"""Keeps Lakshya's Google Sheet ("Pigeon replies - Lakshya + Thea LinkedIn") up to date.

Every event is appended to ~/Pigeon/sheet_outbox.jsonl; with "composio": {"api_key"} set, the agent copies new
lines into the sheet every 10 minutes (it keeps its place in ~/Pigeon/sheet_outbox.offset).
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

from . import composio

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


# ---------------------------------------------------------------- Composio: the agent writes the sheet itself
SHEET_ID = "13bTVPN4D5h5cgdbCzt9d6ijRoIgNpL4-ucP3Zw8I3UY"
TAB = "Untitled"
API = "https://backend.composio.dev"
_lock = threading.Lock()


def _norm(s: str) -> str:
    import re
    s = re.sub(r"^(dr|mr|mrs|ms|ca|er)\.?\s+", "", (s or "").strip().lower())
    return " ".join(re.sub(r"[^\w ]", "", s).split())


def _call(key: str, path: str, body: dict | None = None, method: str = "POST") -> dict:
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"x-api-key": key, "Content-Type": "application/json", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode() or "{}")


def _tool(key: str, acct: str, slug: str, args: dict) -> dict:
    if composio.is_consumer(key):
        return composio.execute(key, slug, args, acct)
    out = _call(key, f"/api/v3.1/tools/execute/{slug}", {"connected_account_id": acct, "arguments": args})
    if out.get("successful") is False or out.get("error"):
        raise RuntimeError(f"{slug}: {str(out.get('error'))[:200]}")
    d = out.get("data") or {}
    return d.get("response_data", d) if isinstance(d, dict) else {}


def _accounts(key: str) -> list:
    if composio.is_consumer(key):
        return [a["id"] for a in composio.accounts(key, "googlesheets")]
    out = _call(key, "/api/v3/connected_accounts?toolkit_slugs=googlesheets&statuses=ACTIVE&limit=20", method="GET")
    return [x.get("id") for x in out.get("items", []) if x.get("id")]


def _read(key: str, acct: str) -> list:
    """All rows, columns A-C and E (what matching needs), read in blocks so each reply stays small."""
    rows, start = [], 1
    while start <= 3000:
        end = start + 199
        d = _tool(key, acct, "GOOGLESHEETS_BATCH_GET", {"spreadsheet_id": SHEET_ID,
                                                        "ranges": [f"{TAB}!A{start}:C{end}", f"{TAB}!E{start}:E{end}"]})
        vrs = d.get("valueRanges")
        if not isinstance(vrs, list) or len(vrs) < 2:
            raise RuntimeError(f"sheet read failed at row {start}")
        abc, e = vrs[0].get("values") or [], vrs[1].get("values") or []
        if any(not isinstance(r, list) for r in abc + e):
            raise RuntimeError(f"sheet read incomplete at row {start}")
        n = max(len(abc), len(e))
        for i in range(n):
            a = (abc[i] if i < len(abc) else []) + [""] * 3
            rows.append([a[0], a[1], a[2], "", (e[i][0] if i < len(e) and e[i] else ""), "", "", ""])
        if n < 200:
            break
        start = end + 1
    if not rows:
        raise RuntimeError("sheet read returned nothing")
    return rows


def flush(cfg: dict, home: Path) -> str:
    """Copy new lines of sheet_outbox.jsonl into the Google Sheet through Composio. Returns a short summary."""
    c = cfg.get("composio") or {}
    key = (c.get("api_key") or "").strip()
    if not key:
        return ""
    if not _lock.acquire(blocking=False):
        return ""
    try:
        out, off_f = home / "sheet_outbox.jsonl", home / "sheet_outbox.offset"
        if not out.exists():
            return ""
        lines = [l for l in out.read_text(encoding="utf-8").splitlines() if l.strip()]
        try:
            off = int(off_f.read_text().strip() or 0)
        except Exception:
            off = 0
        new = []
        for l in lines[off:]:
            try:
                new.append(json.loads(l))
            except Exception:
                pass
        if not new:
            return ""
        accts = [c["sheets_account"]] if c.get("sheets_account") else _accounts(key)
        rows, acct, err = None, None, ""
        for a in accts:
            try:
                rows, acct = _read(key, a), a
                break
            except Exception as e:
                err = str(e)
        if rows is None:
            raise RuntimeError(err or "no Google Sheets account on Composio")
        rows = [list(r) + [""] * (8 - len(r)) for r in rows]
        index = {}
        for i, r in enumerate(rows[1:], start=2):
            if _norm(r[1]):
                index[_norm(r[1])] = i  # bottom-most wins
        last = max([i for i, r in enumerate(rows, start=1) if (r[0] or r[1]).strip()] or [1])
        cells, added, updated = {}, 0, set()
        for d in new:
            k = _norm(d.get("founder"))
            if not k:
                continue
            if k in index:
                i = index[k]
                r = rows[i - 1]
                if d.get("latest"):
                    cells[f"F{i}"] = d["latest"]
                if d.get("next"):
                    cells[f"G{i}"] = d["next"]
                if d.get("yes"):
                    cells[f"H{i}"] = d["yes"]
                for col, n, field in (("A", 0, "account"), ("C", 2, "company"), ("E", 4, "icp")):
                    v = (r[n] or "").strip()
                    if d.get(field) and (not v or v.lower() in ("not found", "not given")):
                        cells[f"{col}{i}"] = d[field]
                        r[n] = d[field]
                updated.add(i)
            else:
                last += 1
                index[k] = last
                rows.append([d.get("account", ""), d["founder"], d.get("company", ""), "", d.get("icp", ""),
                             d.get("latest", ""), d.get("next", ""), d.get("yes", "")])
                for col, v in zip("ABCDEFGH", rows[-1]):
                    cells[f"{col}{last}"] = v
                added += 1
        if cells:
            _tool(key, acct, "GOOGLESHEETS_UPDATE_VALUES_BATCH", {
                "spreadsheet_id": SHEET_ID, "valueInputOption": "RAW",
                "data": [{"range": f"{TAB}!{a1}", "values": [[v]]} for a1, v in cells.items()]})
        off_f.write_text(str(len(lines)))
        return f"{len(updated)} updated, {added} added"
    finally:
        _lock.release()
