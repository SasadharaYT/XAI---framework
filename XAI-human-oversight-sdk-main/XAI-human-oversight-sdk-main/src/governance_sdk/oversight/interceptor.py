"""Execution gate shared by protected sync and async tool calls."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from inspect import isawaitable
from typing import Any

from ..exceptions import (
    ApprovalExpiredError,
    ApprovalRejectedError,
    ApprovalTimeoutError,
    AuthorizationVerificationError,
    BackendUnavailableError,
)
from ..models import ActionRequest, ApprovalDecision, ApprovalStatus
from .approval_handler import _AuthorizationReceiptExpiredError
from .manager import ApprovalManager


class ExecutionInterceptor:
    """Enforce backend decisions and prevent in-process duplicate executions."""

    def __init__(self, manager: ApprovalManager) -> None:
        self._manager = manager
        self._sync_lock = threading.Lock()
        self._claimed: set[str] = set()

    def _claim(self, request: ActionRequest) -> None:
        with self._sync_lock:
            if request.request_id in self._claimed:
                raise AuthorizationVerificationError(
                    "This authorization request was already attempted"
                )
            self._claimed.add(request.request_id)

    @staticmethod
    def _failure(stage: str, error: BaseException) -> dict[str, Any]:
        if stage == "tool_execution":
            outcome = "failed" if isinstance(error, Exception) else "interrupted"
            return {
                "event": "finish",
                "stage": stage,
                "outcome": outcome,
                "failure_code": "tool_error" if outcome == "failed" else "interrupted",
            }
        if (
            isinstance(error, (AuthorizationVerificationError, _AuthorizationReceiptExpiredError))
            and stage == "approval_waiting"
        ):
            stage = "authorization_verification"
        if not isinstance(error, Exception):
            code = "interrupted"
        elif stage in ("start_reporting", "completion_reporting"):
            code = "report_unavailable"
        elif isinstance(error, ApprovalExpiredError):
            code = "expired"
        elif isinstance(error, ApprovalTimeoutError):
            code = "timeout"
        elif isinstance(error, ApprovalRejectedError):
            code = "denied" if stage == "evaluation" else "rejected"
        elif isinstance(error, AuthorizationVerificationError):
            code = "invalid_authorization"
        else:
            code = "request_failed"
        return {"event": "failure", "stage": stage, "failure_code": code}

    def _report(
        self, request: ActionRequest, report: dict[str, Any], *, required: bool = False
    ) -> bool:
        for _ in range(2):
            try:
                reply = self._manager.http.request(
                    "POST",
                    "/api/v1/oversight/execution-reports",
                    json={"request_id": request.request_id, **report},
                )
                if isinstance(reply, dict) and isinstance(reply.get("recorded_at"), str):
                    return True
            except Exception:
                # Even a locally closed transport must preserve the tool result or exception.
                pass
        if required:
            raise BackendUnavailableError("Execution start could not be confirmed")
        return False

    async def _areport(
        self,
        request: ActionRequest,
        report: dict[str, Any],
        *,
        required: bool = False,
    ) -> bool:
        for _ in range(2):
            try:
                reply = await self._manager.http.arequest(
                    "POST",
                    "/api/v1/oversight/execution-reports",
                    json={"request_id": request.request_id, **report},
                )
                if isinstance(reply, dict) and isinstance(reply.get("recorded_at"), str):
                    return True
            except asyncio.CancelledError:
                if required:
                    raise
                return False
            except Exception:
                pass
        if required:
            raise BackendUnavailableError("Execution start could not be confirmed")
        return False

    @staticmethod
    def _reporting_failure() -> dict[str, str]:
        return {
            "event": "failure",
            "stage": "completion_reporting",
            "failure_code": "report_unavailable",
        }

    def _complete(self, request: ActionRequest, report: dict[str, Any]) -> None:
        if not self._report(request, report) and report["event"] == "finish":
            self._report(request, self._reporting_failure())

    async def _acomplete(self, request: ActionRequest, report: dict[str, Any]) -> None:
        if not await self._areport(request, report) and report["event"] == "finish":
            await self._areport(request, self._reporting_failure())

    @staticmethod
    def _success(safe_summary: str | None, explanation_code: str | None) -> dict[str, Any]:
        report: dict[str, Any] = {
            "event": "finish",
            "stage": "tool_execution",
            "outcome": "succeeded",
        }
        if safe_summary in ("completed", "no_changes", "changes_applied"):
            report["summary"] = safe_summary
        if explanation_code in ("completed_requested_operation", "no_changes_needed"):
            report["explanation"] = {
                "source": "agent",
                "method": "approved_catalog",
                "code": explanation_code,
            }
        return report

    def run(
        self,
        request: ActionRequest,
        function: Callable[[], Any],
        timeout: float | None,
        on_decision: Callable[[ApprovalDecision], Any] | None = None,
        *,
        safe_summary: str | None = None,
        explanation_code: str | None = None,
    ) -> Any:
        self._claim(request)
        stage, reporting = "evaluation", True
        try:
            evaluation = self._manager.evaluate(request)
            reporting = evaluation.execution_reporting_version == 1
            if evaluation.outcome == "deny":
                raise ApprovalRejectedError(evaluation.reason or "Backend denied this action")
            if evaluation.outcome == "allow":
                stage = "authorization_verification"
                if evaluation.approval_id is not None:
                    raise AuthorizationVerificationError(
                        "Automatic authorization included an approval ID"
                    )
                self._manager.handler.verify_action(request, evaluation.authorization_receipt or "")
            else:
                stage = "approval_waiting"
                approval = self._manager.create_for_action(request, evaluation.approval_id)
                decision = approval.wait(timeout)
                self._require_approved(decision)
                stage = "start_reporting"
                if on_decision is not None:
                    on_decision(decision)
            stage = "start_reporting"
            if reporting:
                self._report(request, {"event": "start", "stage": "tool_execution"}, required=True)
            stage = "tool_execution"
            result = function()
        except BaseException as error:
            if reporting:
                self._complete(request, self._failure(stage, error))
            raise
        if reporting:
            self._complete(request, self._success(safe_summary, explanation_code))
        return result

    async def arun(
        self,
        request: ActionRequest,
        function: Callable[[], Any],
        timeout: float | None,
        on_decision: Callable[[ApprovalDecision], Any] | None = None,
        *,
        safe_summary: str | None = None,
        explanation_code: str | None = None,
    ) -> Any:
        self._claim(request)
        stage, reporting = "evaluation", True
        try:
            evaluation = await self._manager.aevaluate(request)
            reporting = evaluation.execution_reporting_version == 1
            if evaluation.outcome == "deny":
                raise ApprovalRejectedError(evaluation.reason or "Backend denied this action")
            if evaluation.outcome == "allow":
                stage = "authorization_verification"
                if evaluation.approval_id is not None:
                    raise AuthorizationVerificationError(
                        "Automatic authorization included an approval ID"
                    )
                await self._manager.handler.averify_action(
                    request, evaluation.authorization_receipt or ""
                )
            else:
                stage = "approval_waiting"
                approval = await self._manager.acreate_for_action(request, evaluation.approval_id)
                decision = await approval.await_decision(timeout)
                self._require_approved(decision)
                stage = "start_reporting"
                if on_decision is not None:
                    callback_result = on_decision(decision)
                    if isawaitable(callback_result):
                        await callback_result
            stage = "start_reporting"
            if reporting:
                await self._areport(
                    request, {"event": "start", "stage": "tool_execution"}, required=True
                )
            stage = "tool_execution"
            result = await function()
        except BaseException as error:
            if reporting:
                await self._acomplete(request, self._failure(stage, error))
            raise
        if reporting:
            await self._acomplete(request, self._success(safe_summary, explanation_code))
        return result

    @staticmethod
    def _require_approved(decision: ApprovalDecision) -> None:
        if decision.status == ApprovalStatus.REJECTED:
            raise ApprovalRejectedError("Approval was rejected", comment=decision.reviewer_comment)
        if decision.status == ApprovalStatus.EXPIRED:
            raise ApprovalExpiredError("Approval expired before authorization")
        if decision.status == ApprovalStatus.CANCELLED:
            raise ApprovalRejectedError("Approval was cancelled")
        if decision.status != ApprovalStatus.APPROVED:
            raise BackendUnavailableError("Approval did not reach an executable decision")
