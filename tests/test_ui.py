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
    primitive_names = {capability["name"] for capability in state["capabilities"]}
    assert {"load_sandbox", "query_tasks", "create_task"} <= primitive_names
    assert all(capability["synthesized"] == 0 for capability in state["capabilities"])
    # Metric classes are now derived from runs that actually happened; empty DB -> none.
    assert state["metrics"] == {}
