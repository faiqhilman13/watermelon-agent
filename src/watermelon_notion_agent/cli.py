from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from .agent import build_agent
from .config import Settings
from .llm import build_llm_provider
from .memory import MemoryStore
from .notion import NotionClient, NotionApiError
from .ui import run_dashboard


app = typer.Typer(help="Autonomous Notion platform agent.")
memory_app = typer.Typer(help="Inspect persistent agent memory.")
cap_app = typer.Typer(help="Inspect synthesized capabilities.")
report_app = typer.Typer(help="Inspect execution reports.")
app.add_typer(memory_app, name="memory")
app.add_typer(cap_app, name="capabilities")
app.add_typer(report_app, name="reports")
console = Console()


def _settings() -> Settings:
    return Settings.from_env()


def _memory(settings: Settings) -> MemoryStore:
    return MemoryStore(settings.memory_db_path)


@app.command()
def doctor(
    check_llm: bool = typer.Option(True, help="Make a tiny LLM request when configured."),
    check_notion: bool = typer.Option(True, help="Make a Notion read request when configured."),
) -> None:
    """Check local config, credentials, memory, and live API readiness."""
    settings = _settings()
    rows: list[tuple[str, bool, str]] = []

    def add(name: str, ok: bool, detail: str) -> None:
        rows.append((name, ok, detail))

    token_ok = bool(settings.notion_token and settings.notion_token != "secret_xxx")
    parent_ok = bool(
        settings.notion_parent_page_id
        and settings.notion_parent_page_id != "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
    )
    add("Notion token", token_ok, "set" if token_ok else "missing or placeholder")
    add("Notion parent page", parent_ok, "set" if parent_ok else "missing or placeholder")

    memory = MemoryStore(settings.memory_db_path)
    try:
        memory.set_setting("doctor_last_check", {"ok": True})
        add("Memory DB", True, str(settings.memory_db_path))
        sandbox = memory.get_setting("sandbox")
        add("Sandbox", bool(sandbox), "bootstrapped" if sandbox else "not bootstrapped yet")
    except Exception as exc:  # noqa: BLE001
        add("Memory DB", False, str(exc))
    finally:
        memory.close()

    provider = settings.llm_provider.lower()
    if provider == "deepseek":
        if settings.deepseek_api_key:
            add("LLM config", True, f"deepseek live ({settings.llm_model or 'deepseek-chat'})")
            if check_llm:
                try:
                    build_llm_provider(settings).complete_json(
                        'Return exactly {"ok": true} as JSON.',
                        system="Return compact JSON only.",
                    )
                    add("LLM request", True, settings.llm_model or "deepseek-chat")
                except Exception as exc:  # noqa: BLE001
                    add("LLM request", False, str(exc))
        else:
            add(
                "LLM config",
                True,
                "offline heuristic mode (set DEEPSEEK_API_KEY for live DeepSeek)",
            )
    else:
        llm_key_ok = (
            provider in {"heuristic", "none", "local"}
            or (provider == "openrouter" and bool(settings.openrouter_api_key))
            or (provider == "openai" and bool(settings.openai_api_key))
            or (provider == "anthropic" and bool(settings.anthropic_api_key))
        )
        add("LLM config", llm_key_ok, provider if llm_key_ok else f"{provider} key missing")
        if check_llm and llm_key_ok and provider not in {"heuristic", "none", "local"}:
            try:
                build_llm_provider(settings).complete_json(
                    'Return exactly {"ok": true} as JSON.',
                    system="Return compact JSON only.",
                )
                add("LLM request", True, settings.llm_model or provider)
            except Exception as exc:  # noqa: BLE001
                add("LLM request", False, str(exc))

    if check_notion and token_ok and parent_ok:
        notion = NotionClient(
            settings.notion_token or "",
            notion_version=settings.notion_version,
            base_url=settings.notion_api_base,
        )
        try:
            notion.request("GET", f"/blocks/{settings.notion_parent_page_id}")
            add("Notion parent access", True, "integration can read the parent page")
        except NotionApiError as exc:
            add("Notion parent access", False, str(exc))
        except Exception as exc:  # noqa: BLE001
            add("Notion parent access", False, str(exc))
        finally:
            notion.close()

    table = Table("Check", "Status", "Detail")
    for name, ok, detail in rows:
        table.add_row(name, "ok" if ok else "needs attention", detail)
    console.print(table)
    if any(not ok for _, ok, _ in rows):
        raise typer.Exit(1)


@app.command()
def bootstrap(
    seed_demo_data: bool = typer.Option(
        False, help="Create a few starter tasks for the live demo."
    ),
) -> None:
    """Create or verify the Notion sandbox."""
    settings = _settings()
    memory = _memory(settings)
    agent = build_agent(settings, memory)
    try:
        result = agent.bootstrap(
            settings.notion_parent_page_id or "", seed_demo_data=seed_demo_data
        )
    finally:
        agent.notion.close()
        memory.close()
    console.print_json(data=result)


@app.command()
def run(
    instruction: list[str] = typer.Argument(..., help="Natural-language instruction to execute."),
    json_output: bool = typer.Option(False, "--json", help="Print JSON instead of Markdown."),
) -> None:
    """Run a natural-language instruction against the Notion sandbox."""
    text = " ".join(instruction)
    settings = _settings()
    memory = _memory(settings)
    agent = build_agent(settings, memory)
    try:
        report = agent.run(text)
    finally:
        agent.notion.close()
        memory.close()
    if json_output:
        console.print_json(report.model_dump_json(indent=2))
    else:
        console.print(report.to_markdown())


@memory_app.command("show")
def memory_show(
    layer: str = typer.Option(
        "all", help="Layer to show: all, execution, capability, constraints, sandbox."
    ),
    limit: int = typer.Option(5, help="Number of recent execution rows."),
) -> None:
    """Show persistent memory state."""
    settings = _settings()
    memory = _memory(settings)
    try:
        if layer in {"all", "sandbox"}:
            console.print("[bold]Sandbox[/bold]")
            console.print_json(data=memory.get_setting("sandbox", {}))
        if layer in {"all", "execution"}:
            console.print("[bold]Recent executions[/bold]")
            console.print_json(data=memory.recent_runs(limit))
        if layer in {"all", "capability"}:
            console.print("[bold]Capabilities[/bold]")
            console.print_json(data=memory.list_capabilities())
        if layer in {"all", "constraints"}:
            console.print("[bold]Learned constraints[/bold]")
            console.print_json(data=memory.list_constraints())
    finally:
        memory.close()


@cap_app.command("list")
def capabilities_list() -> None:
    """List primitive and synthesized capabilities."""
    settings = _settings()
    memory = _memory(settings)
    try:
        table = Table("Name", "Status", "Synthesized", "Success", "Failure", "Last used")
        for cap in memory.list_capabilities():
            table.add_row(
                cap["name"],
                cap["status"],
                "yes" if cap["synthesized"] else "no",
                str(cap["success_count"]),
                str(cap["failure_count"]),
                cap["last_used_at"] or "",
            )
        console.print(table)
    finally:
        memory.close()


@report_app.command("latest")
def latest_report(
    json_output: bool = typer.Option(False, "--json", help="Print JSON instead of Markdown."),
) -> None:
    """Show the latest execution report."""
    settings = _settings()
    memory = _memory(settings)
    try:
        report = memory.latest_report()
    finally:
        memory.close()
    if not report:
        console.print("No execution reports found.")
        raise typer.Exit(1)
    if json_output:
        console.print_json(data=report["json"])
    else:
        console.print(report["markdown"])


@report_app.command("compare")
def compare_metrics(task_class: str = typer.Argument("triage_report")) -> None:
    """Compare metrics for repeated task classes."""
    settings = _settings()
    memory = _memory(settings)
    try:
        metrics = memory.metrics_for(task_class)
    finally:
        memory.close()
    table = Table(
        "Run",
        "API Calls",
        "Duration ms",
        "Synthesized",
        "Synth attempts",
        "Validation failures",
        "Created",
    )
    for row in metrics:
        table.add_row(
            row["run_id"][:8],
            str(row["api_calls"]),
            f"{row['duration_ms']:.0f}",
            str(row["planner_retries"]),
            str(row.get("synthesis_attempts", 0)),
            str(row["validation_failures"]),
            row["created_at"],
        )
    console.print(table)


@app.command()
def ui(
    host: str = typer.Option("127.0.0.1", help="Host interface for the local dashboard."),
    port: int = typer.Option(8765, help="Port for the local dashboard."),
    open_browser: bool = typer.Option(False, "--open", help="Open the dashboard in a browser."),
) -> None:
    """Start the local observer dashboard."""
    run_dashboard(_settings(), host=host, port=port, open_browser=open_browser)


@app.command()
def init_env(path: Optional[Path] = typer.Option(None, help="Target .env path.")) -> None:
    """Write a local .env template if one does not exist."""
    target = path or Path(".env")
    if target.exists():
        raise typer.BadParameter(f"{target} already exists")
    template = Path(".env.example").read_text(encoding="utf-8")
    target.write_text(template, encoding="utf-8")
    console.print(f"Wrote {target}")


if __name__ == "__main__":
    app()
