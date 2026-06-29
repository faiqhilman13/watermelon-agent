from __future__ import annotations

from watermelon_notion_agent.models import GoalType
from watermelon_notion_agent.planner import Planner


class _PlannerProvider:
    def __init__(self, payload=None, error: Exception | None = None) -> None:
        self.payload = payload or {}
        self.error = error
        self.prompts: list[str] = []

    def complete_json(self, prompt: str, *, system: str):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return self.payload


def test_planner_classifies_create_task(memory) -> None:
    plan = Planner(memory).plan(
        "Create a high-priority bug task for login timeout affecting mobile users."
    )

    assert plan.goal.goal_type == GoalType.CREATE_TASK
    assert plan.goal.fields["priority"] == "High"
    assert any(step.capability == "create_engineering_task" for step in plan.steps)


def test_planner_classifies_triage(memory) -> None:
    plan = Planner(memory).plan(
        "Find all open tasks without an owner, group them by priority and area, and create a weekly triage report."
    )

    assert plan.goal.goal_type == GoalType.TRIAGE_REPORT
    assert any(step.capability == "weekly_triage_report" for step in plan.steps)
    assert plan.steps[0].target == "report_page"
    assert any(step.requires_synthesis for step in plan.steps)


def test_planner_classifies_stale_bulk_update(memory) -> None:
    plan = Planner(memory).plan(
        "For stale low-priority tasks older than 14 days, add an agent note and move them to Backlog Review."
    )

    assert plan.goal.goal_type == GoalType.STALE_BACKLOG_REVIEW
    assert plan.goal.fields["days_old"] == 14
    assert plan.steps[-1].capability == "bulk_update_stale_tasks"


def test_planner_uses_llm_structured_goal(memory) -> None:
    provider = _PlannerProvider(
        {
            "goal_type": "create_task",
            "confidence": 0.87,
            "fields": {
                "intent": "create",
                "name": "Fix OAuth redirect",
                "priority": "High",
                "area": "Backend",
            },
            "rationale": "The instruction asks for a backend bug task.",
        }
    )

    plan = Planner(memory, provider).plan("Please file a high priority backend bug.")

    assert provider.prompts
    assert plan.planner_source == "llm"
    assert plan.goal.goal_type == GoalType.CREATE_TASK
    assert plan.goal.fields["name"] == "Fix OAuth redirect"
    assert plan.goal.fields["status"] == "Open"


def test_planner_falls_back_when_llm_fails(memory) -> None:
    provider = _PlannerProvider(error=RuntimeError("provider unavailable"))

    plan = Planner(memory, provider).plan("Create a high-priority bug task for login timeout.")

    assert plan.planner_source == "heuristic"
    assert plan.planner_error == "provider unavailable"
    assert plan.goal.goal_type == GoalType.CREATE_TASK
