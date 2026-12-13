from __future__ import annotations

import json

import pytest

from astra.orchestrator import PersistentOrchestrator
from astra.planner import AdaptivePlanner, PlanError
from astra.task_state import TaskStateStore


class FakeProvider:
    def __init__(self, plan):
        self.plan = plan

    def create(self, **kwargs):
        return {"output_text": json.dumps(self.plan)}

    @staticmethod
    def output_text(response):
        return response["output_text"]


def valid_plan():
    return {
        "goal": "demo",
        "steps": [
            {
                "id": "step_1",
                "title": "First",
                "instructions": "Do first",
                "depends_on": [],
                "success_criteria": ["output exists"],
            },
            {
                "id": "step_2",
                "title": "Second",
                "instructions": "Do second",
                "depends_on": ["step_1"],
                "success_criteria": ["verified"],
            },
        ],
    }


def test_task_state_survives_store_reopen(tmp_path):
    path = tmp_path / "tasks.sqlite3"
    store = TaskStateStore(path)
    task = store.create("Build a thing")
    store.update(task.id, status="paused", plan={"steps": []})
    reopened = TaskStateStore(path).get(task.id)
    assert reopened.status == "paused"
    assert reopened.goal == "Build a thing"


def test_planner_rejects_dependency_cycle():
    plan = valid_plan()
    plan["steps"][0]["depends_on"] = ["step_2"]
    with pytest.raises(PlanError, match="cycle"):
        AdaptivePlanner(FakeProvider(plan)).validate(plan)


def test_orchestrator_executes_and_persists_checkpoints(tmp_path):
    state = TaskStateStore(tmp_path / "tasks.sqlite3")
    planner = AdaptivePlanner(FakeProvider(valid_plan()))
    executed = []

    def executor(step, task):
        executed.append(step["id"])
        return {"ok": True, "step": step["id"]}

    orchestrator = PersistentOrchestrator(
        state=state,
        planner=planner,
        executor=executor,
        verifier=lambda step, output: output.get("ok") is True,
    )
    task = orchestrator.submit("Complete the demo")
    assert task.status == "completed"
    assert executed == ["step_1", "step_2"]
    assert task.result["completed_steps"] == ["step_1", "step_2"]


def test_orchestrator_retries_failed_verification(tmp_path):
    state = TaskStateStore(tmp_path / "tasks.sqlite3")
    planner = AdaptivePlanner(FakeProvider(valid_plan()))
    attempts = {"count": 0}

    def executor(step, task):
        attempts["count"] += 1
        return {"ok": attempts["count"] > 1}

    orchestrator = PersistentOrchestrator(
        state=state,
        planner=planner,
        executor=executor,
        verifier=lambda step, output: output["ok"],
        max_attempts=2,
    )
    result = orchestrator.submit("Retry a step")
    assert result.status == "completed"
    assert attempts["count"] == 3
