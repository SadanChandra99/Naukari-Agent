"""Anthropic Messages API over plain HTTPS (no extra library). For people who have an ANTHROPIC_API_KEY; the Claude CLI needs no key."""
from __future__ import annotations

import httpx

from app.ai.provider import LLMProvider
from app.errors import LLMError, LLMUnavailable


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, base_url: str, api_key: str, model: str) -> None:
        self.base_url, self.api_key, self.model = base_url.rstrip("/"), api_key, model
        self._client = httpx.AsyncClient(timeout=None)

    async def complete(self, system: str, prompt: str, *, json_mode: bool = False,
                       temperature: float = 0.1, max_tokens: int = 512) -> str:
        if json_mode:
            system = (system + "\n\n" if system else "") + "Reply with a single JSON object only: no other text, no code fences."
        payload = {"model": self.model, "max_tokens": max_tokens, "temperature": temperature, "system": system,
                   "messages": [{"role": "user", "content": prompt}]}
        try:
            r = await self._client.post(f"{self.base_url}/v1/messages", json=payload,
                                        headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01"})
        except httpx.HTTPError as e:
            raise LLMError(f"anthropic unreachable: {type(e).__name__}") from e
        if r.status_code in (401, 403):
            raise LLMUnavailable("anthropic rejected the API key (Settings, Anthropic API key)")
        if r.status_code == 429:
            raise LLMUnavailable("anthropic rate limit or usage limit reached")
        if r.status_code != 200:
            raise LLMError(f"anthropic HTTP {r.status_code}: {r.text[:200]}")
        try:
            return "".join(b.get("text", "") for b in r.json()["content"] if b.get("type") == "text")
        except (KeyError, TypeError, ValueError) as e:
            raise LLMError("anthropic: unexpected response shape") from e

    async def aclose(self) -> None:
        await self._client.aclose()
