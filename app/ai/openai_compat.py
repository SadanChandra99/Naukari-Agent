"""Generic OpenAI-compatible /chat/completions client (LM Studio, OpenRouter, vLLM, Groq, ...)."""
from __future__ import annotations

import httpx

from app.ai.provider import LLMProvider
from app.errors import LLMError


class OpenAICompatProvider(LLMProvider):
    name = "openai_compat"

    def __init__(self, base_url: str, api_key: str, model: str, name: str = "openai_compat") -> None:
        self.name = name  # "openai" is this same client pointed at api.openai.com
        self.base_url, self.api_key, self.model = base_url.rstrip("/"), api_key, model
        self._client = httpx.AsyncClient(timeout=None)

    async def _post(self, payload: dict) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            return await self._client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
        except httpx.HTTPError as e:
            raise LLMError(f"{self.name} unreachable: {type(e).__name__}") from e

    async def complete(self, system: str, prompt: str, *, json_mode: bool = False,
                       temperature: float = 0.1, max_tokens: int = 512) -> str:
        payload: dict = {
            "model": self.model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        r = await self._post(payload)
        if r.status_code == 400 and json_mode:  # some servers reject response_format
            payload.pop("response_format")
            r = await self._post(payload)
        if r.status_code != 200:
            raise LLMError(f"{self.name} HTTP {r.status_code}: {r.text[:200]}")
        try:
            return r.json()["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, ValueError) as e:
            raise LLMError(f"{self.name}: unexpected response shape") from e

    async def aclose(self) -> None:
        await self._client.aclose()
