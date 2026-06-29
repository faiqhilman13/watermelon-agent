from __future__ import annotations

import pytest

from watermelon_notion_agent.models import ExecutionReport, GoalType, StepStatus
from watermelon_notion_agent.recipes import (
    OpContext,
    RecipeError,
    execute_recipe,
    validate_recipe,
)


def _report() -> ExecutionReport:
    return ExecutionReport(instruction="t", goal_type=GoalType.TRIAGE_REPORT)


def test_validate_recipe_accepts_a_well_formed_recipe() -> None:
    recipe = [
        {"op": "load_sandbox"},
        {"op": "ensure_schema"},
        {"op": "query_tasks", "filter": "unowned_open"},
        {"op": "normalize_tasks"},
        {"op": "group_tasks", "by": ["priority", "area"]},
        {"op": "write_report"},
        {"op": "validate_created", "key": "report_page"},
    ]
    validate_recipe(recipe, target="report_page")  # should not raise


def test_validate_recipe_rejects_unknown_op() -> None:
    with pytest.raises(RecipeError, match="unknown op"):
        validate_recipe([{"op": "load_sandbox"}, {"op": "summon_unicorn"}])


def test_validate_recipe_rejects_unsatisfied_dependency() -> None:
    # group_tasks consumes `tasks`, which nothing here produces.
    with pytest.raises(RecipeError, match="consumes `tasks`"):
        validate_recipe([{"op": "load_sandbox"}, {"op": "group_tasks", "by": ["priority"]}])


def test_validate_recipe_rejects_missing_target() -> None:
    with pytest.raises(RecipeError, match="did not produce required target"):
        validate_recipe([{"op": "load_sandbox"}], target="report_page")


def test_execute_recipe_runs_each_op_and_threads_context(memory, fake_notion) -> None:
    report = _report()
    ctx = OpContext(notion=fake_notion, memory=memory, report=report, inputs={"filter": "unowned_open"})
    recipe = [
        {"op": "load_sandbox"},
        {"op": "ensure_schema"},
        {"op": "query_tasks", "filter": "unowned_open"},
        {"op": "normalize_tasks"},
        {"op": "group_tasks", "by": ["priority", "area"]},
        {"op": "write_report"},
        {"op": "validate_created", "key": "report_page"},
    ]

    execute_recipe(recipe, ctx)

    assert [s.capability for s in report.steps] == [op["op"] for op in recipe]
    assert all(s.status == StepStatus.SUCCESS for s in report.steps)
    assert "report_page" in ctx.scratch


def test_execute_recipe_stops_on_partial_failure(memory, fake_notion) -> None:
    fake_notion.fail_update_ids.add("task-low-front")
    report = _report()
    ctx = OpContext(notion=fake_notion, memory=memory, report=report, inputs={"days_old": 14})
    recipe = [
        {"op": "load_sandbox"},
        {"op": "query_tasks", "filter": "low_priority_active"},
        {"op": "normalize_tasks"},
        {"op": "filter_age", "older_than_days": 14},
        {"op": "update_tasks", "set": {"status": "Backlog Review"}},
    ]

    with pytest.raises(RecipeError, match="Partial bulk update failure"):
        execute_recipe(recipe, ctx)

    assert report.steps[-1].status == StepStatus.FAILED
    assert report.steps[-1].recovery_action
