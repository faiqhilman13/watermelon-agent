from __future__ import annotations

import json
import re

from .llm import LLMProvider
from .memory import MemoryStore
from .models import AgentGoal, AgentPlan, GoalType, PlanStep


# Each goal type maps to exactly one domain capability. The planner does not know
# *how* the capability works -- that recipe is synthesized at runtime. It only
# names the capability, the inputs, and the target output the recipe must produce.
CAPABILITY_BY_GOAL: dict[GoalType, dict[str, str]] = {
    GoalType.CREATE_TASK: {
        "name": "create_engineering_task",
        "description": "Create one engineering task page from the instruction fields.",
        "target": "created_page",
    },
    GoalType.TRIAGE_REPORT: {
        "name": "weekly_triage_report",
        "description": "Query unowned open tasks, group them by priority and area, and write a triage report page.",
        "target": "report_page",
    },
    GoalType.STALE_BACKLOG_REVIEW: {
        "name": "bulk_update_stale_tasks",
        "description": "Find stale low-priority tasks and move them to Backlog Review with an agent note.",
        "target": "update_result",
    },
}


def _title_case_area(text: str) -> str:
    lowered = text.lower()
    if "mobile" in lowered:
        return "Mobile"
    if "login" in lowered or "auth" in lowered:
        return "Auth"
    if "backend" in lowered or "api" in lowered:
        return "Backend"
    if "frontend" in lowered or "ui" in lowered:
        return "Frontend"
    if "data" in lowered:
        return "Data"
    return "General"


def _priority(text: str) -> str:
    lowered = text.lower()
    if "high" in lowered or "urgent" in lowered or "critical" in lowered:
        return "High"
    if "low" in lowered:
        return "Low"
    return "Medium"


def _task_name(text: str) -> str:
    cleaned = re.sub(r"^(create|add)\s+(a|an)?\s*", "", text.strip(), flags=re.I)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(". ")
    if not cleaned:
        return "Engineering task from agent instruction"
    return cleaned[:1].upper() + cleaned[1:120]


class Planner:
    def __init__(self, memory: MemoryStore, llm: LLMProvider | None = None) -> None:
        self.memory = memory
        self.llm = llm

    def plan(self, instruction: str) -> AgentPlan:
        planner_source = "heuristic"
        planner_error = None
        if self.llm:
            try:
                goal = self._classify_with_llm(instruction)
                planner_source = "llm"
            except Exception as exc:  # noqa: BLE001 - fallback is an intentional reliability path
                goal = self._classify(instruction)
                planner_error = str(exc)
        else:
            goal = self._classify(instruction)
        schema_known = bool(self.memory.get_constraint("notion", "engineering_task_schema"))

        if goal.goal_type == GoalType.GENERIC:
            step = PlanStep(
                name="Explain unsupported instruction",
                capability="agent.explain_unsupported",
                inputs={"instruction": instruction},
            )
            return AgentPlan(
                goal=goal,
                steps=[step],
                uses_memory=schema_known,
                planner_source=planner_source,
                planner_error=planner_error,
            )

        meta = CAPABILITY_BY_GOAL[goal.goal_type]
        capability = meta["name"]
        requires_synthesis = self.memory.get_capability(capability) is None
        step = PlanStep(
            name=f"Run capability `{capability}`",
            capability=capability,
            inputs=goal.fields,
            requires_synthesis=requires_synthesis,
            description=meta["description"],
            target=meta["target"],
            input_schema=goal.fields.get("input_schema", {}),
        )
        return AgentPlan(
            goal=goal,
            steps=[step],
            uses_memory=schema_known,
            planner_source=planner_source,
            planner_error=planner_error,
            expected_learning=(
                "Reuse the synthesized recipe and the learned schema on later runs, "
                "dropping synthesis attempts and the schema-fetch API call to zero."
            ),
        )

    def _classify_with_llm(self, instruction: str) -> AgentGoal:
        if not self.llm:
            raise RuntimeError("LLM planner requested without an LLM provider")
        payload = self.llm.complete_json(self._planner_prompt(instruction), system=_PLANNER_SYSTEM)
        if not isinstance(payload, dict):
            raise ValueError("Planner LLM did not return a JSON object")
        try:
            goal_type = GoalType(str(payload.get("goal_type") or "generic"))
        except ValueError as exc:
            raise ValueError(
                f"Unsupported planner goal_type: {payload.get('goal_type')!r}"
            ) from exc
        fields = payload.get("fields")
        if not isinstance(fields, dict):
            fields = {}
        confidence = float(payload.get("confidence") or 0.0)
        rationale = str(payload.get("rationale") or "LLM produced a structured goal.")
        return self._normalize_goal(
            AgentGoal(
                goal_type=goal_type,
                confidence=max(0.0, min(confidence, 1.0)),
                fields=fields,
                rationale=rationale,
            ),
            instruction,
        )

    def _normalize_goal(self, goal: AgentGoal, instruction: str) -> AgentGoal:
        """Fill required fields so downstream recipes stay deterministic."""
        fields = dict(goal.fields)
        if goal.goal_type == GoalType.CREATE_TASK:
            fields.setdefault("intent", "create")
            fields.setdefault("name", _task_name(instruction))
            fields.setdefault("status", "Open")
            fields.setdefault("priority", _priority(instruction))
            fields.setdefault("area", _title_case_area(instruction))
            fields.setdefault("summary", instruction.strip())
            fields.setdefault(
                "agent_notes",
                "Created by the agent after classifying the request as an engineering task.",
            )
        elif goal.goal_type == GoalType.TRIAGE_REPORT:
            fields.setdefault("intent", "triage_report")
            fields.setdefault("filter", "unowned_open")
            fields.setdefault("group_by", ["priority", "area"])
            fields.setdefault("report_title", "Weekly Engineering Triage Report")
        elif goal.goal_type == GoalType.STALE_BACKLOG_REVIEW:
            match = re.search(r"older than\s+(\d+)\s+days", instruction.lower())
            fields.setdefault("intent", "bulk_update")
            fields.setdefault("filter", "low_priority_active")
            fields.setdefault("days_old", int(match.group(1)) if match else 14)
            fields.setdefault("target_status", "Backlog Review")
            fields.setdefault(
                "note",
                "Marked stale by agent: low priority and older than the requested threshold.",
            )
        elif goal.goal_type == GoalType.GENERIC:
            fields.setdefault("instruction", instruction)
        goal.fields = fields
        return goal

    def _planner_prompt(self, instruction: str) -> str:
        return "\n".join(
            [
                "Convert this Notion agent instruction into one supported goal.",
                "",
                f"Instruction: {instruction}",
                "",
                "Supported goal_type values:",
                "- create_task: create one engineering task page.",
                "- triage_report: query unowned/open work, group it, and create a report page.",
                "- stale_backlog_review: find stale low-priority active tasks and move them to Backlog Review.",
                "- generic: unsupported or ambiguous instruction.",
                "",
                "Return JSON only with this shape:",
                json.dumps(
                    {
                        "goal_type": "create_task",
                        "confidence": 0.9,
                        "fields": {
                            "intent": "create",
                            "name": "Short task title",
                            "status": "Open",
                            "priority": "High|Medium|Low",
                            "area": "Auth|Mobile|Backend|Frontend|Data|Ops|General",
                            "summary": "Original request summary",
                            "agent_notes": "Why the agent created it",
                        },
                        "rationale": "Short reason for the classification",
                    }
                ),
                "",
                "For triage_report fields use intent=triage_report, filter=unowned_open, "
                'group_by=["priority","area"], and report_title if provided.',
                "For stale_backlog_review fields use intent=bulk_update, "
                "filter=low_priority_active, days_old, target_status=Backlog Review, and note.",
                "If unsupported, use goal_type=generic with fields.instruction.",
            ]
        )

    def _classify(self, instruction: str) -> AgentGoal:
        lowered = instruction.lower()
        if "stale" in lowered and "low" in lowered and "backlog" in lowered:
            days = 14
            match = re.search(r"older than\s+(\d+)\s+days", lowered)
            if match:
                days = int(match.group(1))
            return AgentGoal(
                goal_type=GoalType.STALE_BACKLOG_REVIEW,
                confidence=0.92,
                fields={
                    "intent": "bulk_update",
                    "filter": "low_priority_active",
                    "days_old": days,
                    "target_status": "Backlog Review",
                    "note": "Marked stale by agent: low priority and older than the requested threshold.",
                },
                rationale="Instruction requests a filtered bulk update of stale low-priority tasks.",
            )
        if (
            "unassigned" in lowered or "without an owner" in lowered or "unowned" in lowered
        ) and "triage" in lowered:
            return AgentGoal(
                goal_type=GoalType.TRIAGE_REPORT,
                confidence=0.94,
                fields={
                    "intent": "triage_report",
                    "filter": "unowned_open",
                    "group_by": ["priority", "area"],
                    "report_title": "Weekly Engineering Triage Report",
                },
                rationale="Instruction asks for unowned task grouping and a triage report.",
            )
        if any(token in lowered for token in ["create", "add"]) and any(
            token in lowered for token in ["task", "bug", "issue"]
        ):
            return AgentGoal(
                goal_type=GoalType.CREATE_TASK,
                confidence=0.9,
                fields={
                    "intent": "create",
                    "name": _task_name(instruction),
                    "status": "Open",
                    "priority": _priority(instruction),
                    "area": _title_case_area(instruction),
                    "summary": instruction.strip(),
                    "agent_notes": "Created by the agent after classifying the request as an engineering task.",
                },
                rationale="Instruction asks to create a task-like object.",
            )
        return AgentGoal(
            goal_type=GoalType.GENERIC,
            confidence=0.2,
            fields={"instruction": instruction},
            rationale="No supported demo workflow matched.",
        )


_PLANNER_SYSTEM = (
    "You are a conservative planner for a Notion engineering-task agent. "
    "Classify instructions into the supported goal types and extract fields. "
    "Respond with compact JSON only."
)
