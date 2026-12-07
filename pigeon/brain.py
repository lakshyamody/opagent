"""Judgment calls go to Claude Code in headless mode (`claude -p`), on Lakshya's own Claude login."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"
ENV: dict = {}  # extra environment for claude, e.g. CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token` (set by the agent from config)


class ClaudeDown(RuntimeError):
    """claude -p itself failed (sign-in, limits, crash), as opposed to a bad answer."""


def available(cmd: str = "claude") -> bool:
    return shutil.which(cmd) is not None


def run(prompt: str, cmd: str = "claude", cwd: str | None = None, tools: str = "", timeout: int = 180) -> str:
    args = [cmd, "-p", "--output-format", "text"]
    if tools:
        args += ["--allowedTools", tools]
    env = dict(os.environ, **ENV) if ENV else None
    r = subprocess.run(args, input=prompt, capture_output=True, text=True, cwd=cwd, timeout=timeout, env=env)
    if r.returncode != 0:
        detail = " | ".join(x for x in (r.stderr.strip()[:600], r.stdout.strip()[:400]) if x)
        raise ClaudeDown(f"claude -p failed (exit {r.returncode}): {detail}")
    return r.stdout.strip()


def diagnose(cmd: str = "claude") -> dict:
    """One tiny call, everything it printed: for working out why claude -p fails."""
    env = dict(os.environ, **ENV) if ENV else None
    try:
        r = subprocess.run([cmd, "-p", "--output-format", "text"], input="Reply with just: ok", capture_output=True, text=True, timeout=120, env=env)
        return {"exit": r.returncode, "stdout": r.stdout[-800:], "stderr": r.stderr[-1500:]}
    except Exception as e:
        return {"exit": None, "error": str(e)[:500]}


def _json(s: str) -> dict:
    m = re.search(r"\{.*\}", s, re.S)
    return json.loads(m.group(0)) if m else {}


def triage(thread_text: str, their_new: str, cmd: str = "claude", headline: str = "") -> dict:
    """Classify what the prospect just said. Returns booleans + a one-line summary."""
    p = (PROMPTS / "triage.md").read_text().replace("{{THREAD}}", thread_text[-6000:]).replace("{{NEW}}", their_new[-2000:]).replace("{{HEADLINE}}", headline or "unknown")
    try:
        return _json(run(p, cmd, timeout=120))
    except Exception as e:
        return {"error": str(e)[:200]}
