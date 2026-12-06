"""Reddit reads for lead lists through Pigeon's reader on the VM (what Aman's reddit-leads skill uses), over ssh.

Same calls and shapes as Kestrel's kestrel/leads/reader.py "vm" mode: search, a thread with its comments,
subreddit search, a subreddit's about. Reads only. The VM's ssh address lives in config.json ("leads": {"vm"}),
never in the repo, and this Mac needs key-based ssh to it (BatchMode: no password prompts).
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Optional

CONFIG = Path(os.path.expanduser(os.environ.get("PIGEON_CONFIG", "~/.pigeon-live/config.json")))


def settings() -> dict:
    try:
        return json.loads(CONFIG.read_text()).get("leads") or {}
    except (OSError, ValueError):
        return {}


def vm_host() -> str:
    host = os.environ.get("PIGEON_READER_VM") or settings().get("vm", "")
    if not host:
        raise RuntimeError(f'no reader VM set: put "leads": {{"vm": "user@host"}} in {CONFIG}')
    return host


def _vm(*args: str, timeout: int = 600):
    s = settings()
    container = s.get("container") or "pigeon-backend-reader-1"
    cmd = "docker exec {} npx tsx src/cli.ts {}".format(container, " ".join(shlex.quote(a) for a in args))
    ssh = ["ssh", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=10", "-o", "BatchMode=yes",
           "-o", "StrictHostKeyChecking=accept-new"]
    if s.get("ssh_key"):
        ssh += ["-i", os.path.expanduser(s["ssh_key"])]
    r = subprocess.run(ssh + [vm_host(), cmd], capture_output=True, text=True, timeout=timeout)
    line = next((x for x in r.stdout.splitlines() if x.startswith('{"data"')), None)
    if line is None:
        raise RuntimeError(f"the reader on {vm_host()} gave nothing: {(r.stderr or r.stdout)[-300:]}")
    return json.loads(line)["data"]


def source() -> str:
    return "vm"


def search(q: str, sub: Optional[str] = None, t: str = "month", limit: int = 100, sort: str = "new") -> list:
    args = ["reddit.search", "--q", q, "--sort", sort, "--t", t, "--limit", str(limit)] + (["--sub", sub] if sub else [])
    d = _vm(*args)
    return (d.get("posts") if isinstance(d, dict) else d) or []


def thread(tid: str, limit: int = 500) -> Optional[dict]:
    tid = tid.strip()
    if tid.startswith("t3_"):
        tid = tid[3:]
    return _vm("reddit.thread", "--thread", tid, "--limit", str(limit))


def subs(q: str, limit: int = 25) -> list:
    return _vm("reddit.subs", "--q", q) or []


def about(sub: str) -> dict:
    return _vm("reddit.about", "--sub", sub)


def check() -> dict:
    """Whether the reader answers."""
    try:
        n = len(search("reddit", sub="AskReddit", t="day", limit=5))
        return {"source": "vm", "ok": True, "note": f"read {n} posts from r/AskReddit through {vm_host()}"}
    except Exception as e:
        return {"source": "vm", "ok": False, "note": str(e)[:300]}
