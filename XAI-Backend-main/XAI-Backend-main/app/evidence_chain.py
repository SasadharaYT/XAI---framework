"""Project-scoped evidence journal. Writers hold the project row lock."""

import hashlib
import json
from datetime import UTC, datetime

from sqlalchemy import String, Text, UniqueConstraint, literal, select, update
from sqlalchemy.orm import Mapped, mapped_column

from . import main as core


class EvidenceHead(core.Base):
    __tablename__ = "evidence_heads"
    project_id: Mapped[str] = mapped_column(String, primary_key=True)
    position: Mapped[int]
    digest: Mapped[str] = mapped_column(String(64))


class EvidenceEvent(core.Base):
    __tablename__ = "evidence_events"
    __table_args__ = (UniqueConstraint("project_id", "request_id", "kind"),)
    project_id: Mapped[str] = mapped_column(String, primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    previous: Mapped[str] = mapped_column(String(64))
    digest: Mapped[str] = mapped_column(String(64))
    body: Mapped[str] = mapped_column(Text)


GENESIS = "0" * 64
SUMMARY_TEXT = {
    "completed": "Operation completed",
    "no_changes": "Operation completed without changes",
    "changes_applied": "Operation applied changes",
}
EXPLANATION_TEXT = {
    "completed_requested_operation": "The agent reports that it completed the requested operation.",
    "no_changes_needed": "The agent reports that no changes were needed.",
}
PREDECESSOR = {
    "authorization_verified": "evaluation",
    "execution_started": "authorization_verified",
    "execution_finished": "execution_started",
    "execution_blocked": "evaluation",
}


def canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def digest(body: str) -> str:
    return hashlib.sha256(body.encode("ascii")).hexdigest()


def lock_project(db, project_id):
    # PostgreSQL takes a row lock. SQLite serializes writes at database scope.
    db.execute(
        update(core.Project)
        .where(core.Project.id == project_id)
        .values(id=core.Project.id)
    )


def now():
    return datetime.now(UTC).isoformat()


def append(db, project_id, request_id, kind, data, *, timestamp=None):
    head = db.get(EvidenceHead, project_id)
    position, previous = (head.position + 1, head.digest) if head else (1, GENESIS)
    body = canonical(
        {
            "version": 1,
            "project_id": project_id,
            "position": position,
            "request_id": request_id,
            "kind": kind,
            "previous": previous,
            "recorded_at": timestamp or now(),
            "data": data,
        }
    )
    event = EvidenceEvent(
        project_id=project_id,
        position=position,
        request_id=request_id,
        kind=kind,
        previous=previous,
        digest=digest(body),
        body=body,
    )
    db.add(event)
    if head is None:
        db.add(
            EvidenceHead(project_id=project_id, position=position, digest=event.digest)
        )
    else:
        head.position, head.digest = position, event.digest
    return event


def valid_data(kind, data):
    if not isinstance(data, dict):
        return False
    if kind == "evaluation":
        return (
            set(data)
            == {"agent_id", "action_name", "outcome", "risk_level", "policy_version"}
            and all(isinstance(value, str) for value in data.values())
            and data["outcome"] in ("allow", "approval_required", "deny")
            and data["risk_level"] in ("low", "medium", "high", "critical")
        )
    if kind in ("authorization_verified", "execution_started"):
        return not data
    if kind == "execution_blocked":
        return (
            set(data) == {"stage", "failure_code"}
            and data["stage"]
            in (
                "evaluation",
                "authorization_verification",
                "approval_waiting",
                "start_reporting",
                "completion_reporting",
            )
            and data["failure_code"]
            in (
                "denied",
                "expired",
                "rejected",
                "timeout",
                "invalid_authorization",
                "interrupted",
                "report_unavailable",
                "request_failed",
            )
        )
    if kind != "execution_finished":
        return False
    if data.get("outcome") != "succeeded":
        return set(data) == {"outcome", "failure_code"} and (
            data["outcome"],
            data["failure_code"],
        ) in (("failed", "tool_error"), ("interrupted", "interrupted"))
    if not set(data) <= {"outcome", "summary", "explanation"}:
        return False
    if "summary" in data and data["summary"] not in SUMMARY_TEXT.values():
        return False
    if "explanation" in data:
        explanation = data["explanation"]
        return (
            isinstance(explanation, dict)
            and set(explanation) == {"method", "source", "text"}
            and explanation["method"] == "approved_catalog"
            and explanation["source"] == "agent"
            and explanation["text"] in EXPLANATION_TEXT.values()
        )
    return True


def verify(db, project_id, checkpoint=None, *, selected=None):
    scope = select(literal(project_id).label("project_id")).subquery()
    rows = db.execute(
        select(EvidenceEvent, EvidenceHead.position, EvidenceHead.digest)
        .select_from(scope)
        .outerjoin(EvidenceHead, EvidenceHead.project_id == scope.c.project_id)
        .outerjoin(EvidenceEvent, EvidenceEvent.project_id == scope.c.project_id)
        .order_by(EvidenceEvent.position)
    )
    last, expected = 0, GENESIS
    previous, checked = GENESIS, 0
    anchored = checkpoint is None
    requests = {}
    for row, head_position, head_digest in rows:
        last, expected = (
            (head_position, head_digest) if head_position is not None else (0, GENESIS)
        )
        if row is None:
            continue
        try:
            body = json.loads(row.body)
            seen = requests.setdefault(row.request_id, set())
            valid = (
                row.position == checked + 1
                and row.previous == previous
                and isinstance(body, dict)
                and canonical(body) == row.body
                and set(body)
                == {
                    "version",
                    "project_id",
                    "position",
                    "request_id",
                    "kind",
                    "previous",
                    "recorded_at",
                    "data",
                }
                and type(body["version"]) is int
                and type(body["position"]) is int
                and body["version"] == 1
                and body["project_id"] == project_id
                and body["request_id"] == row.request_id
                and body["kind"] == row.kind
                and body["position"] == row.position
                and body["previous"] == previous
                and valid_data(row.kind, body["data"])
                and row.kind not in seen
                and (row.kind == "evaluation" or PREDECESSOR[row.kind] in seen)
                and datetime.fromisoformat(body["recorded_at"]).utcoffset() is not None
                and digest(row.body) == row.digest
            )
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            valid = False
        if not valid:
            break
        seen.add(row.kind)
        if selected is not None and row.request_id in selected:
            selected[row.request_id].append(body)
        previous, checked = row.digest, row.position
        if checkpoint and checked == checkpoint["position"]:
            anchored = previous == checkpoint["digest"]
    else:
        if (checked, previous) == (last, expected):
            return {
                "status": "verified" if checked else "not_recorded",
                "checked_through": checked,
                "head_position": last,
                "head_hash": expected,
                "checkpoint_matches": anchored if checkpoint else None,
            }
    return {
        "status": "invalid",
        "checked_through": checked,
        "head_position": last,
        "head_hash": None,
        "checkpoint_matches": False if checkpoint else None,
    }
