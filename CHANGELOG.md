# Changelog

## Unreleased — Autonomous agent refactor

The agent moved from a fixed three-workflow classifier to an **autonomous tool-loop
agent that authors its own reusable skills**.

### New architecture
- **Runtime:** a PydanticAI agent loop driven by **DeepSeek** (OpenAI-compatible —
  direct `DEEPSEEK_API_KEY`, OpenRouter→DeepSeek, or OpenAI). With no key, an offline
  `FunctionModel` heuristic driver runs the *same* loop, so the app and tests work
  without a network call.
- **Tools (`tools.py`):** base Notion tools — create task, query, filter, group,
  write report, bulk-update — that the model composes freely. There is no fixed goal
  taxonomy; the model decides its own steps.
- **Self-authored skills:** `create_skill` composes primitive ops into a recipe that
  is validated + dry-run tested + persisted, then exposed as a `skill__<name>` tool on
  later runs — reused in one call instead of re-derived. Reuse also skips the cached
  schema fetch, so repeat runs make strictly fewer Notion API calls.
- Tool calls run **sequentially** over a shared execution context; one interpreter
  (`recipes.run_one_op`) backs both base tools and skills.

### Removed
- `planner.py`, `synthesis.py`, and the `GoalType` / `AgentGoal` / `AgentPlan` /
  `PlanStep` models. `ExecutionReport.goal_type` is now a free-form string set from
  what the run actually did.

### Kept
- SQLite execution + capability (skill) memory, structured JSON/Markdown reports,
  partial-failure rollback, the observer dashboard, and the readiness `doctor`.

Verified: **19 passed / 1 skipped, ruff clean**; live against DeepSeek + a real Notion
sandbox (create task, triage report + skill authoring, and skill reuse).
