from __future__ import annotations

import json

import httpx

from app.config import SAFETY_LABEL, TRIGGER_LABEL
from app.github_events import parse_issue_event, sign_body
from app.models import SessionSnapshot, TaskStatus
from app.service import build_prompt
from tests.conftest import WEBHOOK_SECRET, RecordingTransport


def _post_webhook(client, payload: dict, *, secret: str = WEBHOOK_SECRET):
    body = json.dumps(payload).encode()
    return client.post(
        "/webhooks/github",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "issues",
            "X-Hub-Signature-256": sign_body(body, secret),
        },
    )


def test_signed_webhook_creates_one_task_and_one_session(
    client, transport: RecordingTransport, fixture_payload: dict
) -> None:
    response = _post_webhook(client, fixture_payload)

    assert response.status_code == 202
    assert response.json()["accepted"] is True
    assert response.json()["devin_session_id"] == "devin-test-session"
    assert len(transport.created_sessions) == 1

    tasks = client.get("/tasks").json()
    assert tasks["count"] == 1
    task = tasks["tasks"][0]
    assert task["status"] == TaskStatus.SESSION_CREATED.value
    assert task["issue_number"] == 4242
    assert task["devin_session_url"] == "https://app.devin.ai/sessions/test"
    assert task["estimated_engineer_hours"] == 2


def test_invalid_signature_never_reaches_the_devin_client(
    client, transport: RecordingTransport, fixture_payload: dict
) -> None:
    response = _post_webhook(client, fixture_payload, secret="wrong-secret")

    assert response.status_code == 401
    assert transport.requests == []
    assert client.get("/tasks").json()["count"] == 0


def test_wrong_repository_is_ignored_without_a_session(
    client, transport: RecordingTransport, fixture_payload: dict
) -> None:
    fixture_payload["repository"]["full_name"] = "someone-else/superset"

    response = _post_webhook(client, fixture_payload)

    assert response.status_code == 202
    assert response.json()["reason"] == "repository_not_allowed"
    assert transport.created_sessions == []
    assert client.get("/tasks").json()["count"] == 0


def test_missing_safety_label_is_ignored_without_a_session(
    client, transport: RecordingTransport, fixture_payload: dict
) -> None:
    fixture_payload["issue"]["labels"] = [{"id": 1, "name": TRIGGER_LABEL}]

    response = _post_webhook(client, fixture_payload)

    assert response.json()["reason"] == "safety_label_missing"
    assert transport.created_sessions == []
    assert client.get("/tasks").json()["count"] == 0


def test_duplicate_event_creates_no_second_task_or_session(
    client, transport: RecordingTransport, fixture_payload: dict
) -> None:
    _post_webhook(client, fixture_payload)
    second = _post_webhook(client, fixture_payload)

    assert second.json()["accepted"] is False
    assert second.json()["reason"] == "duplicate_task"
    assert len(transport.created_sessions) == 1
    assert client.get("/tasks").json()["count"] == 1


def test_simulation_endpoint_uses_the_same_policy(
    client, transport: RecordingTransport, fixture_payload: dict
) -> None:
    response = client.post("/simulate/issue-labeled", json=fixture_payload)

    assert response.status_code == 202
    assert response.json()["accepted"] is True
    assert len(transport.created_sessions) == 1


def test_simulation_endpoint_is_disabled_outside_development(
    client, settings, fixture_payload: dict
) -> None:
    client.app.state.settings = settings.model_copy(update={"app_env": "production"})

    response = client.post("/simulate/issue-labeled", json=fixture_payload)

    assert response.status_code == 404


def test_eligible_event_builds_the_required_prompt(
    client, transport: RecordingTransport, fixture_payload: dict
) -> None:
    _post_webhook(client, fixture_payload)

    body = json.loads(transport.created_sessions[0].content)
    prompt = body["prompt"]

    assert body["repos"] == ["example-owner/superset"]
    assert "https://github.com/example-owner/superset/issues/4242" in prompt
    assert "Support standard q filtering in the Extensions list API" in prompt
    assert "Acceptance criteria" in prompt
    assert "Do not merge the pull request" in prompt
    assert "open a pull request" in prompt
    assert WEBHOOK_SECRET not in prompt


def test_prompt_contains_no_secrets(fixture_payload: dict) -> None:
    prompt = build_prompt(parse_issue_event(fixture_payload))

    assert TRIGGER_LABEL in prompt
    assert SAFETY_LABEL in prompt
    assert "cog_" not in prompt


def test_successful_terminal_session_becomes_succeeded(
    client, service, fixture_payload: dict
) -> None:
    _post_webhook(client, fixture_payload)
    task = service.repository.list_all()[0]

    updated = service.apply_snapshot(
        task,
        SessionSnapshot(
            session_id="devin-test-session",
            status="exit",
            status_detail="finished",
            url="https://app.devin.ai/sessions/test",
            pr_urls=["https://github.com/example-owner/superset/pull/99"],
            structured_output={
                "outcome": "pr_opened",
                "summary": "Added q filtering support",
                "pr_url": "https://github.com/example-owner/superset/pull/99",
                "validation_summary": "pytest tests/extensions -q: 12 passed",
            },
        ),
    )

    assert updated.status is TaskStatus.SUCCEEDED
    assert updated.pr_url == "https://github.com/example-owner/superset/pull/99"
    assert updated.validation_summary == "pytest tests/extensions -q: 12 passed"
    assert updated.blocker_reason is None
    assert updated.completed_at is not None
    assert updated.elapsed_seconds is not None


def test_final_report_wins_over_a_session_still_waiting_for_the_user(
    client, service, fixture_payload: dict
) -> None:
    _post_webhook(client, fixture_payload)
    task = service.repository.list_all()[0]

    updated = service.apply_snapshot(
        task,
        SessionSnapshot(
            session_id="devin-test-session",
            status="running",
            status_detail="waiting_for_user",
            pr_urls=["https://github.com/example-owner/superset/pull/99"],
            structured_output={
                "outcome": "pr_opened",
                "summary": "Added q filtering support",
                "pr_url": "https://github.com/example-owner/superset/pull/99",
                "validation_summary": "pytest tests/extensions -q: 12 passed",
            },
        ),
    )

    assert updated.status is TaskStatus.SUCCEEDED
    assert updated.completed_at is not None
    assert service.repository.list_unfinished() == []


def test_waiting_session_without_a_final_report_is_blocked(
    client, service, fixture_payload: dict
) -> None:
    _post_webhook(client, fixture_payload)
    task = service.repository.list_all()[0]

    updated = service.apply_snapshot(
        task,
        SessionSnapshot(
            session_id="devin-test-session",
            status="running",
            status_detail="waiting_for_user",
        ),
    )

    assert updated.status is TaskStatus.BLOCKED
    assert updated.completed_at is None


def test_blocked_session_records_the_blocker(
    client, service, fixture_payload: dict
) -> None:
    _post_webhook(client, fixture_payload)
    task = service.repository.list_all()[0]

    updated = service.apply_snapshot(
        task,
        SessionSnapshot(
            session_id="devin-test-session",
            status="exit",
            structured_output={
                "outcome": "blocked",
                "summary": "needs product decision",
                "blocker_reason": "Acceptance criteria require a schema change",
            },
        ),
    )

    assert updated.status is TaskStatus.BLOCKED
    assert updated.blocker_reason == "Acceptance criteria require a schema change"
    assert updated.pr_url is None


def test_running_session_moves_to_in_progress(
    client, service, fixture_payload: dict
) -> None:
    _post_webhook(client, fixture_payload)
    task = service.repository.list_all()[0]

    updated = service.apply_snapshot(
        task,
        SessionSnapshot(
            session_id="devin-test-session", status="running", status_detail="working"
        ),
    )

    assert updated.status is TaskStatus.IN_PROGRESS
    assert updated.completed_at is None
    assert service.repository.list_unfinished() == [updated]


def test_errored_session_becomes_failed(client, service, fixture_payload: dict) -> None:
    _post_webhook(client, fixture_payload)
    task = service.repository.list_all()[0]

    updated = service.apply_snapshot(
        task, SessionSnapshot(session_id="devin-test-session", status="error")
    )

    assert updated.status is TaskStatus.FAILED
    assert updated.blocker_reason is not None
    assert service.repository.list_unfinished() == []


def test_devin_api_failure_marks_the_task_failed(
    settings, fixture_payload: dict
) -> None:
    from app.devin_client import DevinClient
    from app.repository import TaskRepository
    from app.service import MaintenanceService

    transport = RecordingTransport(lambda request: httpx.Response(500, json={}))
    service = MaintenanceService(
        settings=settings,
        repository=TaskRepository(":memory:"),
        devin_client=DevinClient(
            api_key="cog_test_key", org_id="org-test", transport=transport
        ),
    )

    result = service.handle_issue_event(parse_issue_event(fixture_payload))

    assert result.accepted is True
    assert result.task is not None
    assert result.task.status is TaskStatus.FAILED
    assert result.task.devin_session_id is None


def test_poll_unfinished_advances_tasks(
    client, service, transport: RecordingTransport, fixture_payload: dict
) -> None:
    _post_webhook(client, fixture_payload)

    updated = service.poll_unfinished()

    assert [task.status for task in updated] == [TaskStatus.IN_PROGRESS]
    assert any(request.method == "GET" for request in transport.requests)
