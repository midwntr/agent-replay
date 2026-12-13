"""Optional real OpenAI-compatible client.

Used only when ``LLM_BASE_URL`` and ``LLM_API_KEY`` are set. Offline tests and
the default demo use :class:`agent_replay.mock_llm.MockLLM` instead.
"""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any, Iterator


class OpenAIClient:
    def __init__(self, base_url: str, api_key: str, model: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.name = model

    def _request(self, body: dict[str, Any]) -> urllib.request.Request:
        return urllib.request.Request(
            f"{self.base_url}/v1/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "content-type": "application/json",
                "authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"model": self.name, "messages": messages}
        if tools:
            body["tools"] = tools
        with urllib.request.urlopen(self._request(body), timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))

    def stream(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> Iterator[dict[str, Any]]:
        body: dict[str, Any] = {"model": self.name, "messages": messages, "stream": True}
        if tools:
            body["tools"] = tools
        with urllib.request.urlopen(self._request(body), timeout=60) as response:
            for raw in response:
                line = raw.decode("utf-8").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                yield json.loads(data)


def client_from_env() -> Any:
    """Return a real client when configured, otherwise the deterministic mock."""
    from .mock_llm import MockLLM

    base_url = os.environ.get("LLM_BASE_URL")
    api_key = os.environ.get("LLM_API_KEY")
    model = os.environ.get("LLM_MODEL", "gpt-4o-mini")
    if base_url and api_key:
        return OpenAIClient(base_url, api_key, model)
    return MockLLM()
