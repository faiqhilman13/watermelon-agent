from __future__ import annotations

from typing import Any

from .memory import MemoryStore
from .models import CapabilitySpec, CapabilityStatus
from .recipes import validate_recipe


class CapabilitySynthesisError(RuntimeError):
    """Raised when an agent-proposed skill fails validation."""


class CapabilityRegistry:
    """Registers agent-authored skills after validating them.

    A *skill* is a recipe: an ordered list of primitive ops. ``register`` runs the
    same static + side-effect-free dry-run validation the old synthesizer used
    (``validate_recipe``) and, only if it passes, stores the skill in capability
    memory so it is exposed as a reusable tool on later runs. An invalid recipe
    raises ``CapabilitySynthesisError`` with the reason; the ``create_skill`` tool
    hands that back to the model so it can repair and try again.
    """

    def __init__(self, memory: MemoryStore) -> None:
        self.memory = memory

    def register(
        self,
        *,
        name: str,
        description: str,
        recipe: list[dict[str, Any]],
        run_id: str | None = None,
        target: str | None = None,
        input_schema: dict[str, Any] | None = None,
    ) -> CapabilitySpec:
        attempt = self.memory.count_capability_attempts(name) + 1
        try:
            validate_recipe(recipe, target=target)
        except Exception as exc:  # RecipeError or malformed input
            self.memory.record_capability_attempt(
                name,
                run_id=run_id,
                attempt_number=attempt,
                status="failed",
                reason=f"[skill] {exc}",
                recipe=recipe if isinstance(recipe, list) else [],
            )
            raise CapabilitySynthesisError(str(exc)) from exc

        spec = CapabilitySpec(
            name=name,
            description=description,
            input_schema=input_schema or {},
            recipe=recipe,
            status=CapabilityStatus.ACTIVE,
            synthesized=True,
        )
        self.memory.upsert_capability(spec)
        self.memory.record_capability_attempt(
            name,
            run_id=run_id,
            attempt_number=attempt,
            status="success",
            reason=f"[skill] Composed a {len(recipe)}-op skill and passed dry-run validation.",
            recipe=recipe,
        )
        return spec
