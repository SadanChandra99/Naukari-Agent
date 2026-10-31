"""Ollama (local, free, offline) via its native /api/chat endpoint."""
from __future__ import annotations

import httpx

from app.ai.provider import LLMProvider
from app.errors import LLMError


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(self, base_url: str, model: str) -> None:
        self.base_url, self.model = base_url.rstrip("/"), model
        self._client = httpx.AsyncClient(timeout=None)  # outer FallbackProvider enforces timeouts

    async def complete(self, system: str, prompt: str, *, json_mode: bool = False,
                       temperature: float = 0.1, max_tokens: int = 512) -> str:
        payload: dict = {
            "model": self.model,
            "stream": False,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        if json_mode:
            payload["format"] = "json"
        try:
            r = await self._client.post(f"{self.base_url}/api/chat", json=payload)
        except httpx.HTTPError as e:
            raise LLMError(f"ollama unreachable at {self.base_url}: {type(e).__name__}") from e
        if r.status_code != 200:
            raise LLMError(f"ollama HTTP {r.status_code}: {r.text[:200]} (did you `ollama pull {self.model}`?)")
        return (r.json().get("message") or {}).get("content", "")

    async def aclose(self) -> None:
        await self._client.aclose()
