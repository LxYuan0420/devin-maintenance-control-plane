"""HTTP routes. All policy and lifecycle logic lives in app.service."""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from app.config import SERVICE_VERSION, Settings, get_settings
from app.devin_client import DevinApiError, DevinClient
from app.github_events import (
    InvalidSignatureError,
    MalformedEventError,
    parse_issue_event,
    parse_pull_request_event,
    verify_signature,
)
from app.models import Task
from app.repository import TaskRepository
from app.service import MaintenanceService, SessionPoller

logger = logging.getLogger("control_plane")


def build_service(settings: Settings) -> MaintenanceService:
    devin_client: DevinClient | None = None
    if settings.devin_configured:
        try:
            devin_client = DevinClient(
                api_key=settings.devin_api_key,
                org_id=settings.devin_org_id,
                base_url=settings.devin_api_base_url,
            )
        except DevinApiError:
            devin_client = None
    else:
        logger.warning("devin_credentials_missing")
    return MaintenanceService(
        settings=settings,
        repository=TaskRepository(settings.task_db_path),
        devin_client=devin_client,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = getattr(app.state, "settings", None) or get_settings()
    service = getattr(app.state, "service", None) or build_service(settings)
    app.state.settings = settings
    app.state.service = service
    poller = SessionPoller(service, settings.poll_interval_seconds)
    app.state.poller = poller
    poller.start()
    try:
        yield
    finally:
        poller.stop()


app = FastAPI(
    title="Devin Maintenance Control Plane",
    version=SERVICE_VERSION,
    lifespan=lifespan,
)


def get_service(request: Request) -> MaintenanceService:
    service = getattr(request.app.state, "service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="service is not ready")
    return service


def get_request_settings(request: Request) -> Settings:
    return getattr(request.app.state, "settings", None) or get_settings()


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "version": SERVICE_VERSION}


@app.post("/webhooks/github")
async def github_webhook(
    request: Request,
    service: MaintenanceService = Depends(get_service),
    settings: Settings = Depends(get_request_settings),
    x_github_event: str | None = Header(default=None),
    x_hub_signature_256: str | None = Header(default=None),
) -> JSONResponse:
    body = await request.body()
    try:
        verify_signature(body, x_hub_signature_256, settings.webhook_secret)
    except InvalidSignatureError:
        logger.warning("webhook_signature_rejected")
        raise HTTPException(status_code=401, detail="invalid signature") from None

    if x_github_event == "pull_request":
        return _handle_pull_request_payload(service, body)
    if x_github_event is not None and x_github_event != "issues":
        return _rejected("unsupported_event", f"event '{x_github_event}' is ignored")

    return _handle_payload(service, body)


@app.post("/simulate/issue-labeled")
async def simulate_issue_labeled(
    request: Request,
    service: MaintenanceService = Depends(get_service),
    settings: Settings = Depends(get_request_settings),
) -> JSONResponse:
    if not settings.is_development:
        raise HTTPException(
            status_code=404, detail="simulation is only available in development"
        )
    return _handle_payload(service, await request.body())


@app.get("/tasks")
def list_tasks(service: MaintenanceService = Depends(get_service)) -> dict:
    tasks = service.repository.list_all()
    counts = Counter(task.status.value for task in tasks)
    return {
        "count": len(tasks),
        "counts_by_status": dict(counts),
        "tasks": [_task_payload(task) for task in tasks],
    }


@app.get("/tasks/{task_id}")
def get_task(task_id: str, service: MaintenanceService = Depends(get_service)) -> dict:
    task = service.repository.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    return _task_payload(task)


@app.get("/report")
def report(service: MaintenanceService = Depends(get_service)) -> dict:
    return service.build_report()


def _handle_payload(service: MaintenanceService, body: bytes) -> JSONResponse:
    try:
        payload = json.loads(body)
    except ValueError:
        return _rejected("malformed_payload", "request body is not valid JSON")

    try:
        event = parse_issue_event(payload)
    except MalformedEventError as exc:
        return _rejected("malformed_event", str(exc))

    result = service.handle_issue_event(event)
    return JSONResponse(status_code=202, content=result.to_payload())


def _handle_pull_request_payload(
    service: MaintenanceService, body: bytes
) -> JSONResponse:
    try:
        payload = json.loads(body)
    except ValueError:
        return _rejected("malformed_payload", "request body is not valid JSON")

    try:
        event = parse_pull_request_event(payload)
    except MalformedEventError as exc:
        return _rejected("malformed_event", str(exc))

    result = service.handle_pull_request_event(event)
    return JSONResponse(status_code=202, content=result.to_payload())


def _rejected(reason: str, detail: str) -> JSONResponse:
    logger.info("event_rejected", extra={"reason": reason})
    return JSONResponse(
        status_code=202,
        content={
            "accepted": False,
            "reason": reason,
            "detail": detail,
            "task_id": None,
            "devin_session_id": None,
        },
    )


def _task_payload(task: Task) -> dict:
    return task.model_dump(mode="json")
