from __future__ import annotations

import json
from typing import Any, Protocol


class TextGenerator(Protocol):
    def create(self, *, instructions: str, input: str | list[dict[str, Any]], mode: str = "DEEP", **kwargs: Any) -> dict[str, Any]: ...
    def output_text(self, response: dict[str, Any]) -> str: ...


class PlanError(ValueError):
    """Raised when a generated task plan is invalid."""


class AdaptivePlanner:
    """Builds bounded plans whose tool steps are constrained to an allowlist."""

    INSTRUCTIONS = """You are ASTRA's task planner.
Return only valid JSON:
{
  "goal": "short restatement",
  "steps": [
    {
      "id": "step_1",
      "title": "short title",
      "instructions": "concrete action",
      "kind": "reasoning",
      "tool_name": null,
      "arguments": {},
      "depends_on": [],
      "success_criteria": ["observable condition"]
    }
  ]
}
Use kind="reasoning" for analysis or drafting. Use kind="tool" only when one
of the supplied available_tools directly performs the step. For tool steps,
tool_name must exactly match an available tool and arguments must be a JSON
object matching its schema. Never invent tools, tool names, capabilities,
permissions, external actions, or results. If no supplied tool is appropriate,
use reasoning and clearly state any limitation. Create the smallest complete
plan, 1-12 steps. Dependencies must refer to other step IDs. Do not include
hidden reasoning or private chain-of-thought. Do not request or assume
permissions. Every step needs observable success criteria."""

    def __init__(
        self,
        provider: TextGenerator,
        *,
        max_steps: int = 12,
        allowed_tools: list[dict[str, Any]] | None = None,
    ) -> None:
        self.provider = provider
        self.max_steps = max(1, min(int(max_steps), 12))
        self.allowed_tools = {
            str(item.get("name")): item
            for item in (allowed_tools or [])
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        }

    def plan(self, goal: str) -> dict[str, Any]:
        if not isinstance(goal, str) or not goal.strip():
            raise PlanError("Goal must not be empty")
        request = {
            "goal": goal.strip()[:12000],
            "available_tools": [
                {
                    "name": name,
                    "description": str(spec.get("description") or "")[:500],
                    "parameters": spec.get("parameters") or {},
                }
                for name, spec in self.allowed_tools.items()
            ],
        }
        response = self.provider.create(
            instructions=self.INSTRUCTIONS,
            input=json.dumps(request, ensure_ascii=False),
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
        normalized: list[dict[str, Any]] = []
        for step in steps:
            if not isinstance(step, dict):
                raise PlanError("Each plan step must be an object")
            step_id = step.get("id")
            if not isinstance(step_id, str) or not step_id.strip() or len(step_id) > 80 or step_id in ids:
                raise PlanError("Step IDs must be unique non-empty strings of at most 80 characters")
            ids.add(step_id)
            for field in ("title", "instructions"):
                if not isinstance(step.get(field), str) or not step[field].strip():
                    raise PlanError(f"Step {step_id} requires {field}")
            if len(step["title"]) > 200 or len(step["instructions"]) > 4000:
                raise PlanError(f"Step {step_id} exceeds text limits")
            deps = step.get("depends_on", [])
            if not isinstance(deps, list) or not all(isinstance(dep, str) for dep in deps):
                raise PlanError(f"Step {step_id} dependencies must be string IDs")
            criteria = step.get("success_criteria")
            if not isinstance(criteria, list) or not criteria or not all(isinstance(item, str) and item.strip() for item in criteria):
                raise PlanError(f"Step {step_id} requires non-empty success criteria")
            kind = step.get("kind", "reasoning")
            if not isinstance(kind, str) or kind not in {"reasoning", "tool"}:
                raise PlanError(f"Step {step_id} has an unsupported kind")
            tool_name = step.get("tool_name")
            arguments = step.get("arguments", {})
            if kind == "tool":
                if not isinstance(tool_name, str) or tool_name not in self.allowed_tools:
                    raise PlanError(f"Step {step_id} selected a tool outside the allowlist")
                if not isinstance(arguments, dict):
                    raise PlanError(f"Step {step_id} tool arguments must be an object")
                if len(json.dumps(arguments, ensure_ascii=False, default=str)) > 16000:
                    raise PlanError(f"Step {step_id} tool arguments are too large")
                self._validate_arguments(
                    self.allowed_tools[tool_name].get("parameters") or {},
                    arguments,
                    f"Step {step_id} arguments",
                )
            else:
                tool_name = None
                arguments = {}
            if len(deps) > self.max_steps:
                raise PlanError(f"Step {step_id} has too many dependencies")
            if len(criteria) > 8 or any(len(item) > 500 for item in criteria):
                raise PlanError(f"Step {step_id} success criteria exceed limits")
            normalized.append({
                "id": step_id,
                "title": step["title"],
                "instructions": step["instructions"],
                "kind": kind,
                "tool_name": tool_name,
                "arguments": arguments,
                "depends_on": deps,
                "success_criteria": criteria,
            })
        for step in normalized:
            deps = step["depends_on"]
            if len(set(deps)) != len(deps) or any(dep not in ids for dep in deps):
                raise PlanError(f"Step {step['id']} has unknown or duplicate dependencies")
            if step["id"] in deps:
                raise PlanError(f"Step {step['id']} cannot depend on itself")
        self._assert_acyclic(normalized)
        normalized = self._topological_order(normalized)
        goal = plan.get("goal")
        if not isinstance(goal, str) or not goal.strip():
            raise PlanError("Plan goal must not be empty")
        return {
            "goal": goal.strip()[:12000],
            "steps": normalized,
            "execution": {},
        }



    @staticmethod
    def _topological_order(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
        remaining = {step["id"]: step for step in steps}
        completed: set[str] = set()
        ordered: list[dict[str, Any]] = []
        while remaining:
            ready = [
                step for step in steps
                if step["id"] in remaining
                and set(step.get("depends_on", [])) <= completed
            ]
            if not ready:
                raise PlanError("Plan cannot be ordered by dependencies")
            for step in ready:
                ordered.append(step)
                completed.add(step["id"])
                remaining.pop(step["id"])
        return ordered

    @classmethod
    def _validate_arguments(cls, schema: dict[str, Any], value: Any, path: str) -> None:
        expected = schema.get("type")
        type_checks = {
            "object": lambda item: isinstance(item, dict),
            "array": lambda item: isinstance(item, list),
            "string": lambda item: isinstance(item, str),
            "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
            "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
            "boolean": lambda item: isinstance(item, bool),
        }
        check = type_checks.get(expected)
        if check and not check(value):
            raise PlanError(f"{path} must be {expected}")
        if "enum" in schema and value not in schema["enum"]:
            raise PlanError(f"{path} is not an allowed value")
        if expected == "object":
            properties = schema.get("properties") or {}
            required = schema.get("required") or []
            missing = [key for key in required if key not in value]
            if missing:
                raise PlanError(f"{path} is missing required fields: {', '.join(missing)}")
            if schema.get("additionalProperties") is False:
                unknown = set(value) - set(properties)
                if unknown:
                    raise PlanError(f"{path} contains unsupported fields: {', '.join(sorted(unknown))}")
            for key, item in value.items():
                if key in properties:
                    cls._validate_arguments(properties[key], item, f"{path}.{key}")
        elif expected == "array":
            if "items" in schema:
                for index, item in enumerate(value):
                    cls._validate_arguments(schema["items"], item, f"{path}[{index}]")
        elif expected == "string":
            if len(value) < schema.get("minLength", 0):
                raise PlanError(f"{path} is too short")
            if len(value) > schema.get("maxLength", 100000):
                raise PlanError(f"{path} is too long")
        elif expected in {"number", "integer"}:
            if "minimum" in schema and value < schema["minimum"]:
                raise PlanError(f"{path} is below its minimum")
            if "maximum" in schema and value > schema["maximum"]:
                raise PlanError(f"{path} exceeds its maximum")
            if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
                raise PlanError(f"{path} is below its exclusive minimum")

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
