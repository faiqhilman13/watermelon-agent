from __future__ import annotations

import time
from typing import Any

import httpx

from . import payloads


class NotionApiError(RuntimeError):
    def __init__(self, status_code: int, message: str, payload: dict[str, Any] | None = None):
        super().__init__(f"Notion API error {status_code}: {message}")
        self.status_code = status_code
        self.payload = payload or {}


class NotionClient:
    def __init__(
        self,
        token: str,
        *,
        notion_version: str = "2026-03-11",
        base_url: str = "https://api.notion.com/v1",
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.call_count = 0
        self.last_latency_ms = 0.0
        self._client = httpx.Client(
            timeout=timeout,
            headers={
                "Authorization": f"Bearer {token}",
                "Notion-Version": notion_version,
                "Content-Type": "application/json",
            },
        )

    def close(self) -> None:
        self._client.close()

    def request(
        self, method: str, path: str, *, json: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.call_count += 1
        started = time.perf_counter()
        response = self._client.request(method, f"{self.base_url}{path}", json=json)
        self.last_latency_ms = (time.perf_counter() - started) * 1000
        if response.status_code >= 400:
            try:
                body = response.json()
            except ValueError:
                body = {"message": response.text}
            message = body.get("message") or body.get("code") or response.text
            raise NotionApiError(response.status_code, message, body)
        if not response.content:
            return {}
        return response.json()

    def create_page_under_page(
        self, parent_page_id: str, title: str, children: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        return self.request(
            "POST",
            "/pages",
            json=payloads.create_page_under_page_payload(parent_page_id, title, children),
        )

    def create_database(self, parent_page_id: str, title: str) -> dict[str, Any]:
        return self.request(
            "POST", "/databases", json=payloads.create_database_payload(parent_page_id, title)
        )

    def retrieve_database(self, database_id: str) -> dict[str, Any]:
        return self.request("GET", f"/databases/{database_id}")

    def retrieve_data_source(self, data_source_id: str) -> dict[str, Any]:
        return self.request("GET", f"/data_sources/{data_source_id}")

    def query_data_source(
        self,
        data_source_id: str,
        *,
        filter: dict[str, Any] | None = None,
        sorts: list[dict[str, Any]] | None = None,
        page_size: int = 100,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"page_size": page_size}
        if filter:
            body["filter"] = filter
        if sorts:
            body["sorts"] = sorts
        return self.request("POST", f"/data_sources/{data_source_id}/query", json=body)

    def create_task(self, data_source_id: str, task: dict[str, Any]) -> dict[str, Any]:
        return self.request(
            "POST", "/pages", json=payloads.create_task_payload(data_source_id, task)
        )

    def update_page(self, page_id: str, properties: dict[str, Any]) -> dict[str, Any]:
        return self.request(
            "PATCH", f"/pages/{page_id}", json=payloads.update_task_payload(properties)
        )

    def append_blocks(self, block_id: str, children: list[dict[str, Any]]) -> dict[str, Any]:
        return self.request("PATCH", f"/blocks/{block_id}/children", json={"children": children})


def extract_initial_data_source_id(database: dict[str, Any]) -> str | None:
    data_sources = database.get("data_sources") or database.get("dataSources") or []
    if data_sources:
        first = data_sources[0]
        if isinstance(first, dict):
            return first.get("id")
    initial = database.get("initial_data_source")
    if isinstance(initial, dict):
        return initial.get("id")
    return None
