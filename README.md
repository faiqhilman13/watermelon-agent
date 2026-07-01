# Watermelon Notion Agent

Autonomous Platform Agent for the Watermelon Software recruitment assignment. It runs a **PydanticAI + DeepSeek tool loop** against a real Notion sandbox: the model calls Notion tools, decides its own steps, and **authors new reusable skills at runtime** when a task recurs. It keeps persistent structured memory and reports measurable learning across repeated instructions.

## What It Builds

- A Notion engineering-task sandbox with an `Engineering Tasks` data source and `Triage Reports` area.
- A CLI command: `notion-agent run "..."`.
- SQLite execution memory and capability (skill) memory.
- **An autonomous tool loop (PydanticAI):** the LLM calls base Notion tools —
  create task, query, filter, group, write report, bulk-update — and composes them
  freely to satisfy a request. There is no fixed goal taxonomy.
- **Self-authored skills:** when a multi-step pattern recurs, the agent calls
  `create_skill` to freeze a sequence of primitive ops into a skill that is
  validated, dry-run tested, persisted, and exposed as a `skill__<name>` tool on
  later runs — reused in one call instead of being re-derived.
- **DeepSeek drives the loop** (direct `DEEPSEEK_API_KEY`, or via OpenRouter /
  any OpenAI-compatible endpoint). With no key, a deterministic offline driver runs
  the *same* loop so the app and tests work end-to-end without a network call.
- Rollback for partial bulk-update failures: successful earlier updates are
  reverted and the rollback outcome is included in the report.
- Structured JSON and Markdown execution reports after every run.

The agent's fixed vocabulary is the generic primitive ops (`recipes.OP_CATALOG`)
and the base tools that wrap them. Everything domain-specific is either the LLM
composing tools in the loop or a self-authored skill — a recipe run by one generic
interpreter (`recipes.execute_recipe`). See [ARCHITECTURE.md](ARCHITECTURE.md).

## Architecture Diagram

![Watermelon Notion Agent architecture](docs/architecture-diagram.png)

## Setup

```bash
cd /Users/faiqhilman/Projects/watermelon-notion-agent
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
cp .env.example .env
```

Create a Notion internal integration with read, insert, and update permissions. Share one parent page with that integration, then fill in:

```bash
NOTION_TOKEN=secret_xxx
NOTION_PARENT_PAGE_ID=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

## How skills get authored

When a multi-step task recurs, the agent calls `create_skill(name, description,
recipe)`. The registry validates the recipe (structure, data dependencies, and a
side-effect-free dry-run) and, only if it passes, stores it — then it is callable
as `skill__<name>` on the next run. Invalid recipes are handed back to the model
(via `ModelRetry`) to fix and try again.

- **Live** — DeepSeek proposes the recipe. Configure either `DEEPSEEK_API_KEY`
  (direct) or `LLM_PROVIDER=openrouter` + `OPENROUTER_API_KEY` with
  `LLM_MODEL=deepseek/deepseek-v4-flash`.
- **Offline** — with no key, a deterministic PydanticAI `FunctionModel` driver
  orchestrates the base tools so the app runs without a network call; skill
  authoring and reuse are exercised by the test suite (`tests/test_agent.py`).

> Note: the `deepseek-chat` alias sunsets 2026-07-24 → switch `LLM_MODEL` to
> `deepseek-v4-flash` after that; watch pydantic-ai issue #5193 for tool-call support.

Both live and offline paths run the identical validate → dry-run → register → reuse
pipeline through one interpreter.

## Run

```bash
notion-agent doctor
notion-agent bootstrap --seed-demo-data
notion-agent memory show
notion-agent run "Create a high-priority bug task for login timeout affecting mobile users."
notion-agent run "Find all open tasks without an owner, group them by priority and area, and create a weekly triage report."
notion-agent run "For stale low-priority tasks older than 14 days, add an agent note explaining why they are stale and move them to Backlog Review."
notion-agent reports compare create_task
notion-agent reports compare triage_report
notion-agent capabilities list
```

Once the agent has authored a skill for a workflow, re-running it reuses the saved
skill (no re-synthesis) and skips the cached schema fetch, so the repeat run makes
strictly fewer Notion API calls. See [DEMO.md](DEMO.md) for the walkthrough.

Generated execution reports are written to `reports/<run_id>.json` and `reports/<run_id>.md`.

## Local Observer UI

Start the dashboard:

```bash
notion-agent ui --open
```

The UI runs at `http://127.0.0.1:8765` by default. It is a dark, dependency-free
observability console (native HTML/CSS/JS, no build step) that surfaces:

- **Learning signal** - per task class, API calls and synthesis cost charted from
  first run to latest, with the run-over-run delta.
- **Assignment evidence** - a checklist mapped directly to the PDF criteria.
- **Run timeline** - recent runs with status, calls, synthesis count, failures, and duration.
- **Execution trace** - one step per recipe op, with status, API cost, timing,
  output, errors/recovery, and expandable inputs/output.
- **Agent reasoning** - the latest run's decisions, memory updates, and
  synthesized vs reused capabilities.
- **Capability registry** - primitive vs synthesized, success rate, latency, and
  the synthesized recipe op-flow.
- **Synthesis attempts** - the generate, test, repair audit trail.
- **Learned memory** - the discovered data-source schema and strategy stats.

It can also trigger `bootstrap` and `run` once `.env` contains valid Notion credentials.

## Memory Commands

```bash
notion-agent memory show --layer sandbox
notion-agent memory show --layer execution
notion-agent memory show --layer capability
notion-agent memory show --layer constraints
```

## Readiness Check

```bash
notion-agent doctor
```

`doctor` verifies the `.env` shape, memory database writability, LLM
configuration, sandbox status, and live Notion parent-page access when
credentials are present. It never prints API key values.

## Tests

```bash
pytest
```

The normal test suite uses a fake Notion client and does not touch real Notion data.

To run the gated real integration smoke test:

```bash
RUN_NOTION_INTEGRATION=1 pytest tests/test_integration_notion.py
```

## Dependencies (and why)

Kept deliberately small; every dependency is justified per the brief:

- **httpx** — direct Notion REST calls and LLM calls. Chosen over an SDK so the
  newer Notion data-source API shape and every request are explicit in the code.
- **pydantic-ai** — drives the agent tool loop (model-agnostic; DeepSeek via its
  OpenAI-compatible API). It owns only the loop, tool schemas, and retries; the
  base tools, skill registrar, validator, and op interpreter are our own so the
  skill-authoring path stays fully visible rather than hidden behind a framework.
- **pydantic** — typed models for execution reports and skill specs, with free
  JSON (de)serialization into SQLite and report files.
- **typer** + **rich** — CLI surface and readable tables/JSON for the demo.
- **python-dotenv** — load `.env` for credentials.
- Standard library for memory (`sqlite3`), the dashboard (`http.server`), and the
  recipe interpreter.

## Current Notion API Assumptions

This repo targets `Notion-Version: 2026-03-11` and uses:

- Page creation: `POST /v1/pages`
- Page updates: `PATCH /v1/pages/{page_id}`
- Database creation with an `initial_data_source`: `POST /v1/databases`
- Data-source query: `POST /v1/data_sources/{data_source_id}/query`
- Block append: `PATCH /v1/blocks/{block_id}/children`

References: [Create a page](https://developers.notion.com/reference/post-page), [Update page](https://developers.notion.com/reference/patch-page), [Create a database](https://developers.notion.com/reference/create-database), [Query a data source](https://developers.notion.com/reference/query-a-data-source), [Append block children](https://developers.notion.com/reference/patch-block-children).
