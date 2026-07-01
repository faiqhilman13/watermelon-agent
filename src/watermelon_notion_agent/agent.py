from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel

from . import payloads
from .capabilities import CapabilityRegistry
from .config import Settings
from .llm import build_agent_model
from .memory import MemoryStore
from .models import ExecutionReport, StepReport, StepStatus
from .notion import NotionClient, extract_initial_data_source_id
from .recipes import OpContext
from .tools import (
    BASE_TOOLS,
    AgentDeps,
    build_skill_toolset,
    build_system_prompt,
    heuristic_policy,
)

try:  # bound the loop when a real model is driving it
    from pydantic_ai.usage import UsageLimits
except Exception:  # pragma: no cover - import shape guard
    UsageLimits = None  # type: ignore[assignment]

EventSink = Callable[[dict[str, Any]], None]


class NotionAgent:
    def __init__(
        self,
        *,
        memory: MemoryStore,
        notion: NotionClient,
        reports_dir: Path,
        model: Any | None = None,
        max_steps: int = 12,
    ) -> None:
        self.memory = memory
        self.notion = notion
        self.reports_dir = reports_dir
        self.registry = CapabilityRegistry(memory)
        # A DeepSeek model when a key is configured, else the offline heuristic driver.
        self.model = model or FunctionModel(heuristic_policy)
        self.max_steps = max_steps
        self.system_prompt = build_system_prompt()

    # ------------------------------------------------------------------ #
    # Sandbox bootstrap
    # ------------------------------------------------------------------ #
    def bootstrap(self, parent_page_id: str, *, seed_demo_data: bool = False) -> dict[str, Any]:
        existing = self.memory.get_setting("sandbox")
        if existing:
            return {"status": "already_bootstrapped", "sandbox": existing}

        sandbox = self.notion.create_page_under_page(
            parent_page_id,
            "Watermelon Agent Sandbox",
            [payloads.paragraph("Sandbox for the Watermelon autonomous Notion agent demo.")],
        )
        sandbox_page_id = sandbox["id"]
        database = self.notion.create_database(sandbox_page_id, "Engineering Tasks")
        database_id = database["id"]
        data_source_id = extract_initial_data_source_id(database)
        if not data_source_id:
            refreshed = self.notion.retrieve_database(database_id)
            data_source_id = extract_initial_data_source_id(refreshed)
        if not data_source_id:
            raise RuntimeError(
                "Notion did not return a data source id for the created Engineering Tasks database"
            )

        reports_page = self.notion.create_page_under_page(
            sandbox_page_id,
            "Triage Reports",
            [payloads.paragraph("Agent-generated triage reports are written here.")],
        )
        scratchpad_page = self.notion.create_page_under_page(
            sandbox_page_id,
            "Agent Scratchpad",
            [payloads.paragraph("Transparent demo notes and intermediate artifacts.")],
        )
        sandbox_config = {
            "sandbox_page_id": sandbox_page_id,
            "engineering_tasks_database_id": database_id,
            "engineering_tasks_data_source_id": data_source_id,
            "triage_reports_page_id": reports_page["id"],
            "scratchpad_page_id": scratchpad_page["id"],
        }
        self.memory.set_setting("sandbox", sandbox_config)

        seeded: list[str] = []
        if seed_demo_data:
            seeded = self._seed_demo_tasks(data_source_id)
        return {"status": "created", "sandbox": sandbox_config, "seeded_tasks": seeded}

    # ------------------------------------------------------------------ #
    # Instruction execution — the PydanticAI tool loop
    # ------------------------------------------------------------------ #
    def run(self, instruction: str, on_event: EventSink | None = None) -> ExecutionReport:
        def emit(payload: dict[str, Any]) -> None:
            if on_event is None:
                return
            try:
                on_event(payload)
            except Exception:  # noqa: BLE001 - streaming must never break a run
                pass

        report = ExecutionReport(instruction=instruction)
        op_ctx = OpContext(
            notion=self.notion, memory=self.memory, report=report, inputs={}, on_event=emit
        )
        deps = AgentDeps(
            op_ctx=op_ctx,
            memory=self.memory,
            registry=self.registry,
            report=report,
            run_id=report.run_id,
        )
        agent = Agent(
            self.model,
            deps_type=AgentDeps,
            system_prompt=self.system_prompt,
            tools=BASE_TOOLS,
            toolsets=[build_skill_toolset(self.memory)],
            retries=3,
        )

        emit({"type": "start", "text": "Got it — working on it…"})
        reply = ""
        run_kwargs: dict[str, Any] = {"deps": deps}
        if UsageLimits is not None:
            run_kwargs["usage_limits"] = UsageLimits(request_limit=self.max_steps)
        try:
            # Tools share one OpContext (scratch data flows between calls), so tool
            # calls MUST run one at a time in order. Force sequential execution even
            # when the model emits parallel tool calls.
            with Agent.parallel_tool_call_execution_mode("sequential"):
                result = agent.run_sync(instruction, **run_kwargs)
            reply = (result.output or "").strip()
        except Exception as exc:  # noqa: BLE001 - a tool/loop failure becomes a structured report
            reply = self._record_loop_failure(report, op_ctx, exc)

        report.goal_type = deps.task_class or "chat"
        report.metrics["reply"] = reply
        if not report.steps:
            # Pure conversational turn: record it so the run has a success step + reply.
            report.steps.append(
                StepReport(
                    index=op_ctx.next_index(),
                    name="Reply conversationally",
                    capability="agent.chat",
                    status=StepStatus.SUCCESS,
                    inputs={"instruction": instruction},
                    output={"summary": reply, "reply": reply},
                    ended_at=datetime.now(timezone.utc),
                )
            )
        if reply:
            emit({"type": "chat", "text": reply})

        report.finish()
        self._persist_learning(report)
        self.memory.store_report(report)
        self._write_report_files(report)
        emit({"type": "done", "run_id": report.run_id})
        return report

    def _record_loop_failure(
        self, report: ExecutionReport, op_ctx: OpContext, exc: Exception
    ) -> str:
        """Turn an exception from the tool loop into a structured failure.

        Op-level failures already appended a failed StepReport (with rollback, if
        any) before raising, so we only add a step when nothing was recorded."""
        if not any(step.status == StepStatus.FAILED for step in report.steps):
            report.steps.append(
                StepReport(
                    index=op_ctx.next_index(),
                    name="Agent loop error",
                    capability="agent.loop",
                    status=StepStatus.FAILED,
                    error=str(exc),
                    recovery_action="Stopped and returned a structured failure report.",
                    ended_at=datetime.now(timezone.utc),
                )
            )
        report.decisions.append(f"The tool loop stopped on an error: {exc}")
        return "I hit a problem partway through and stopped safely with the work recorded."

    # ------------------------------------------------------------------ #
    # Demo seed + learning persistence + report files
    # ------------------------------------------------------------------ #
    def _seed_demo_tasks(self, data_source_id: str) -> list[str]:
        tasks = [
            {
                "name": "Investigate intermittent auth timeout",
                "status": "Open",
                "priority": "High",
                "area": "Auth",
                "summary": "Demo seed task with no owner.",
            },
            {
                "name": "Clean up old dashboard copy",
                "status": "Open",
                "priority": "Low",
                "area": "Frontend",
                "summary": "Demo seed task used for stale-task updates.",
            },
            {
                "name": "Review mobile crash logs",
                "status": "In Progress",
                "priority": "Medium",
                "area": "Mobile",
                "summary": "Demo seed task with no owner.",
            },
        ]
        ids = []
        for task in tasks:
            created = self.notion.create_task(data_source_id, task)
            ids.append(created["id"])
        return ids

    def _persist_learning(self, report: ExecutionReport) -> None:
        key = report.goal_type
        if key in {"chat", "general", "dry-run"}:
            return
        previous = self.memory.get_constraint("agent.strategy", key, {}) or {}
        run_count = int(previous.get("run_count") or 0) + 1
        best_api_calls = min(
            int(previous.get("best_api_calls", report.api_calls) or report.api_calls),
            report.api_calls,
        )
        best_duration_ms = min(
            float(previous.get("best_duration_ms", report.duration_ms) or report.duration_ms),
            report.duration_ms,
        )
        self.memory.learn_constraint(
            "agent.strategy",
            key,
            {
                "run_count": run_count,
                "last_api_calls": report.api_calls,
                "last_duration_ms": report.duration_ms,
                "last_synthesis_attempts": report.synthesis_attempts,
                "best_api_calls": best_api_calls,
                "best_duration_ms": best_duration_ms,
                "best_synthesis_attempts": min(
                    int(
                        previous.get("best_synthesis_attempts", report.synthesis_attempts)
                        or report.synthesis_attempts
                    ),
                    report.synthesis_attempts,
                ),
                "preferred_capabilities": [
                    step.capability
                    for step in report.steps
                    if step.status == StepStatus.SUCCESS
                ],
            },
            report.run_id,
        )

    def _write_report_files(self, report: ExecutionReport) -> None:
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        base = self.reports_dir / report.run_id
        base.with_suffix(".json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
        base.with_suffix(".md").write_text(report.to_markdown(), encoding="utf-8")


def build_agent(settings: Settings, memory: MemoryStore) -> NotionAgent:
    """Wire up a ready-to-run agent from settings and an open memory store.

    Shared by the CLI and the web server. The model is DeepSeek when
    ``DEEPSEEK_API_KEY`` is set, otherwise the offline heuristic driver.
    """
    settings.require_notion()
    notion = NotionClient(
        settings.notion_token or "",
        notion_version=settings.notion_version,
        base_url=settings.notion_api_base,
    )
    return NotionAgent(
        memory=memory,
        notion=notion,
        reports_dir=settings.reports_dir,
        model=build_agent_model(settings),
        max_steps=settings.agent_max_steps,
    )
