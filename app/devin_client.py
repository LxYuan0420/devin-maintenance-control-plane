"""The only module that talks to the Devin v3 Organization API."""

from __future__ import annotations

import httpx

from app.models import SessionCreation, SessionSnapshot

TERMINAL_SESSION_STATUSES = frozenset({"exit", "error", "suspended"})
# A validated `outcome` means the agent filed its final report, even when the session
# itself stays alive waiting for a human.
FINAL_OUTCOMES = frozenset({"pr_opened", "blocked", "failed"})
WAITING_STATUS_DETAILS = frozenset({"waiting_for_user", "waiting_for_approval"})

REMEDIATION_OUTPUT_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["outcome", "summary"],
    "properties": {
        "outcome": {
            "type": "string",
            "enum": ["pr_opened", "blocked", "failed"],
            "description": "pr_opened only when a pull request was opened.",
        },
        "summary": {"type": "string"},
        "pr_url": {"type": ["string", "null"]},
        "files_changed": {"type": "array", "items": {"type": "string"}},
        "validation_summary": {
            "type": ["string", "null"],
            "description": "Validation command(s) run and their result.",
        },
        "blocker_reason": {"type": ["string", "null"]},
        "follow_up_risk": {"type": ["string", "null"]},
    },
}


class DevinApiError(Exception):
    """Raised when the Devin API is unreachable or its response is unusable."""


class DevinClient:
    """Thin, strict wrapper over the two v3 endpoints this service needs."""

    def __init__(
        self,
        *,
        api_key: str,
        org_id: str,
        base_url: str = "https://api.devin.ai",
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        if not api_key or not org_id:
            raise DevinApiError("DEVIN_API_KEY and DEVIN_ORG_ID must both be set")
        self._org_id = org_id
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def create_session(
        self, *, prompt: str, title: str, tags: list[str], repository: str
    ) -> SessionCreation:
        payload = {
            "prompt": prompt,
            "title": title,
            "tags": tags,
            "repos": [repository],
            "structured_output_schema": REMEDIATION_OUTPUT_SCHEMA,
        }
        data = self._request(
            "POST", f"/v3/organizations/{self._org_id}/sessions", json=payload
        )
        session_id = data.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            raise DevinApiError("create-session response did not contain a session_id")
        url = data.get("url")
        return SessionCreation(
            session_id=session_id, url=url if isinstance(url, str) else None
        )

    def get_session(self, session_id: str) -> SessionSnapshot:
        data = self._request(
            "GET", f"/v3/organizations/{self._org_id}/sessions/{session_id}"
        )
        status = data.get("status")
        if not isinstance(status, str) or not status:
            raise DevinApiError("session response did not contain a status")
        structured_output = data.get("structured_output")
        url = data.get("url")
        status_detail = data.get("status_detail")
        return SessionSnapshot(
            session_id=session_id,
            status=status,
            status_detail=status_detail if isinstance(status_detail, str) else None,
            url=url if isinstance(url, str) else None,
            pr_urls=_parse_pr_urls(data.get("pull_requests")),
            structured_output=(
                structured_output if isinstance(structured_output, dict) else None
            ),
        )

    def _request(self, method: str, path: str, **kwargs: object) -> dict:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise DevinApiError(f"{method} {path} failed: {exc}") from exc
        if response.status_code >= 400:
            raise DevinApiError(f"{method} {path} returned HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise DevinApiError(f"{method} {path} returned non-JSON body") from exc
        if not isinstance(data, dict):
            raise DevinApiError(f"{method} {path} returned an unexpected JSON shape")
        return data


def _parse_pr_urls(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    urls: list[str] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        url = entry.get("pr_url") or entry.get("url")
        if isinstance(url, str) and url:
            urls.append(url)
    return urls
