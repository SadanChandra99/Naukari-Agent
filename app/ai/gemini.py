"""Google Gemini free tier (REST generateContent). API key is sent as a header, never in the URL."""
from __future__ import annotations

import httpx

from app.ai.provider import LLMProvider
from app.errors import LLMError


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(self, base_url: str, api_key: str, model: str) -> None:
        self.base_url = (base_url or "https://generativelanguage.googleapis.com").rstrip("/")
        self.api_key, self.model = api_key, model
        self._client = httpx.AsyncClient(timeout=None)

    async def complete(self, system: str, prompt: str, *, json_mode: bool = False,
                       temperature: float = 0.1, max_tokens: int = 512) -> str:
        gen: dict = {"temperature": temperature, "maxOutputTokens": max_tokens}
        if json_mode:
            gen["responseMimeType"] = "application/json"
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": gen,
        }
        url = f"{self.base_url}/v1beta/models/{self.model}:generateContent"
        try:
            r = await self._client.post(url, json=payload, headers={"x-goog-api-key": self.api_key})
        except httpx.HTTPError as e:
            raise LLMError(f"gemini unreachable: {type(e).__name__}") from e
        if r.status_code != 200:
            raise LLMError(f"gemini HTTP {r.status_code}: {r.text[:200]}")
        try:
            parts = r.json()["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts)
        except (KeyError, IndexError, ValueError) as e:
            raise LLMError("gemini: unexpected response shape (blocked or empty?)") from e

    async def aclose(self) -> None:
        await self._client.aclose()
