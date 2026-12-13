from __future__ import annotations

import json
from typing import Any, Protocol


class TextGenerator(Protocol):
    def create(self, *, instructions: str, input: str, mode: str = "DEEP", **kwargs: Any) -> dict[str, Any]: ...
    def output_text(self, response: dict[str, Any]) -> str: ...


class PlanError(ValueError):
    """Raised when a generated task plan is invalid."""


class AdaptivePlanner:
    """Creates a bounded, machine-checkable execution plan."""

    INSTRUCTIONS = """You are ASTRA's task planner.
Return only valid JSON with this shape:
{
  "goal": "short restatement",
  "steps": [
    {
      "id": "step_1",
      "title": "short title",
      "instructions": "concrete action",
      "depends_on": [],
      "success_criteria": ["observable condition"]
    }
  ]
}
Create the smallest complete plan. Use 1-12 steps. Dependencies must refer
to other step IDs. Do not include hidden reasoning or private chain-of-thought.
Do not request or assume permissions. Mark external approvals as prerequisites
in the relevant step's success criteria. Every step needs observable criteria."""

    def __init__(self, provider: TextGenerator, *, max_steps: int = 12) -> None:
        self.provider = provider
        self.max_steps = max(1, min(int(max_steps), 12))

    def plan(self, goal: str) -> dict[str, Any]:
        response = self.provider.create(
            instructions=self.INSTRUCTIONS,
            input=f"User goal:\n{goal}",
            mode="DEEP",
        )
        raw = self.provider.output_text(response)
        try:
            data = json.loads(raw)
        except (TypeError, json.JSONDecodeError) as exc:
            raise PlanError("Planner returned invalid JSON") from exc
        return self.validate(data)

    def validate(self, plan: Any) -> dict[str, Any]:
        if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list):
            raise PlanError("Plan must contain a steps array")
        steps = plan["steps"]
        if not 1 <= len(steps) <= self.max_steps:
            raise PlanError(f"Plan must contain 1-{self.max_steps} steps")
        ids: set[str] = set()
        for step in steps:
            if not isinstance(step, dict):
                raise PlanError("Each plan step must be an object")
            step_id = step.get("id")
            if not isinstance(step_id, str) or not step_id.strip() or step_id in ids:
                raise PlanError("Step IDs must be unique non-empty strings")
            ids.add(step_id)
            for field in ("title", "instructions"):
                if not isinstance(step.get(field), str) or not step[field].strip():
                    raise PlanError(f"Step {step_id} requires {field}")
            if not isinstance(step.get("depends_on", []), list):
                raise PlanError(f"Step {step_id} dependencies must be an array")
            if not isinstance(step.get("success_criteria"), list) or not step["success_criteria"]:
                raise PlanError(f"Step {step_id} requires success criteria")
        for step in steps:
            deps = step.get("depends_on", [])
            if len(set(deps)) != len(deps) or any(dep not in ids for dep in deps):
                raise PlanError(f"Step {step['id']} has unknown or duplicate dependencies")
            if step["id"] in deps:
                raise PlanError(f"Step {step['id']} cannot depend on itself")
        self._assert_acyclic(steps)
        return {
            "goal": str(plan.get("goal") or "").strip(),
            "steps": steps,
            "execution": {},
        }

    @staticmethod
    def _assert_acyclic(steps: list[dict[str, Any]]) -> None:
        dependencies = {step["id"]: set(step.get("depends_on", [])) for step in steps}
        visited: set[str] = set()
        active: set[str] = set()

        def visit(node: str) -> None:
            if node in active:
                raise PlanError("Plan contains a dependency cycle")
            if node in visited:
                return
            active.add(node)
            for dependency in dependencies[node]:
                visit(dependency)
            active.remove(node)
            visited.add(node)

        for node in dependencies:
            visit(node)
