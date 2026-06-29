from __future__ import annotations

from .memory import MemoryStore
from .models import CapabilitySpec, CapabilityStatus
from .recipes import validate_recipe
from .synthesis import SynthesisRequest, Synthesizer


class CapabilitySynthesisError(RuntimeError):
    pass


class CapabilityRegistry:
    """Synthesizes capabilities at runtime via generate -> test -> register.

    The synthesizer proposes a recipe; ``validate_recipe`` tests it (structure,
    data dependencies, and a side-effect-free dry-run that proves it produces the
    requested target). A valid recipe is registered into capability memory and
    reused on later runs. A recipe that fails is reported back to the synthesizer
    as the error to fix, up to ``max_attempts``; after that the failure is raised
    with the reason so the agent can report it instead of silently failing.
    """

    def __init__(
        self, memory: MemoryStore, synthesizer: Synthesizer, *, max_attempts: int = 3
    ) -> None:
        self.memory = memory
        self.synthesizer = synthesizer
        self.max_attempts = max_attempts

    def synthesize(
        self, request: SynthesisRequest, *, run_id: str | None = None
    ) -> tuple[CapabilitySpec, int]:
        prior_error: str | None = None
        for attempt in range(1, self.max_attempts + 1):
            recipe: list = []
            try:
                recipe = self.synthesizer.propose(request, prior_error)
                validate_recipe(recipe, target=request.target)
            except Exception as exc:
                prior_error = str(exc)
                self.memory.record_capability_attempt(
                    request.name,
                    run_id=run_id,
                    attempt_number=attempt,
                    status="failed",
                    reason=f"[{self.synthesizer.kind}] {prior_error}",
                    recipe=recipe,
                )
                if attempt == self.max_attempts:
                    raise CapabilitySynthesisError(
                        f"Failed to synthesize `{request.name}` after {self.max_attempts} "
                        f"attempt(s): {prior_error}"
                    ) from exc
                continue

            spec = CapabilitySpec(
                name=request.name,
                description=request.description,
                input_schema=request.input_schema,
                recipe=recipe,
                status=CapabilityStatus.ACTIVE,
                synthesized=True,
            )
            self.memory.upsert_capability(spec)
            self.memory.record_capability_attempt(
                request.name,
                run_id=run_id,
                attempt_number=attempt,
                status="success",
                reason=(
                    f"[{self.synthesizer.kind}] Composed a {len(recipe)}-op recipe and "
                    "passed dry-run validation."
                ),
                recipe=recipe,
            )
            return spec, attempt
        raise CapabilitySynthesisError(f"Failed to synthesize `{request.name}`")
