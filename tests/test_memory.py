from __future__ import annotations

from watermelon_notion_agent.capabilities import CapabilityRegistry
from watermelon_notion_agent.models import CapabilityStatus
from watermelon_notion_agent.synthesis import HeuristicSynthesizer, SynthesisRequest


def _bulk_request() -> SynthesisRequest:
    return SynthesisRequest(
        name="bulk_update_stale_tasks",
        description="Move stale low-priority tasks to Backlog Review.",
        goal_type="stale_backlog_review",
        target="update_result",
        fields={
            "intent": "bulk_update",
            "filter": "low_priority_active",
            "days_old": 14,
            "target_status": "Backlog Review",
        },
    )


def test_memory_seeds_primitives(memory) -> None:
    primitives = {cap["name"]: cap for cap in memory.list_capabilities()}

    assert "notion.query_data_source" in primitives
    assert primitives["notion.query_data_source"]["status"] == CapabilityStatus.PRIMITIVE.value


def test_capability_synthesis_persists(memory) -> None:
    registry = CapabilityRegistry(memory, HeuristicSynthesizer())

    spec, attempts = registry.synthesize(_bulk_request(), run_id="run-1")

    assert spec.name == "bulk_update_stale_tasks"
    assert attempts == 1
    persisted = memory.get_capability("bulk_update_stale_tasks")
    assert persisted is not None
    # The recipe is built from real primitive ops, not a hard-coded literal.
    ops = [operation["op"] for operation in persisted.recipe]
    assert "query_tasks" in ops
    assert "update_tasks" in ops
