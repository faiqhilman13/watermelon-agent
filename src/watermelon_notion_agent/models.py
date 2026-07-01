from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class StepStatus(StrEnum):
    PENDING = "pending"
    SUCCESS = "success"
    FAILED = "failed"
    SYNTHESIZED = "synthesized"


class CapabilityStatus(StrEnum):
    PRIMITIVE = "primitive"
    ACTIVE = "active"
    FAILED = "failed"


class StepReport(BaseModel):
    index: int
    name: str
    capability: str
    status: StepStatus
    inputs: dict[str, Any] = Field(default_factory=dict)
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    recovery_action: str | None = None
    api_calls: int = 0
    started_at: datetime = Field(default_factory=utc_now)
    ended_at: datetime | None = None


class ExecutionReport(BaseModel):
    run_id: str = Field(default_factory=lambda: str(uuid4()))
    instruction: str
    # Free-form class label for the run (used to group metrics). No longer a fixed
    # enum: the agent sets it from what it actually did -- a base workflow name, a
    # reused skill name, or "chat"/"general".
    goal_type: str = "general"
    success: bool = False
    started_at: datetime = Field(default_factory=utc_now)
    ended_at: datetime | None = None
    duration_ms: float = 0.0
    api_calls: int = 0
    planner_retries: int = 0
    validation_failures: int = 0
    synthesis_attempts: int = 0
    decisions: list[str] = Field(default_factory=list)
    memory_updates: list[str] = Field(default_factory=list)
    synthesized_capabilities: list[str] = Field(default_factory=list)
    reused_capabilities: list[str] = Field(default_factory=list)
    steps: list[StepReport] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    rollback_actions: list[dict[str, Any]] = Field(default_factory=list)

    def finish(self) -> None:
        self.ended_at = utc_now()
        self.duration_ms = (self.ended_at - self.started_at).total_seconds() * 1000
        self.api_calls = sum(step.api_calls for step in self.steps)
        self.success = all(
            step.status in {StepStatus.SUCCESS, StepStatus.SYNTHESIZED} for step in self.steps
        )

    def to_markdown(self) -> str:
        lines = [
            f"# Execution Report `{self.run_id}`",
            "",
            f"- Instruction: {self.instruction}",
            f"- Task class: {self.goal_type}",
            f"- Success: {self.success}",
            f"- API calls: {self.api_calls}",
            f"- Duration ms: {self.duration_ms:.0f}",
            f"- Skills created this run: {self.planner_retries}",
            f"- Synthesis attempts: {self.synthesis_attempts}",
            f"- Validation failures: {self.validation_failures}",
            "",
            "## Decisions",
        ]
        lines.extend(f"- {decision}" for decision in self.decisions or ["No special decisions."])
        lines.append("")
        lines.append("## Steps")
        for step in self.steps:
            lines.extend(
                [
                    f"### {step.index}. {step.name}",
                    f"- Capability: `{step.capability}`",
                    f"- Status: {step.status.value}",
                    f"- API calls: {step.api_calls}",
                ]
            )
            if step.error:
                lines.append(f"- Error: {step.error}")
            if step.recovery_action:
                lines.append(f"- Recovery: {step.recovery_action}")
            if step.output:
                summary = step.output.get("summary") or step.output.get("id") or step.output
                lines.append(f"- Output: `{summary}`")
        lines.append("")
        lines.append("## Memory Updates")
        lines.extend(f"- {update}" for update in self.memory_updates or ["No memory changes."])
        if self.rollback_actions:
            lines.append("")
            lines.append("## Rollback Actions")
            for action in self.rollback_actions:
                rolled_back = action.get("rolled_back") or []
                rollback_failed = action.get("rollback_failed") or []
                lines.append(
                    f"- {action.get('operation', 'operation')}: rolled back "
                    f"{len(rolled_back)} item(s), rollback failures {len(rollback_failed)}."
                )
        if self.synthesized_capabilities:
            lines.append("")
            lines.append("## Synthesized Capabilities")
            lines.extend(f"- `{name}`" for name in self.synthesized_capabilities)
        if self.reused_capabilities:
            lines.append("")
            lines.append("## Reused Capabilities")
            lines.extend(
                f"- `{name}` (loaded from memory, no synthesis)"
                for name in self.reused_capabilities
            )
        return "\n".join(lines) + "\n"


class CapabilitySpec(BaseModel):
    name: str
    description: str
    input_schema: dict[str, Any] = Field(default_factory=dict)
    recipe: list[dict[str, Any]] = Field(default_factory=list)
    status: CapabilityStatus = CapabilityStatus.ACTIVE
    synthesized: bool = True
