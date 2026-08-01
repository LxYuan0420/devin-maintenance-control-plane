from __future__ import annotations

import json

import pytest

from app.github_events import (
    InvalidSignatureError,
    MalformedEventError,
    parse_issue_event,
    sign_body,
    verify_signature,
)

SECRET = "s3cret"


def test_valid_signature_is_accepted() -> None:
    body = b'{"action":"labeled"}'
    verify_signature(body, sign_body(body, SECRET), SECRET)


@pytest.mark.parametrize(
    "header",
    [None, "", "sha1=deadbeef", "sha256=deadbeef"],
)
def test_invalid_signature_is_rejected(header: str | None) -> None:
    body = b'{"action":"labeled"}'
    with pytest.raises(InvalidSignatureError):
        verify_signature(body, header, SECRET)


def test_signature_rejected_when_body_is_modified() -> None:
    body = b'{"action":"labeled"}'
    signature = sign_body(body, SECRET)
    with pytest.raises(InvalidSignatureError):
        verify_signature(body + b" ", signature, SECRET)


def test_parse_fixture_event(fixture_payload: dict) -> None:
    event = parse_issue_event(fixture_payload)

    assert event.action == "labeled"
    assert event.repository_full_name == "example-owner/superset"
    assert event.issue_number == 4242
    assert event.added_label == "devin-remediate"
    assert set(event.issue_labels) == {"low-risk", "devin-remediate"}
    assert event.issue_state == "open"
    assert event.is_pull_request is False
    assert "Acceptance criteria" in event.issue_body


def test_pull_request_payload_is_detected(fixture_payload: dict) -> None:
    fixture_payload["issue"]["pull_request"] = {"url": "https://example.invalid/pr/1"}

    assert parse_issue_event(fixture_payload).is_pull_request is True


@pytest.mark.parametrize(
    "mutation",
    [
        lambda payload: payload.pop("action"),
        lambda payload: payload.pop("issue"),
        lambda payload: payload.pop("repository"),
        lambda payload: payload["issue"].pop("number"),
        lambda payload: payload["issue"].update({"labels": "low-risk"}),
    ],
)
def test_malformed_payloads_are_rejected(fixture_payload: dict, mutation) -> None:
    mutation(fixture_payload)
    with pytest.raises(MalformedEventError):
        parse_issue_event(fixture_payload)


def test_non_object_payload_is_rejected() -> None:
    with pytest.raises(MalformedEventError):
        parse_issue_event(json.loads("[]"))
