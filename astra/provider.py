from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from urllib.parse import quote
from typing import Any


class AstraProviderError(RuntimeError):
    """Safe error raised for model gateway failures."""


class AstraProvider:
    """Small Responses API adapter for GPT-6.3 Astra.

    DEEP requests use configurable reasoning effort. PERSISTENT requests use
    the documented background + clock + 24h persistent-reasoning shape and
    intentionally do not set reasoning.effort in the same request.
    """

    def __init__(
        self,
        *,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: int = 120,
    ) -> None:
        self.model = (model or os.getenv("ASTRA_MODEL") or "gpt-6.3-astra").strip()
        self.base_url = (
            base_url or os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1"
        ).rstrip("/")
        self.api_key = (api_key or os.getenv("OPENAI_API_KEY") or "").strip()
        self.timeout = max(5, int(timeout))

    def create(
        self,
        *,
        instructions: str,
        input: str | list[dict[str, Any]],
        mode: str = "FAST",
        reasoning_effort: str | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        mode = mode.upper()
        payload: dict[str, Any] = {
            "model": self.model,
            "store": False,
            "instructions": instructions,
            "input": input,
        }
        if tools:
            payload["tools"] = tools
        if mode == "DEEP":
            effort = reasoning_effort or os.getenv("ASTRA_REASONING_EFFORT", "xhigh")
            if effort not in {"low", "medium", "high", "xhigh", "max"}:
                raise ValueError("Unsupported ASTRA reasoning effort")
            payload["reasoning"] = {"effort": effort}
        elif mode != "FAST":
            raise ValueError("Use create_persistent() for PERSISTENT mode")
        return self._request(payload)

    def create_persistent(
        self,
        *,
        instructions: str,
        input: str | list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Start a persistent background response (API feature may be beta)."""
        payload: dict[str, Any] = {
            "model": self.model,
            "background": True,
            "store": True,
            "instructions": instructions,
            "input": input,
            "tools": [{"type": "clock"}, *(tools or [])],
            "reasoning": {
                "experimental": {
                    "persistent": {
                        "deadline": "24h"
                    }
                }
            },
        }
        return self._request(payload)

    def retrieve(self, response_id: str) -> dict[str, Any]:
        if not response_id or not response_id.strip():
            raise ValueError("response_id is required")
        if len(response_id) > 200:
            raise ValueError("response_id is invalid")
        return self._request({}, method="GET", path=f"/responses/{quote(response_id, safe='')}")

    def _request(
        self,
        payload: dict[str, Any],
        *,
        method: str = "POST",
        path: str = "/responses",
    ) -> dict[str, Any]:
        if not self.api_key:
            raise AstraProviderError("OPENAI_API_KEY is not configured")
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8") if method != "GET" else None,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8")[:1000]
            except Exception:
                pass
            raise AstraProviderError(
                f"Responses API request failed: HTTP {exc.code} {detail}"
            ) from exc
        except urllib.error.URLError as exc:
            raise AstraProviderError("Responses API network request failed") from exc
        try:
            result = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AstraProviderError("Responses API returned invalid JSON") from exc
        if not isinstance(result, dict):
            raise AstraProviderError("Responses API returned an invalid response")
        return result

    @staticmethod
    def output_text(response: dict[str, Any]) -> str:
        value = response.get("output_text")
        if isinstance(value, str) and value.strip():
            return value.strip()
        chunks: list[str] = []
        for item in response.get("output") or []:
            if item.get("type") != "message":
                continue
            for part in item.get("content") or []:
                if part.get("type") in {"output_text", "text"} and isinstance(part.get("text"), str):
                    chunks.append(part["text"])
        return "\n".join(chunks).strip()
