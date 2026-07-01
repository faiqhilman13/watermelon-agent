"""The agent's tool layer.

Two kinds of tools are exposed to the LLM:

* **Base tools** — thin, explicit-argument wrappers over the primitive ops in
  ``recipes.OP_CATALOG``. Each runs one (or two) ops through ``run_one_op`` on the
  shared ``OpContext``, so a novel request is fulfilled by the model composing
  these in the loop. Data flows between calls via the shared context scratch.
* **`create_skill`** — the meta-tool. When a multi-step pattern recurs, the model
  freezes it into a validated, persisted skill (a recipe of ops) that is exposed
  as a first-class ``skill__<name>`` tool on later runs (see ``build_skill_toolset``).

The same module also provides the offline ``heuristic_policy`` used with
``FunctionModel`` when no DeepSeek key is set, so the app and tests run without a
network call while exercising the exact same tool loop.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.messages import (
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.toolsets import FunctionToolset

from .capabilities import CapabilityRegistry, CapabilitySynthesisError
from .memory import MemoryStore
from .models import ExecutionReport
from .recipes import (
    ALLOWED_FILTERS,
    OpContext,
    catalog_for_prompt,
    execute_recipe,
    run_one_op,
)


# --------------------------------------------------------------------------- #
# Dependencies shared by every tool call within one run
# --------------------------------------------------------------------------- #
@dataclass
class AgentDeps:
    op_ctx: OpContext
    memory: MemoryStore
    registry: CapabilityRegistry
    report: ExecutionReport
    run_id: str
    task_class: str | None = None

    def classify(self, value: str) -> None:
        """First terminal action of a run names its metric class."""
        if self.task_class is None:
            self.task_class = value


def _ensure_loaded(deps: AgentDeps) -> None:
    if "sandbox" not in deps.op_ctx.scratch:
        run_one_op(deps.op_ctx, {"op": "load_sandbox"})


def _slim(task: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": task.get("id"),
        "title": task.get("title"),
        "priority": task.get("priority"),
        "status": task.get("status"),
        "area": task.get("area"),
    }


# --------------------------------------------------------------------------- #
# Base tools (explicit args, JSON returns)
# --------------------------------------------------------------------------- #
def load_workspace(ctx: RunContext[AgentDeps]) -> dict[str, Any]:
    """Load the Notion sandbox workspace (data-source and page ids) into context."""
    return run_one_op(ctx.deps.op_ctx, {"op": "load_sandbox"}).output


def get_task_schema(ctx: RunContext[AgentDeps]) -> dict[str, Any]:
    """Make the Engineering Tasks schema available. Fetches it from Notion the first
    time and reuses the learned copy (zero API calls) on later runs."""
    _ensure_loaded(ctx.deps)
    return run_one_op(ctx.deps.op_ctx, {"op": "ensure_schema"}).output


def query_tasks(ctx: RunContext[AgentDeps], filter: str = "all") -> dict[str, Any]:
    """Query task pages using a named filter and return normalized tasks.

    filter must be one of: all, unowned_open, low_priority_active.
    """
    if filter not in ALLOWED_FILTERS:
        raise ModelRetry(f"Unknown filter '{filter}'. Use one of: {', '.join(ALLOWED_FILTERS)}.")
    _ensure_loaded(ctx.deps)
    run_one_op(ctx.deps.op_ctx, {"op": "query_tasks", "filter": filter})
    run_one_op(ctx.deps.op_ctx, {"op": "normalize_tasks"})
    tasks = ctx.deps.op_ctx.scratch.get("tasks", [])
    return {"count": len(tasks), "tasks": [_slim(t) for t in tasks]}


def filter_stale_tasks(ctx: RunContext[AgentDeps], older_than_days: int = 14) -> dict[str, Any]:
    """Keep only the tasks currently in context created more than `older_than_days` ago."""
    return run_one_op(
        ctx.deps.op_ctx, {"op": "filter_age", "older_than_days": older_than_days}
    ).output


def group_tasks(ctx: RunContext[AgentDeps], by: list[str] | None = None) -> dict[str, Any]:
    """Group the tasks in context by one or two fields, e.g. ["priority", "area"]."""
    return run_one_op(ctx.deps.op_ctx, {"op": "group_tasks", "by": by or ["priority", "area"]}).output


def create_task(
    ctx: RunContext[AgentDeps],
    name: str,
    priority: str = "Medium",
    area: str = "General",
    status: str = "Open",
    summary: str = "",
    agent_notes: str = "Created by the agent.",
) -> dict[str, Any]:
    """Create one engineering task page in Notion.

    priority: High|Medium|Low. area: Auth|Mobile|Backend|Frontend|Data|Ops|General.
    """
    deps = ctx.deps
    _ensure_loaded(deps)
    deps.op_ctx.inputs.update(
        {
            "name": name,
            "priority": priority,
            "area": area,
            "status": status,
            "summary": summary,
            "agent_notes": agent_notes,
        }
    )
    run_one_op(deps.op_ctx, {"op": "create_task"})
    out = run_one_op(deps.op_ctx, {"op": "validate_created", "key": "created_page"}).output
    deps.classify("create_task")
    created = deps.op_ctx.scratch.get("created_page", {})
    return {"created_id": created.get("id"), "url": created.get("url"), "summary": out.get("summary")}


def write_triage_report(
    ctx: RunContext[AgentDeps], report_title: str = "Weekly Engineering Triage Report"
) -> dict[str, Any]:
    """Write a grouped triage report page. Call group_tasks first so there is a grouping to render."""
    deps = ctx.deps
    _ensure_loaded(deps)
    deps.op_ctx.inputs["report_title"] = report_title
    run_one_op(deps.op_ctx, {"op": "write_report", "parent": "triage_reports_page_id"})
    out = run_one_op(deps.op_ctx, {"op": "validate_created", "key": "report_page"}).output
    deps.classify("triage_report")
    report_page = deps.op_ctx.scratch.get("report_page", {})
    return {"report_id": report_page.get("id"), "url": report_page.get("url"), "summary": out.get("summary")}


def bulk_update_tasks(
    ctx: RunContext[AgentDeps],
    target_status: str = "Backlog Review",
    note: str = "Marked stale by agent.",
) -> dict[str, Any]:
    """Update every task currently in context to `target_status`, adding an agent note.

    Rolls back successful updates if any page fails (partial-failure safety)."""
    deps = ctx.deps
    _ensure_loaded(deps)
    deps.op_ctx.inputs.update({"target_status": target_status, "note": note})
    out = run_one_op(
        deps.op_ctx, {"op": "update_tasks", "set": {"status": target_status}}
    ).output
    deps.classify("stale_backlog_review")
    return out


def create_skill(
    ctx: RunContext[AgentDeps],
    name: str,
    description: str,
    recipe: list[dict[str, Any]],
    target: str | None = None,
) -> dict[str, Any]:
    """Author a NEW reusable skill from primitive ops when repeating a multi-step task.

    `recipe` is an ordered list of ops like {"op": "query_tasks", "filter": "unowned_open"}.
    It is validated and dry-run tested before being saved; once saved it is callable as
    `skill__<name>` on later runs. The available ops, their params, and filters are listed
    in the system prompt. If validation fails you will be told why so you can fix and retry.
    """
    deps = ctx.deps
    safe = re.sub(r"[^a-zA-Z0-9_]", "_", name).strip("_") or "skill"
    deps.report.synthesis_attempts += 1
    try:
        spec = deps.registry.register(
            name=safe, description=description, recipe=recipe, run_id=deps.run_id, target=target
        )
    except CapabilitySynthesisError as exc:
        raise ModelRetry(
            f"Skill `{safe}` failed validation: {exc}. Fix the recipe and call create_skill again."
        ) from exc
    deps.report.synthesized_capabilities.append(spec.name)
    deps.report.planner_retries += 1
    deps.report.memory_updates.append(
        f"Synthesized and registered skill `{spec.name}` ({len(recipe)} ops)."
    )
    deps.op_ctx.emit(
        {
            "type": "synthesized",
            "capability": spec.name,
            "ops": len(recipe),
            "text": f"Built a new skill ({len(recipe)} steps) and saved it — next time I'll reuse it.",
        }
    )
    return {"status": "registered", "name": spec.name, "ops": len(recipe)}


BASE_TOOLS = [
    load_workspace,
    get_task_schema,
    query_tasks,
    filter_stale_tasks,
    group_tasks,
    create_task,
    write_triage_report,
    bulk_update_tasks,
    create_skill,
]


# --------------------------------------------------------------------------- #
# Dynamic skill tools (one per registered, agent-authored skill)
# --------------------------------------------------------------------------- #
def _make_skill_tool(skill_name: str):
    def run_skill(ctx: RunContext[AgentDeps]) -> dict[str, Any]:
        deps = ctx.deps
        spec = deps.memory.get_capability(skill_name)
        if spec is None or not spec.recipe:
            raise ModelRetry(f"Skill `{skill_name}` is not available.")
        deps.op_ctx.emit(
            {
                "type": "reuse",
                "capability": skill_name,
                "ops": len(spec.recipe),
                "text": (
                    "I already know how to do this — reusing a skill I taught myself earlier "
                    f"({len(spec.recipe)} steps), no rebuilding needed."
                ),
            }
        )
        before = deps.op_ctx.notion.call_count
        try:
            execute_recipe(spec.recipe, deps.op_ctx)
        except Exception:
            deps.memory.record_capability_use(skill_name, False, deps.op_ctx.notion.last_latency_ms)
            raise
        deps.memory.record_capability_use(skill_name, True, deps.op_ctx.notion.last_latency_ms)
        deps.report.reused_capabilities.append(skill_name)
        deps.report.decisions.append(
            f"Reused self-authored skill `{skill_name}` from memory ({len(spec.recipe)} ops); "
            "no rebuilding needed."
        )
        deps.classify(skill_name)
        return {
            "status": "ran",
            "skill": skill_name,
            "ops": len(spec.recipe),
            "api_calls": deps.op_ctx.notion.call_count - before,
        }

    return run_skill


def build_skill_toolset(memory: MemoryStore) -> FunctionToolset:
    """Expose every registered, agent-authored skill as a `skill__<name>` tool.

    Rebuilt each run from memory, so a skill created in one run is callable in the next.
    """
    toolset: FunctionToolset = FunctionToolset()
    for cap in memory.list_capabilities():
        if not cap.get("synthesized"):
            continue
        name = cap["name"]
        toolset.add_function(
            _make_skill_tool(name),
            takes_ctx=True,
            name=f"skill__{name}",
            description=f"Reusable skill: {cap.get('description') or name}. "
            f"Runs a saved {len(cap.get('recipe') or [])}-op recipe.",
        )
    return toolset


# --------------------------------------------------------------------------- #
# System prompt
# --------------------------------------------------------------------------- #
def build_system_prompt() -> str:
    catalog_lines = [
        f"  - {op['op']}({', '.join(op['params']) or 'no params'})"
        f"{' [required: ' + ', '.join(op['required_params']) + ']' if op['required_params'] else ''}"
        f" — {op['description']}"
        for op in catalog_for_prompt()
    ]
    return "\n".join(
        [
            "You are the Watermelon Notion agent. You operate a Notion 'Engineering Tasks' "
            "workspace by calling tools, observing results, and continuing until the user's "
            "request is done. Be autonomous: decide which tools to call and in what order.",
            "",
            "Guidance:",
            "- For greetings, small talk, or general questions, just reply conversationally "
            "(no tools).",
            "- Prefer an existing `skill__<name>` tool when one already matches the request.",
            "- When you complete a repeatable MULTI-STEP Notion workflow that has no matching "
            "skill, call `create_skill` to save the exact op sequence so future runs reuse it "
            "in one call.",
            "- After finishing, reply with a short natural-language summary of what you did.",
            "",
            f"query filters: {', '.join(ALLOWED_FILTERS)}.",
            "",
            "Primitive ops available to `create_skill` recipes (use ONLY these):",
            *catalog_lines,
            "",
            "Recipe rules: start with load_sandbox then ensure_schema; each op's inputs must be "
            "produced by an earlier op; end create/report recipes with validate_created.",
        ]
    )


# --------------------------------------------------------------------------- #
# Offline heuristic driver (FunctionModel) — no network, drives the same loop
# --------------------------------------------------------------------------- #
def _title_case_area(text: str) -> str:
    low = text.lower()
    if "mobile" in low:
        return "Mobile"
    if "login" in low or "auth" in low:
        return "Auth"
    if "backend" in low or "api" in low:
        return "Backend"
    if "frontend" in low or "ui" in low:
        return "Frontend"
    if "data" in low:
        return "Data"
    return "General"


def _priority(text: str) -> str:
    low = text.lower()
    if "high" in low or "urgent" in low or "critical" in low:
        return "High"
    if "low" in low:
        return "Low"
    return "Medium"


def _task_name(text: str) -> str:
    cleaned = re.sub(r"^(create|add)\s+(a|an)?\s*", "", text.strip(), flags=re.I)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(". ")
    if not cleaned:
        return "Engineering task from agent instruction"
    return cleaned[:1].upper() + cleaned[1:120]


def _task_fields(instruction: str) -> dict[str, Any]:
    return {
        "name": _task_name(instruction),
        "priority": _priority(instruction),
        "area": _title_case_area(instruction),
        "status": "Open",
        "summary": instruction.strip(),
        "agent_notes": "Created by the agent after classifying the request as an engineering task.",
    }


def _instruction_text(messages) -> str:
    for message in messages:
        for part in getattr(message, "parts", []):
            if isinstance(part, UserPromptPart):
                content = part.content
                return content if isinstance(content, str) else " ".join(map(str, content))
    return ""


def _returned_tools(messages) -> set[str]:
    return {
        part.tool_name
        for message in messages
        for part in getattr(message, "parts", [])
        if isinstance(part, ToolReturnPart)
    }


def _plan_steps(instruction: str) -> tuple[str, list[tuple[str, dict[str, Any]]]]:
    low = instruction.lower()
    if "stale" in low and ("low" in low or "backlog" in low):
        days = 14
        match = re.search(r"older than\s+(\d+)\s+days", low)
        if match:
            days = int(match.group(1))
        return "stale_backlog_review", [
            ("get_task_schema", {}),
            ("query_tasks", {"filter": "low_priority_active"}),
            ("filter_stale_tasks", {"older_than_days": days}),
            (
                "bulk_update_tasks",
                {
                    "target_status": "Backlog Review",
                    "note": "Marked stale by agent: low priority and older than the threshold.",
                },
            ),
        ]
    if "triage" in low or "unowned" in low or "without an owner" in low or "unassigned" in low:
        return "triage_report", [
            ("get_task_schema", {}),
            ("query_tasks", {"filter": "unowned_open"}),
            ("group_tasks", {"by": ["priority", "area"]}),
            ("write_triage_report", {"report_title": "Weekly Engineering Triage Report"}),
        ]
    if any(t in low for t in ["create", "add"]) and any(
        t in low for t in ["task", "bug", "issue"]
    ):
        return "create_task", [("create_task", _task_fields(instruction))]
    return "chat", []


def _final_text(task_class: str, instruction: str) -> str:
    if task_class == "create_task":
        return "Done — I created the engineering task in Notion."
    if task_class == "triage_report":
        return "Done — I queried the unowned open tasks, grouped them, and wrote the triage report."
    if task_class == "stale_backlog_review":
        return "Done — I moved the stale low-priority tasks to Backlog Review with an agent note."
    return (
        "Hey! I'm the Watermelon Notion agent. I can create engineering tasks, build a triage "
        "report of unowned open work, or clean up stale low-priority tasks — just tell me what "
        "you need."
    )


def heuristic_policy(messages, info: AgentInfo) -> ModelResponse:
    """Offline stand-in for DeepSeek: classifies the instruction and drives the base
    tools one call at a time, then returns a natural-language summary. Used with
    FunctionModel when no DEEPSEEK_API_KEY is set."""
    instruction = _instruction_text(messages)
    task_class, steps = _plan_steps(instruction)
    available = {tool.name for tool in info.function_tools}
    returned = _returned_tools(messages)
    for tool_name, args in steps:
        if tool_name in available and tool_name not in returned:
            return ModelResponse(parts=[ToolCallPart(tool_name, args)])
    return ModelResponse(parts=[TextPart(_final_text(task_class, instruction))])
