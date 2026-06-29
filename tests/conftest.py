from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from watermelon_notion_agent.memory import MemoryStore


class FakeNotion:
    def __init__(self) -> None:
        self.call_count = 0
        self.last_latency_ms = 3.0
        self.updated_pages: list[tuple[str, dict[str, Any]]] = []
        self.fail_update_ids: set[str] = set()
        old = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
        new = datetime.now(timezone.utc).isoformat()
        self.pages = [
            self._page("task-high-auth", "Investigate auth timeout", "High", "Auth", "Open", old),
            self._page("task-low-front", "Clean up stale copy", "Low", "Frontend", "Open", old),
            self._page("task-low-new", "New low-priority chore", "Low", "Ops", "Open", new),
        ]

    def _tick(self) -> None:
        self.call_count += 1

    def _page(
        self, page_id: str, title: str, priority: str, area: str, status: str, created: str
    ) -> dict[str, Any]:
        return {
            "id": page_id,
            "url": f"https://notion.test/{page_id}",
            "created_time": created,
            "properties": {
                "Name": {
                    "type": "title",
                    "title": [{"plain_text": title, "text": {"content": title}}],
                },
                "Priority": {"type": "select", "select": {"name": priority}},
                "Area": {"type": "select", "select": {"name": area}},
                "Status": {"type": "select", "select": {"name": status}},
                "Owner": {"type": "people", "people": []},
            },
        }

    def retrieve_data_source(self, data_source_id: str) -> dict[str, Any]:
        self._tick()
        return {
            "id": data_source_id,
            "properties": {
                "Name": {"type": "title"},
                "Status": {"type": "select"},
                "Priority": {"type": "select"},
                "Owner": {"type": "people"},
                "Due": {"type": "date"},
                "Area": {"type": "select"},
                "Summary": {"type": "rich_text"},
                "Agent Notes": {"type": "rich_text"},
            },
        }

    def query_data_source(self, data_source_id: str, **kwargs: Any) -> dict[str, Any]:
        self._tick()
        filter_payload = kwargs.get("filter") or {}
        text = str(filter_payload)
        if "Low" in text:
            pages = [
                page
                for page in self.pages
                if page["properties"]["Priority"]["select"]["name"] == "Low"
            ]
        else:
            pages = [page for page in self.pages if page["properties"]["Owner"]["people"] == []]
        return {"results": pages}

    def create_task(self, data_source_id: str, task: dict[str, Any]) -> dict[str, Any]:
        self._tick()
        page_id = f"created-{len(self.pages) + 1}"
        page = self._page(
            page_id,
            task["name"],
            task.get("priority", "Medium"),
            task.get("area", "General"),
            task.get("status", "Open"),
            datetime.now(timezone.utc).isoformat(),
        )
        self.pages.append(page)
        return {"id": page_id, "url": f"https://notion.test/{page_id}"}

    def create_page_under_page(
        self, parent_page_id: str, title: str, children: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        self._tick()
        return {
            "id": f"page-{title.lower().replace(' ', '-')}",
            "url": f"https://notion.test/{title}",
        }

    def update_page(self, page_id: str, properties: dict[str, Any]) -> dict[str, Any]:
        self._tick()
        if page_id in self.fail_update_ids:
            raise RuntimeError(f"forced update failure for {page_id}")
        self.updated_pages.append((page_id, properties))
        return {"id": page_id}

    def close(self) -> None:
        pass


@pytest.fixture()
def memory(tmp_path: Path) -> MemoryStore:
    store = MemoryStore(tmp_path / "memory.sqlite3")
    store.set_setting(
        "sandbox",
        {
            "sandbox_page_id": "sandbox",
            "engineering_tasks_database_id": "database",
            "engineering_tasks_data_source_id": "data-source",
            "triage_reports_page_id": "reports",
            "scratchpad_page_id": "scratch",
        },
    )
    yield store
    store.close()


@pytest.fixture()
def fake_notion() -> FakeNotion:
    return FakeNotion()
