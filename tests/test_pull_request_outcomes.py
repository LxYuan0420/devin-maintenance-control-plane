from __future__ import annotations

import json

import pytest

from app.github_events import (
    MalformedEventError,
    parse_pull_request_event,
    sign_body,
)
from app.models import PullRequestState, SessionSnapshot, TaskStatus
from tests.conftest import TARGET_REPOSITORY, WEBHOOK_SECRET

PR_URL = f"https://github.com/{TARGET_REPOSITORY}/pull/77"


def _pull_request_payload(
    *,
    action: str = "closed",
    merged: bool = True,
    repository: str = TARGET_REPOSITORY,
    pr_url: str = PR_URL,
) -> dict:
    return {
        "action": action,
        "repository": {"full_name": repository},
        "pull_request": {
            "html_url": pr_url,
            "number": 77,
            "state": "closed" if action == "closed" else "open",
            "merged": merged,
            "created_at": "2026-08-01T09:00:00Z",
            "merged_at": "2026-08-01T11:30:00Z" if merged else None,
            "closed_at": "2026-08-01T11:30:00Z" if action == "closed" else None,
        },
    }


def _post_pull_request(client, payload: dict, *, secret: str = WEBHOOK_SECRET):
    body = json.dumps(payload).encode()
    return client.post(
        "/webhooks/github",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "pull_request",
            "X-Hub-Signature-256": sign_body(body, secret),
        },
    )


def _deliver_pull_request(client, service, fixture_payload: dict):
    """Drive one issue through to a succeeded task owning PR_URL."""
    body = json.dumps(fixture_payload).encode()
    client.post(
        "/webhooks/github",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "issues",
            "X-Hub-Signature-256": sign_body(body, WEBHOOK_SECRET),
        },
    )
    task = service.repository.list_all()[0]
    return service.apply_snapshot(
        task,
        SessionSnapshot(
            session_id="devin-test-session",
            status="exit",
            structured_output={
                "outcome": "pr_opened",
                "pr_url": PR_URL,
                "validation_summary": "pytest -q: 12 passed",
            },
        ),
    )


def test_merged_pull_request_records_outcome_and_review_latency(
    client, service, fixture_payload: dict
) -> None:
    task = _deliver_pull_request(client, service, fixture_payload)
    assert task.status is TaskStatus.SUCCEEDED

    response = _post_pull_request(client, _pull_request_payload())

    assert response.status_code == 202
    assert response.json()["accepted"] is True

    updated = service.repository.get(task.id)
    assert updated is not None
    assert updated.pr_state is PullRequestState.MERGED
    assert updated.pr_merged_at == "2026-08-01T11:30:00Z"
    assert updated.review_latency_seconds == 9000.0


def test_closed_unmerged_pull_request_is_recorded_as_closed(
    client, service, fixture_payload: dict
) -> None:
    task = _deliver_pull_request(client, service, fixture_payload)

    _post_pull_request(client, _pull_request_payload(merged=False))

    updated = service.repository.get(task.id)
    assert updated is not None
    assert updated.pr_state is PullRequestState.CLOSED
    assert updated.pr_merged_at is None
    assert updated.review_latency_seconds is None


def test_pull_request_the_service_did_not_delegate_is_ignored(
    client, service, fixture_payload: dict
) -> None:
    task = _deliver_pull_request(client, service, fixture_payload)

    response = _post_pull_request(
        client,
        _pull_request_payload(
            pr_url=f"https://github.com/{TARGET_REPOSITORY}/pull/999"
        ),
    )

    assert response.status_code == 202
    assert response.json()["accepted"] is False
    assert response.json()["reason"] == "no_matching_task"

    unchanged = service.repository.get(task.id)
    assert unchanged is not None
    assert unchanged.pr_state is None


def test_pull_request_from_another_repository_is_rejected(client) -> None:
    response = _post_pull_request(
        client, _pull_request_payload(repository="someone-else/superset")
    )

    assert response.status_code == 202
    assert response.json()["reason"] == "repository_not_allowed"


def test_pull_request_actions_that_do_not_change_the_outcome_are_ignored(
    client,
) -> None:
    response = _post_pull_request(
        client, _pull_request_payload(action="synchronize", merged=False)
    )

    assert response.status_code == 202
    assert response.json()["reason"] == "unsupported_action"


def test_unsigned_pull_request_event_is_rejected(client, service) -> None:
    response = _post_pull_request(client, _pull_request_payload(), secret="wrong")

    assert response.status_code == 401


def test_malformed_pull_request_payload_is_reported() -> None:
    payload = _pull_request_payload()
    del payload["pull_request"]["merged"]

    with pytest.raises(MalformedEventError):
        parse_pull_request_event(payload)


def test_report_exposes_merge_rate_and_review_latency(
    client, service, fixture_payload: dict
) -> None:
    empty = client.get("/report").json()
    assert empty["merge_rate"] is None
    assert empty["median_review_latency_seconds"] is None
    assert empty["pull_requests_awaiting_review"] == 0

    _deliver_pull_request(client, service, fixture_payload)

    awaiting = client.get("/report").json()
    assert awaiting["delivered_pull_requests"] == 1
    assert awaiting["pull_requests_awaiting_review"] == 1
    assert awaiting["merge_rate"] is None

    _post_pull_request(client, _pull_request_payload())

    merged = client.get("/report").json()
    assert merged["merged_pull_requests"] == 1
    assert merged["closed_unmerged_pull_requests"] == 0
    assert merged["pull_requests_awaiting_review"] == 0
    assert merged["merge_rate"] == 1.0
    assert merged["median_review_latency_seconds"] == 9000.0
    assert "not reviewer effort" in merged["review_definition"]
