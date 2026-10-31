"""Groq free tier (OpenAI-compatible)."""
from __future__ import annotations

from app.ai.openai_compat import OpenAICompatProvider


class GroqProvider(OpenAICompatProvider):
    name = "groq"

    def __init__(self, base_url: str, api_key: str, model: str) -> None:
        super().__init__(base_url or "https://api.groq.com/openai/v1", api_key, model)
