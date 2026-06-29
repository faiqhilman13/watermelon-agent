from __future__ import annotations

import os

import pytest

from watermelon_notion_agent.agent import NotionAgent
from watermelon_notion_agent.config import Settings
from watermelon_notion_agent.memory import MemoryStore
from watermelon_notion_agent.notion import NotionClient


@pytest.mark.skipif(
    os.getenv("RUN_NOTION_INTEGRATION") != "1", reason="Real Notion integration test is opt-in"
)
def test_real_notion_bootstrap_and_create_task(tmp_path):
    settings = Settings.from_env()
    settings.require_notion()
    memory = MemoryStore(tmp_path / "integration-memory.sqlite3")
    notion = NotionClient(
        settings.notion_token or "",
        notion_version=settings.notion_version,
        base_url=settings.notion_api_base,
    )
    agent = NotionAgent(memory=memory, notion=notion, reports_dir=tmp_path)
    try:
        agent.bootstrap(settings.notion_parent_page_id or "", seed_demo_data=False)
        report = agent.run("Create a high-priority bug task for integration smoke test.")
        assert report.success
    finally:
        notion.close()
        memory.close()
