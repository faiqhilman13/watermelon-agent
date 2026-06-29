from __future__ import annotations

from typing import Any

import pytest

from watermelon_notion_agent.capabilities import CapabilityRegistry, CapabilitySynthesisError
from watermelon_notion_agent.llm import _parse_json_block
from watermelon_notion_agent.synthesis import (
    HeuristicSynthesizer,
    LLMSynthesizer,
    SynthesisRequest,
)


def _triage_request() -> SynthesisRequest:
    return SynthesisRequest(
        name="weekly_triage_report",
        description="Triage unowned tasks into a report.",
        goal_type="triage_report",
        target="report_page",
        fields={
            "intent": "triage_report",
            "filter": "unowned_open",
            "group_by": ["priority", "area"],
        },
    )


def test_heuristic_synthesizer_composes_valid_triage_recipe() -> None:
    recipe = HeuristicSynthesizer().propose(_triage_request())
    ops = [op["op"] for op in recipe]

    assert ops[0] == "load_sandbox"
    assert "query_tasks" in ops
    assert "group_tasks" in ops
    assert "write_report" in ops


class _FakeProvider:
    """Returns a canned recipe payload, mimicking a real LLM JSON response."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.prompts: list[str] = []

    def complete_json(self, prompt: str, *, system: str) -> dict[str, Any]:
        self.prompts.append(prompt)
        return self.payload


def test_llm_synthesizer_parses_recipe_from_provider() -> None:
    provider = _FakeProvider(
        {"recipe": [{"op": "load_sandbox"}, {"op": "create_task"}, {"op": "validate_created", "key": "created_page"}]}
    )
    recipe = LLMSynthesizer(provider).propose(
        SynthesisRequest(
            name="create_engineering_task",
            description="Create a task.",
            goal_type="create_task",
            target="created_page",
            fields={"intent": "create"},
        )
    )

    assert [op["op"] for op in recipe] == ["load_sandbox", "create_task", "validate_created"]
    assert provider.prompts  # the provider was actually called


class _FlakySynthesizer:
    """Proposes a broken recipe first, then a valid one -- exercises the
    generate -> test -> repair loop and confirms the validation error is fed back."""

    kind = "flaky"

    def __init__(self) -> None:
        self.calls = 0
        self.errors_seen: list[str | None] = []

    def propose(self, request: SynthesisRequest, prior_error: str | None = None) -> list[dict]:
        self.calls += 1
        self.errors_seen.append(prior_error)
        if self.calls == 1:
            return [{"op": "group_tasks", "by": ["priority"]}]  # missing `tasks` dependency
        return [
            {"op": "load_sandbox"},
            {"op": "create_task"},
            {"op": "validate_created", "key": "created_page"},
        ]


def test_registry_repairs_after_failed_attempt(memory) -> None:
    synth = _FlakySynthesizer()
    registry = CapabilityRegistry(memory, synth, max_attempts=3)

    spec, attempts = registry.synthesize(
        SynthesisRequest(
            name="create_engineering_task",
            description="Create a task.",
            goal_type="create_task",
            target="created_page",
            fields={"intent": "create"},
        ),
        run_id="run-x",
    )

    assert attempts == 2
    assert synth.calls == 2
    # The second proposal received the first attempt's validation error to fix.
    assert synth.errors_seen[0] is None
    assert synth.errors_seen[1] is not None
    assert memory.get_capability("create_engineering_task") is not None


class _BrokenSynthesizer:
    kind = "broken"

    def propose(self, request: SynthesisRequest, prior_error: str | None = None) -> list[dict]:
        return [{"op": "definitely_not_an_op"}]


def test_registry_reports_failure_after_max_attempts(memory) -> None:
    registry = CapabilityRegistry(memory, _BrokenSynthesizer(), max_attempts=2)

    with pytest.raises(CapabilitySynthesisError, match="after 2 attempt"):
        registry.synthesize(
            SynthesisRequest(
                name="doomed",
                description="x",
                goal_type="generic",
                target="created_page",
            ),
            run_id="run-y",
        )


def test_parse_json_block_strips_code_fences() -> None:
    assert _parse_json_block('```json\n{"a": 1}\n```') == {"a": 1}
    assert _parse_json_block('{"b": 2}') == {"b": 2}
