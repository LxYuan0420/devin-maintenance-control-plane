"""SQLite persistence for task records."""

from __future__ import annotations

import json
import sqlite3
import threading
from enum import Enum
from pathlib import Path

from app.models import Task

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    repository TEXT NOT NULL,
    issue_number INTEGER NOT NULL,
    issue_url TEXT NOT NULL,
    issue_title TEXT NOT NULL,
    issue_labels TEXT NOT NULL,
    status TEXT NOT NULL,
    devin_session_id TEXT,
    devin_session_url TEXT,
    pr_url TEXT,
    pr_state TEXT,
    pr_merged_at TEXT,
    review_latency_seconds REAL,
    validation_summary TEXT,
    blocker_reason TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    elapsed_seconds REAL,
    estimated_engineer_hours REAL NOT NULL,
    UNIQUE (repository, issue_number)
);
"""

_UPDATABLE_FIELDS = (
    "status",
    "devin_session_id",
    "devin_session_url",
    "pr_url",
    "pr_state",
    "pr_merged_at",
    "review_latency_seconds",
    "validation_summary",
    "blocker_reason",
    "completed_at",
    "elapsed_seconds",
)


_ADDED_COLUMNS = {
    "pr_state": "pr_state TEXT",
    "pr_merged_at": "pr_merged_at TEXT",
    "review_latency_seconds": "review_latency_seconds REAL",
}


class DuplicateTaskError(Exception):
    """Raised when a task already exists for a repository/issue pair."""


class TaskRepository:
    """Thread-safe SQLite store. One row per remediated issue."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(db_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.executescript(_SCHEMA)
            self._add_missing_columns()
            self._connection.commit()

    def _add_missing_columns(self) -> None:
        """Bring a database created by an earlier version up to the schema."""
        existing = {
            row["name"]
            for row in self._connection.execute("PRAGMA table_info(tasks)").fetchall()
        }
        for column, ddl in _ADDED_COLUMNS.items():
            if column not in existing:
                self._connection.execute(f"ALTER TABLE tasks ADD COLUMN {ddl}")

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def create(self, task: Task) -> Task:
        row = _to_row(task)
        columns = ", ".join(row)
        placeholders = ", ".join(f":{name}" for name in row)
        with self._lock:
            try:
                self._connection.execute(
                    f"INSERT INTO tasks ({columns}) VALUES ({placeholders})", row
                )
            except sqlite3.IntegrityError as exc:
                raise DuplicateTaskError(str(exc)) from exc
            self._connection.commit()
        return task

    def update(self, task_id: str, **fields: object) -> Task:
        unknown = set(fields) - set(_UPDATABLE_FIELDS)
        if unknown:
            raise ValueError(f"cannot update fields: {sorted(unknown)}")
        values: dict[str, object] = {}
        for name, value in fields.items():
            values[name] = value.value if isinstance(value, Enum) else value
        assignments = ", ".join(f"{name} = :{name}" for name in values)
        values["id"] = task_id
        with self._lock:
            self._connection.execute(
                f"UPDATE tasks SET {assignments} WHERE id = :id", values
            )
            self._connection.commit()
        updated = self.get(task_id)
        if updated is None:
            raise KeyError(task_id)
        return updated

    def get(self, task_id: str) -> Task | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return _from_row(row) if row else None

    def get_by_issue(self, repository: str, issue_number: int) -> Task | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM tasks WHERE repository = ? AND issue_number = ?",
                (repository, issue_number),
            ).fetchone()
        return _from_row(row) if row else None

    def list_all(self) -> list[Task]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
        return [_from_row(row) for row in rows]

    def get_by_pr_url(self, repository: str, pr_url: str) -> Task | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM tasks WHERE repository = ? AND pr_url = ?",
                (repository, pr_url),
            ).fetchone()
        return _from_row(row) if row else None

    def list_unfinished(self) -> list[Task]:
        """Tasks whose Devin session has not reached a terminal state yet."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM tasks WHERE completed_at IS NULL ORDER BY created_at ASC"
            ).fetchall()
        return [_from_row(row) for row in rows]


def _to_row(task: Task) -> dict[str, object]:
    data = task.model_dump()
    data["status"] = task.status.value
    data["pr_state"] = task.pr_state.value if task.pr_state else None
    data["issue_labels"] = json.dumps(task.issue_labels)
    return data


def _from_row(row: sqlite3.Row) -> Task:
    data = dict(row)
    data["issue_labels"] = json.loads(data["issue_labels"])
    return Task.model_validate(data)
