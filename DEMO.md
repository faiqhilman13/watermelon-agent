# Demo

## Optional: turn on real LLM planning + synthesis

By default synthesis uses the deterministic heuristic composer (no key needed).
To run the **LLM** planning and synthesis path with OpenRouter/DeepSeek, set in
`.env`:

```bash
LLM_PROVIDER=openrouter
LLM_MODEL=deepseek/deepseek-v4-flash
OPENROUTER_API_KEY=...
```

Either way the recipe is validated, dry-run tested, registered, and reused
identically — the main difference is who proposes the goal and recipe.

## Before The Demo

```bash
notion-agent doctor
notion-agent bootstrap --seed-demo-data
notion-agent ui --open
notion-agent capabilities list   # only primitive ops exist so far
```

Use the local dashboard as the primary observation surface. Show that only
primitive Notion ops exist before the first agent run.

## Instruction 1 — simple (synthesize + learn schema)

```bash
notion-agent run "Create a high-priority bug task for login timeout affecting mobile users."
```

Expected:
- No `create_engineering_task` capability exists, so the agent **synthesizes** one
  (a recipe of primitive ops) and registers it.
- The `ensure_schema` op fetches and learns the data-source schema.
- Creates one task page (`Status=Open`, `Priority=High`, `Area=Mobile`/`Auth`).
- JSON + Markdown reports written under `reports/`. **API calls = 2.**

## Instruction 2 — compound (synthesize a multi-step recipe)

```bash
notion-agent run "Find all open tasks without an owner, group them by priority and area, and create a weekly triage report."
```

Expected:
- Synthesizes `weekly_triage_report` (load → ensure_schema → query → normalize →
  group → write_report → validate).
- Queries live Notion tasks and writes a grouped report page under `Triage Reports`.
- `synthesis_attempts ≥ 1` on this first run.

## Instruction 3 — partial-failure safe bulk update

```bash
notion-agent run "For stale low-priority tasks older than 14 days, add an agent note explaining why they are stale and move them to Backlog Review."
```

Expected:
- Synthesizes `bulk_update_stale_tasks` (query low-priority active → filter by
  age locally → update each).
- Updates matching pages to `Status=Backlog Review` with an `Agent Notes` value.
- If any page update fails, attempts to roll back successful earlier updates and
  returns a structured partial-failure report listing updated, failed, rolled
  back, and rollback-failed page ids.

## Before/after learning evidence (real numbers)

```bash
notion-agent run "Create a high-priority bug task for a second issue."   # create-task, run 2
notion-agent run "Find all open tasks without an owner, group them by priority and area, and create a weekly triage report."  # triage, run 2
notion-agent reports compare create_task
notion-agent reports compare triage_report
notion-agent capabilities list
```

What to point at:
- **Create-task API calls: 2 (run 1) → 1 (run 2)** — the schema fetch is cached
  in memory, so `ensure_schema` makes zero calls the second time.
- **Triage synthesis attempts: ≥1 (run 1) → 0 (run 2)** — the recipe is loaded
  from capability memory and executed directly instead of being composed again.
- `capabilities list` shows the synthesized capabilities with rising success
  counts; `capability_attempts` holds the synthesis audit trail.

## Walkthrough video outline

1. Show `.env` shape (OpenRouter/DeepSeek for LLM planning + synthesis, Notion
   token + parent page required).
2. Run `doctor`, then `bootstrap --seed-demo-data`; show only primitive capabilities exist.
3. Start the UI; show empty execution memory.
4. Run instructions 1–3; show each synthesized recipe and the created Notion pages.
5. Re-run create-task and triage; show API calls and synthesis attempts dropping.
6. Open the bulk-update report and walk the partial-failure + rollback handling.
7. Explain `ARCHITECTURE.md`: memory layers, synthesis (generate→test→register),
   and the learning signal.
