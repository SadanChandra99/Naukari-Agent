"""CONTEXT.md loader: the owner's standing requirements, read at startup.

Two audiences:
  * humans / the repo: the whole file documents what the agent must do and what has been learned about Naukri;
  * the LLM (Ollama, Groq, Gemini...): only the block between <!-- LLM:START --> and <!-- LLM:END --> (a compact
    brief) is injected into prompts, so even small local models can follow it. Hard behaviours (caps, filters,
    company lists, ordering) are enforced in code/config; the brief tells the model how to judge the gray areas.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)
_BLOCK = re.compile(r"<!--\s*LLM:START\s*-->(.*?)<!--\s*LLM:END\s*-->", re.S | re.I)


@dataclass(frozen=True)
class AgentContext:
    full_text: str = ""
    llm_brief: str = ""
    path: str = ""

    def __bool__(self) -> bool:
        return bool(self.llm_brief or self.full_text)


def load_context(path: str | Path | None, max_chars: int = 2500) -> AgentContext:
    """Load CONTEXT.md. Missing file -> empty context (the agent still runs on config alone)."""
    if not path:
        return AgentContext()
    p = Path(path)
    if not p.is_file():
        log.warning("context file not found: %s (continuing with config only)", p)
        return AgentContext(path=str(p))
    text = p.read_text(encoding="utf-8")
    m = _BLOCK.search(text)
    brief = (m.group(1) if m else text[:max_chars]).strip()
    brief = re.sub(r"\n{3,}", "\n\n", brief)
    if len(brief) > max_chars:
        brief = brief[:max_chars].rsplit("\n", 1)[0] + "\n[...truncated]"
    log.info("context loaded", extra={"ctx": {"file": str(p), "chars": len(text), "llm_brief_chars": len(brief)}})
    return AgentContext(full_text=text, llm_brief=brief, path=str(p))
