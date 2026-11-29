import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from governance_sdk.exceptions import (
    ApprovalExpiredError,
    AuthorizationVerificationError,
    BackendUnavailableError,
)

EVALUATE = "/api/v1/oversight/evaluate"
VERIFY = "/api/v1/authorizations/verify"
REPORT = "/api/v1/oversight/execution-reports"


@pytest.fixture
def reporting(mocked_governance):
    client = mocked_governance
    events = []

    def evaluate(request):
        assert request.headers["X-Execution-Reporting"] == "1"
        return httpx.Response(
            200,
            json={
                "outcome": "allow",
                "execution_reporting_version": 1,
                "authorization_receipt": "sensitive-receipt",
            },
        )

    def verify(_request):
        return httpx.Response(
            200,
            json={
                "valid": True,
                "consumed": True,
                "expires_at": (datetime.now(UTC) + timedelta(minutes=1)).isoformat(),
            },
        )

    def capture(request):
        events.append(json.loads(request.content))
        return httpx.Response(200, json={"recorded_at": datetime.now(UTC).isoformat()})

    client._test_handlers.update({EVALUATE: evaluate, VERIFY: verify, REPORT: capture})
    return client, events


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("fails", [False, True])
def test_reports_start_before_call_and_sanitizes_completion(reporting, asynchronous, fails):
    client, events = reporting
    sensitive = "secret-person@example.test"

    def tool():
        assert [event["event"] for event in events] == ["start"]
        if fails:
            raise ValueError(sensitive)
        return {"token": sensitive}

    async def async_tool():
        return tool()

    wrapped = client.protect(
        async_tool if asynchronous else tool,
        safe_summary="completed",
        explanation_code="completed_requested_operation",
    )

    def call():
        return asyncio.run(wrapped()) if asynchronous else wrapped()

    if fails:
        with pytest.raises(ValueError, match=sensitive):
            call()
        assert events[-1]["outcome"] == "failed"
        assert events[-1]["failure_code"] == "tool_error"
        assert "summary" not in events[-1]
    else:
        assert call() == {"token": sensitive}
        assert events[-1]["outcome"] == "succeeded"
        assert events[-1]["summary"] == "completed"
        assert events[-1]["explanation"]["source"] == "agent"
    assert [event["event"] for event in events] == ["start", "finish"]
    assert events[0]["request_id"] == events[1]["request_id"]
    assert sensitive not in json.dumps(events)
    assert "sensitive-receipt" not in json.dumps(events)


@pytest.mark.parametrize(
    ("status", "error", "code"),
    [
        (403, AuthorizationVerificationError, "invalid_authorization"),
        (410, ApprovalExpiredError, "expired"),
    ],
)
def test_failed_verification_reports_without_start(reporting, status, error, code):
    client, events = reporting
    client._test_handlers[VERIFY] = lambda _: httpx.Response(status, json={})

    @client.protect
    def tool():
        pytest.fail("Unauthorized tool ran")

    with pytest.raises(error):
        tool()
    assert [(event["stage"], event["failure_code"]) for event in events] == [
        ("authorization_verification", code)
    ]


def test_lost_completion_returns_tool_result_without_replaying(reporting):
    client, events = reporting
    capture = client._test_handlers[REPORT]
    calls = []

    def fail_completion(request):
        response = capture(request)
        return httpx.Response(503, json={}) if events[-1]["event"] == "finish" else response

    client._test_handlers[REPORT] = fail_completion

    @client.protect(idempotency_key=lambda: "12345678-1234-4234-8234-123456789012")
    def tool():
        calls.append(True)
        return "local result"

    assert tool() == "local result"
    assert [event["event"] for event in events] == ["start", "finish", "finish", "failure"]
    assert events[1] == events[2]
    assert events[-1]["stage"] == "completion_reporting"
    with pytest.raises(AuthorizationVerificationError):
        tool()
    assert calls == [True]


def test_unconfirmed_start_keeps_tool_from_running(reporting):
    client, events = reporting
    capture = client._test_handlers[REPORT]

    def lose_start(request):
        response = capture(request)
        return httpx.Response(503, json={}) if events[-1]["event"] == "start" else response

    client._test_handlers[REPORT] = lose_start

    @client.protect
    def tool():
        pytest.fail("Tool ran without a confirmed start")

    with pytest.raises(BackendUnavailableError):
        tool()
    assert [event["event"] for event in events] == ["start", "start", "failure"]
    assert events[-1]["stage"] == "start_reporting"
