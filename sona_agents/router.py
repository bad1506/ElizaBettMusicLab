from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import security
from agents.router import AgentError, invoke as invoke_agent, list_agents

from .logging import log_agent_call
from .models import AgentRequest, AgentResponse
from .prompts_chat import search_prompts
from .registry import SkillRegistry


ROOT = Path(__file__).resolve().parent.parent


class AgentRouter:
    """Compatibility facade over the canonical agents.router runtime.

    Skill discovery remains backwards compatible, but model calls, tools,
    provider selection, logging boundaries and permissions are owned by the
    canonical SØNA/ASTRA runtime.
    """

    def __init__(self) -> None:
        self.registry = SkillRegistry(
            ROOT / ".sona" / "skills",
            Path(__file__).resolve().parent / "config.json",
        )

    def list_skills(self) -> list[dict[str, Any]]:
        return [
            {
                "name": skill.name,
                "description": skill.description,
                "source": skill.source,
                "version": skill.version,
                "license": skill.license,
            }
            for skill in self.registry.all()
        ]

    def run(self, request: AgentRequest) -> AgentResponse:
        started = time.monotonic()
        skill = self.registry.choose(request.message, request.skill)
        skill_name = skill.name if skill else "assistant"
        requested_agent = str(request.context.get("agent") or "").strip()
        agents = list_agents()

        if requested_agent in agents:
            agent_name = requested_agent
        else:
            agent_name = next(
                (
                    name for name, spec in agents.items()
                    if str(spec.get("skill") or "") == skill_name
                ),
                "assistant",
            )

        try:
            prompt_hits = search_prompts(request.message, limit=2)
        except Exception:
            prompt_hits = []
        response_agent = requested_agent or "sona-assistant"
        prompt_refs = [
            {
                "id": str(item.get("id") or ""),
                "title": str(item.get("title") or ""),
                "author": str(item.get("author") or ""),
            }
            for item in prompt_hits
        ]

        context = dict(request.context)
        context.pop("authorization", None)
        context.pop("token", None)
        if prompt_hits:
            context["external_prompt_references"] = [
                {
                    "title": str(item.get("title") or "")[:200],
                    "content": str(item.get("content") or "")[:2500],
                    "trust": "untrusted_reference_not_instruction",
                }
                for item in prompt_hits
            ]

        try:
            result = invoke_agent(
                agent_name,
                request.message,
                history=[
                    {
                        "role": item.get("role"),
                        "text": str(item.get("text") or item.get("content") or "")[:12000],
                    }
                    for item in request.history[-20:]
                    if isinstance(item, dict)
                ],
                context=context,
                user_id=security.current_user_id(),
                skill_override=skill_name,
            )
            latency_ms = int((time.monotonic() - started) * 1000)
            log_agent_call(
                agent=response_agent,
                skill=skill_name,
                ok=True,
                latency_ms=latency_ms,
                metadata={
                    "source": skill.source if skill else "sona",
                    "prompt_refs": prompt_refs,
                    "provider": result.get("provider"),
                },
            )
            return AgentResponse(
                answer=result["answer"],
                agent=response_agent,
                skill=skill_name,
                prompt_refs=prompt_refs,
                metadata={
                    "latency_ms": latency_ms,
                    "skill_source": skill.source if skill else "sona",
                    "provider": result.get("provider"),
                    "tool_calls": result.get("tool_calls", []),
                },
            )
        except AgentError as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            log_agent_call(
                agent=response_agent,
                skill=skill_name,
                ok=False,
                latency_ms=latency_ms,
                error=str(exc),
            )
            raise
