from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from watermelon_notion_agent.agent import NotionAgent
from watermelon_notion_agent.models import GoalType


def make_agent(memory, fake_notion, tmp_path: Path) -> NotionAgent:
    return NotionAgent(memory=memory, notion=fake_notion, reports_dir=tmp_path)


def test_create_task_run_learns_schema_and_synthesizes(memory, fake_notion, tmp_path: Path) -> None:
    agent = make_agent(memory, fake_notion, tmp_path)

    report = agent.run("Create a high-priority bug task for login timeout affecting mobile users.")

    assert report.success
    assert report.goal_type == GoalType.CREATE_TASK
    assert "create_engineering_task" in report.synthesized_capabilities
    assert memory.get_constraint("notion", "engineering_task_schema")
    assert (tmp_path / f"{report.run_id}.json").exists()


def test_triage_repeated_run_reuses_capability_and_drops_cost(
    memory, fake_notion, tmp_path: Path
) -> None:
    agent = make_agent(memory, fake_notion, tmp_path)
    instruction = "Find all open tasks without an owner, group them by priority and area, and create a weekly triage report."

    first = agent.run(instruction)
    second = agent.run(instruction)

    assert first.success
    assert second.success

    # First run synthesizes the capability; the second reuses it from memory.
    assert first.synthesized_capabilities == ["weekly_triage_report"]
    assert first.synthesis_attempts >= 1
    assert second.synthesized_capabilities == []
    assert second.reused_capabilities == ["weekly_triage_report"]
    assert second.synthesis_attempts == 0

    # Real learning signal: the schema fetch is cached, so the second run makes
    # strictly fewer live Notion API calls.
    assert second.api_calls < first.api_calls

    metrics = memory.metrics_for("triage_report")
    assert len(metrics) == 2


def test_recipe_steps_are_executed_not_just_described(memory, fake_notion, tmp_path: Path) -> None:
    agent = make_agent(memory, fake_notion, tmp_path)

    report = agent.run("Create a high-priority bug task for login timeout affecting mobile users.")

    # The synthesized recipe is what actually ran: one StepReport per recipe op,
    # ending with the create + validation primitives.
    capabilities = [step.capability for step in report.steps]
    assert "create_task" in capabilities
    assert "validate_created" in capabilities
    assert report.steps[-1].status == "success"


def test_stale_bulk_update_records_partial_failure(memory, fake_notion, tmp_path: Path) -> None:
    fake_notion.fail_update_ids.add("task-low-front")
    agent = make_agent(memory, fake_notion, tmp_path)

    report = agent.run(
        "For stale low-priority tasks older than 14 days, add an agent note explaining why they are stale and move them to Backlog Review."
    )

    assert not report.success
    assert report.steps[-1].status == "failed"
    assert "Partial bulk update failure" in (report.steps[-1].error or "")


def test_stale_bulk_update_rolls_back_successful_updates_on_partial_failure(
    memory, fake_notion, tmp_path: Path
) -> None:
    old = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
    fake_notion.pages.append(
        fake_notion._page("task-low-back", "Old low backend chore", "Low", "Backend", "Open", old)
    )
    fake_notion.fail_update_ids.add("task-low-back")
    agent = make_agent(memory, fake_notion, tmp_path)

    report = agent.run(
        "For stale low-priority tasks older than 14 days, add an agent note explaining why they are stale and move them to Backlog Review."
    )

    assert not report.success
    assert report.rollback_actions
    rollback = report.rollback_actions[0]
    assert rollback["updated_before_failure"] == ["task-low-front"]
    assert rollback["rolled_back"] == ["task-low-front"]
    assert fake_notion.updated_pages[-1][0] == "task-low-front"
