from __future__ import annotations

import pytest

from agents.providers.astra_provider import AstraAgentProvider


class FakeAstraClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return self.responses.pop(0)

    @staticmethod
    def output_text(response):
        return response.get("output_text", "")


def test_astra_provider_generates_text():
    provider = AstraAgentProvider()
    fake = FakeAstraClient([{"output_text": "Готово"}])
    provider.client = fake

    answer = provider.generate(system="system", messages=[{"role": "user", "content": "hi"}])

    assert answer == "Готово"
    assert fake.requests[0]["instructions"] == "system"
    assert fake.requests[0]["mode"] in {"FAST", "DEEP"}


def test_astra_provider_executes_allowlisted_tool_and_continues():
    provider = AstraAgentProvider()
    fake = FakeAstraClient([
        {
            "output": [{
                "type": "function_call",
                "name": "music.inspect",
                "call_id": "call_1",
                "arguments": "{\"track\": \"demo\"}",
            }]
        },
        {"output_text": "Анализ завершён"},
    ])
    provider.client = fake
    executed = []

    def execute_tool(name, arguments):
        executed.append((name, arguments))
        return {"ok": True, "bpm": 120}

    answer, calls = provider.generate_with_tools(
        system="system",
        messages=[{"role": "user", "content": "analyze"}],
        tools=[{"type": "function", "name": "music.inspect"}],
        execute_tool=execute_tool,
        max_rounds=2,
    )

    assert answer == "Анализ завершён"
    assert calls == [{"name": "music.inspect", "status": "ok"}]
    assert executed == [("music.inspect", {"track": "demo"})]
    continuation = fake.requests[1]["input"]
    assert continuation[-1]["type"] == "function_call_output"
    assert continuation[-1]["call_id"] == "call_1"
    assert '"bpm": 120' in continuation[-1]["output"]


def test_astra_provider_rejects_tool_rounds_outside_bounds():
    provider = AstraAgentProvider()
    with pytest.raises(ValueError, match="tool round"):
        provider.generate_with_tools(
            system="system",
            messages=[],
            tools=[],
            execute_tool=lambda name, args: {},
            max_rounds=0,
        )
