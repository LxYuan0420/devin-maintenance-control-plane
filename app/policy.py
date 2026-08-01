"""Eligibility decisions for incoming issue events."""

from __future__ import annotations

from app.config import SAFETY_LABEL, TRIGGER_LABEL
from app.models import DecisionReason, IssueEvent, PolicyDecision

SUPPORTED_ACTION = "labeled"


def evaluate(
    event: IssueEvent, *, target_repository: str, has_existing_task: bool
) -> PolicyDecision:
    """Decide whether an event may become a Devin remediation task."""
    if event.action != SUPPORTED_ACTION:
        return _reject(
            DecisionReason.UNSUPPORTED_ACTION,
            f"only the '{SUPPORTED_ACTION}' action is processed",
        )

    if event.repository_full_name != target_repository:
        return _reject(
            DecisionReason.REPOSITORY_NOT_ALLOWED,
            "repository is not the configured target repository",
        )

    if event.added_label != TRIGGER_LABEL:
        return _reject(
            DecisionReason.TRIGGER_LABEL_NOT_ADDED,
            f"the added label is not '{TRIGGER_LABEL}'",
        )

    if SAFETY_LABEL not in event.issue_labels:
        return _reject(
            DecisionReason.SAFETY_LABEL_MISSING,
            f"the issue does not carry the '{SAFETY_LABEL}' label",
        )

    if event.is_pull_request:
        return _reject(
            DecisionReason.ISSUE_IS_PULL_REQUEST,
            "pull requests are not remediated",
        )

    if event.issue_state != "open":
        return _reject(DecisionReason.ISSUE_NOT_OPEN, "the issue is not open")

    if has_existing_task:
        return _reject(
            DecisionReason.DUPLICATE_TASK,
            "a task already exists for this issue",
        )

    return PolicyDecision(
        eligible=True,
        reason=DecisionReason.ELIGIBLE,
        detail="issue is eligible for delegated remediation",
    )


def _reject(reason: DecisionReason, detail: str) -> PolicyDecision:
    return PolicyDecision(eligible=False, reason=reason, detail=detail)
