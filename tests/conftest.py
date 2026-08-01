from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import app as fastapi_app
from app.config import Settings
from app.devin_client import DevinClient
from app.repository import TaskRepository
from app.service import MaintenanceService

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "issue_labeled.json"
TARGET_REPOSITORY = "example-owner/superset"
WEBHOOK_SECRET = "test-webhook-secret"


class RecordingTransport(httpx.BaseTransport):
    """Fake transport standing in for the Devin API boundary only."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self._handler = handler
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        return self._handler(request)

    @property
    def created_sessions(self) -> list[httpx.Request]:
        return [
            request
            for request in self.requests
            if request.method == "POST" and request.url.path.endswith("/sessions")
        ]


def default_handler(request: httpx.Request) -> httpx.Response:
    if request.method == "POST":
        return httpx.Response(
            200,
            json={
                "session_id": "devin-test-session",
                "url": "https://app.devin.ai/sessions/test",
            },
        )
    return httpx.Response(
        200,
        json={
            "session_id": "devin-test-session",
            "status": "running",
            "status_detail": "working",
            "url": "https://app.devin.ai/sessions/test",
            "pull_requests": [],
            "acus_consumed": 0,
            "created_at": 0,
            "updated_at": 0,
            "org_id": "org-test",
            "tags": [],
        },
    )


@pytest.fixture
def fixture_payload() -> dict:
    return json.loads(FIXTURE_PATH.read_text())


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        devin_api_key="cog_test_key",
        devin_org_id="org-test",
        webhook_secret=WEBHOOK_SECRET,
        target_repository=TARGET_REPOSITORY,
        task_db_path=str(tmp_path / "tasks.db"),
        estimated_engineer_hours_per_task=2,
        app_env="development",
    )


@pytest.fixture
def transport() -> RecordingTransport:
    return RecordingTransport(default_handler)


@pytest.fixture
def service(settings: Settings, transport: RecordingTransport) -> MaintenanceService:
    client = DevinClient(
        api_key=settings.devin_api_key,
        org_id=settings.devin_org_id,
        base_url=settings.devin_api_base_url,
        transport=transport,
    )
    return MaintenanceService(
        settings=settings,
        repository=TaskRepository(settings.task_db_path),
        devin_client=client,
    )


@pytest.fixture
def client(settings: Settings, service: MaintenanceService):
    fastapi_app.state.settings = settings
    fastapi_app.state.service = service
    with TestClient(fastapi_app) as test_client:
        yield test_client
    fastapi_app.state.service = None
    service.repository.close()
