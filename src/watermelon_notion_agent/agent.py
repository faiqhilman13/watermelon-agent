from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from collections.abc import Callable

from . import payloads
from .capabilities import CapabilityRegistry, CapabilitySynthesisError
from .llm import LLMProvider
from .memory import MemoryStore
from .models import ExecutionReport, GoalType, PlanStep, StepReport, StepStatus
from .notion import NotionClient, extract_initial_data_source_id
from .planner import Planner
from .recipes import OpContext, execute_recipe
from .synthesis import HeuristicSynthesizer, SynthesisRequest, Synthesizer

EventSink = Callable[[dict[str, Any]], None]

# Plain-English names for each goal, used in the chat stream.
_GOAL_FRIENDLY: dict[GoalType, str] = {
    GoalType.CREATE_TASK: "create a task",
    GoalType.TRIAGE_REPORT: "build a triage report",
    GoalType.STALE_BACKLOG_REVIEW: "clean up stale tasks",
    GoalType.GENERIC: "help with that",
}

_CHAT_SYSTEM = (
    "You are the Watermelon Notion agent, chatting inside a demo console. Reply "
    "naturally and conversationally, like a normal chat assistant -- greetings, small "
    "talk, and general questions all deserve a real reply, not a refusal. "
    "You also have three real Notion capabilities: creating an engineering task, "
    "building a weekly triage report of unowned open tasks, and finding stale "
    "low-priority tasks to move to Backlog Review. If the user's request sounds like "
    "one of those three, briefly say so and ask them to phrase it as an instruction "
    "(e.g. \"create a task for ...\"). Keep replies short -- a few sentences at most."
)


def _friendly_goal(goal_type: GoalType, confidence: float) -> str:
    label = _GOAL_FRIENDLY.get(goal_type, goal_type.value.replace("_", " "))
    suffix = f" (I'm {round(confidence * 100)}% sure.)" if confidence else ""
    return f"Got it — you want me to {label}.{suffix}"


class NotionAgent:
    def __init__(
        self,
        *,
        memory: MemoryStore,
        notion: NotionClient,
        reports_dir: Path,
        synthesizer: Synthesizer | None = None,
        planner_llm: LLMProvider | None = None,
        synthesis_max_attempts: int = 3,
    ) -> None:
        self.memory = memory
        self.notion = notion
        self.reports_dir = reports_dir
        self.planner = Planner(memory, planner_llm)
        self.capabilities = CapabilityRegistry(
            memory,
            synthesizer or HeuristicSynthesizer(),
            max_attempts=synthesis_max_attempts,
        )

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
    # Instruction execution
    # ------------------------------------------------------------------ #
    def run(self, instruction: str, on_event: EventSink | None = None) -> ExecutionReport:
        def emit(payload: dict[str, Any]) -> None:
            if on_event is None:
                return
            try:
                on_event(payload)
            except Exception:  # noqa: BLE001 - streaming must never break a run
                pass

        emit({"type": "start", "text": "Got it — working on it…"})
        plan = self.planner.plan(instruction)
        report = ExecutionReport(instruction=instruction, goal_type=plan.goal.goal_type)
        report.decisions.append(
            f"Classified instruction as {plan.goal.goal_type.value} "
            f"with {plan.planner_source} planner "
            f"(confidence {plan.goal.confidence:.2f}): {plan.goal.rationale}"
        )
        emit(
            {
                "type": "plan",
                "goal_type": plan.goal.goal_type.value,
                "confidence": plan.goal.confidence,
                "text": _friendly_goal(plan.goal.goal_type, plan.goal.confidence),
            }
        )
        if plan.planner_error:
            report.decisions.append(
                f"LLM planner failed and the agent fell back to heuristic planning: "
                f"{plan.planner_error}"
            )
        if plan.uses_memory:
            report.decisions.append("Learned Notion task schema is already in memory.")

        step = plan.steps[0]

        if step.capability == "agent.explain_unsupported":
            self._handle_generic(report, step, instruction, emit)
        else:
            spec = self._resolve_capability(step, plan.goal.fields, report, emit)
            if spec is not None:
                self._execute_capability(spec.recipe, plan.goal.fields, report, emit)

        report.finish()
        self._persist_learning(report)
        self.memory.store_report(report)
        self._write_report_files(report)
        emit({"type": "done", "run_id": report.run_id})
        return report

    def _resolve_capability(
        self,
        step: PlanStep,
        fields: dict[str, Any],
        report: ExecutionReport,
        emit: EventSink,
    ):
        existing = self.memory.get_capability(step.capability)
        if existing is not None and existing.synthesized and existing.recipe:
            report.reused_capabilities.append(existing.name)
            report.decisions.append(
                f"Reused capability `{existing.name}` from memory "
                f"({len(existing.recipe)} ops); no synthesis needed."
            )
            emit(
                {
                    "type": "reuse",
                    "capability": existing.name,
                    "ops": len(existing.recipe),
                    "text": (
                        "I already know how to do this — reusing a skill I taught myself "
                        f"earlier ({len(existing.recipe)} steps), no rebuilding needed."
                    ),
                }
            )
            return existing

        learned_schema = self.memory.get_constraint("notion", "engineering_task_schema") or {}
        request = SynthesisRequest(
            name=step.capability,
            description=step.description or f"Capability for {report.goal_type.value}",
            goal_type=report.goal_type.value,
            target=step.target or "",
            fields=fields,
            input_schema=step.input_schema,
            schema_properties=list(learned_schema),
        )
        report.decisions.append(
            f"No capability `{step.capability}` in memory; synthesizing one from primitives."
        )
        emit(
            {
                "type": "synthesize",
                "capability": step.capability,
                "text": "I don't have a skill for this yet — building one from scratch…",
            }
        )
        try:
            spec, attempts = self.capabilities.synthesize(request, run_id=report.run_id)
        except CapabilitySynthesisError as exc:
            emit(
                {
                    "type": "synthesis_failed",
                    "text": "I tried building a skill for this but couldn't get it working safely.",
                }
            )
            self._report_synthesis_failure(report, step, str(exc))
            return None
        report.synthesized_capabilities.append(spec.name)
        report.synthesis_attempts += attempts
        report.planner_retries += 1
        report.memory_updates.append(
            f"Synthesized and registered capability `{spec.name}` "
            f"({len(spec.recipe)} ops, {attempts} attempt(s))."
        )
        emit(
            {
                "type": "synthesized",
                "capability": spec.name,
                "ops": len(spec.recipe),
                "attempts": attempts,
                "text": (
                    f"Built a new skill ({len(spec.recipe)} steps) and saved it — "
                    "next time I'll just reuse it."
                ),
            }
        )
        return spec

    def _execute_capability(
        self,
        recipe: list[dict[str, Any]],
        fields: dict[str, Any],
        report: ExecutionReport,
        emit: EventSink | None = None,
    ) -> None:
        ctx = OpContext(
            notion=self.notion, memory=self.memory, report=report, inputs=fields, on_event=emit
        )
        capability = report.synthesized_capabilities[-1:] or report.reused_capabilities[-1:]
        name = capability[0] if capability else "capability"
        try:
            execute_recipe(recipe, ctx)
            self.memory.record_capability_use(name, True, self.notion.last_latency_ms)
        except Exception:
            # The failing op already appended a structured failed step in the report.
            self.memory.record_capability_use(name, False, self.notion.last_latency_ms)

    def _handle_generic(
        self,
        report: ExecutionReport,
        step: PlanStep,
        instruction: str,
        emit: EventSink,
    ) -> None:
        # Falls back to the canned unsupported message in heuristic mode or if the chat call fails.
        llm = self.planner.llm
        if llm is not None:
            try:
                reply = llm.complete_chat(instruction, system=_CHAT_SYSTEM).strip()
                if not reply:
                    raise ValueError("LLM returned an empty chat reply")
            except Exception as exc:  # noqa: BLE001 - fall back to the canned reply
                report.decisions.append(
                    f"Chat reply failed; falling back to the canned unsupported message: {exc}"
                )
            else:
                report.steps.append(
                    StepReport(
                        index=1,
                        name="Reply conversationally",
                        capability=step.capability,
                        status=StepStatus.SUCCESS,
                        inputs=step.inputs,
                        output={"summary": reply, "reply": reply},
                        ended_at=datetime.now(timezone.utc),
                    )
                )
                report.decisions.append(
                    "Instruction didn't match a Notion workflow; replied conversationally instead."
                )
                emit({"type": "chat", "text": reply})
                return

        emit({"type": "unsupported", "text": "I'm not sure how to do that one yet."})
        self._report_unsupported(report, step)

    def _report_unsupported(self, report: ExecutionReport, step: PlanStep) -> None:
        report.steps.append(
            StepReport(
                index=1,
                name="Explain unsupported instruction",
                capability=step.capability,
                status=StepStatus.SUCCESS,
                inputs=step.inputs,
                output={
                    "summary": (
                        "I don't have a workflow for that yet. I can create a task, "
                        "build a triage report, or clean up stale tasks — try asking for "
                        "one of those."
                    )
                },
                ended_at=datetime.now(timezone.utc),
            )
        )
        report.decisions.append(
            "Returned a clear unsupported-instruction result rather than a half-complete action."
        )

    def _report_synthesis_failure(
        self, report: ExecutionReport, step: PlanStep, error: str
    ) -> None:
        report.validation_failures += 1
        report.steps.append(
            StepReport(
                index=1,
                name=f"Synthesize capability `{step.capability}`",
                capability=step.capability,
                status=StepStatus.FAILED,
                inputs=step.inputs,
                error=error,
                recovery_action=(
                    "Reported the synthesis failure and the attempted recipes instead of "
                    "executing a broken capability."
                ),
                ended_at=datetime.now(timezone.utc),
            )
        )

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
        if report.goal_type in {
            GoalType.TRIAGE_REPORT,
            GoalType.CREATE_TASK,
            GoalType.STALE_BACKLOG_REVIEW,
        }:
            key = report.goal_type.value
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
