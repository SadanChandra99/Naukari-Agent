"""Pluggable LLM interface, fallback chain and factory."""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import os
import re
from abc import ABC, abstractmethod
from typing import Any, Mapping

import httpx

from app.config import LLMCfg
from app.errors import LLMError, LLMUnavailable
from app.util import retry_async

log = logging.getLogger(__name__)


# Who is asking: "agent" = the company-site AI agent. The Claude budget keeps a share back for everything else (matching, screening answers).
LLM_PURPOSE: contextvars.ContextVar[str] = contextvars.ContextVar("llm_purpose", default="")


@contextlib.contextmanager
def purpose(name: str):  # noqa: ANN201
    tok = LLM_PURPOSE.set(name)
    try:
        yield
    finally:
        LLM_PURPOSE.reset(tok)


class LLMProvider(ABC):
    name = "base"

    def usable(self, purpose: str = "") -> str:
        """'' if a call can go out now, else a short reason (budget spent, CLI missing, ...)."""
        return ""

    @abstractmethod
    async def complete(self, system: str, prompt: str, *, json_mode: bool = False,
                       temperature: float = 0.1, max_tokens: int = 512) -> str:
        """Return the model's text reply. Raise LLMError on failure."""

    async def aclose(self) -> None:  # pragma: no cover - trivial
        return None


class NullProvider(LLMProvider):
    """'No-LLM' mode: the agent falls back to rules only."""

    name = "none"

    def usable(self, purpose: str = "") -> str:
        return "no AI is selected (rules only)"

    async def complete(self, *a: Any, **k: Any) -> str:
        raise LLMUnavailable("no LLM provider configured (rule-based mode)")


class FallbackProvider(LLMProvider):
    """Try providers in order; each gets a timeout and exponential-backoff retries."""

    def __init__(self, providers: list[LLMProvider], timeout: float, retries: int) -> None:
        self.providers, self.timeout, self.retries = providers, timeout, retries
        self.name = "chain(" + ",".join(p.name for p in providers) + ")"

    async def complete(self, system: str, prompt: str, *, json_mode: bool = False,
                       temperature: float = 0.1, max_tokens: int = 512) -> str:
        errors: list[str] = []
        for p in self.providers:
            async def call(p: LLMProvider = p) -> str:
                return await asyncio.wait_for(
                    p.complete(system, prompt, json_mode=json_mode, temperature=temperature, max_tokens=max_tokens),
                    timeout=self.timeout)
            try:
                return await retry_async(call, retries=self.retries, base=1.5, label=f"llm:{p.name}",
                                         retry_on=(LLMError, asyncio.TimeoutError, httpx.HTTPError),
                                         no_retry=(LLMUnavailable,))  # "limit reached / not installed" will not fix itself in 3 seconds: go to the next provider
            except Exception as e:  # noqa: BLE001
                errors.append(f"{p.name}: {type(e).__name__}: {e}")
                log.warning("LLM provider %s failed, trying next", p.name)
        raise LLMUnavailable("all LLM providers failed: " + " | ".join(errors))

    def usable(self, purpose: str = "") -> str:
        reasons = []
        for p in self.providers:
            if not (why := p.usable(purpose)):
                return ""
            reasons.append(f"{p.name}: {why}")
        return "; ".join(reasons) or "no AI provider"

    async def aclose(self) -> None:
        for p in self.providers:
            await p.aclose()


def extract_json(text: str) -> dict[str, Any]:
    """Pull the first JSON object out of a model reply (tolerates ``` fences and chatter)."""
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise LLMError(f"no JSON object in model reply: {text[:120]!r}")
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError as e:
            raise LLMError(f"invalid JSON in model reply: {e}") from e
    if not isinstance(obj, dict):
        raise LLMError("model reply JSON is not an object")
    return obj


def build_provider(cfg: LLMCfg, env: Mapping[str, str] | None = None, *, data_dir: str | os.PathLike[str] | None = None,
                   tz: str = "UTC") -> LLMProvider:
    """Build primary + fallback chain. Providers missing an API key are skipped with a warning.
    data_dir / tz: where the Claude CLI's daily call count is kept, and whose midnight resets it."""
    from app.ai.gemini import GeminiProvider
    from app.ai.groq import GroqProvider
    from app.ai.ollama import OllamaProvider
    from app.ai.openai_compat import OpenAICompatProvider

    env = env if env is not None else os.environ
    names: list[str] = []
    for n in [cfg.provider, *cfg.fallback_chain]:
        if n != "none" and n not in names:
            names.append(n)

    providers: list[LLMProvider] = []
    for n in names:
        if n == "claude_cli":
            from app.ai import claude_run
            from app.ai.claude_cli import ClaudeCliProvider, DailyBudget, usage_path
            if not cfg.claude_cli.bridge_url and not claude_run.find(cfg.claude_cli.command):
                log.warning("LLM provider 'claude_cli' skipped: the '%s' command was not found (install Claude Code, or set a bridge address)",
                            cfg.claude_cli.command)
                continue
            providers.append(ClaudeCliProvider(cfg.claude_cli, env.get(cfg.claude_cli.api_key_env, ""), DailyBudget(usage_path(data_dir), tz)))
            continue
        pc = getattr(cfg, n)
        key = env.get(pc.api_key_env, "") if pc.api_key_env else ""
        if pc.api_key_env and not key and n in ("groq", "gemini", "openai", "anthropic"):
            log.warning("LLM provider '%s' skipped: env var %s not set", n, pc.api_key_env)
            continue
        if n == "ollama":
            providers.append(OllamaProvider(pc.base_url, pc.model))
        elif n == "groq":
            providers.append(GroqProvider(pc.base_url, key, pc.model))
        elif n == "gemini":
            providers.append(GeminiProvider(pc.base_url, key, pc.model))
        elif n == "openai":
            providers.append(OpenAICompatProvider(pc.base_url, key, pc.model, name="openai"))
        elif n == "anthropic":
            from app.ai.anthropic import AnthropicProvider
            providers.append(AnthropicProvider(pc.base_url, key, pc.model))
        elif n == "openai_compat":
            providers.append(OpenAICompatProvider(pc.base_url, key, pc.model))
    if not providers:
        log.warning("no usable LLM provider; running in rule-based (no-LLM) mode")
        return NullProvider()
    return FallbackProvider(providers, cfg.timeout_seconds, cfg.retries)
