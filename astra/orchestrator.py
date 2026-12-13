from __future__ import annotations

from typing import Any, Callable

from .planner import AdaptivePlanner
from .task_state import TaskRecord, TaskStateStore


StepExecutor = Callable[[dict[str, Any], TaskRecord], dict[str, Any]]
StepVerifier = Callable[[dict[str, Any], dict[str, Any]], bool]


class OrchestrationError(RuntimeError):
    """Raised when an ASTRA task cannot be completed safely."""


class PersistentOrchestrator:
    """Durable, bounded execution loop.

    The executor is injected deliberately: this first release does not grant
    model-generated plans direct shell, filesystem, browser, or payment access.
    Those capabilities will be added through separately permissioned adapters.
    """

    def __init__(
        self,
        *,
        state: TaskStateStore,
        planner: AdaptivePlanner,
        executor: StepExecutor,
        verifier: StepVerifier,
        max_attempts: int = 2,
    ) -> None:
        self.state = state
        self.planner = planner
        self.executor = executor
        self.verifier = verifier
        self.max_attempts = max(1, min(int(max_attempts), 5))

    def submit(self, goal: str) -> TaskRecord:
        task = self.state.create(goal)
        self.state.update(task.id, status="planning")
        try:
            plan = self.planner.plan(goal)
        except Exception as exc:
            self.state.update(task.id, status="failed", error=str(exc)[:1000])
            self.state.record_event(
                task.id,
                "task.planning_failed",
                {"error_type": type(exc).__name__},
            )
            return self.state.get(task.id)
        self.state.update(task.id, status="running", plan=plan)
        return self.run(task.id)

    def pause(self, task_id: str) -> TaskRecord:
        try:
            return self.state.pause_if_active(task_id)
        except ValueError as exc:
            raise OrchestrationError(str(exc)) from exc

    def resume(self, task_id: str) -> TaskRecord:
        try:
            self.state.claim_for_resume(task_id)
        except ValueError as exc:
            raise OrchestrationError(str(exc)) from exc
        return self.run(task_id)

    def run(self, task_id: str) -> TaskRecord:
        task = self.state.get(task_id)
        if not task.plan:
            raise OrchestrationError("Task has no plan")
        execution = dict(task.plan.get("execution") or {})
        steps = task.plan["steps"]

        try:
            for step in steps:
                latest_state = self.state.get(task_id)
                if latest_state.status == "paused":
                    return latest_state
                step_id = step["id"]
                if execution.get(step_id, {}).get("status") == "completed":
                    continue
                unmet = [
                    dep for dep in step.get("depends_on", [])
                    if execution.get(dep, {}).get("status") != "completed"
                ]
                if unmet:
                    raise OrchestrationError(
                        f"Dependencies not completed for {step_id}: {', '.join(unmet)}"
                    )
                self.state.update(task_id, current_step=step_id)
                latest = self.state.get(task_id)
                last_error: str | None = None
                for attempt in range(1, self.max_attempts + 1):
                    try:
                        output = self.executor(step, latest)
                        if not isinstance(output, dict):
                            raise OrchestrationError("Step executor must return an object")
                        if not self.verifier(step, output):
                            raise OrchestrationError("Step output did not satisfy success criteria")
                        execution[step_id] = {
                            "status": "completed",
                            "attempts": attempt,
                            "output": output,
                        }
                        plan = dict(self.state.get(task_id).plan)
                        plan["execution"] = execution
                        self.state.update(task_id, plan=plan)
                        self.state.record_event(
                            task_id,
                            "step.completed",
                            {"step_id": step_id, "attempt": attempt, "kind": step.get("kind", "reasoning")},
                        )
                        break
                    except Exception as exc:
                        last_error = f"{type(exc).__name__}: {str(exc)[:300]}"
                        self.state.record_event(
                            task_id,
                            "step.retry",
                            {"step_id": step_id, "attempt": attempt, "error_type": type(exc).__name__},
                        )
                else:
                    execution[step_id] = {
                        "status": "failed",
                        "attempts": self.max_attempts,
                        "error": last_error,
                    }
                    plan = dict(self.state.get(task_id).plan)
                    plan["execution"] = execution
                    self.state.update(task_id, plan=plan, status="failed", error=last_error)
                    self.state.record_event(
                        task_id,
                        "step.failed",
                        {"step_id": step_id, "attempts": self.max_attempts},
                    )
                    return self.state.get(task_id)

            final = {
                "goal": task.goal,
                "completed_steps": [
                    step_id for step_id, item in execution.items()
                    if item.get("status") == "completed"
                ],
                "step_results": {
                    step_id: item.get("output")
                    for step_id, item in execution.items()
                    if item.get("status") == "completed"
                },
            }
            plan = dict(self.state.get(task_id).plan)
            plan["execution"] = execution
            return self.state.update(
                task_id,
                status="completed",
                plan=plan,
                current_step=None,
                result=final,
                error=None,
            )
        except Exception as exc:
            current = self.state.get(task_id)
            self.state.update(
                task_id,
                status="failed",
                plan={**current.plan, "execution": execution},
                error=str(exc)[:1000],
            )
            self.state.record_event(
                task_id,
                "task.execution_failed",
                {"error_type": type(exc).__name__},
            )
            return self.state.get(task_id)
