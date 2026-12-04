"""Email through Lakshya's Gmail, connected on Composio (needs "composio": {"api_key"} in config).

The sender is the Gmail account whose Composio connection mentions "gmail_from" (default lakshyamody@gmail.com),
so the agent never sends from any other Gmail that happens to be connected.
"""
from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import re
import urllib.request
from pathlib import Path

from . import composio, sheet, templates as T

log = logging.getLogger("pigeon")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_acct_cache: dict = {}


def find_email(text: str) -> str:
    m = EMAIL_RE.findall(text or "")
    return m[-1].rstrip(".") if m else ""


def _gmail_account(cfg: dict) -> str:
    c = cfg.get("composio") or {}
    want = (c.get("gmail_from") or "lakshyamody@gmail.com").lower()
    if c.get("gmail_account"):
        return c["gmail_account"]
    if want in _acct_cache:
        return _acct_cache[want]
    if composio.is_consumer(c["api_key"]):
        for a in composio.accounts(c["api_key"], "gmail"):
            if a["email"] == want:
                _acct_cache[want] = a["id"]
                return a["id"]
        raise RuntimeError(f"no active Gmail connection for {want} on Composio")
    out = sheet._call(c["api_key"], "/api/v3/connected_accounts?toolkit_slugs=gmail&statuses=ACTIVE&limit=50", method="GET")
    for x in out.get("items", []):
        if want in json.dumps(x).lower():
            _acct_cache[want] = x["id"]
            return x["id"]
    raise RuntimeError(f"no active Gmail connection for {want} on Composio")


def _upload(key: str, path: Path) -> dict:
    data = path.read_bytes()
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    r = sheet._call(key, "/api/v3.1/files/upload/request", {"toolkit_slug": "gmail", "tool_slug": "GMAIL_SEND_EMAIL",
                                                             "filename": path.name, "mimetype": mime,
                                                             "md5": hashlib.md5(data).hexdigest()})
    url = r.get("new_presigned_url") or r.get("newPresignedUrl")
    if not url or not r.get("key"):
        raise RuntimeError(f"upload request failed: {str(r)[:200]}")
    put = urllib.request.Request(url, data=data, method="PUT", headers={"Content-Type": mime})
    with urllib.request.urlopen(put, timeout=60) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"upload failed: HTTP {resp.status}")
    return {"name": path.name, "mimetype": mime, "s3key": r["key"]}


def send(cfg: dict, to: str, subject: str, body: str, file: str | None = None) -> None:
    c = cfg.get("composio") or {}
    if not c.get("api_key"):
        raise RuntimeError("Composio API key not set")
    if cfg.get("dry_run"):
        log.info("DRY RUN email to %s: %s", to, subject)
        return
    acct = _gmail_account(cfg)
    args = {"recipient_email": to, "subject": subject, "body": body, "is_html": False}
    if composio.is_consumer(c["api_key"]):
        if file:
            composio.send_with_attachment(c["api_key"], acct, args, file)
        else:
            composio.execute(c["api_key"], "GMAIL_SEND_EMAIL", args, acct)
        return
    if file:
        args["attachment"] = _upload(c["api_key"], Path(file))
    sheet._tool(c["api_key"], acct, "GMAIL_SEND_EMAIL", args)


def list_email(first: str, brand: str, count: int | None, account: str) -> tuple[str, str]:
    """Subject and body for emailing a finished list. Always sent from Lakshya's Gmail, so it's signed Lakshya."""
    b = (brand or "").rstrip(".") or "you"
    n = count or 10
    via = "on LinkedIn" if account == "Lakshya" else "on LinkedIn with Thea"
    body = (f"Hey {first},\n\nHere's the list for {b} we spoke about {via}.\n\n"
            f"I've picked out {n} Reddit conversations where people are discussing things related to what you sell. "
            "Thought these would be a good starting point to show you the kind of opportunities we're finding.\n\n"
            "Have a look whenever you get a chance. Would love to know what you think.\n\n"
            "Lakshya\nPigeon (trypigeon.in)")
    subject = f"Reddit conversations for {b}" if brand else "Your Reddit conversations list"
    return subject, body
