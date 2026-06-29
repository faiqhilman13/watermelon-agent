from __future__ import annotations

import json
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .agent import NotionAgent
from .config import Settings
from .llm import build_llm_provider
from .memory import MemoryStore
from .notion import NotionClient
from .synthesis import build_synthesizer


UI_DIR = Path(__file__).resolve().parent / "web"


def _metric_improved(rows: list[dict[str, Any]]) -> bool:
    if len(rows) < 2:
        return False
    first = rows[0]
    latest = rows[-1]
    return latest.get("api_calls", 0) < first.get("api_calls", 0) or latest.get(
        "synthesis_attempts", 0
    ) < first.get("synthesis_attempts", 0)


def _assignment_evidence(
    *,
    runs: list[dict[str, Any]],
    capabilities: list[dict[str, Any]],
    attempts: list[dict[str, Any]],
    constraints: list[dict[str, Any]],
    metrics: dict[str, list[dict[str, Any]]],
    latest_report: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    synthesized = [cap for cap in capabilities if cap.get("synthesized")]
    learned_schema = any(
        item.get("scope") == "notion" and item.get("key") == "engineering_task_schema"
        for item in constraints
    )
    return [
        {
            "criterion": "Natural language to Notion execution",
            "met": any(row.get("success") and row.get("api_calls", 0) > 0 for row in runs),
            "evidence": "successful run with live API calls",
        },
        {
            "criterion": "Execution memory",
            "met": bool(runs),
            "evidence": f"{len(runs)} persisted recent run(s)",
        },
        {
            "criterion": "Capability memory",
            "met": bool(synthesized),
            "evidence": f"{len(synthesized)} synthesized reusable capability/capabilities",
        },
        {
            "criterion": "Memory changes behavior",
            "met": learned_schema or any(_metric_improved(rows) for rows in metrics.values()),
            "evidence": "schema reuse or lower repeat-run cost observed",
        },
        {
            "criterion": "Runtime capability synthesis",
            "met": any(attempt.get("status") == "success" for attempt in attempts),
            "evidence": "generate/test/register attempt recorded",
        },
        {
            "criterion": "Measurable learning signal",
            "met": any(_metric_improved(rows) for rows in metrics.values()),
            "evidence": "repeat-run API calls or synthesis attempts dropped",
        },
        {
            "criterion": "Structured report",
            "met": bool(latest_report),
            "evidence": "latest JSON and Markdown report available",
        },
        {
            "criterion": "Partial failure handling",
            "met": any(
                not row.get("success") and row.get("validation_failures", 0) > 0 for row in runs
            ),
            "evidence": "failed run stopped with validation/recovery details",
        },
    ]


def build_dashboard_state(settings: Settings) -> dict[str, Any]:
    memory = MemoryStore(settings.memory_db_path)
    try:
        notion_token_set = bool(settings.notion_token and settings.notion_token != "secret_xxx")
        parent_page_set = bool(
            settings.notion_parent_page_id
            and settings.notion_parent_page_id != "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
        )
        runs = memory.recent_runs(12)
        capabilities = memory.list_capabilities()
        attempts = memory.recent_capability_attempts(20)
        constraints = memory.list_constraints()
        latest_report = memory.latest_report()
        metrics = {
            "create_task": memory.metrics_for("create_task", 12),
            "triage_report": memory.metrics_for("triage_report", 12),
            "stale_backlog_review": memory.metrics_for("stale_backlog_review", 12),
        }
        return {
            "configured": {
                "notion": notion_token_set and parent_page_set,
                "notionToken": notion_token_set,
                "parentPage": parent_page_set,
                "llmProvider": settings.llm_provider,
                "llmModel": settings.llm_model or "",
                "notionVersion": settings.notion_version,
                "dbPath": str(settings.memory_db_path),
                "reportsDir": str(settings.reports_dir),
            },
            "sandbox": memory.get_setting("sandbox", {}),
            "recentRuns": runs,
            "capabilities": capabilities,
            "capabilityAttempts": attempts,
            "constraints": constraints,
            "latestReport": latest_report,
            "metrics": metrics,
            "assignmentEvidence": _assignment_evidence(
                runs=runs,
                capabilities=capabilities,
                attempts=attempts,
                constraints=constraints,
                metrics=metrics,
                latest_report=latest_report,
            ),
        }
    finally:
        memory.close()


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, default=str, indent=2).encode("utf-8")


def _read_json(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("content-length", "0") or "0")
    if length == 0:
        return {}
    return json.loads(handler.rfile.read(length).decode("utf-8"))


def _make_agent(settings: Settings, memory: MemoryStore) -> NotionAgent:
    settings.require_notion()
    notion = NotionClient(
        settings.notion_token or "",
        notion_version=settings.notion_version,
        base_url=settings.notion_api_base,
    )
    planner_llm = None
    if settings.llm_provider.lower() not in {"heuristic", "none", "local"}:
        planner_llm = build_llm_provider(settings)
    return NotionAgent(
        memory=memory,
        notion=notion,
        reports_dir=settings.reports_dir,
        synthesizer=build_synthesizer(settings),
        planner_llm=planner_llm,
        synthesis_max_attempts=settings.synthesis_max_attempts,
    )


class DashboardHandler(BaseHTTPRequestHandler):
    settings: Settings

    server_version = "WatermelonNotionAgentUI/0.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/":
            self._send_file(UI_DIR / "index.html", "text/html; charset=utf-8")
            return
        if parsed.path == "/styles.css":
            self._send_file(UI_DIR / "styles.css", "text/css; charset=utf-8")
            return
        if parsed.path == "/app.js":
            self._send_file(UI_DIR / "app.js", "text/javascript; charset=utf-8")
            return
        if parsed.path == "/api/state":
            self._send_json(build_dashboard_state(self.settings))
            return
        self._send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/run":
            self._handle_run()
            return
        if parsed.path == "/api/bootstrap":
            self._handle_bootstrap()
            return
        self._send_error(HTTPStatus.NOT_FOUND, "Not found")

    def _handle_run(self) -> None:
        payload = _read_json(self)
        instruction = str(payload.get("instruction") or "").strip()
        if not instruction:
            self._send_error(HTTPStatus.BAD_REQUEST, "Instruction is required")
            return
        memory = MemoryStore(self.settings.memory_db_path)
        agent: NotionAgent | None = None
        try:
            agent = _make_agent(self.settings, memory)
            report = agent.run(instruction)
            self._send_json({"ok": True, "report": report.model_dump(mode="json")})
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        finally:
            if agent:
                agent.notion.close()
            memory.close()

    def _handle_bootstrap(self) -> None:
        payload = _read_json(self)
        memory = MemoryStore(self.settings.memory_db_path)
        agent: NotionAgent | None = None
        try:
            agent = _make_agent(self.settings, memory)
            result = agent.bootstrap(
                self.settings.notion_parent_page_id or "",
                seed_demo_data=bool(payload.get("seedDemoData")),
            )
            self._send_json({"ok": True, "result": result})
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        finally:
            if agent:
                agent.notion.close()
            memory.close()

    def _send_file(self, path: Path, content_type: str) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("content-type", content_type)
        self.end_headers()
        self.wfile.write(path.read_bytes())

    def _send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = _json_bytes(payload)
        self.send_response(status)
        self.send_header("content-type", "application/json; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, status: HTTPStatus, message: str) -> None:
        self._send_json({"ok": False, "error": message}, status=status)


def run_dashboard(
    settings: Settings,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = False,
) -> None:
    DashboardHandler.settings = settings
    server = ThreadingHTTPServer((host, port), DashboardHandler)
    url = f"http://{host}:{port}"
    if open_browser:
        threading.Timer(0.25, lambda: webbrowser.open(url)).start()
    try:
        print(f"Watermelon Notion Agent UI: {url}")
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping UI server.")
    finally:
        server.server_close()
