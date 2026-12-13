from __future__ import annotations

import json

import pytest

from astra.orchestrator import PersistentOrchestrator
from astra.planner import AdaptivePlanner, PlanError
from astra.runtime import AstraTaskRuntime, user_task_store
from astra.task_state import TaskStateStore


class FakeProvider:
    def __init__(self, plan=None, outputs=None):
        self.plan = plan or {
            "goal": "test goal",
            "steps": [{
                "id": "step_1",
                "title": "Draft",
                "instructions": "Produce a concise draft",
                "kind": "reasoning",
                "depends_on": [],
                "success_criteria": ["A non-empty draft exists"],
            }],
        }
        self.outputs = list(outputs or ["Draft complete"])
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            return {"output_text": json.dumps(self.plan)}
        return {"output_text": self.outputs.pop(0)}

    @staticmethod
    def output_text(response):
        return response.get("output_text", "")


def test_task_store_lists_recent_and_filters_status(tmp_path):
    store = TaskStateStore(tmp_path / "tasks.sqlite3")
    first = store.create("first")
    store.update(first.id, status="completed")
    second = store.create("second")
    store.update(second.id, status="failed")

    assert [item.id for item in store.list_recent(limit=10)] == [second.id, first.id]
    assert [item.id for item in store.list_recent(status="completed")] == [first.id]


def test_task_store_path_is_separate_per_user(tmp_path):
    first = user_task_store(tmp_path / "user-a")
    second = user_task_store(tmp_path / "user-b")
    a = first.create("private A")
    b = second.create("private B")

    assert first.get(a.id).goal == "private A"
    assert second.get(b.id).goal == "private B"
    with pytest.raises(KeyError):
        second.get(a.id)


def test_task_runtime_plans_executes_and_persists(tmp_path):
    provider = FakeProvider(outputs=[
        "Draft complete",
        '{"passed": true, "reason": "The draft is present."}',
    ])
    state = TaskStateStore(tmp_path / "tasks.sqlite3")
    runtime = AstraTaskRuntime(state=state, provider=provider)

    task = runtime.submit("Create a draft")

    assert task.status == "completed"
    assert task.result["completed_steps"] == ["step_1"]
    assert task.result["step_results"]["step_1"]["output"] == "Draft complete"
    assert len(provider.calls) == 3


def test_planner_rejects_tool_outside_allowlist():
    plan = {
        "goal": "bad plan",
        "steps": [{
            "id": "step_1",
            "title": "Run a command",
            "instructions": "Run arbitrary shell",
            "kind": "tool",
            "tool_name": "shell.exec",
            "arguments": {"command": "id"},
            "depends_on": [],
            "success_criteria": ["command ran"],
        }],
    }
    with pytest.raises(PlanError, match="outside the allowlist"):
        AdaptivePlanner(FakeProvider()).validate(plan)


def test_orchestrator_retries_executor_exception(tmp_path):
    state = TaskStateStore(tmp_path / "tasks.sqlite3")
    planner = AdaptivePlanner(FakeProvider())
    attempts = {"count": 0}

    def executor(step, task):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise TimeoutError("temporary")
        return {"ok": True}

    runner = PersistentOrchestrator(
        state=state,
        planner=planner,
        executor=executor,
        verifier=lambda step, output: output.get("ok") is True,
        max_attempts=2,
    )
    result = runner.submit("Retry safely")

    assert result.status == "completed"
    assert attempts["count"] == 2


def test_astra_api_exposes_authenticated_task_routes():
    from astra.api import router

    paths = {route.path for route in router.routes}
    assert {
        "/astra/status",
        "/astra/tasks",
        "/astra/tasks/{task_id}",
        "/astra/tasks/{task_id}/events",
        "/astra/tasks/{task_id}/pause",
        "/astra/tasks/{task_id}/resume",
    }.issubset(paths)

def test_orchestrator_pauses_at_checkpoint_and_resumes(tmp_path):
    plan = {
        "goal": "pause and resume",
        "steps": [
            {
                "id": "step_1",
                "title": "First",
                "instructions": "First step",
                "kind": "reasoning",
                "depends_on": [],
                "success_criteria": ["done"],
            },
            {
                "id": "step_2",
                "title": "Second",
                "instructions": "Second step",
                "kind": "reasoning",
                "depends_on": ["step_1"],
                "success_criteria": ["done"],
            },
        ],
    }
    state = TaskStateStore(tmp_path / "tasks.sqlite3")
    planner = AdaptivePlanner(FakeProvider(plan))
    executed = []

    def executor(step, task):
        executed.append(step["id"])
        if step["id"] == "step_1":
            state.update(task.id, status="paused")
        return {"ok": True}

    runner = PersistentOrchestrator(
        state=state,
        planner=planner,
        executor=executor,
        verifier=lambda step, output: output.get("ok") is True,
    )
    paused = runner.submit("Pause safely")
    assert paused.status == "paused"
    assert executed == ["step_1"]

    completed = runner.resume(paused.id)
    assert completed.status == "completed"
    assert executed == ["step_1", "step_2"]

def test_task_resume_claim_rejects_fresh_running_task(tmp_path):
    store = TaskStateStore(tmp_path / "tasks.sqlite3")
    task = store.create("still running")
    store.update(
        task.id,
        status="running",
        plan={
            "goal": "still running",
            "steps": [{
                "id": "step_1",
                "title": "Work",
                "instructions": "Do work",
                "depends_on": [],
                "success_criteria": ["done"],
            }],
            "execution": {},
        },
    )
    with pytest.raises(ValueError, match="cannot be resumed"):
        store.claim_for_resume(task.id)

def test_task_runtime_executes_only_registered_read_only_tool(tmp_path, monkeypatch):
    from astra import runtime as runtime_module

    plan = {
        "goal": "inspect current audio",
        "steps": [{
            "id": "step_1",
            "title": "Read current intelligence",
            "instructions": "Retrieve the current user's music intelligence report",
            "kind": "tool",
            "tool_name": "music.get_current_intelligence_report",
            "arguments": {},
            "depends_on": [],
            "success_criteria": ["A structured report is returned"],
        }],
    }
    called = []
    monkeypatch.setattr(
        runtime_module,
        "execute_tool",
        lambda name, arguments: called.append((name, arguments)) or {"status": "ok", "technical": {"bpm": 120}},
    )
    runtime = AstraTaskRuntime(
        state=TaskStateStore(tmp_path / "tasks.sqlite3"),
        provider=FakeProvider(plan),
    )

    task = runtime.submit("Inspect my current audio")

    assert task.status == "completed"
    assert called == [("music.get_current_intelligence_report", {})]
    assert task.result["step_results"]["step_1"]["result"]["technical"]["bpm"] == 120


def test_planner_validates_tool_arguments_against_schema():
    from agents.tools.registry import get_tool_specs

    tools = get_tool_specs(["music.diagnose_vocal_in_section"])
    planner = AdaptivePlanner(FakeProvider(), allowed_tools=tools)
    plan = {
        "goal": "diagnose a section",
        "steps": [{
            "id": "step_1",
            "title": "Diagnose",
            "instructions": "Analyze the section",
            "kind": "tool",
            "tool_name": "music.diagnose_vocal_in_section",
            "arguments": {"section_start_sec": -2},
            "depends_on": [],
            "success_criteria": ["A diagnosis is returned"],
        }],
    }
    with pytest.raises(PlanError, match="below its minimum"):
        planner.validate(plan)

def test_planner_reorders_steps_by_dependencies():
    plan = {
        "goal": "ordered plan",
        "steps": [
            {
                "id": "step_2",
                "title": "Second",
                "instructions": "Do second",
                "depends_on": ["step_1"],
                "success_criteria": ["second is complete"],
            },
            {
                "id": "step_1",
                "title": "First",
                "instructions": "Do first",
                "depends_on": [],
                "success_criteria": ["first is complete"],
            },
        ],
    }
    validated = AdaptivePlanner(FakeProvider()).validate(plan)
    assert [step["id"] for step in validated["steps"]] == ["step_1", "step_2"]

def test_task_runtime_records_audit_events(tmp_path):
    provider = FakeProvider(outputs=[
        "Draft complete",
        '{"passed": true, "reason": "The draft is present."}',
    ])
    state = TaskStateStore(tmp_path / "tasks.sqlite3")
    runtime = AstraTaskRuntime(state=state, provider=provider)

    task = runtime.submit("Create a draft")
    events = state.list_events(task.id)

    names = [event["event"] for event in events]
    assert names[0] == "task.created"
    assert "task.step_selected" in names
    assert "step.completed" in names
    assert names[-1] == "task.status_changed"

def test_planning_failure_is_persisted_as_failed_task(tmp_path):
    provider = FakeProvider(plan={"goal": "broken", "steps": []})
    state = TaskStateStore(tmp_path / "tasks.sqlite3")
    runtime = AstraTaskRuntime(state=state, provider=provider)

    task = runtime.submit("Create a plan")

    assert task.status == "failed"
    assert task.error
    assert any(event["event"] == "task.planning_failed" for event in state.list_events(task.id))
