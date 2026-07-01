"""Executable capability recipes.

A capability is a *recipe*: an ordered list of primitive operations drawn from
``OP_CATALOG``. The same interpreter (``execute_recipe``) runs every capability,
whether it was synthesized by the LLM or composed by the heuristic fallback.
Nothing about a domain capability (triage, bulk update, ...) is hard-coded in the
agent — the agent only knows how to run a recipe of primitives.

``validate_recipe`` is the "test" half of capability synthesis: it statically
checks structure/dependencies and then dry-runs the recipe (no network, no side
effects) to prove it actually produces the requested target before it is
registered into capability memory.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from . import payloads
from .models import ExecutionReport, StepReport, StepStatus


class RecipeError(RuntimeError):
    """Raised when a recipe is structurally invalid or fails its dry-run."""


# --------------------------------------------------------------------------- #
# Op catalog metadata (also fed to the LLM so it can only compose known ops)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class OpSpec:
    name: str
    description: str
    params: tuple[str, ...] = ()
    required_params: tuple[str, ...] = ()
    consumes: tuple[str, ...] = ()
    produces: tuple[str, ...] = ()


OP_CATALOG: dict[str, OpSpec] = {
    "load_sandbox": OpSpec(
        name="load_sandbox",
        description="Load the bootstrapped Notion sandbox ids into context.",
        produces=("sandbox",),
    ),
    "ensure_schema": OpSpec(
        name="ensure_schema",
        description=(
            "Make the Engineering Tasks data-source schema available. Fetches it "
            "from Notion only if it has not been learned yet; otherwise reuses the "
            "schema from memory and makes zero API calls."
        ),
        consumes=("sandbox",),
        produces=("schema",),
    ),
    "query_tasks": OpSpec(
        name="query_tasks",
        description="Query task pages from the data source using a named filter.",
        params=("filter",),
        required_params=("filter",),
        consumes=("sandbox",),
        produces=("pages",),
    ),
    "normalize_tasks": OpSpec(
        name="normalize_tasks",
        description="Convert raw Notion pages into normalized task dicts.",
        consumes=("pages",),
        produces=("tasks",),
    ),
    "filter_age": OpSpec(
        name="filter_age",
        description="Keep only tasks created more than `older_than_days` days ago.",
        params=("older_than_days",),
        consumes=("tasks",),
        produces=("tasks",),
    ),
    "group_tasks": OpSpec(
        name="group_tasks",
        description="Group tasks by one or two fields, e.g. priority then area.",
        params=("by",),
        required_params=("by",),
        consumes=("tasks",),
        produces=("grouped",),
    ),
    "create_task": OpSpec(
        name="create_task",
        description="Create one engineering task page from the instruction fields.",
        consumes=("sandbox",),
        produces=("created_page",),
    ),
    "write_report": OpSpec(
        name="write_report",
        description="Write a grouped triage report page under Triage Reports.",
        params=("parent",),
        consumes=("sandbox", "grouped"),
        produces=("report_page",),
    ),
    "update_tasks": OpSpec(
        name="update_tasks",
        description=(
            "Update every task in context (status + agent note). Collects per-page "
            "failures and raises a structured partial-failure error if any fail."
        ),
        params=("set",),
        consumes=("sandbox", "tasks"),
        produces=("update_result",),
    ),
    "validate_created": OpSpec(
        name="validate_created",
        description="Assert that a produced page (created_page/report_page) has an id.",
        params=("key",),
        required_params=("key",),
        consumes=(),
        produces=(),
    ),
}


def catalog_for_prompt() -> list[dict[str, Any]]:
    """Serializable catalog handed to the LLM synthesizer."""
    return [
        {
            "op": spec.name,
            "description": spec.description,
            "params": list(spec.params),
            "required_params": list(spec.required_params),
            "consumes": list(spec.consumes),
            "produces": list(spec.produces),
        }
        for spec in OP_CATALOG.values()
    ]


# --------------------------------------------------------------------------- #
# Normalization helpers
# --------------------------------------------------------------------------- #
def _page_title(page: dict[str, Any]) -> str:
    for value in page.get("properties", {}).values():
        if value.get("type") == "title":
            chunks = value.get("title") or []
            return "".join(
                chunk.get("plain_text") or chunk.get("text", {}).get("content", "")
                for chunk in chunks
            )
    return page.get("id", "Untitled")


def _select_name(page: dict[str, Any], prop: str, default: str = "None") -> str:
    value = page.get("properties", {}).get(prop, {})
    selected = value.get("select")
    return selected.get("name", default) if isinstance(selected, dict) else default


def _rich_text_plain(page: dict[str, Any], prop: str) -> str:
    value = page.get("properties", {}).get(prop, {})
    chunks = value.get("rich_text") or []
    return "".join(
        chunk.get("plain_text") or chunk.get("text", {}).get("content", "")
        for chunk in chunks
        if isinstance(chunk, dict)
    )


def normalize_task(page: dict[str, Any]) -> dict[str, Any]:
    status = _select_name(page, "Status", "None")
    agent_notes = _rich_text_plain(page, "Agent Notes")
    return {
        "id": page.get("id"),
        "url": page.get("url"),
        "created_time": page.get("created_time"),
        "title": _page_title(page),
        "priority": _select_name(page, "Priority", "None"),
        "status": status,
        "area": _select_name(page, "Area", "General"),
        "rollback_properties": {
            "Status": payloads.select_property(status if status != "None" else None),
            "Agent Notes": payloads.rich_text_property(agent_notes),
        },
    }


_FILTERS: dict[str, Callable[[], dict[str, Any] | None]] = {
    "unowned_open": payloads.unowned_open_filter,
    "low_priority_active": payloads.low_priority_active_filter,
    "all": lambda: None,
}

ALLOWED_FILTERS: tuple[str, ...] = tuple(_FILTERS)


# --------------------------------------------------------------------------- #
# Execution context
# --------------------------------------------------------------------------- #
class _DryNotion:
    """Stand-in client for dry-run validation. Never makes a request."""

    call_count = 0
    last_latency_ms = 0.0


@dataclass
class OpContext:
    notion: Any
    memory: Any
    report: ExecutionReport
    inputs: dict[str, Any] = field(default_factory=dict)
    scratch: dict[str, Any] = field(default_factory=dict)
    dry_run: bool = False
    on_event: Callable[[dict[str, Any]], None] | None = None
    step_counter: int = 0

    def next_index(self) -> int:
        """Monotonic StepReport index shared across all ops in a run (direct
        tool calls and skill recipes alike)."""
        self.step_counter += 1
        return self.step_counter

    def emit(self, payload: dict[str, Any]) -> None:
        """Push a live progress event to a listener (e.g. the chat UI stream)."""
        if self.on_event is None:
            return
        try:
            self.on_event(payload)
        except Exception:  # noqa: BLE001 - progress streaming must never break execution
            pass

    def sandbox(self) -> dict[str, Any]:
        sandbox = self.scratch.get("sandbox")
        if not sandbox:
            raise RecipeError("Recipe used a sandbox value before `load_sandbox` ran")
        return sandbox


OpHandler = Callable[[OpContext, dict[str, Any]], dict[str, Any]]


# --------------------------------------------------------------------------- #
# Op handlers
# --------------------------------------------------------------------------- #
def _op_load_sandbox(ctx: OpContext, op: dict[str, Any]) -> dict[str, Any]:
    if ctx.dry_run:
        ctx.scratch["sandbox"] = {
            "engineering_tasks_data_source_id": "dry",
            "triage_reports_page_id": "dry",
        }
        return {"summary": "Loaded sandbox (dry-run)"}
    sandbox = ctx.memory.get_setting("sandbox")
    if not sandbox:
        raise RecipeError("Sandbox is not bootstrapped. Run `notion-agent bootstrap` first.")
    ctx.scratch["sandbox"] = sandbox
    return {"summary": "Loaded sandbox configuration"}


def _op_ensure_schema(ctx: OpContext, op: dict[str, Any]) -> dict[str, Any]:
    if ctx.dry_run:
        ctx.scratch["schema"] = {}
        return {"summary": "Schema available (dry-run)"}
    learned = ctx.memory.get_constraint("notion", "engineering_task_schema")
    if learned:
        ctx.scratch["schema"] = learned
        ctx.report.decisions.append(
            "Reused learned data-source schema from memory; skipped fetch (0 API calls)."
        )
        return {"summary": "Reused learned schema (0 API calls)", "reused": True}
    data_source_id = ctx.sandbox()["engineering_tasks_data_source_id"]
    data_source = ctx.notion.retrieve_data_source(data_source_id)
    properties = data_source.get("properties", {})
    ctx.memory.learn_constraint("notion", "engineering_task_schema", properties, ctx.report.run_id)
    ctx.scratch["schema"] = properties
    ctx.report.memory_updates.append(
        f"Learned Engineering Tasks data-source schema ({len(properties)} properties)."
    )
    return {"summary": f"Discovered {len(properties)} properties", "reused": False}


def _op_query_tasks(ctx: OpContext, op: dict[str, Any]) -> dict[str, Any]:
    filter_name = op.get("filter", "all")
    if filter_name not in _FILTERS:
        raise RecipeError(f"Unknown query filter '{filter_name}'")
    if ctx.dry_run:
        ctx.scratch["pages"] = []
        return {"summary": "Queried 0 page(s) (dry-run)"}
    filter_payload = _FILTERS[filter_name]()
    sorts = (
        [{"property": "Priority", "direction": "ascending"}]
        if filter_name == "unowned_open"
        else None
    )
    response = ctx.notion.query_data_source(
        ctx.sandbox()["engineering_tasks_data_source_id"],
        filter=filter_payload,
        sorts=sorts,
    )
    pages = response.get("results", [])
    ctx.scratch["pages"] = pages
    return {"summary": f"Queried {len(pages)} page(s) with filter `{filter_name}`"}


def _op_normalize_tasks(ctx: OpContext, op: dict[str, Any]) -> dict[str, Any]:
    pages = ctx.scratch.get("pages", [])
    tasks = [normalize_task(page) for page in pages]
    ctx.scratch["tasks"] = tasks
    return {"summary": f"Normalized {len(tasks)} task(s)", "tasks": tasks}


def _op_filter_age(ctx: OpContext, op: dict[str, Any]) -> dict[str, Any]:
    days_old = int(op.get("older_than_days") or ctx.inputs.get("days_old") or 14)
    tasks = ctx.scratch.get("tasks", [])
    if ctx.dry_run:
        return {"summary": f"Age filter ready ({days_old}d, dry-run)"}
    cutoff = datetime.now(timezone.utc) - timedelta(days=days_old)
    stale = []
    for task in tasks:
        created_time = task.get("created_time")
        if not created_time:
            continue
        created = datetime.fromisoformat(created_time.replace("Z", "+00:00"))
        if created < cutoff:
            stale.append(task)
    ctx.scratch["tasks"] = stale
    return {"summary": f"{len(stale)} of {len(tasks)} task(s) older than {days_old} days"}


def _op_group_tasks(ctx: OpContext, op: dict[str, Any]) -> dict[str, Any]:
    keys = op.get("by") or ["priority"]
    if isinstance(keys, str):
        keys = [keys]
    tasks = ctx.scratch.get("tasks", [])
    primary = keys[0]
    secondary = keys[1] if len(keys) > 1 else None
    grouped: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for task in tasks:
        outer = str(task.get(primary, "None"))
        inner = str(task.get(secondary, "All")) if secondary else "All"
        grouped[outer][inner].append(task)
    grouped_dict = {outer: dict(inner) for outer, inner in grouped.items()}
    ctx.scratch["grouped"] = grouped_dict
    return {"summary": f"Grouped tasks by {', '.join(keys)}", "groups": len(grouped_dict)}


def _op_create_task(ctx: OpContext, op: dict[str, Any]) -> dict[str, Any]:
    if ctx.dry_run:
        ctx.scratch["created_page"] = {"id": "dry-run", "url": None}
        return {"summary": "Would create task (dry-run)"}
    task = {
        "name": ctx.inputs.get("name") or "Engineering task from agent instruction",
        "status": ctx.inputs.get("status", "Open"),
        "priority": ctx.inputs.get("priority", "Medium"),
        "area": ctx.inputs.get("area", "General"),
        "summary": ctx.inputs.get("summary"),
        "agent_notes": ctx.inputs.get("agent_notes"),
    }
    page = ctx.notion.create_task(ctx.sandbox()["engineering_tasks_data_source_id"], task)
    page_id = page.get("id")
    if not page_id:
        raise RecipeError("Notion create page response did not include a page id")
    ctx.scratch["created_page"] = page
    return {"summary": f"Created task page {page_id}", "id": page_id, "url": page.get("url")}


def _op_write_report(ctx: OpContext, op: dict[str, Any]) -> dict[str, Any]:
    if ctx.dry_run:
        ctx.scratch["report_page"] = {"id": "dry-run", "url": None}
        return {"summary": "Would write report (dry-run)"}
    grouped = ctx.scratch.get("grouped", {})
    title_prefix = ctx.inputs.get("report_title") or "Weekly Engineering Triage Report"
    title = f"{title_prefix} - {datetime.now(timezone.utc).date().isoformat()}"
    page = ctx.notion.create_page_under_page(
        ctx.sandbox()["triage_reports_page_id"],
        title,
        payloads.triage_report_blocks(grouped),
    )
    page_id = page.get("id")
    if not page_id:
        raise RecipeError("Notion report page response did not include a page id")
    ctx.scratch["report_page"] = page
    ctx.report.memory_updates.append("Recorded reusable grouping strategy for triage reports.")
    return {"summary": f"Created triage report {page_id}", "id": page_id, "url": page.get("url")}


def _op_update_tasks(ctx: OpContext, op: dict[str, Any]) -> dict[str, Any]:
    settings = op.get("set") or {}
    target_status = settings.get("status") or ctx.inputs.get("target_status") or "Backlog Review"
    note = ctx.inputs.get("note") or "Marked stale by agent."
    tasks = ctx.scratch.get("tasks", [])
    if ctx.dry_run:
        ctx.scratch["update_result"] = {"updated": [], "failed": []}
        return {"summary": "Bulk update ready (dry-run)"}
    updated: list[str] = []
    failed: list[dict[str, str]] = []
    originals: dict[str, dict[str, Any]] = {}
    for task in tasks:
        originals[task["id"]] = task.get("rollback_properties") or {}
        try:
            ctx.notion.update_page(
                task["id"],
                {
                    "Status": payloads.select_property(target_status),
                    "Agent Notes": payloads.rich_text_property(note),
                },
            )
            updated.append(task["id"])
        except Exception as exc:  # noqa: BLE001 - per-page failure is collected, not swallowed
            failed.append({"id": task["id"], "error": str(exc)})
    ctx.scratch["update_result"] = {"updated": updated, "failed": failed}
    if failed:
        rolled_back: list[str] = []
        rollback_failed: list[dict[str, str]] = []
        for page_id in updated:
            try:
                ctx.notion.update_page(page_id, originals.get(page_id, {}))
                rolled_back.append(page_id)
            except Exception as exc:  # noqa: BLE001 - rollback failures must be surfaced
                rollback_failed.append({"id": page_id, "error": str(exc)})
        ctx.report.rollback_actions.append(
            {
                "operation": "bulk_update_stale_tasks",
                "reason": "partial_update_failure",
                "updated_before_failure": updated,
                "rolled_back": rolled_back,
                "rollback_failed": rollback_failed,
            }
        )
        import json

        raise RecipeError(
            "Partial bulk update failure: "
            + json.dumps(
                {
                    "updated": updated,
                    "failed": failed,
                    "rolled_back": rolled_back,
                    "rollback_failed": rollback_failed,
                },
                sort_keys=True,
            )
        )
    return {"summary": f"Updated {len(updated)} task(s) to {target_status}", "updated": updated}


def _op_validate_created(ctx: OpContext, op: dict[str, Any]) -> dict[str, Any]:
    key = op.get("key")
    if not key:
        raise RecipeError("validate_created requires a `key` param")
    obj = ctx.scratch.get(key)
    if not isinstance(obj, dict) or not obj.get("id"):
        raise RecipeError(f"Validation failed: `{key}` was not produced with an id")
    return {"summary": f"Validated `{key}` -> {obj['id']}"}


OP_HANDLERS: dict[str, OpHandler] = {
    "load_sandbox": _op_load_sandbox,
    "ensure_schema": _op_ensure_schema,
    "query_tasks": _op_query_tasks,
    "normalize_tasks": _op_normalize_tasks,
    "filter_age": _op_filter_age,
    "group_tasks": _op_group_tasks,
    "create_task": _op_create_task,
    "write_report": _op_write_report,
    "update_tasks": _op_update_tasks,
    "validate_created": _op_validate_created,
}


# --------------------------------------------------------------------------- #
# Static validation + dry-run "test"
# --------------------------------------------------------------------------- #
def _static_validate(recipe: list[dict[str, Any]]) -> None:
    if not recipe:
        raise RecipeError("Recipe must contain at least one operation")
    produced: set[str] = set()
    for index, op in enumerate(recipe, start=1):
        if not isinstance(op, dict) or "op" not in op:
            raise RecipeError(f"Recipe step {index} is missing an `op` field: {op!r}")
        name = op["op"]
        spec = OP_CATALOG.get(name)
        if spec is None:
            raise RecipeError(
                f"Recipe step {index} uses unknown op `{name}`. "
                f"Allowed ops: {', '.join(sorted(OP_CATALOG))}"
            )
        for required in spec.required_params:
            if op.get(required) in (None, ""):
                raise RecipeError(
                    f"Op `{name}` (step {index}) is missing required param `{required}`"
                )
        for needed in spec.consumes:
            if needed not in produced:
                raise RecipeError(
                    f"Op `{name}` (step {index}) consumes `{needed}` which no earlier op produces"
                )
        produced.update(spec.produces)


def validate_recipe(recipe: list[dict[str, Any]], *, target: str | None = None) -> None:
    """Test a recipe before registering it: structure, dependencies, and a dry-run.

    The dry-run executes the real op handlers against a stub client (no network,
    no writes) so a malformed recipe fails here instead of in production. Any
    raised ``RecipeError`` is surfaced to the synthesizer's repair loop.
    """
    _static_validate(recipe)
    dry_ctx = OpContext(
        notion=_DryNotion(),
        memory=None,
        report=ExecutionReport(instruction="<dry-run>", goal_type="dry-run"),
        inputs={},
        dry_run=True,
    )
    for op in recipe:
        OP_HANDLERS[op["op"]](dry_ctx, op)
    if target and target not in dry_ctx.scratch:
        raise RecipeError(f"Recipe dry-run did not produce required target `{target}`")


# --------------------------------------------------------------------------- #
# Interpreter
# --------------------------------------------------------------------------- #
def _op_label(op: dict[str, Any]) -> str:
    spec = OP_CATALOG.get(op["op"])
    return spec.description if spec else op["op"]


# Plain-English labels for the chat stream, one per primitive op.
FRIENDLY_OP_LABELS: dict[str, str] = {
    "load_sandbox": "Opening your workspace",
    "ensure_schema": "Checking your task fields",
    "query_tasks": "Searching your tasks",
    "normalize_tasks": "Reading the results",
    "filter_age": "Finding the stale ones",
    "group_tasks": "Grouping by priority and area",
    "create_task": "Creating the task in Notion",
    "write_report": "Writing the report page",
    "update_tasks": "Updating the tasks",
    "validate_created": "Double-checking it saved",
}


def friendly_op(op_name: str) -> str:
    return FRIENDLY_OP_LABELS.get(op_name, op_name.replace("_", " ").capitalize())


def run_one_op(ctx: OpContext, op: dict[str, Any]) -> StepReport:
    """Execute a single primitive op against the shared context, appending one
    StepReport (index drawn from the run-global counter). Raises on failure after
    recording the failed step.

    This is the single execution primitive shared by direct base-tool calls (one
    op at a time, driven by the LLM loop) and by ``execute_recipe`` (a stored
    skill's op sequence), so both paths produce identical StepReports and metrics.
    """
    index = ctx.next_index()
    before_calls = ctx.notion.call_count
    label = friendly_op(op["op"])
    ctx.emit({"type": "step_start", "index": index, "op": op["op"], "text": label})
    step = StepReport(
        index=index,
        name=_op_label(op),
        capability=op["op"],
        status=StepStatus.PENDING,
        inputs={k: v for k, v in op.items() if k != "op"},
    )
    try:
        step.output = OP_HANDLERS[op["op"]](ctx, op)
        step.status = StepStatus.SUCCESS
    except Exception as exc:
        step.status = StepStatus.FAILED
        step.error = str(exc)
        step.recovery_action = (
            "Stopped execution and returned a structured partial-failure report "
            "instead of a half-complete result."
        )
        step.api_calls = ctx.notion.call_count - before_calls
        step.ended_at = datetime.now(timezone.utc)
        ctx.report.steps.append(step)
        ctx.report.validation_failures += 1
        ctx.emit(
            {
                "type": "step_end",
                "index": index,
                "op": op["op"],
                "status": "failed",
                "api_calls": step.api_calls,
                "text": label,
            }
        )
        raise
    step.api_calls = ctx.notion.call_count - before_calls
    step.ended_at = datetime.now(timezone.utc)
    ctx.report.steps.append(step)
    done_text = label
    if op["op"] == "ensure_schema" and isinstance(step.output, dict) and step.output.get("reused"):
        done_text = "Reused what I already learned about your tasks (no extra calls)"
    ctx.emit(
        {
            "type": "step_end",
            "index": index,
            "op": op["op"],
            "status": "success",
            "api_calls": step.api_calls,
            "text": done_text,
        }
    )
    return step


def execute_recipe(recipe: list[dict[str, Any]], ctx: OpContext) -> None:
    """Run a stored skill's recipe, one StepReport per op. Stops on the first
    failure and re-raises so the caller can record a partial-failure report."""
    for op in recipe:
        run_one_op(ctx, op)
