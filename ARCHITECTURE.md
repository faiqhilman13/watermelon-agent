# Architecture

## What the memory system stores, and why

Memory is one SQLite database (`MemoryStore`) holding two active layers plus
supporting state, deliberately split between *what happened* and *what I can do*:

- **Execution memory** — `execution_runs`, `execution_steps`, `metrics`: every
  instruction, its classification, one row per executed recipe op (status, API
  calls, error, recovery action), plus per-run duration, API calls, synthesis
  attempts, validation failures, and the full JSON/Markdown report.
- **Capability memory** — `capabilities`, `capability_attempts`: each capability
  stored as an **executable recipe** (an ordered list of primitive ops) with
  success/failure counts and average latency, and a full audit trail of every
  synthesis attempt (success or failure, the reason, and the recipe tried).
- **Learned constraints** — `learned_constraints`: knowledge discovered at
  runtime, notably the live Engineering Tasks data-source schema and per-task
  strategy stats. **Settings** holds the sandbox ids.

The split matters because reuse must change behavior, not just recall text.
Capabilities are stored as recipes, so reusing one means *re-executing* it, not
re-deriving it. The schema is stored as a constraint, so later runs *skip*
rediscovering it. Historical evidence stays separate from reusable know-how.

## How capability synthesis works

The agent ships with only generic primitive ops (`recipes.OP_CATALOG`:
load/query/normalize/filter/group/create/update/validate). It has **no
hard-coded domain operation** — triage, bulk update, etc. exist only as recipes
synthesized at runtime and run by one generic interpreter (`execute_recipe`).

On a capability gap the registry runs **generate → test → register**:

1. **Generate** — a `Synthesizer` proposes a recipe composed from the catalog.
   `LLMSynthesizer` (the real path; `LLM_PROVIDER=openrouter|openai|anthropic`
   + key) hands the model the op catalog and the learned schema and asks for a JSON recipe.
   `HeuristicSynthesizer` is a deterministic offline fallback (default) so the
   system runs with no key.
2. **Test** — `validate_recipe` checks structure and data dependencies, then
   **dry-runs** the recipe through the real op handlers against a stub client (no
   network, no writes) and asserts it produces the requested target.
3. **Register / repair** — a valid recipe is persisted to capability memory and
   reused thereafter. An invalid one is fed back to the synthesizer as the error
   to fix, up to N attempts; after N the failure and attempted recipes are
   reported rather than silently failing.

## Learning signal: run N vs run 1

Two measurable signals, both visible in reports and `reports compare`:

- **Synthesis cost.** First exposure to a task class synthesizes and registers a
  capability (`synthesis_attempts ≥ 1`). Later runs load the stored recipe and
  execute it directly (`synthesis_attempts = 0`).
- **Live API calls.** `ensure_schema` fetches the data-source schema once and
  caches it as a constraint; later runs skip the fetch. **Create-task: 2 Notion
  API calls on run 1 → 1 on run 2.** Triage's schema fetch is likewise elided
  once learned, so its first-vs-later difference shows up as synthesis cost.

So on run N the agent composes nothing, makes fewer Notion calls, and executes a
recipe it learned earlier — versus reasoning a recipe from scratch and
discovering the schema on run 1.

## Honest scope (what's real, what I'd build next)

Real and tested: two-layer persistent memory, recipe synthesis with dry-run
validation + a repair loop, recipe reuse, partial-failure handling, structured
reports, LLM-backed structured planning, a readiness `doctor`, and rollback for
bulk-update partial failures. The OpenRouter/DeepSeek path is wired end to end
and turns on with `LLM_PROVIDER=openrouter`; the default heuristic composer
exercises the identical validate/execute pipeline so everything is runnable and
tested offline.

Deliberately bounded: the planner maps instructions into the supported demo goal
types, with keyword classification as fallback. Next I would extend synthesis
beyond composing catalog primitives to generating and sandbox-testing new Python
ops for genuinely novel Notion operations.
