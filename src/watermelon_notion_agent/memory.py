from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import CapabilitySpec, CapabilityStatus, ExecutionReport
from .recipes import OP_CATALOG


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dumps(value: Any) -> str:
    return json.dumps(value, default=str, sort_keys=True)


def _loads(value: str | None, default: Any = None) -> Any:
    if value is None:
        return default
    return json.loads(value)


class MemoryStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # PydanticAI executes sync tools on a worker thread, so the connection is
        # touched from a different thread than the one that created it. Tool calls
        # within a run are sequential, so cross-thread use is safe here.
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.migrate()
        self.seed_primitives()

    def close(self) -> None:
        self.conn.close()

    def migrate(self) -> None:
        self.conn.executescript(
            """
            create table if not exists execution_runs (
                id text primary key,
                instruction text not null,
                goal_type text not null,
                started_at text not null,
                ended_at text,
                success integer not null,
                api_calls integer not null,
                duration_ms real not null,
                planner_retries integer not null,
                validation_failures integer not null,
                report_json text not null,
                report_markdown text not null
            );

            create table if not exists execution_steps (
                id integer primary key autoincrement,
                run_id text not null,
                step_index integer not null,
                name text not null,
                capability text not null,
                status text not null,
                input_json text not null,
                output_json text not null,
                error text,
                recovery_action text,
                api_calls integer not null
            );

            create table if not exists capabilities (
                name text primary key,
                description text not null,
                input_schema text not null,
                recipe_json text not null,
                status text not null,
                synthesized integer not null,
                success_count integer not null default 0,
                failure_count integer not null default 0,
                avg_latency_ms real not null default 0,
                last_used_at text,
                created_at text not null,
                updated_at text not null
            );

            create table if not exists capability_attempts (
                id integer primary key autoincrement,
                capability_name text not null,
                run_id text,
                attempt_number integer not null,
                status text not null,
                reason text not null,
                recipe_json text not null,
                created_at text not null
            );

            create table if not exists learned_constraints (
                id integer primary key autoincrement,
                scope text not null,
                key text not null,
                value_json text not null,
                source_run_id text,
                created_at text not null,
                updated_at text not null,
                unique(scope, key)
            );

            create table if not exists metrics (
                id integer primary key autoincrement,
                run_id text not null,
                task_class text not null,
                api_calls integer not null,
                duration_ms real not null,
                planner_retries integer not null,
                validation_failures integer not null,
                synthesis_attempts integer not null default 0,
                created_at text not null
            );

            create table if not exists settings (
                key text primary key,
                value_json text not null,
                updated_at text not null
            );
            """
        )
        self._ensure_column("metrics", "synthesis_attempts", "integer not null default 0")
        self.conn.commit()

    def _ensure_column(self, table: str, column: str, ddl: str) -> None:
        existing = {row["name"] for row in self.conn.execute(f"pragma table_info({table})")}
        if column not in existing:
            self.conn.execute(f"alter table {table} add column {column} {ddl}")

    def seed_primitives(self) -> None:
        """Seed the real primitive ops the synthesizer composes from.

        Every entry in ``recipes.OP_CATALOG`` is a genuine, executable primitive.
        Seeding them as PRIMITIVE capabilities means ``capabilities list`` shows the
        actual building-block vocabulary before any run, and each synthesized domain
        capability is visibly a composition of exactly these ops.
        """
        for spec in OP_CATALOG.values():
            if self.get_capability(spec.name):
                continue
            self.upsert_capability(
                CapabilitySpec(
                    name=spec.name,
                    description=spec.description,
                    recipe=[{"op": spec.name}],
                    status=CapabilityStatus.PRIMITIVE,
                    synthesized=False,
                )
            )

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("select value_json from settings where key = ?", (key,)).fetchone()
        return _loads(row["value_json"], default) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        self.conn.execute(
            """
            insert into settings (key, value_json, updated_at)
            values (?, ?, ?)
            on conflict(key) do update set value_json = excluded.value_json, updated_at = excluded.updated_at
            """,
            (key, _dumps(value), _now()),
        )
        self.conn.commit()

    def get_capability(self, name: str) -> CapabilitySpec | None:
        row = self.conn.execute("select * from capabilities where name = ?", (name,)).fetchone()
        if not row:
            return None
        return CapabilitySpec(
            name=row["name"],
            description=row["description"],
            input_schema=_loads(row["input_schema"], {}),
            recipe=_loads(row["recipe_json"], []),
            status=CapabilityStatus(row["status"]),
            synthesized=bool(row["synthesized"]),
        )

    def list_capabilities(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            select name, description, status, synthesized, success_count, failure_count,
                   avg_latency_ms, last_used_at, recipe_json
            from capabilities
            order by synthesized asc, name asc
            """
        ).fetchall()
        result = []
        for row in rows:
            record = dict(row)
            recipe = _loads(record.pop("recipe_json"), [])
            record["recipe"] = [op.get("op") for op in recipe] if isinstance(recipe, list) else []
            result.append(record)
        return result

    def recent_capability_attempts(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            select capability_name, run_id, attempt_number, status, reason, recipe_json, created_at
            from capability_attempts
            order by id desc
            limit ?
            """,
            (limit,),
        ).fetchall()
        result = []
        for row in rows:
            record = dict(row)
            recipe = _loads(record.pop("recipe_json"), [])
            record["recipe_ops"] = (
                [op.get("op") for op in recipe] if isinstance(recipe, list) else []
            )
            result.append(record)
        return result

    def upsert_capability(self, spec: CapabilitySpec) -> None:
        now = _now()
        self.conn.execute(
            """
            insert into capabilities (
                name, description, input_schema, recipe_json, status, synthesized, created_at, updated_at
            ) values (?, ?, ?, ?, ?, ?, ?, ?)
            on conflict(name) do update set
                description = excluded.description,
                input_schema = excluded.input_schema,
                recipe_json = excluded.recipe_json,
                status = excluded.status,
                synthesized = excluded.synthesized,
                updated_at = excluded.updated_at
            """,
            (
                spec.name,
                spec.description,
                _dumps(spec.input_schema),
                _dumps(spec.recipe),
                spec.status.value,
                int(spec.synthesized),
                now,
                now,
            ),
        )
        self.conn.commit()

    def count_capability_attempts(self, capability_name: str) -> int:
        row = self.conn.execute(
            "select count(*) as n from capability_attempts where capability_name = ?",
            (capability_name,),
        ).fetchone()
        return int(row["n"]) if row else 0

    def record_capability_attempt(
        self,
        capability_name: str,
        *,
        run_id: str | None,
        attempt_number: int,
        status: str,
        reason: str,
        recipe: list[dict[str, Any]],
    ) -> None:
        self.conn.execute(
            """
            insert into capability_attempts
            (capability_name, run_id, attempt_number, status, reason, recipe_json, created_at)
            values (?, ?, ?, ?, ?, ?, ?)
            """,
            (capability_name, run_id, attempt_number, status, reason, _dumps(recipe), _now()),
        )
        self.conn.commit()

    def record_capability_use(self, name: str, success: bool, latency_ms: float = 0) -> None:
        row = self.conn.execute(
            "select success_count, failure_count, avg_latency_ms from capabilities where name = ?",
            (name,),
        ).fetchone()
        if not row:
            return
        success_count = row["success_count"] + (1 if success else 0)
        failure_count = row["failure_count"] + (0 if success else 1)
        total_successes = max(success_count, 1)
        avg_latency = (
            (row["avg_latency_ms"] * max(row["success_count"], 0)) + latency_ms
        ) / total_successes
        self.conn.execute(
            """
            update capabilities
            set success_count = ?, failure_count = ?, avg_latency_ms = ?, last_used_at = ?, updated_at = ?
            where name = ?
            """,
            (success_count, failure_count, avg_latency, _now(), _now(), name),
        )
        self.conn.commit()

    def learn_constraint(
        self, scope: str, key: str, value: Any, source_run_id: str | None = None
    ) -> None:
        now = _now()
        self.conn.execute(
            """
            insert into learned_constraints (scope, key, value_json, source_run_id, created_at, updated_at)
            values (?, ?, ?, ?, ?, ?)
            on conflict(scope, key) do update set
                value_json = excluded.value_json,
                source_run_id = excluded.source_run_id,
                updated_at = excluded.updated_at
            """,
            (scope, key, _dumps(value), source_run_id, now, now),
        )
        self.conn.commit()

    def get_constraint(self, scope: str, key: str, default: Any = None) -> Any:
        row = self.conn.execute(
            "select value_json from learned_constraints where scope = ? and key = ?",
            (scope, key),
        ).fetchone()
        return _loads(row["value_json"], default) if row else default

    def list_constraints(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "select scope, key, value_json, updated_at from learned_constraints order by updated_at desc"
        ).fetchall()
        return [
            {
                "scope": row["scope"],
                "key": row["key"],
                "value": _loads(row["value_json"], {}),
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def store_report(self, report: ExecutionReport) -> None:
        report_json = report.model_dump(mode="json")
        report_markdown = report.to_markdown()
        self.conn.execute(
            """
            insert into execution_runs
            (id, instruction, goal_type, started_at, ended_at, success, api_calls, duration_ms,
             planner_retries, validation_failures, report_json, report_markdown)
            values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                report.run_id,
                report.instruction,
                report.goal_type,
                report.started_at.isoformat(),
                report.ended_at.isoformat() if report.ended_at else None,
                int(report.success),
                report.api_calls,
                report.duration_ms,
                report.planner_retries,
                report.validation_failures,
                _dumps(report_json),
                report_markdown,
            ),
        )
        for step in report.steps:
            self.conn.execute(
                """
                insert into execution_steps
                (run_id, step_index, name, capability, status, input_json, output_json,
                 error, recovery_action, api_calls)
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.run_id,
                    step.index,
                    step.name,
                    step.capability,
                    step.status.value,
                    _dumps(step.inputs),
                    _dumps(step.output),
                    step.error,
                    step.recovery_action,
                    step.api_calls,
                ),
            )
        self.conn.execute(
            """
            insert into metrics
            (run_id, task_class, api_calls, duration_ms, planner_retries, validation_failures,
             synthesis_attempts, created_at)
            values (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                report.run_id,
                report.goal_type,
                report.api_calls,
                report.duration_ms,
                report.planner_retries,
                report.validation_failures,
                report.synthesis_attempts,
                _now(),
            ),
        )
        self.conn.commit()

    def latest_report(self) -> dict[str, Any] | None:
        row = self.conn.execute(
            "select report_json, report_markdown from execution_runs order by started_at desc limit 1"
        ).fetchone()
        if not row:
            return None
        return {"json": _loads(row["report_json"], {}), "markdown": row["report_markdown"]}

    def get_report(self, run_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "select report_json, report_markdown from execution_runs where id = ?",
            (run_id,),
        ).fetchone()
        if not row:
            return None
        return {"json": _loads(row["report_json"], {}), "markdown": row["report_markdown"]}

    def recent_runs(self, limit: int = 5) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            select id, instruction, goal_type, success, api_calls, duration_ms, planner_retries,
                   validation_failures, started_at
            from execution_runs
            order by started_at desc
            limit ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def distinct_task_classes(self, limit: int = 12) -> list[str]:
        """Task classes seen in metrics, most-recently-active first.

        Replaces the old hard-coded {create_task, triage_report, stale_backlog_review}
        list now that runs are classified by what the agent actually did.
        """
        rows = self.conn.execute(
            """
            select task_class, max(created_at) as last_seen
            from metrics
            group by task_class
            order by last_seen desc
            limit ?
            """,
            (limit,),
        ).fetchall()
        return [row["task_class"] for row in rows]

    def metrics_for(self, task_class: str, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            select run_id, task_class, api_calls, duration_ms, planner_retries,
                   validation_failures, synthesis_attempts, created_at
            from metrics
            where task_class = ?
            order by created_at asc
            limit ?
            """,
            (task_class, limit),
        ).fetchall()
        return [dict(row) for row in rows]
