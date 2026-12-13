from __future__ import annotations

import json
import os
from typing import Any, Callable

from astra.provider import AstraProvider


ToolExecutor = Callable[[str, dict[str, Any]], dict[str, Any]]


class AstraAgentProvider:
    """GPT-6.3 Astra adapter implementing the legacy SØNA provider contract."""

    name = "astra"

    def __init__(self) -> None:
        self.client = AstraProvider()

    @staticmethod
    def _mode() -> str:
        value = os.getenv("ASTRA_AGENT_MODE", "FAST").strip().upper()
        return value if value in {"FAST", "DEEP"} else "FAST"

    def generate(self, *, system: str, messages: list[dict[str, Any]]) -> str:
        response = self.client.create(
            instructions=system,
            input=messages,
            mode=self._mode(),
            tools=[{"type": "web_search"}],
        )
        answer = self.client.output_text(response)
        if not answer:
            raise RuntimeError("GPT-6.3 Astra returned an empty response")
        return answer

    def generate_with_tools(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        execute_tool: ToolExecutor,
        max_rounds: int = 4,
    ) -> tuple[str, list[dict[str, str]]]:
        if max_rounds < 1 or max_rounds > 8:
            raise ValueError("Invalid tool round limit")

        conversation = list(messages)
        calls: list[dict[str, str]] = []
        available_tools = [{"type": "web_search"}, *tools]

        for _round in range(max_rounds):
            response = self.client.create(
                instructions=system,
                input=conversation,
                mode=self._mode(),
                tools=available_tools,
            )
            output = response.get("output") or []
            function_calls = [
                item for item in output
                if isinstance(item, dict) and item.get("type") == "function_call"
            ]

            if not function_calls:
                answer = self.client.output_text(response)
                if not answer:
                    raise RuntimeError("GPT-6.3 Astra returned an empty response")
                return answer, calls

            # Carry the model's response items forward, then append each tool result.
            conversation.extend(output)
            for call in function_calls:
                name = str(call.get("name") or "")
                call_id = str(call.get("call_id") or "")
                if not name or not call_id:
                    raise RuntimeError("Astra returned an incomplete function call")
                try:
                    raw_arguments = call.get("arguments") or "{}"
                    arguments = json.loads(raw_arguments)
                    if not isinstance(arguments, dict):
                        raise ValueError("Tool arguments must be a JSON object")
                    result = execute_tool(name, arguments)
                    calls.append({"name": name, "status": "ok"})
                    tool_output = json.dumps(result, ensure_ascii=False, default=str)
                except Exception as exc:
                    calls.append({"name": name, "status": "error"})
                    tool_output = json.dumps(
                        {"ok": False, "error": str(exc)[:500]},
                        ensure_ascii=False,
                    )
                conversation.append({
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": tool_output,
                })

        raise RuntimeError("Astra exceeded the maximum tool-call rounds")
