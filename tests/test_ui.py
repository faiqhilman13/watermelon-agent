from __future__ import annotations

from pathlib import Path

from watermelon_notion_agent.config import Settings
from watermelon_notion_agent.ui import build_dashboard_state


def test_dashboard_state_reads_memory_layers(tmp_path: Path) -> None:
    settings = Settings(memory_db_path=tmp_path / "ui-memory.sqlite3", reports_dir=tmp_path)

    state = build_dashboard_state(settings)

    assert state["configured"]["notion"] is False
    assert state["sandbox"] == {}
    assert state["recentRuns"] == []
    assert state["latestReport"] is None
    assert any(
        capability["name"] == "notion.query_data_source" for capability in state["capabilities"]
    )
    assert set(state["metrics"]) == {"create_task", "triage_report", "stale_backlog_review"}
