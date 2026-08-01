from __future__ import annotations

from app import policy
from app.github_events import parse_issue_event
from app.models import DecisionReason

TARGET = "example-owner/superset"


def _decide(payload: dict, *, has_existing_task: bool = False):
    return policy.evaluate(
        parse_issue_event(payload),
        target_repository=TARGET,
        has_existing_task=has_existing_task,
    )


def test_eligible_event(fixture_payload: dict) -> None:
    decision = _decide(fixture_payload)

    assert decision.eligible is True
    assert decision.reason is DecisionReason.ELIGIBLE


def test_wrong_repository_is_ignored(fixture_payload: dict) -> None:
    fixture_payload["repository"]["full_name"] = "someone-else/superset"

    decision = _decide(fixture_payload)

    assert decision.eligible is False
    assert decision.reason is DecisionReason.REPOSITORY_NOT_ALLOWED


def test_other_action_is_ignored(fixture_payload: dict) -> None:
    fixture_payload["action"] = "unlabeled"

    assert _decide(fixture_payload).reason is DecisionReason.UNSUPPORTED_ACTION


def test_other_label_added_is_ignored(fixture_payload: dict) -> None:
    fixture_payload["label"]["name"] = "documentation"

    assert _decide(fixture_payload).reason is DecisionReason.TRIGGER_LABEL_NOT_ADDED


def test_missing_safety_label_is_ignored(fixture_payload: dict) -> None:
    fixture_payload["issue"]["labels"] = [{"id": 1, "name": "devin-remediate"}]

    assert _decide(fixture_payload).reason is DecisionReason.SAFETY_LABEL_MISSING


def test_closed_issue_is_ignored(fixture_payload: dict) -> None:
    fixture_payload["issue"]["state"] = "closed"

    assert _decide(fixture_payload).reason is DecisionReason.ISSUE_NOT_OPEN


def test_pull_request_is_ignored(fixture_payload: dict) -> None:
    fixture_payload["issue"]["pull_request"] = {"url": "https://example.invalid/pr/1"}

    assert _decide(fixture_payload).reason is DecisionReason.ISSUE_IS_PULL_REQUEST


def test_existing_task_is_ignored(fixture_payload: dict) -> None:
    assert (
        _decide(fixture_payload, has_existing_task=True).reason
        is DecisionReason.DUPLICATE_TASK
    )
