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

## How the tool loop and skill authoring work

The agent is a **PydanticAI tool loop** (`agent.NotionAgent.run`). DeepSeek — or
the offline `FunctionModel` driver when no key is set — is given base tools that
wrap the generic primitive ops (`recipes.OP_CATALOG`:
load/query/normalize/filter/group/create/update/validate). The model calls tools,
observes results, and continues until the request is done. There is **no fixed
goal taxonomy and no hard-coded domain operation**; a request is satisfied either
by the model composing base tools in the loop, or by reusing a self-authored skill.

When a multi-step pattern recurs, the model calls `create_skill(name, description,
recipe)` and the registry runs **validate → dry-run → register**:

1. **Validate** — `validate_recipe` checks structure and data dependencies (every
   op's inputs are produced by an earlier op).
2. **Dry-run** — it executes the recipe through the real op handlers against a stub
   client (no network, no writes) and asserts it produces the requested target.
3. **Register / repair** — a valid recipe is persisted to capability memory and
   exposed as a `skill__<name>` tool on later runs. An invalid one is handed back
   to the model via `ModelRetry` with the reason, so it can fix and call again.

Base tools (direct one-op-at-a-time calls) and skills (a stored op sequence run by
`execute_recipe`) go through the **same** single execution primitive
(`recipes.run_one_op`), so both produce identical step reports and metrics.

## Learning signal: run N vs run 1

Two measurable signals, both visible in reports and `reports compare`:

- **Authoring cost.** First exposure to a workflow has the model orchestrate base
  tools and author a skill (`synthesis_attempts ≥ 1`, one entry in
  `synthesized_capabilities`). Later runs call the saved `skill__<name>` in one
  step (`synthesis_attempts = 0`, the skill in `reused_capabilities`) — fewer LLM
  turns, no re-derivation.
- **Live API calls.** `ensure_schema` fetches the data-source schema once and
  caches it as a constraint; later runs skip the fetch. A reused workflow whose
  recipe includes `ensure_schema` therefore makes strictly fewer Notion API calls
  than its first run (proven in `tests/test_agent.py::test_skill_is_reused_next_run_and_drops_cost`).

So on run N the agent re-derives nothing and makes fewer Notion calls, versus
composing tools from scratch and discovering the schema on run 1.

## Honest scope (what's real, what I'd build next)

Real and tested: an autonomous PydanticAI tool loop, two-layer persistent memory,
runtime skill authoring with dry-run validation + a `ModelRetry` repair loop, skill
reuse across runs, partial-failure handling with rollback, structured reports, and
a readiness `doctor`. DeepSeek drives the loop live (`DEEPSEEK_API_KEY`, or
OpenRouter/OpenAI-compatible); the offline `FunctionModel` driver exercises the
identical tool loop and validate/execute pipeline, so everything is runnable and
tested offline.

Deliberately bounded: skills compose the fixed catalog of primitive ops (a safe,
deterministic vocabulary). The next step is a guarded codegen tier — letting the
agent author genuinely new ops (real code) behind an AST allowlist and sandboxed
execution — for Notion operations the primitives can't yet express.
