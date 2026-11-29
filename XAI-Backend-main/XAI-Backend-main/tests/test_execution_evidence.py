import hashlib

import pytest
from sqlalchemy import delete, update
from test_automatic_authorization import verification as authorization_request
from test_policy import store_policy
from test_project_policy import api as project_api

from app import governance, main
from app.evidence_anchor import DirectoryAnchor, publish_checkpoint, verification
from app.evidence_chain import EvidenceEvent, verify

api = project_api

REPORTS = "/api/v1/oversight/execution-reports"
DETAIL = "/api/v1/projects/p/evaluations/r"
VERIFY = "/api/v1/projects/p/evidence-verification"
KEY = {"Authorization": "Bearer sdk-key"}


def report(client, event, stage="tool_execution", **data):
    return client.post(
        REPORTS,
        headers=KEY,
        json={"request_id": "r", "event": event, "stage": stage, **data},
    )


def accept(api, authorize=True):
    _, _, sessions, action = api
    store_policy(sessions, "allow")
    result = governance.evaluate_action(action, "r", "p", "1")
    assert result["execution_reporting_version"] == 1
    if authorize:
        governance.verify_authorization(
            authorization_request(action, result["authorization_receipt"]), "p"
        )


def test_receipt_transitions_idempotency_and_safe_fields(api):
    client, headers, _, _ = api
    accept(api, authorize=False)
    assert report(client, "start").status_code == 409
    accept(api)
    assert report(client, "finish", outcome="succeeded").status_code == 409
    first = report(client, "start")
    assert first.status_code == 200
    assert report(client, "start").json() == first.json()
    pending = client.get(DETAIL, headers=headers["member"]).json()
    assert pending["execution_receipt"]["outcome"] == "incomplete"
    assert pending["execution_receipt"]["finished_at"] is None
    assert pending["recorded_explanation"] is None
    secret = "secret-person@example.test"
    rejected = report(client, "finish", outcome="succeeded", summary=secret)
    assert rejected.status_code == 422
    assert secret not in rejected.text
    details = {
        "outcome": "succeeded",
        "summary": "no_changes",
        "explanation": {
            "source": "agent",
            "method": "approved_catalog",
            "code": "no_changes_needed",
        },
    }
    assert (
        report(
            client,
            "finish",
            **{
                **details,
                "explanation": {**details["explanation"], "source": "policy_evaluator"},
            },
        ).status_code
        == 422
    )
    finish = report(client, "finish", **details)
    assert finish.status_code == 200
    assert report(client, "finish", **details).json() == finish.json()
    assert (
        report(
            client, "finish", outcome="failed", failure_code="tool_error"
        ).status_code
        == 409
    )
    record = client.get(DETAIL, headers=headers["member"]).json()
    assert (
        record["execution_receipt"]["summary"] == "Operation completed without changes"
    )
    assert record["recorded_explanation"]["source"] == "agent"
    assert record["recorded_explanation"]["policy_version"] == "v1"
    assert record["evidence_chain"]["checked_through"] == 4
    assert record["evidence_chain"]["anchor_status"] == "unconfigured"


@pytest.mark.parametrize(
    ("outcome", "stage", "code"),
    [
        ("deny", "evaluation", "denied"),
        ("allow", "authorization_verification", "invalid_authorization"),
        ("allow", "authorization_verification", "expired"),
        ("approval_required", "approval_waiting", "rejected"),
        ("approval_required", "approval_waiting", "expired"),
    ],
)
def test_blocked_receipt_has_no_tool_start(api, outcome, stage, code):
    client, headers, sessions, action = api
    store_policy(sessions, outcome)
    governance.evaluate_action(action, "r", "p")
    assert report(client, "failure", stage, failure_code=code).status_code == 200
    receipt = client.get(DETAIL, headers=headers["member"]).json()["execution_receipt"]
    assert receipt["outcome"] == "blocked"
    assert receipt["stage"] == stage
    assert receipt["failure_code"] == code
    assert receipt["started_at"] is receipt["finished_at"] is None


@pytest.mark.parametrize("damage", ["modified", "deleted", "truncated", "reordered"])
def test_chain_detects_damage(api, damage):
    _, _, sessions, _ = api
    accept(api)
    with sessions.begin() as db:
        target = EvidenceEvent.position == (2 if damage == "truncated" else 1)
        if damage in ("deleted", "truncated"):
            db.execute(delete(EvidenceEvent).where(target))
        else:
            values = {"body": "[]"} if damage == "modified" else {"position": 3}
            db.execute(update(EvidenceEvent).where(target).values(**values))
    with sessions() as db:
        assert verify(db, "p")["status"] == "invalid"


def test_anchor_failure_retry_and_access(api, tmp_path, monkeypatch):
    client, headers, sessions, _ = api
    accept(api)
    directory = tmp_path / "external"
    monkeypatch.setenv("EVIDENCE_ANCHOR_DIRECTORY", str(directory))
    provider = DirectoryAnchor(directory)
    with pytest.raises(OSError), sessions.begin() as db:
        publish_checkpoint(db, "p", provider)
    with sessions() as db:
        assert verification(db, "p")["anchor_status"] == "unavailable"
    directory.mkdir()
    with sessions() as db:
        assert verification(db, "p")["anchor_status"] == "pending"
    with monkeypatch.context() as failure:

        def unavailable(*_args):
            raise OSError("publication failed")

        failure.setattr(provider, "publish", unavailable)
        with pytest.raises(OSError), sessions.begin() as db:
            publish_checkpoint(db, "p", provider)
    with sessions() as db:
        assert verification(db, "p")["anchor_status"] == "pending"
    for _ in range(2):
        with sessions.begin() as db:
            publish_checkpoint(db, "p", provider)
    assert client.get(VERIFY, headers=headers["other"]).status_code == 403
    assert client.get(VERIFY, headers=KEY).status_code == 401
    assert client.get(VERIFY, headers=headers["member"]).json()["anchor_through"] == 2
    provider.publish("p", {"project_id": "p", "position": 2, "digest": "a" * 64})
    assert (
        client.get(VERIFY, headers=headers["member"]).json()["anchor_status"]
        == "mismatch"
    )
    with pytest.raises(ValueError), sessions.begin() as db:
        publish_checkpoint(db, "p", provider)
    assert (
        client.post(
            REPORTS,
            json={"request_id": "r", "event": "start", "stage": "tool_execution"},
        ).status_code
        == 401
    )


def test_reports_cannot_cross_projects(api):
    client, _, sessions, _ = api
    accept(api)
    with sessions.begin() as db:
        db.add(
            main.ProjectAPIKey(
                id="other-key",
                project_id="q",
                name="SDK",
                key_prefix="other",
                key_hash=hashlib.sha256(b"other-key").hexdigest(),
                created_by="other",
            )
        )
    response = client.post(
        REPORTS,
        headers={"Authorization": "Bearer other-key"},
        json={"request_id": "r", "event": "start", "stage": "tool_execution"},
    )
    assert response.status_code == 404
