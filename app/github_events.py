"""Raw GitHub event validation, signature verification, and typed parsing."""

from __future__ import annotations

import hashlib
import hmac

from app.models import IssueEvent, PullRequestEvent

SIGNATURE_PREFIX = "sha256="


class InvalidSignatureError(Exception):
    """Raised when a webhook signature is missing or does not match the body."""


class MalformedEventError(Exception):
    """Raised when a payload does not structurally match a GitHub issues event."""


def verify_signature(body: bytes, signature_header: str | None, secret: str) -> None:
    """Verify GitHub's ``X-Hub-Signature-256`` against the unmodified body."""
    if not secret:
        raise InvalidSignatureError("webhook secret is not configured")
    if not signature_header or not signature_header.startswith(SIGNATURE_PREFIX):
        raise InvalidSignatureError("missing or malformed signature header")

    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    provided = signature_header[len(SIGNATURE_PREFIX) :]
    if not hmac.compare_digest(digest, provided):
        raise InvalidSignatureError("signature mismatch")


def sign_body(body: bytes, secret: str) -> str:
    """Produce the header value GitHub would send for ``body``."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"{SIGNATURE_PREFIX}{digest}"


def parse_issue_event(payload: object) -> IssueEvent:
    """Parse a GitHub ``issues`` webhook payload into a typed event."""
    if not isinstance(payload, dict):
        raise MalformedEventError("payload must be a JSON object")

    action = payload.get("action")
    if not isinstance(action, str) or not action:
        raise MalformedEventError("missing action")

    repository = payload.get("repository")
    if not isinstance(repository, dict):
        raise MalformedEventError("missing repository")
    repository_full_name = repository.get("full_name")
    if not isinstance(repository_full_name, str) or not repository_full_name:
        raise MalformedEventError("missing repository.full_name")

    issue = payload.get("issue")
    if not isinstance(issue, dict):
        raise MalformedEventError("missing issue")

    number = issue.get("number")
    if not isinstance(number, int) or isinstance(number, bool):
        raise MalformedEventError("missing issue.number")

    html_url = issue.get("html_url")
    if not isinstance(html_url, str) or not html_url:
        raise MalformedEventError("missing issue.html_url")

    title = issue.get("title")
    if not isinstance(title, str) or not title:
        raise MalformedEventError("missing issue.title")

    state = issue.get("state")
    if not isinstance(state, str) or not state:
        raise MalformedEventError("missing issue.state")

    body = issue.get("body")
    if body is not None and not isinstance(body, str):
        raise MalformedEventError("issue.body must be a string when present")

    labels = _parse_labels(issue.get("labels"))
    added_label = _parse_added_label(payload.get("label"))

    return IssueEvent(
        action=action,
        repository_full_name=repository_full_name,
        issue_number=number,
        issue_url=html_url,
        issue_title=title,
        issue_body=body or "",
        issue_state=state,
        issue_labels=labels,
        added_label=added_label,
        is_pull_request=isinstance(issue.get("pull_request"), dict),
    )


def parse_pull_request_event(payload: object) -> PullRequestEvent:
    """Parse a GitHub ``pull_request`` webhook payload into a typed event."""
    if not isinstance(payload, dict):
        raise MalformedEventError("payload must be a JSON object")

    action = payload.get("action")
    if not isinstance(action, str) or not action:
        raise MalformedEventError("missing action")

    repository = payload.get("repository")
    if not isinstance(repository, dict):
        raise MalformedEventError("missing repository")
    repository_full_name = repository.get("full_name")
    if not isinstance(repository_full_name, str) or not repository_full_name:
        raise MalformedEventError("missing repository.full_name")

    pull_request = payload.get("pull_request")
    if not isinstance(pull_request, dict):
        raise MalformedEventError("missing pull_request")

    html_url = pull_request.get("html_url")
    if not isinstance(html_url, str) or not html_url:
        raise MalformedEventError("missing pull_request.html_url")

    state = pull_request.get("state")
    if not isinstance(state, str) or not state:
        raise MalformedEventError("missing pull_request.state")

    merged = pull_request.get("merged")
    if not isinstance(merged, bool):
        raise MalformedEventError("missing pull_request.merged")

    created_at = pull_request.get("created_at")
    if not isinstance(created_at, str) or not created_at:
        raise MalformedEventError("missing pull_request.created_at")

    return PullRequestEvent(
        action=action,
        repository_full_name=repository_full_name,
        pr_url=html_url,
        pr_state=state,
        merged=merged,
        created_at=created_at,
        merged_at=_optional_str(pull_request.get("merged_at"), "merged_at"),
        closed_at=_optional_str(pull_request.get("closed_at"), "closed_at"),
    )


def _optional_str(raw: object, field: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise MalformedEventError(f"pull_request.{field} must be a string when present")
    return raw


def _parse_labels(raw: object) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise MalformedEventError("issue.labels must be a list")
    names: list[str] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise MalformedEventError("issue.labels entries must be objects")
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            raise MalformedEventError("issue.labels entries need a name")
        names.append(name)
    return tuple(names)


def _parse_added_label(raw: object) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise MalformedEventError("label must be an object when present")
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise MalformedEventError("label.name is required when label is present")
    return name
