"""Capability synthesis.

When the agent meets an instruction it has no capability for, it must *build*
one. Synthesis here means composing a new recipe out of the primitive ops in
``recipes.OP_CATALOG`` -- "composing existing tools in a new way" and "generating
a new API-call sequence", both of which the brief explicitly allows.

Two synthesizers implement the same ``propose`` contract:

* ``LLMSynthesizer`` -- the real path. It hands the LLM the op catalog and the
  learned schema and asks for a recipe. The recipe is then validated and
  dry-run tested by the registry; on failure the error is fed back for a repair
  attempt. This requires an API key (LLM_PROVIDER=openrouter|openai|anthropic).

* ``HeuristicSynthesizer`` -- a deterministic, offline fallback that composes the
  same recipe shape from the goal spec. It lets the system run and the test suite
  pass with no API key, and is what runs under the default LLM_PROVIDER=heuristic.

Either way the output is an executable recipe that goes through the identical
validate -> dry-run -> register pipeline, so the synthesis path is real.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol

from .config import Settings
from .llm import LLMProvider, build_llm_provider
from .recipes import ALLOWED_FILTERS, catalog_for_prompt


@dataclass
class SynthesisRequest:
    name: str
    description: str
    goal_type: str
    target: str
    fields: dict[str, Any] = field(default_factory=dict)
    input_schema: dict[str, Any] = field(default_factory=dict)
    schema_properties: list[str] = field(default_factory=list)


class Synthesizer(Protocol):
    kind: str

    def propose(
        self, request: SynthesisRequest, prior_error: str | None = None
    ) -> list[dict[str, Any]]: ...


# --------------------------------------------------------------------------- #
# Heuristic (offline) synthesizer
# --------------------------------------------------------------------------- #
class HeuristicSynthesizer:
    """Compose a recipe deterministically from the goal spec.

    This is intentionally compositional rather than a name->recipe lookup: the
    ops are appended based on what the goal needs (a read step, an age filter, a
    grouping, a write vs. an update), which keeps it honest as a fallback for the
    LLM path while exercising the exact same interpreter.
    """

    kind = "heuristic"

    def propose(
        self, request: SynthesisRequest, prior_error: str | None = None
    ) -> list[dict[str, Any]]:
        fields = request.fields
        intent = fields.get("intent")
        recipe: list[dict[str, Any]] = [{"op": "load_sandbox"}, {"op": "ensure_schema"}]

        if intent == "create":
            recipe.append({"op": "create_task"})
            recipe.append({"op": "validate_created", "key": "created_page"})
            return recipe

        # Everything else starts by reading tasks.
        recipe.append({"op": "query_tasks", "filter": fields.get("filter", "all")})
        recipe.append({"op": "normalize_tasks"})

        if fields.get("days_old") is not None:
            recipe.append({"op": "filter_age", "older_than_days": fields["days_old"]})

        if intent == "triage_report":
            recipe.append({"op": "group_tasks", "by": fields.get("group_by", ["priority", "area"])})
            recipe.append({"op": "write_report", "parent": "triage_reports_page_id"})
            recipe.append({"op": "validate_created", "key": "report_page"})
        elif intent == "bulk_update":
            recipe.append(
                {
                    "op": "update_tasks",
                    "set": {"status": fields.get("target_status", "Backlog Review")},
                }
            )
        return recipe


# --------------------------------------------------------------------------- #
# LLM synthesizer (the real path)
# --------------------------------------------------------------------------- #
_SYSTEM = (
    "You design capabilities for an autonomous Notion agent by composing a recipe "
    "from a fixed catalog of primitive operations. Respond with compact JSON only."
)


class LLMSynthesizer:
    kind = "llm"

    def __init__(self, provider: LLMProvider) -> None:
        self.provider = provider

    def _param_hints(self, fields: dict[str, Any]) -> list[str]:
        """Concrete param values the recipe should use, derived from the goal."""
        hints: list[str] = []
        if fields.get("filter"):
            hints.append(f'- query_tasks MUST include "filter": "{fields["filter"]}"')
        if fields.get("group_by"):
            hints.append(f'- group_tasks MUST include "by": {json.dumps(fields["group_by"])}')
        if fields.get("days_old") is not None:
            hints.append(f'- filter_age MUST include "older_than_days": {fields["days_old"]}')
        if fields.get("target_status"):
            hints.append(
                f'- update_tasks MUST include "set": {{"status": "{fields["target_status"]}"}}'
            )
        return hints

    def _prompt(self, request: SynthesisRequest, prior_error: str | None) -> str:
        catalog = json.dumps(catalog_for_prompt(), indent=2)
        example = json.dumps(
            {
                "recipe": [
                    {"op": "load_sandbox"},
                    {"op": "ensure_schema"},
                    {"op": "query_tasks", "filter": "unowned_open"},
                    {"op": "normalize_tasks"},
                    {"op": "group_tasks", "by": ["priority"]},
                    {"op": "write_report"},
                    {"op": "validate_created", "key": "report_page"},
                ]
            }
        )
        parts = [
            f"Capability to build: {request.name}",
            f"Goal: {request.description}",
            f"Goal type: {request.goal_type}",
            f"Instruction fields: {json.dumps(request.fields, default=str)}",
            f"Learned data-source properties: {request.schema_properties}",
            "",
            "Available primitive operations (use ONLY these `op` names):",
            catalog,
            "",
            "Rules:",
            '- Output JSON only: {"recipe": [{"op": "...", ...params}, ...]}.',
            "- Use only ops from the catalog and include EVERY required param for each op.",
            "- Each op's `consumes` must be produced by an earlier op "
            "(load_sandbox produces `sandbox`).",
            "- Start with load_sandbox then ensure_schema.",
            f"- The recipe MUST produce `{request.target}` "
            "(end create/report recipes with validate_created).",
            f"- `query_tasks` filter must be one of: {', '.join(ALLOWED_FILTERS)}.",
        ]
        hints = self._param_hints(request.fields)
        if hints:
            parts += ["", "Use these exact param values for this instruction:", *hints]
        parts += ["", "Format example (structure only, adapt to the goal):", example]
        if prior_error:
            parts += [
                "",
                f"Your previous attempt FAILED validation: {prior_error}",
                "Fix exactly that problem and return the corrected full recipe.",
            ]
        return "\n".join(parts)

    def propose(
        self, request: SynthesisRequest, prior_error: str | None = None
    ) -> list[dict[str, Any]]:
        payload = self.provider.complete_json(self._prompt(request, prior_error), system=_SYSTEM)
        recipe = payload.get("recipe") if isinstance(payload, dict) else None
        if not isinstance(recipe, list):
            raise ValueError(f"LLM did not return a `recipe` list (got keys: {list(payload)})")
        return recipe


def build_synthesizer(settings: Settings) -> Synthesizer:
    provider_name = settings.llm_provider.lower()
    if provider_name in {"heuristic", "none", "local"}:
        return HeuristicSynthesizer()
    return LLMSynthesizer(build_llm_provider(settings))
