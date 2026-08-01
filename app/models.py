"""Typed DTOs and enums shared across the service."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict


class TaskStatus(str, Enum):
    ACCEPTED = "accepted"
    SESSION_CREATED = "session_created"
    IN_PROGRESS = "in_progress"
    SUCCEEDED = "succeeded"
    BLOCKED = "blocked"
    FAILED = "failed"


TERMINAL_STATUSES = frozenset(
    {TaskStatus.SUCCEEDED, TaskStatus.BLOCKED, TaskStatus.FAILED}
)


class IssueEvent(BaseModel):
    """A parsed and structurally valid GitHub ``issues`` event."""

    model_config = ConfigDict(frozen=True)

    action: str
    repository_full_name: str
    issue_number: int
    issue_url: str
    issue_title: str
    issue_body: str
    issue_state: str
    issue_labels: tuple[str, ...]
    added_label: str | None
    is_pull_request: bool


class PullRequestEvent(BaseModel):
    """A parsed and structurally valid GitHub ``pull_request`` event."""

    model_config = ConfigDict(frozen=True)

    action: str
    repository_full_name: str
    pr_url: str
    pr_state: str
    merged: bool
    created_at: str
    merged_at: str | None
    closed_at: str | None


class PullRequestState(str, Enum):
    OPEN = "open"
    MERGED = "merged"
    CLOSED = "closed"


class DecisionReason(str, Enum):
    ELIGIBLE = "eligible"
    UNSUPPORTED_ACTION = "unsupported_action"
    REPOSITORY_NOT_ALLOWED = "repository_not_allowed"
    TRIGGER_LABEL_NOT_ADDED = "trigger_label_not_added"
    SAFETY_LABEL_MISSING = "safety_label_missing"
    ISSUE_NOT_OPEN = "issue_not_open"
    ISSUE_IS_PULL_REQUEST = "issue_is_pull_request"
    DUPLICATE_TASK = "duplicate_task"
    NO_MATCHING_TASK = "no_matching_task"


class PolicyDecision(BaseModel):
    model_config = ConfigDict(frozen=True)

    eligible: bool
    reason: DecisionReason
    detail: str


class Task(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    repository: str
    issue_number: int
    issue_url: str
    issue_title: str
    issue_labels: list[str]
    status: TaskStatus
    devin_session_id: str | None = None
    devin_session_url: str | None = None
    pr_url: str | None = None
    pr_state: PullRequestState | None = None
    pr_merged_at: str | None = None
    review_latency_seconds: float | None = None
    validation_summary: str | None = None
    blocker_reason: str | None = None
    created_at: str
    completed_at: str | None = None
    elapsed_seconds: float | None = None
    estimated_engineer_hours: float


class SessionCreation(BaseModel):
    """The subset of the Devin create-session response the service relies on."""

    model_config = ConfigDict(frozen=True)

    session_id: str
    url: str | None = None


class SessionSnapshot(BaseModel):
    """The subset of the Devin session-detail response the service relies on."""

    model_config = ConfigDict(frozen=True)

    session_id: str
    status: str
    status_detail: str | None = None
    url: str | None = None
    pr_urls: list[str] = []
    structured_output: dict | None = None
