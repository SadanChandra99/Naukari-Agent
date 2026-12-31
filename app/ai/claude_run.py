"""Run the user's own `claude` CLI (Claude Code, print mode) as a plain text completion.

Standard library only, so scripts/claude_bridge.py (which runs on the host, outside the container) can reuse it.
The call is single-turn and tool-less: the CLI can not read files, run commands or browse, and it keeps no session on disk.
The prompt travels on stdin (never on the command line, so it is not visible in `ps`). It uses the user's own Claude login.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import tempfile

MAX_OUTPUT_BYTES = 2_000_000


class CliError(Exception):
    """kind: missing (no binary) | auth (not signed in) | limit (usage / rate limit) | timeout | failed."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def find(command: str) -> str | None:
    """Absolute path of the CLI (`command` may be a name on PATH or a full path), or None."""
    command = (command or "claude").strip()
    return shutil.which(os.path.expanduser(command))


def build_args(exe: str, model: str, system: str) -> list[str]:
    args = [exe, "-p", "--output-format", "json", "--tools", "", "--no-session-persistence"]
    if model.strip():
        args += ["--model", model.strip()]
    if system.strip():
        args += ["--system-prompt", system]
    return args


def classify(text: str) -> str:
    t = text.lower()
    if any(s in t for s in ("not logged in", "please run /login", "run /login", "invalid api key", "authentication", "oauth token")):
        return "auth"
    if any(s in t for s in ("usage limit", "rate limit", "limit reached", "quota", "overloaded", "429", "too many requests")):
        return "limit"
    return "failed"


def parse(stdout: str) -> str:
    """The reply text from `--output-format json`; raises CliError if the CLI reported an error."""
    try:
        obj = json.loads(stdout)
    except ValueError:
        text = stdout.strip()  # a CLI that ignored --output-format: use the plain text
        if not text:
            raise CliError("failed", "the Claude CLI returned nothing") from None
        return text
    if isinstance(obj, list):  # some versions print the event list
        obj = next((o for o in reversed(obj) if isinstance(o, dict) and o.get("type") == "result"), {})
    result = str(obj.get("result") or "") if isinstance(obj, dict) else ""
    if isinstance(obj, dict) and obj.get("is_error"):
        raise CliError(classify(result), result[:300] or "the Claude CLI reported an error")
    if not result.strip():
        raise CliError("failed", "the Claude CLI returned an empty reply")
    return result


async def run(command: str, model: str, system: str, prompt: str, timeout: float = 120.0) -> str:
    exe = find(command)
    if not exe:
        raise CliError("missing", f"the Claude CLI '{command or 'claude'}' was not found on this computer")
    try:
        proc = await asyncio.create_subprocess_exec(
            *build_args(exe, model, system), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=tempfile.gettempdir())  # an empty, neutral folder: no project files or CLAUDE.md get pulled into the call
    except OSError as e:
        raise CliError("missing", f"could not start the Claude CLI: {e}") from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as e:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), 5)
        if isinstance(e, asyncio.CancelledError):
            raise
        raise CliError("timeout", f"the Claude CLI did not answer within {timeout:.0f}s") from e
    text, errtext = out[:MAX_OUTPUT_BYTES].decode("utf-8", "replace"), err[:20_000].decode("utf-8", "replace")
    if proc.returncode != 0:
        with contextlib.suppress(ValueError):
            json.loads(text)
            parse(text)  # a JSON error body (is_error) tells us exactly why; it raises CliError
        detail = (errtext or text).strip()
        raise CliError(classify(detail), f"the Claude CLI exited with {proc.returncode}: {detail[:300]}")
    return parse(text)
