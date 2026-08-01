from __future__ import annotations

import uuid

from app.models import Task, TaskStatus
from app.service import REPORT_DEFINITION, REVIEW_DEFINITION


def _add_task(
    service,
    *,
    status: TaskStatus,
    created_at: str,
    completed_at: str | None = None,
    elapsed_seconds: float | None = None,
) -> Task:
    task = Task(
        id=str(uuid.uuid4()),
        repository="example-owner/superset",
        issue_number=hash(created_at) % 10_000,
        issue_url="https://github.com/example-owner/superset/issues/1",
        issue_title="Example",
        issue_labels=["low-risk", "devin-remediate"],
        status=status,
        created_at=created_at,
        completed_at=completed_at,
        elapsed_seconds=elapsed_seconds,
        estimated_engineer_hours=2,
    )
    return service.repository.create(task)


def test_empty_report_uses_null_instead_of_invented_values(service) -> None:
    report = service.build_report()

    assert report == {
        "active_tasks": 0,
        "completed_tasks": 0,
        "succeeded_tasks": 0,
        "blocked_or_failed_tasks": 0,
        "success_rate": None,
        "median_elapsed_seconds": None,
        "estimated_engineer_hours_released": 0,
        "delivered_pull_requests": 0,
        "merged_pull_requests": 0,
        "closed_unmerged_pull_requests": 0,
        "pull_requests_awaiting_review": 0,
        "merge_rate": None,
        "median_review_latency_seconds": None,
        "definition": REPORT_DEFINITION,
        "review_definition": REVIEW_DEFINITION,
    }


def test_report_counts_elapsed_time_and_estimated_hours(service) -> None:
    _add_task(
        service,
        status=TaskStatus.SUCCEEDED,
        created_at="2026-01-01T00:00:00+00:00",
        completed_at="2026-01-01T00:10:00+00:00",
        elapsed_seconds=600.0,
    )
    _add_task(
        service,
        status=TaskStatus.SUCCEEDED,
        created_at="2026-01-02T00:00:00+00:00",
        completed_at="2026-01-02T00:20:00+00:00",
        elapsed_seconds=1200.0,
    )
    _add_task(
        service,
        status=TaskStatus.BLOCKED,
        created_at="2026-01-03T00:00:00+00:00",
        completed_at="2026-01-03T00:05:00+00:00",
        elapsed_seconds=300.0,
    )
    _add_task(
        service, status=TaskStatus.IN_PROGRESS, created_at="2026-01-04T00:00:00+00:00"
    )

    report = service.build_report()

    assert report["active_tasks"] == 1
    assert report["completed_tasks"] == 3
    assert report["succeeded_tasks"] == 2
    assert report["blocked_or_failed_tasks"] == 1
    assert report["success_rate"] == 0.6667
    assert report["median_elapsed_seconds"] == 600.0
    assert report["estimated_engineer_hours_released"] == 4
    assert report["definition"] == REPORT_DEFINITION


def test_report_endpoint_matches_service_report(client, service) -> None:
    _add_task(
        service,
        status=TaskStatus.SUCCEEDED,
        created_at="2026-01-01T00:00:00+00:00",
        completed_at="2026-01-01T00:10:00+00:00",
        elapsed_seconds=600.0,
    )

    assert client.get("/report").json() == service.build_report()
