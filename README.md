# Watermelon Notion Agent

Autonomous Platform Agent for the Watermelon Software recruitment assignment. It runs against a real Notion sandbox, keeps persistent structured memory, synthesizes reusable capabilities at runtime, and reports measurable learning across repeated instructions.

## What It Builds

- A Notion engineering-task sandbox with an `Engineering Tasks` data source and `Triage Reports` area.
- A CLI command: `notion-agent run "..."`.
- SQLite execution memory and capability memory.
- Runtime capability synthesis: domain capabilities (task creation, weekly triage
  report, stale-task bulk update) are **composed at runtime from primitive ops**,
  dry-run tested, registered, and reused — not hard-coded.
- LLM-backed structured planning when `LLM_PROVIDER=openrouter|openai|anthropic`,
  with deterministic keyword planning as a reliability fallback.
- Rollback for partial bulk-update failures: successful earlier updates are
  reverted and the rollback outcome is included in the report.
- Structured JSON and Markdown execution reports after every run.

The agent knows only generic primitive ops (`recipes.OP_CATALOG`). Everything
domain-specific is a synthesized recipe run by one generic interpreter
(`recipes.execute_recipe`). See [ARCHITECTURE.md](ARCHITECTURE.md).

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

## Capability Synthesis: LLM vs heuristic

A synthesizer proposes a recipe; the registry validates, dry-run tests, registers,
and reuses it. Two interchangeable synthesizers implement the same contract:

- **LLM (the real path)** — set `LLM_PROVIDER=openrouter` (or `openai`/`anthropic`)
  plus the matching API key. The model is handed the primitive-op catalog and the
  learned schema and returns a recipe; invalid recipes are fed back for repair.
  This repo is configured for OpenRouter with `LLM_MODEL=deepseek/deepseek-v4-flash`
  (`OPENROUTER_API_KEY` in `.env`).
- **Heuristic (offline)** — `LLM_PROVIDER=heuristic` composes the recipe
  deterministically with no API key, so the system and test suite run without one.

Both paths go through the identical validate → dry-run → register → reuse pipeline.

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

Re-running an instruction reuses the synthesized recipe (synthesis attempts drop
to 0) and skips the cached schema fetch (create-task drops from 2 to 1 Notion API
calls). See [DEMO.md](DEMO.md) for the before/after walkthrough.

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
- **pydantic** — typed models for plans, reports, and capability specs, with
  free JSON (de)serialization into SQLite and report files.
- **typer** + **rich** — CLI surface and readable tables/JSON for the demo.
- **python-dotenv** — load `.env` for credentials.
- Standard library only for memory (`sqlite3`), the dashboard (`http.server`),
  and the recipe interpreter. No agent framework: the planner, synthesizer,
  validator, and interpreter are small and explicit so the synthesis path is
  fully visible rather than hidden behind a framework.

## Current Notion API Assumptions

This repo targets `Notion-Version: 2026-03-11` and uses:

- Page creation: `POST /v1/pages`
- Page updates: `PATCH /v1/pages/{page_id}`
- Database creation with an `initial_data_source`: `POST /v1/databases`
- Data-source query: `POST /v1/data_sources/{data_source_id}/query`
- Block append: `PATCH /v1/blocks/{block_id}/children`

References: [Create a page](https://developers.notion.com/reference/post-page), [Update page](https://developers.notion.com/reference/patch-page), [Create a database](https://developers.notion.com/reference/create-database), [Query a data source](https://developers.notion.com/reference/query-a-data-source), [Append block children](https://developers.notion.com/reference/patch-block-children).
