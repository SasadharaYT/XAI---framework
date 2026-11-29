"""Ingest bounded SDK lifecycle reports for an accepted evaluation."""

import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from . import main as core
from .evidence_chain import (
    EXPLANATION_TEXT,
    SUMMARY_TEXT,
    EvidenceEvent,
    append,
    lock_project,
)
from .governance import current_project

router = APIRouter()


class ExplanationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["agent"]
    method: Literal["approved_catalog"]
    code: Literal["completed_requested_operation", "no_changes_needed"]


class ExecutionReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=256)
    event: Literal["start", "finish", "failure"]
    stage: Literal[
        "evaluation",
        "authorization_verification",
        "approval_waiting",
        "start_reporting",
        "tool_execution",
        "completion_reporting",
    ]
    outcome: Literal["succeeded", "failed", "interrupted"] | None = None
    failure_code: (
        Literal[
            "denied",
            "expired",
            "rejected",
            "timeout",
            "invalid_authorization",
            "interrupted",
            "report_unavailable",
            "tool_error",
            "request_failed",
        ]
        | None
    ) = None
    summary: Literal["completed", "no_changes", "changes_applied"] | None = None
    explanation: ExplanationIn | None = None


def report_data(report: ExecutionReport) -> tuple[dict[str, Any], str]:
    if (
        report.event == "start"
        and report.stage == "tool_execution"
        and not any(
            (report.outcome, report.failure_code, report.summary, report.explanation)
        )
    ):
        return {}, "execution_started"
    if report.event == "finish" and report.stage == "tool_execution":
        if report.outcome == "succeeded" and not report.failure_code:
            data: dict[str, Any] = {"outcome": report.outcome}
            if report.summary:
                data["summary"] = SUMMARY_TEXT[report.summary]
            if report.explanation:
                data["explanation"] = {
                    "text": EXPLANATION_TEXT[report.explanation.code],
                    "source": report.explanation.source,
                    "method": report.explanation.method,
                }
            return data, "execution_finished"
        if (
            (report.outcome, report.failure_code)
            in (("failed", "tool_error"), ("interrupted", "interrupted"))
            and not report.summary
            and not report.explanation
        ):
            return {
                "outcome": report.outcome,
                "failure_code": report.failure_code,
            }, "execution_finished"
    if (
        report.event == "failure"
        and report.stage != "tool_execution"
        and not any((report.outcome, report.summary, report.explanation))
    ):
        allowed = {
            "evaluation": {"denied", "request_failed", "interrupted"},
            "authorization_verification": {
                "invalid_authorization",
                "expired",
                "request_failed",
                "interrupted",
            },
            "approval_waiting": {
                "expired",
                "rejected",
                "timeout",
                "request_failed",
                "interrupted",
            },
            "start_reporting": {"report_unavailable", "interrupted"},
            "completion_reporting": {"report_unavailable", "interrupted"},
        }
        if report.failure_code in allowed[report.stage]:
            return {
                "stage": report.stage,
                "failure_code": report.failure_code,
            }, "execution_blocked"
    raise HTTPException(422, "Invalid execution lifecycle transition")


@router.post("/api/v1/oversight/execution-reports")
def report_execution(
    report: ExecutionReport, project_id: Annotated[str, Depends(current_project)]
):
    data, kind = report_data(report)
    with core.SessionLocal() as db:
        lock_project(db, project_id)
        events = db.scalars(
            select(EvidenceEvent).where(
                EvidenceEvent.project_id == project_id,
                EvidenceEvent.request_id == report.request_id,
            )
        ).all()
        by_kind = {event.kind: json.loads(event.body) for event in events}
        if "evaluation" not in by_kind:
            raise HTTPException(404, "Evaluation reporting is unavailable")
        if kind in by_kind:
            previous = by_kind[kind]
            if previous["data"] != data:
                raise HTTPException(409, "Conflicting execution report")
            return {"recorded_at": previous["recorded_at"]}
        decision = by_kind["evaluation"]["data"]["outcome"]
        verified = "authorization_verified" in by_kind
        if kind == "execution_started":
            valid = verified and "execution_blocked" not in by_kind
        elif kind == "execution_finished":
            blocked = by_kind.get("execution_blocked")
            valid = "execution_started" in by_kind and (
                blocked is None or blocked["data"]["stage"] == "completion_reporting"
            )
        elif report.stage == "start_reporting":
            valid = verified and "execution_finished" not in by_kind
        elif report.stage == "completion_reporting":
            valid = (
                "execution_started" in by_kind and "execution_finished" not in by_kind
            )
        else:
            valid = "execution_started" not in by_kind and not verified
            if report.failure_code == "denied":
                valid = valid and decision == "deny"
        if not valid:
            raise HTTPException(409, "Execution report is out of order")
        event = append(db, project_id, report.request_id, kind, data)
        db.commit()
        return {"recorded_at": json.loads(event.body)["recorded_at"]}
