from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

import security
from .runtime import AstraTaskRuntime, user_task_store
from .task_state import TaskRecord


BASE = Path(__file__).resolve().parents[1]
router = APIRouter(prefix="/astra", tags=["ASTRA"])


class TaskCreateRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=12000)


def _runtime() -> AstraTaskRuntime:
    root = security.user_storage(BASE)["root"]
    return AstraTaskRuntime(state=user_task_store(root))


def _public_task(task: TaskRecord) -> dict[str, Any]:
    return asdict(task)


@router.post("/tasks")
def create_task(request: TaskCreateRequest):
    try:
        task = _runtime().submit(request.goal)
        return {"ok": True, "task": _public_task(task)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, "ASTRA could not complete the task") from exc


@router.get("/tasks")
def list_tasks(
    limit: int = Query(default=20, ge=1, le=100),
    status: str | None = Query(default=None),
):
    try:
        tasks = _runtime().list_recent(limit=limit, status=status)
        return {"ok": True, "tasks": [_public_task(task) for task in tasks]}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/tasks/{task_id}/events")
def get_task_events(task_id: str, limit: int = Query(default=100, ge=1, le=500)):
    try:
        runtime = _runtime()
        runtime.get(task_id)
        return {"ok": True, "events": runtime.state.list_events(task_id, limit=limit)}
    except KeyError as exc:
        raise HTTPException(404, "ASTRA task not found") from exc


@router.get("/tasks/{task_id}")
def get_task(task_id: str):
    try:
        return {"ok": True, "task": _public_task(_runtime().get(task_id))}
    except KeyError as exc:
        raise HTTPException(404, "ASTRA task not found") from exc


@router.post("/tasks/{task_id}/pause")
def pause_task(task_id: str):
    try:
        task = _runtime().pause(task_id)
        return {"ok": True, "task": _public_task(task)}
    except KeyError as exc:
        raise HTTPException(404, "ASTRA task not found") from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/tasks/{task_id}/resume")
def resume_task(task_id: str):
    try:
        task = _runtime().resume(task_id)
        return {"ok": True, "task": _public_task(task)}
    except KeyError as exc:
        raise HTTPException(404, "ASTRA task not found") from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, "ASTRA could not resume the task") from exc
