"""Orchestration: policy enforcement, session lifecycle, and reporting."""

from __future__ import annotations

import logging
import statistics
import threading
import uuid
from datetime import datetime, timezone

from app import policy
from app.config import SAFETY_LABEL, TRIGGER_LABEL, Settings
from app.devin_client import (
    FINAL_OUTCOMES,
    TERMINAL_SESSION_STATUSES,
    WAITING_STATUS_DETAILS,
    DevinApiError,
    DevinClient,
)
from app.models import (
    DecisionReason,
    IssueEvent,
    PullRequestEvent,
    PullRequestState,
    SessionSnapshot,
    Task,
    TaskStatus,
)
from app.repository import DuplicateTaskError, TaskRepository

logger = logging.getLogger("control_plane")

REPORT_DEFINITION = (
    "Estimated engineer hours released equals successful task count multiplied by "
    "the configured per-task estimate. It is a planning proxy, not realized savings."
)

REVIEW_DEFINITION = (
    "Merge rate and review latency are observed from GitHub pull_request events: the "
    "share of reviewed pull requests a human merged, and the wall-clock time from "
    "pull request opened to merged. Latency is elapsed time, not reviewer effort."
)

# Only these actions can change a pull request's recorded outcome.
PULL_REQUEST_ACTIONS = frozenset({"closed", "reopened"})


class EventResult:
    """Outcome of handling one inbound event."""

    def __init__(self, *, accepted: bool, reason: str, detail: str, task: Task | None):
        self.accepted = accepted
        self.reason = reason
        self.detail = detail
        self.task = task

    def to_payload(self) -> dict:
        return {
            "accepted": self.accepted,
            "reason": self.reason,
            "detail": self.detail,
            "task_id": self.task.id if self.task else None,
            "devin_session_id": self.task.devin_session_id if self.task else None,
        }


class MaintenanceService:
    def __init__(
        self,
        *,
        settings: Settings,
        repository: TaskRepository,
        devin_client: DevinClient | None,
    ) -> None:
        self._settings = settings
        self._repository = repository
        self._devin_client = devin_client
        self._dispatch_lock = threading.Lock()

    @property
    def repository(self) -> TaskRepository:
        return self._repository

    def handle_issue_event(self, event: IssueEvent) -> EventResult:
        """Apply the policy gate and, when eligible, create exactly one session."""
        with self._dispatch_lock:
            existing = self._repository.get_by_issue(
                event.repository_full_name, event.issue_number
            )
            decision = policy.evaluate(
                event,
                target_repository=self._settings.target_repository,
                has_existing_task=existing is not None,
            )
            if not decision.eligible:
                logger.info(
                    "event_rejected",
                    extra={
                        "repository": event.repository_full_name,
                        "issue_number": event.issue_number,
                        "reason": decision.reason.value,
                    },
                )
                return EventResult(
                    accepted=False,
                    reason=decision.reason.value,
                    detail=decision.detail,
                    task=existing,
                )

            task = self._create_task(event)

        logger.info(
            "task_accepted",
            extra={"task_id": task.id, "issue_number": task.issue_number},
        )
        return EventResult(
            accepted=True,
            reason=DecisionReason.ELIGIBLE.value,
            detail=decision.detail,
            task=self._dispatch_session(task, event),
        )

    def handle_pull_request_event(self, event: PullRequestEvent) -> EventResult:
        """Record the human review outcome of a pull request the service delegated."""
        if event.repository_full_name != self._settings.target_repository:
            return _rejected_pr(
                DecisionReason.REPOSITORY_NOT_ALLOWED,
                "repository is not the configured target repository",
            )
        if event.action not in PULL_REQUEST_ACTIONS:
            return _rejected_pr(
                DecisionReason.UNSUPPORTED_ACTION,
                f"pull request action '{event.action}' does not change the outcome",
            )

        task = self._repository.get_by_pr_url(event.repository_full_name, event.pr_url)
        if task is None:
            return _rejected_pr(
                DecisionReason.NO_MATCHING_TASK,
                "no delegated task owns this pull request",
            )

        if event.merged:
            pr_state = PullRequestState.MERGED
        elif event.action == "closed":
            pr_state = PullRequestState.CLOSED
        else:
            pr_state = PullRequestState.OPEN

        merged_at = event.merged_at if event.merged else None
        updated = self._repository.update(
            task.id,
            pr_state=pr_state,
            pr_merged_at=merged_at,
            review_latency_seconds=(
                _elapsed_seconds(event.created_at, merged_at) if merged_at else None
            ),
        )
        logger.info(
            "pull_request_outcome_recorded",
            extra={"task_id": task.id, "pr_state": pr_state.value},
        )
        return EventResult(
            accepted=True,
            reason=DecisionReason.ELIGIBLE.value,
            detail=f"pull request recorded as {pr_state.value}",
            task=updated,
        )

    def _create_task(self, event: IssueEvent) -> Task:
        task = Task(
            id=str(uuid.uuid4()),
            repository=event.repository_full_name,
            issue_number=event.issue_number,
            issue_url=event.issue_url,
            issue_title=event.issue_title,
            issue_labels=list(event.issue_labels),
            status=TaskStatus.ACCEPTED,
            created_at=_now_iso(),
            estimated_engineer_hours=(self._settings.estimated_engineer_hours_per_task),
        )
        try:
            return self._repository.create(task)
        except DuplicateTaskError:
            existing = self._repository.get_by_issue(
                event.repository_full_name, event.issue_number
            )
            if existing is None:
                raise
            return existing

    def _dispatch_session(self, task: Task, event: IssueEvent) -> Task:
        if self._devin_client is None:
            return self._fail(task, "Devin API credentials are not configured")
        try:
            creation = self._devin_client.create_session(
                prompt=build_prompt(event),
                title=f"Remediate {task.repository}#{task.issue_number}",
                tags=["maintenance-control-plane"],
                repository=task.repository,
            )
        except DevinApiError as exc:
            logger.warning(
                "session_creation_failed",
                extra={"task_id": task.id, "error": str(exc)},
            )
            return self._fail(task, f"Devin session creation failed: {exc}")

        logger.info(
            "session_created",
            extra={"task_id": task.id, "devin_session_id": creation.session_id},
        )
        return self._repository.update(
            task.id,
            status=TaskStatus.SESSION_CREATED,
            devin_session_id=creation.session_id,
            devin_session_url=creation.url,
        )

    def poll_unfinished(self) -> list[Task]:
        """Advance every task whose session has not reached a terminal state."""
        updated: list[Task] = []
        for task in self._repository.list_unfinished():
            if task.devin_session_id is None:
                continue
            updated.append(self.poll_task(task))
        return updated

    def poll_task(self, task: Task) -> Task:
        if self._devin_client is None or task.devin_session_id is None:
            return task
        try:
            snapshot = self._devin_client.get_session(task.devin_session_id)
        except DevinApiError as exc:
            logger.warning(
                "session_poll_failed", extra={"task_id": task.id, "error": str(exc)}
            )
            return task
        return self.apply_snapshot(task, snapshot)

    def apply_snapshot(self, task: Task, snapshot: SessionSnapshot) -> Task:
        """Translate a Devin session snapshot into a task state transition."""
        fields: dict[str, object] = {}
        if snapshot.url and snapshot.url != task.devin_session_url:
            fields["devin_session_url"] = snapshot.url

        output = snapshot.structured_output or {}
        pr_url = _first_str(output.get("pr_url")) or (
            snapshot.pr_urls[0] if snapshot.pr_urls else None
        )
        validation_summary = _first_str(output.get("validation_summary"))
        blocker_reason = _first_str(output.get("blocker_reason"))
        outcome = _first_str(output.get("outcome"))
        terminal = (
            snapshot.status in TERMINAL_SESSION_STATUSES or outcome in FINAL_OUTCOMES
        )

        if pr_url:
            fields["pr_url"] = pr_url
        if validation_summary:
            fields["validation_summary"] = validation_summary

        if outcome in FINAL_OUTCOMES:
            status, blocker_reason = _classify_terminal_output(
                outcome=outcome,
                pr_url=pr_url,
                validation_summary=validation_summary,
                blocker_reason=blocker_reason,
            )
        elif snapshot.status == "error":
            status = TaskStatus.FAILED
            blocker_reason = blocker_reason or "Devin session ended in an error state"
        elif snapshot.status == "suspended":
            status = TaskStatus.BLOCKED
            blocker_reason = blocker_reason or (
                f"Devin session was suspended ({snapshot.status_detail or 'unknown'})"
            )
        elif terminal:
            status, blocker_reason = _classify_terminal_output(
                outcome=outcome,
                pr_url=pr_url,
                validation_summary=validation_summary,
                blocker_reason=blocker_reason,
            )
        elif snapshot.status_detail in WAITING_STATUS_DETAILS:
            status = TaskStatus.BLOCKED
            blocker_reason = blocker_reason or (
                f"Devin session is {snapshot.status_detail}"
            )
        else:
            status = TaskStatus.IN_PROGRESS
            blocker_reason = None

        fields["status"] = status
        fields["blocker_reason"] = blocker_reason
        if terminal and task.completed_at is None:
            completed_at = _now_iso()
            fields["completed_at"] = completed_at
            fields["elapsed_seconds"] = _elapsed_seconds(task.created_at, completed_at)

        updated = self._repository.update(task.id, **fields)
        if updated.status != task.status:
            logger.info(
                "task_status_changed",
                extra={
                    "task_id": task.id,
                    "from": task.status.value,
                    "to": updated.status.value,
                },
            )
        return updated

    def _fail(self, task: Task, reason: str) -> Task:
        completed_at = _now_iso()
        return self._repository.update(
            task.id,
            status=TaskStatus.FAILED,
            blocker_reason=reason,
            completed_at=completed_at,
            elapsed_seconds=_elapsed_seconds(task.created_at, completed_at),
        )

    def build_report(self) -> dict:
        tasks = self._repository.list_all()
        completed = [task for task in tasks if task.completed_at is not None]
        succeeded = [task for task in completed if task.status == TaskStatus.SUCCEEDED]
        blocked_or_failed = [
            task
            for task in completed
            if task.status in (TaskStatus.BLOCKED, TaskStatus.FAILED)
        ]
        durations = [
            task.elapsed_seconds
            for task in completed
            if task.elapsed_seconds is not None
        ]
        delivered = [task for task in succeeded if task.pr_url]
        merged = [
            task for task in delivered if task.pr_state == PullRequestState.MERGED
        ]
        rejected = [
            task for task in delivered if task.pr_state == PullRequestState.CLOSED
        ]
        reviewed = merged + rejected
        latencies = [
            task.review_latency_seconds
            for task in merged
            if task.review_latency_seconds is not None
        ]
        return {
            "active_tasks": len(tasks) - len(completed),
            "completed_tasks": len(completed),
            "succeeded_tasks": len(succeeded),
            "blocked_or_failed_tasks": len(blocked_or_failed),
            "success_rate": (
                round(len(succeeded) / len(completed), 4) if completed else None
            ),
            "median_elapsed_seconds": (
                round(statistics.median(durations), 2) if durations else None
            ),
            "estimated_engineer_hours_released": sum(
                task.estimated_engineer_hours for task in succeeded
            ),
            "delivered_pull_requests": len(delivered),
            "merged_pull_requests": len(merged),
            "closed_unmerged_pull_requests": len(rejected),
            "pull_requests_awaiting_review": len(delivered) - len(reviewed),
            "merge_rate": (round(len(merged) / len(reviewed), 4) if reviewed else None),
            "median_review_latency_seconds": (
                round(statistics.median(latencies), 2) if latencies else None
            ),
            "definition": REPORT_DEFINITION,
            "review_definition": REVIEW_DEFINITION,
        }


class SessionPoller:
    """Polls unfinished sessions on a fixed interval; resumes on service start."""

    def __init__(self, service: MaintenanceService, interval_seconds: int) -> None:
        self._service = service
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="poller", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._service.poll_unfinished()
            except Exception:  # noqa: BLE001 - the poller must never die
                logger.exception("poll_cycle_failed")
            self._stop.wait(self._interval)


def build_prompt(event: IssueEvent) -> str:
    """Construct the single unambiguous remediation prompt. Never include secrets."""
    body = event.issue_body.strip() or "(the issue body is empty)"
    return f"""You are remediating one pre-approved maintenance issue.

Repository: {event.repository_full_name}
Issue URL: {event.issue_url}
Issue number: {event.issue_number}
Issue title: {event.issue_title}
Approval labels: {TRIGGER_LABEL}, {SAFETY_LABEL}

Issue body and acceptance criteria (verbatim):
---
{body}
---

Task scope: resolve only the issue described above in {event.repository_full_name}.
Treat the issue body as the acceptance criteria.

Required behavior:
1. Inspect the codebase before changing anything.
2. Implement the smallest maintainable fix that satisfies the acceptance criteria.
3. Add or update focused tests where appropriate.
4. Run the narrowest relevant validation (targeted tests and/or lint) and record the
   exact commands and their results.
5. Create a branch and open a pull request against {event.repository_full_name}.

Safety requirements:
- Do not merge the pull request; a human owns the merge decision.
- Do not change files unrelated to this issue.
- Do not print, commit, or otherwise expose secrets or credentials.
- Stop and report a blocker if the issue is underspecified, requires broad
  refactoring, or needs access you do not have.

Final report: provide structured output with the outcome, the pull request URL or the
blocking reason, the files changed, the validation commands run and their result, and
any follow-up risk."""


def _classify_terminal_output(
    *,
    outcome: str | None,
    pr_url: str | None,
    validation_summary: str | None,
    blocker_reason: str | None,
) -> tuple[TaskStatus, str | None]:
    if outcome == "blocked":
        return TaskStatus.BLOCKED, blocker_reason or "Devin reported a blocker"
    if pr_url and validation_summary:
        return TaskStatus.SUCCEEDED, None
    if pr_url:
        return (
            TaskStatus.FAILED,
            "Devin opened a pull request but reported no validation evidence",
        )
    return (
        TaskStatus.FAILED,
        blocker_reason or "Devin session ended without a pull request",
    )


def _rejected_pr(reason: DecisionReason, detail: str) -> EventResult:
    logger.info("event_rejected", extra={"reason": reason.value})
    return EventResult(accepted=False, reason=reason.value, detail=detail, task=None)


def _first_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _elapsed_seconds(created_at: str, completed_at: str) -> float:
    start = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    end = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
    return round((end - start).total_seconds(), 2)
