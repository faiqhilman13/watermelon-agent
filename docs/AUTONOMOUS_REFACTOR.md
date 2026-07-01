# Autonomous Agent Refactor — Working Plan & Progress

> Durable reference for the refactor from a fixed 3-workflow scaffold into an
> autonomous PydanticAI + DeepSeek tool-loop agent that authors its own reusable
> skills. **Re-read this file after any context compaction.** Update the
> checkboxes and Progress Log as slices complete.

## Goal (one sentence)
Replace the `GoalType`/`Planner` single-shot classifier with a real PydanticAI
agent loop where DeepSeek calls a broad set of Notion tools, iterates, and can
**create new skills** (validated, dry-run-tested, persisted, reused next run)
when no existing tool fits.

## Locked decisions
- **LLM:** DeepSeek. `OpenAIChatModel("deepseek-chat", provider=DeepSeekProvider(api_key=...))`.
  Alias `deepseek-chat` sunsets 2026-07-24 → then `deepseek-v4-flash`; watch pydantic-ai #5193.
- **Runtime:** PydanticAI (`pydantic-ai-slim[openai]`), NOT roll-your-own / LangGraph.
- **Skills:** composed primitives (NOT codegen). A skill = validated recipe over base ops,
  stored in memory, exposed as a tool on later runs.

## Verified environment facts (2026-07-01)
- venv: `.venv/bin/python` = Python 3.14.3; run tests with `.venv/bin/python -m pytest -q`.
- Installed `pydantic-ai-slim[openai]` **2.2.0** (openai 2.44, pulls pydantic-graph). Network to PyPI works.
- Verified import paths (all OK in 2.2.0):
  - `from pydantic_ai import Agent, RunContext, Tool`
  - `from pydantic_ai.models.openai import OpenAIChatModel`
  - `from pydantic_ai.providers.deepseek import DeepSeekProvider`
  - `from pydantic_ai.models.test import TestModel`  ·  `from pydantic_ai.models.function import FunctionModel, AgentInfo`
  - `from pydantic_ai.toolsets import FunctionToolset, AbstractToolset`
- `Agent(model, *, deps_type=, system_prompt=, tools=, toolsets=, retries=)`. `agent.run_sync(prompt, *, deps=)`.
- **Gotcha:** `agent.override(model=...)` still requires a base model on the agent. So SET the model at
  construction (DeepSeek when key present, else `FunctionModel(heuristic_policy)`), do not rely on override.
- Offline driver proven: a `FunctionModel` policy `fn(messages, info: AgentInfo) -> ModelResponse` with
  `parts=[ToolCallPart(name, args) | TextPart(content)]` drives the real loop; inspect prior
  `ToolReturnPart`s in `messages` to branch; return a `TextPart` (no tool calls) to finish.
  `AgentInfo.function_tools` lists available tool defs (use to detect `skill__<name>` availability).

## Target architecture
```
NotionAgent.run(instruction)
  deps = AgentDeps(notion, memory, report, settings, op_ctx=OpContext(shared scratch), emit)
  agent = Agent(model, deps_type=AgentDeps, system_prompt=SYSTEM,
                tools=[BASE TOOLS + create_skill], toolsets=[build_skill_toolset(memory)])
  result = agent.run_sync(instruction, deps=deps)   # loop: model -> tool calls -> observe -> repeat
  report.task_class = deps.task_class or "chat"; report.finish(); persist; write files
```
- **Base tools** (explicit args, JSON returns; each wraps an OP_CATALOG op via `recipes.run_one_op`
  on the shared `op_ctx`, appending one StepReport): `load_workspace, get_task_schema, query_tasks(filter),
  filter_stale_tasks(older_than_days), group_tasks(by), create_task(...), write_triage_report(title?),
  bulk_update_tasks(target_status, note)`.
- **create_skill(name, description, recipe)** meta-tool → `CapabilityRegistry.register` = validate_recipe
  (static + dry-run) → `memory.upsert_capability` + `record_capability_attempt`. Available as a tool next run.
- **Skill toolset**: `build_skill_toolset(memory)` adds `skill__<name>` tool per synthesized capability;
  calling it runs `execute_recipe(recipe, op_ctx)` and records capability use (success/failure/latency).
- **Offline heuristic policy** (`FunctionModel`) replaces old planner+HeuristicSynthesizer: orchestrates base
  tools for create/triage/stale, plain reply for chat. Skill create/reuse exercised by scripted test policies.

## Reuse vs replace
- REUSE: `memory.py` (MemoryStore), `ExecutionReport`/`StepReport`, `recipes.py` interpreter +
  `validate_recipe` dry-run, `notion.py` client, CLI/UI shells, conftest `FakeNotion`.
- REPLACE/DELETE: `planner.py` (delete), `synthesis.py` (delete), `models.GoalType/AgentGoal/AgentPlan/PlanStep`
  (delete), `agent.NotionAgent.run` (rewrite around PydanticAI), `capabilities.py` (slim to `register`).
- **REVISED:** keep report field **named `goal_type` but typed `str`** (not enum) — preserves DB column +
  frontend JS (`web/*.js` read `report.goal_type`). Delete `GoalType`/`AgentGoal`/`AgentPlan`/`PlanStep`.
  Values now free-form: "create_task"/"triage_report"/"stale_backlog_review"/<skill name>/"chat"/"general".
- **Coupling note:** removing `GoalType` from models.py breaks recipes/agent/planner at import, so Slices 2–5
  land as ONE coordinated pass (import-check each module) and the suite goes green together, not per-slice.
- Use `str(report.goal_type)` (never `.value`) in memory.py since it's a plain str now.

## Slices (each ends GREEN: `.venv/bin/python -m pytest -q`)
- [x] Slice 0 — recon, install pydantic-ai, verify API, green baseline (30 pass / 1 skip)
- [x] Slice 1 — pyproject dep + config DeepSeek settings + `llm.build_agent_model` (DeepSeekHttpProvider for doctor too)
- [x] Slice 2 — models (`goal_type: str`; dropped planner/goal models) + recipes (`run_one_op`, dropped GoalType) + memory (`str` goal_type, `distinct_task_classes`, `check_same_thread=False`)
- [x] Slice 3 — slimmed `capabilities.register`; deleted `synthesis.py` + `planner.py` (+ their tests)
- [x] Slice 4 — `tools.py`: AgentDeps, base tools, create_skill, skill toolset, SYSTEM prompt, heuristic FunctionModel policy
- [x] Slice 5 — rewrote `agent.py` NotionAgent around PydanticAI; `build_agent` picks model
- [x] Slice 6 — CLI `doctor` (deepseek + offline mode) + `.env.example` + `ui.py` dynamic task classes
- [x] Slice 7 — rewrote `test_agent.py`; added create_skill + reuse tests (scripted FunctionModel); suite green
- [x] Slice 8 — README/ARCHITECTURE updated; offline end-to-end smoke; final green; ruff clean

## STATUS: COMPLETE + LIVE-VERIFIED + COMMITTED.
Offline green (19 pass/1 skip, ruff clean), live-verified against DeepSeek (OpenRouter→deepseek-v4-flash)
+ real Notion, committed & pushed to `origin/autonomous-agent-refactor` (8cbafa1). Parallel-tool-call race
fixed via `Agent.parallel_tool_call_execution_mode("sequential")` around the run.

## Progress Log
- 2026-07-01: Slice 0 done. Env verified, plan written.
- 2026-07-01: Slice 1 done (deps+config+model factory), tests 30 pass/1 skip. Config default llm_provider="deepseek".
- 2026-07-01: Slices 2–7 landed as one coordinated core rewrite. Fixed sqlite cross-thread (PydanticAI runs
  sync tools on a worker thread) via `check_same_thread=False`. Suite: **19 passed, 1 skipped**, ruff clean.
- 2026-07-01: `build_agent_model` also supports OpenRouter→DeepSeek + OpenAI (user's live `.env` uses
  OpenRouter→deepseek-v4-flash, so the loop is driven, not offline-fallback).
- 2026-07-01: Slice 8 done. Offline end-to-end verified (chat/create/triage/stale all succeed). README +
  ARCHITECTURE updated.
- 2026-07-01: LIVE verified via OpenRouter→deepseek-v4-flash + real Notion: create (1 call), triage +
  create_skill (authored `weekly_triage_report`, 7 ops, real report page), reuse (`skill__weekly_triage_report`,
  no synthesis). First live triage exposed a parallel-tool-call race (double `load_sandbox`, scrambled step
  indices) → FIXED by wrapping run_sync in `Agent.parallel_tool_call_execution_mode("sequential")`; re-verified
  clean. Committed + pushed → `origin/autonomous-agent-refactor` (8cbafa1). demo-video.mp4 left untracked.
