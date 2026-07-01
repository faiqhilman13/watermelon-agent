from __future__ import annotations

import pytest

from watermelon_notion_agent.capabilities import CapabilityRegistry, CapabilitySynthesisError
from watermelon_notion_agent.models import CapabilityStatus


def _bulk_recipe() -> list[dict]:
    return [
        {"op": "load_sandbox"},
        {"op": "ensure_schema"},
        {"op": "query_tasks", "filter": "low_priority_active"},
        {"op": "normalize_tasks"},
        {"op": "filter_age", "older_than_days": 14},
        {"op": "update_tasks", "set": {"status": "Backlog Review"}},
    ]


def test_memory_seeds_primitives(memory) -> None:
    primitives = {cap["name"]: cap for cap in memory.list_capabilities()}

    # Primitives are the real, executable OP_CATALOG ops skills compose from.
    assert "query_tasks" in primitives
    assert primitives["query_tasks"]["status"] == CapabilityStatus.PRIMITIVE.value
    assert primitives["query_tasks"]["synthesized"] == 0


def test_registry_validates_and_persists_skill(memory) -> None:
    registry = CapabilityRegistry(memory)

    spec = registry.register(
        name="bulk_update_stale_tasks",
        description="Move stale low-priority tasks to Backlog Review.",
        recipe=_bulk_recipe(),
        run_id="run-1",
        target="update_result",
    )

    assert spec.name == "bulk_update_stale_tasks"
    persisted = memory.get_capability("bulk_update_stale_tasks")
    assert persisted is not None
    # The recipe is stored as a real sequence of primitive ops.
    ops = [operation["op"] for operation in persisted.recipe]
    assert "query_tasks" in ops
    assert "update_tasks" in ops


def test_registry_rejects_invalid_recipe_and_records_attempt(memory) -> None:
    registry = CapabilityRegistry(memory)

    # group_tasks consumes `tasks`, which no earlier op produces -> fails validation.
    with pytest.raises(CapabilitySynthesisError):
        registry.register(
            name="broken_skill",
            description="bad",
            recipe=[{"op": "load_sandbox"}, {"op": "group_tasks", "by": ["priority"]}],
        )

    assert memory.get_capability("broken_skill") is None
    attempts = memory.recent_capability_attempts()
    assert any(a["capability_name"] == "broken_skill" and a["status"] == "failed" for a in attempts)
