"""Keeps Lakshya's Google Sheet ("Pigeon replies - Lakshya + Thea LinkedIn") up to date.

The sheet runs a small Apps Script web app (apps_script/replies_sheet.gs). The agent POSTs one row per
event; the script updates that founder's row (matched on the Founder column) or adds a new one.
Config: "sheet": {"url": "<web app URL>", "secret": "<same secret as in the script>"}.
"""
from __future__ import annotations

import json
import logging
import threading
import urllib.request
from datetime import datetime, timedelta, timezone

log = logging.getLogger("pigeon")
IST = timezone(timedelta(hours=5, minutes=30))


def stamp() -> str:
    n = datetime.now(IST)
    return n.strftime("%b ") + str(n.day) + " " + n.strftime("%I:%M%p").lstrip("0").lower()


def push(cfg: dict, row: dict) -> None:
    """row: account, founder, company?, website?, icp?, latest, next, yes? (only founder is required)."""
    s = cfg.get("sheet") or {}
    if not s.get("url") or not row.get("founder"):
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
