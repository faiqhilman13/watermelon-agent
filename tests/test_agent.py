from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from watermelon_notion_agent.agent import NotionAgent


def make_agent(memory, fake_notion, tmp_path: Path, model=None) -> NotionAgent:
    return NotionAgent(memory=memory, notion=fake_notion, reports_dir=tmp_path, model=model)


TRIAGE_RECIPE = [
    {"op": "load_sandbox"},
    {"op": "ensure_schema"},
    {"op": "query_tasks", "filter": "unowned_open"},
    {"op": "normalize_tasks"},
    {"op": "group_tasks", "by": ["priority", "area"]},
    {"op": "write_report", "parent": "triage_reports_page_id"},
    {"op": "validate_created", "key": "report_page"},
]


def scripted(calls: list[tuple[str, dict]], final: str = "done"):
    """Build a FunctionModel policy that emits the given tool calls one at a time
    (each tool called once, in order) and then returns `final` as text."""

    def policy(messages, info) -> ModelResponse:
        returned = {
            part.tool_name
            for message in messages
            for part in getattr(message, "parts", [])
            if isinstance(part, ToolReturnPart)
        }
        for name, args in calls:
            if name not in returned:
                return ModelResponse(parts=[ToolCallPart(name, args)])
        return ModelResponse(parts=[TextPart(final)])

    return policy


# --------------------------------------------------------------------------- #
# Default offline heuristic driver (FunctionModel) exercising the real loop
# --------------------------------------------------------------------------- #
def test_create_task_runs_through_the_tool_loop(memory, fake_notion, tmp_path: Path) -> None:
    agent = make_agent(memory, fake_notion, tmp_path)

    report = agent.run("Create a high-priority bug task for login timeout affecting mobile users.")

    assert report.success
    assert report.goal_type == "create_task"
    capabilities = [step.capability for step in report.steps]
    assert "create_task" in capabilities
    assert "validate_created" in capabilities
    assert report.steps[-1].status == "success"
    assert (tmp_path / f"{report.run_id}.json").exists()


def test_triage_report_runs_query_group_write(memory, fake_notion, tmp_path: Path) -> None:
    agent = make_agent(memory, fake_notion, tmp_path)

    report = agent.run(
        "Find all open tasks without an owner, group them by priority and area, "
        "and create a weekly triage report."
    )

    assert report.success
    assert report.goal_type == "triage_report"
    capabilities = [step.capability for step in report.steps]
    for op in ("query_tasks", "group_tasks", "write_report", "validate_created"):
        assert op in capabilities


def test_chat_instruction_gets_conversational_reply(memory, fake_notion, tmp_path: Path) -> None:
    agent = make_agent(memory, fake_notion, tmp_path)

    report = agent.run("Hi there")

    assert report.success
    assert report.goal_type == "chat"
    assert report.steps[-1].capability == "agent.chat"
    assert report.steps[-1].output["reply"]
    assert report.metrics["reply"]


def test_stale_bulk_update_records_partial_failure(memory, fake_notion, tmp_path: Path) -> None:
    fake_notion.fail_update_ids.add("task-low-front")
    agent = make_agent(memory, fake_notion, tmp_path)

    report = agent.run(
        "For stale low-priority tasks older than 14 days, add an agent note explaining why "
        "they are stale and move them to Backlog Review."
    )

    assert not report.success
    failed = [step for step in report.steps if step.status == "failed"]
    assert failed
    assert "Partial bulk update failure" in (failed[-1].error or "")


def test_stale_bulk_update_rolls_back_on_partial_failure(memory, fake_notion, tmp_path: Path) -> None:
    old = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
    fake_notion.pages.append(
        fake_notion._page("task-low-back", "Old low backend chore", "Low", "Backend", "Open", old)
    )
    fake_notion.fail_update_ids.add("task-low-back")
    agent = make_agent(memory, fake_notion, tmp_path)

    report = agent.run(
        "For stale low-priority tasks older than 14 days, add an agent note explaining why "
        "they are stale and move them to Backlog Review."
    )

    assert not report.success
    assert report.rollback_actions
    rollback = report.rollback_actions[0]
    assert rollback["updated_before_failure"] == ["task-low-front"]
    assert rollback["rolled_back"] == ["task-low-front"]
    assert fake_notion.updated_pages[-1][0] == "task-low-front"


# --------------------------------------------------------------------------- #
# Self-authored skills: create once, reuse next run (driven by scripted models)
# --------------------------------------------------------------------------- #
def test_create_skill_registers_a_reusable_skill(memory, fake_notion, tmp_path: Path) -> None:
    policy = scripted(
        [
            ("get_task_schema", {}),
            ("query_tasks", {"filter": "unowned_open"}),
            ("group_tasks", {"by": ["priority", "area"]}),
            ("write_triage_report", {"report_title": "Weekly Engineering Triage Report"}),
            (
                "create_skill",
                {
                    "name": "weekly_triage",
                    "description": "Weekly triage report of unowned open tasks.",
                    "recipe": TRIAGE_RECIPE,
                    "target": "report_page",
                },
            ),
        ],
        final="Built and saved the weekly triage skill.",
    )
    agent = make_agent(memory, fake_notion, tmp_path, model=FunctionModel(policy))

    report = agent.run("Build a weekly triage report and remember how so you can reuse it.")

    assert report.success
    assert "weekly_triage" in report.synthesized_capabilities
    persisted = memory.get_capability("weekly_triage")
    assert persisted is not None and persisted.synthesized
    assert [op["op"] for op in persisted.recipe] == [op["op"] for op in TRIAGE_RECIPE]


def test_skill_is_reused_next_run_and_drops_cost(memory, fake_notion, tmp_path: Path) -> None:
    build = scripted(
        [
            ("get_task_schema", {}),
            ("query_tasks", {"filter": "unowned_open"}),
            ("group_tasks", {"by": ["priority", "area"]}),
            ("write_triage_report", {"report_title": "Weekly Engineering Triage Report"}),
            (
                "create_skill",
                {
                    "name": "weekly_triage",
                    "description": "Weekly triage report of unowned open tasks.",
                    "recipe": TRIAGE_RECIPE,
                    "target": "report_page",
                },
            ),
        ],
        final="Saved the skill.",
    )
    reuse = scripted([("skill__weekly_triage", {})], final="Reused the skill.")

    first = make_agent(memory, fake_notion, tmp_path, model=FunctionModel(build)).run(
        "Build the weekly triage report and save the skill."
    )
    second = make_agent(memory, fake_notion, tmp_path, model=FunctionModel(reuse)).run(
        "Run the weekly triage report again."
    )

    assert first.success and second.success
    # First run authored the skill; second run reused it with no synthesis.
    assert first.synthesized_capabilities == ["weekly_triage"]
    assert second.synthesized_capabilities == []
    assert second.reused_capabilities == ["weekly_triage"]
    assert second.goal_type == "weekly_triage"
    # Real learning signal: the cached schema means the reuse run makes fewer API calls.
    assert second.api_calls < first.api_calls
