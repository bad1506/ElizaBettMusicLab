from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class TaskRecord:
    id: str
    goal: str
    status: str
    plan: dict[str, Any]
    current_step: str | None
    result: dict[str, Any] | None
    error: str | None
    created_at: str
    updated_at: str


class TaskStateStore:
    """SQLite task state. Deployments should pass a per-user durable path."""

    STATUSES = {"queued", "planning", "running", "paused", "completed", "failed"}

    def __init__(self, database: str | Path = "data/astra_tasks.sqlite3") -> None:
        self.database = str(database)
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        with self._session() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS astra_tasks (
                    id TEXT PRIMARY KEY,
                    goal TEXT NOT NULL,
                    status TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    current_step TEXT,
                    result_json TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            db.execute("CREATE INDEX IF NOT EXISTS idx_astra_tasks_status ON astra_tasks(status)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_astra_tasks_updated ON astra_tasks(updated_at DESC)")
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS astra_task_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL REFERENCES astra_tasks(id) ON DELETE CASCADE,
                    event TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            db.execute("CREATE INDEX IF NOT EXISTS idx_astra_task_events_task ON astra_task_events(task_id, id)")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def _session(self):
        db = self._connect()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def create(self, goal: str) -> TaskRecord:
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("Task goal must not be empty")
        now = _now()
        record = TaskRecord(
            id=uuid.uuid4().hex,
            goal=goal.strip(),
            status="queued",
            plan={},
            current_step=None,
            result=None,
            error=None,
            created_at=now,
            updated_at=now,
        )
        with self._session() as db:
            db.execute(
                """INSERT INTO astra_tasks
                (id, goal, status, plan_json, current_step, result_json, error, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (record.id, record.goal, record.status, "{}", None, None, None, now, now),
            )
            db.execute(
                "INSERT INTO astra_task_events (task_id, event, details_json, created_at) VALUES (?, ?, ?, ?)",
                (record.id, "task.created", json.dumps({"status": "queued"}), now),
            )
        return record

    def get(self, task_id: str) -> TaskRecord:
        with self._session() as db:
            row = db.execute("SELECT * FROM astra_tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(f"Unknown ASTRA task: {task_id}")
        return self._from_row(row)

    def list_recent(self, *, limit: int = 20, status: str | None = None) -> list[TaskRecord]:
        limit = max(1, min(int(limit), 100))
        if status is not None and status not in self.STATUSES:
            raise ValueError("Invalid task status")
        with self._session() as db:
            if status:
                rows = db.execute(
                    "SELECT * FROM astra_tasks WHERE status = ? ORDER BY updated_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM astra_tasks ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._from_row(row) for row in rows]


    def pause_if_active(self, task_id: str) -> TaskRecord:
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM astra_tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                raise KeyError(f"Unknown ASTRA task: {task_id}")
            if row["status"] != "running":
                raise ValueError(f"Task can only be paused while running, current status: {row['status']}")
            now = _now()
            db.execute(
                "UPDATE astra_tasks SET status = ?, updated_at = ? WHERE id = ?",
                ("paused", now, task_id),
            )
            db.execute(
                "INSERT INTO astra_task_events (task_id, event, details_json, created_at) VALUES (?, ?, ?, ?)",
                (task_id, "task.paused", json.dumps({"from": row["status"]}), now),
            )
        return self.get(task_id)

    def claim_for_resume(self, task_id: str, *, stale_after_seconds: int = 900) -> TaskRecord:
        stale_after_seconds = max(60, min(int(stale_after_seconds), 86400))
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=stale_after_seconds)
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT status, plan_json, updated_at FROM astra_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown ASTRA task: {task_id}")
            if not json.loads(row["plan_json"] or "{}").get("steps"):
                raise ValueError("Task has no persisted plan")
            status = row["status"]
            resumable = status in {"paused", "failed"}
            if status in {"queued", "planning", "running"}:
                try:
                    updated = datetime.fromisoformat(row["updated_at"])
                    resumable = updated < cutoff
                except (TypeError, ValueError):
                    resumable = False
            if not resumable:
                raise ValueError(f"Task cannot be resumed from status: {status}")
            now = _now()
            db.execute(
                "UPDATE astra_tasks SET status = ?, error = NULL, updated_at = ? WHERE id = ?",
                ("running", now, task_id),
            )
            db.execute(
                "INSERT INTO astra_task_events (task_id, event, details_json, created_at) VALUES (?, ?, ?, ?)",
                (task_id, "task.resumed", json.dumps({"from": status}), now),
            )
        return self.get(task_id)

    def record_event(self, task_id: str, event: str, details: dict[str, Any] | None = None) -> None:
        if not isinstance(event, str) or not event.strip() or len(event) > 80:
            raise ValueError("Invalid task event name")
        payload = details or {}
        if not isinstance(payload, dict):
            raise ValueError("Task event details must be an object")
        serialized = json.dumps(payload, ensure_ascii=False, default=str)
        if len(serialized) > 4000:
            raise ValueError("Task event details are too large")
        with self._session() as db:
            exists = db.execute("SELECT 1 FROM astra_tasks WHERE id = ?", (task_id,)).fetchone()
            if exists is None:
                raise KeyError(f"Unknown ASTRA task: {task_id}")
            db.execute(
                "INSERT INTO astra_task_events (task_id, event, details_json, created_at) VALUES (?, ?, ?, ?)",
                (task_id, event.strip(), serialized, _now()),
            )

    def list_events(self, task_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._session() as db:
            exists = db.execute("SELECT 1 FROM astra_tasks WHERE id = ?", (task_id,)).fetchone()
            if exists is None:
                raise KeyError(f"Unknown ASTRA task: {task_id}")
            rows = db.execute(
                "SELECT id, event, details_json, created_at FROM astra_task_events WHERE task_id = ? ORDER BY id DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "event": row["event"],
                "details": json.loads(row["details_json"]),
                "created_at": row["created_at"],
            }
            for row in reversed(rows)
        ]

    def update(self, task_id: str, **changes: Any) -> TaskRecord:
        allowed = {"status", "plan", "current_step", "result", "error"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"Unsupported task fields: {sorted(unknown)}")
        if "status" in changes and changes["status"] not in self.STATUSES:
            raise ValueError("Invalid task status")
        columns: dict[str, Any] = {}
        for key, value in changes.items():
            if key == "plan":
                columns["plan_json"] = json.dumps(value, ensure_ascii=False, default=str)
            elif key == "result":
                columns["result_json"] = None if value is None else json.dumps(value, ensure_ascii=False, default=str)
            else:
                columns[key] = value
        columns["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in columns)
        with self._session() as db:
            previous = db.execute("SELECT status FROM astra_tasks WHERE id = ?", (task_id,)).fetchone()
            if previous is None:
                raise KeyError(f"Unknown ASTRA task: {task_id}")
            cursor = db.execute(
                f"UPDATE astra_tasks SET {assignments} WHERE id = ?",
                (*columns.values(), task_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Unknown ASTRA task: {task_id}")
            if "status" in changes and changes["status"] != previous["status"]:
                db.execute(
                    "INSERT INTO astra_task_events (task_id, event, details_json, created_at) VALUES (?, ?, ?, ?)",
                    (
                        task_id,
                        "task.status_changed",
                        json.dumps({"from": previous["status"], "to": changes["status"]}),
                        columns["updated_at"],
                    ),
                )
            if "current_step" in changes and changes["current_step"]:
                db.execute(
                    "INSERT INTO astra_task_events (task_id, event, details_json, created_at) VALUES (?, ?, ?, ?)",
                    (
                        task_id,
                        "task.step_selected",
                        json.dumps({"step_id": changes["current_step"]}),
                        columns["updated_at"],
                    ),
                )
        return self.get(task_id)

    @staticmethod
    def _from_row(row: sqlite3.Row) -> TaskRecord:
        return TaskRecord(
            id=row["id"],
            goal=row["goal"],
            status=row["status"],
            plan=json.loads(row["plan_json"] or "{}"),
            current_step=row["current_step"],
            result=json.loads(row["result_json"]) if row["result_json"] else None,
            error=row["error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
