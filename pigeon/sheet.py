"""Keeps Lakshya's Google Sheet ("Pigeon replies - Lakshya + Thea LinkedIn") up to date.

Default (no setup): every event is appended to ~/Pigeon/sheet_outbox.jsonl, and an hourly Claude
scheduled task copies new lines into the sheet (it keeps its place in ~/Pigeon/sheet_outbox.offset).
Optional: if "sheet": {"url", "secret"} points at the Apps Script web app (apps_script/replies_sheet.gs),
rows are posted straight away instead.
"""
from __future__ import annotations

import json
import logging
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("pigeon")
IST = timezone(timedelta(hours=5, minutes=30))


def stamp() -> str:
    n = datetime.now(IST)
    return n.strftime("%b ") + str(n.day) + " " + n.strftime("%I:%M%p").lstrip("0").lower()


def push(cfg: dict, row: dict) -> None:
    """row: account, founder, company?, website?, icp?, latest, next, yes? (only founder is required)."""
    s = cfg.get("sheet") or {}
    if not row.get("founder") or cfg.get("dry_run"):
        return
    if not s.get("url"):
        try:
            out = Path(cfg.get("home", "~/Pigeon")).expanduser() / "sheet_outbox.jsonl"
            with open(out, "a", encoding="utf-8") as f:
                f.write(json.dumps(dict(row, at=datetime.now(IST).isoformat(timespec="minutes")), ensure_ascii=False) + "\n")
        except Exception as e:
            log.warning("sheet outbox: %s", e)
        return
    body = json.dumps(dict(row, secret=s.get("secret", ""))).encode()

    def go():
        try:
            req = urllib.request.Request(s["url"], data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=20) as r:
                out = r.read().decode()[:200]
            if '"ok":true' not in out.replace(" ", ""):
                log.warning("sheet: %s -> %s", row.get("founder"), out)
        except Exception as e:  # never let the sheet slow down or break LinkedIn work
            log.warning("sheet: %s failed: %s", row.get("founder"), e)

    threading.Thread(target=go, daemon=True).start()
