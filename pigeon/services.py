"""Calendly (read only), Gmail (send), phone + Mac notifications."""
from __future__ import annotations

import json
import mimetypes
import smtplib
import ssl
import subprocess
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path


# ---------------------------------------------------------------- Calendly (never books, cancels or reschedules)
class Calendly:
    def __init__(self, token: str, user_uri: str):
        self.token, self.user = token, user_uri

    def _get(self, path: str, **q) -> dict:
        url = path if path.startswith("http") else "https://api.calendly.com" + path
        if q:
            url += "?" + urllib.parse.urlencode(q)
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.token}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    def events(self, min_start: datetime, status: str | None = "active") -> list:
        q = dict(user=self.user, min_start_time=min_start.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
                 sort="start_time:asc", count=100)
        if status:
            q["status"] = status
        return self._get("/scheduled_events", **q).get("collection", [])

    def invitees(self, event_uri: str) -> list:
        return self._get(event_uri + "/invitees", count=10).get("collection", [])


def upcoming_calls(cal: Calendly, days_back: int = 3) -> list:
    out = []
    for e in cal.events(datetime.now(timezone.utc) - timedelta(days=days_back)):
        for i in cal.invitees(e["uri"]):
            if i.get("status") == "canceled":
                continue
            out.append({"uuid": e["uri"].rsplit("/", 1)[-1], "start": e["start_time"], "created": e.get("created_at", ""),
                        "name": i.get("name", ""), "email": i.get("email", ""), "tz": i.get("timezone") or "Asia/Kolkata",
                        "note": " ".join(qa.get("answer", "") for qa in i.get("questions_and_answers") or [])})
    return out


# ---------------------------------------------------------------- Gmail via an app password
def send_email(cfg: dict, to: str, subject: str, body: str, attachments: list | None = None) -> None:
    g = cfg.get("gmail") or {}
    if not (g.get("address") and g.get("app_password")):
        raise RuntimeError("gmail not configured")
    m = EmailMessage()
    m["From"] = g.get("from_name", "") and f'{g["from_name"]} <{g["address"]}>' or g["address"]
    m["To"] = to
    if g.get("cc"):
        m["Cc"] = g["cc"]
    m["Subject"] = subject
    m.set_content(body)
    for a in attachments or []:
        p = Path(a)
        ct = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        mt, st = ct.split("/", 1)
        m.add_attachment(p.read_bytes(), maintype=mt, subtype=st, filename=p.name)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context()) as s:
        s.login(g["address"], g["app_password"])
        s.send_message(m)


# ---------------------------------------------------------------- notifications
def notify(cfg: dict, title: str, text: str, urgent: bool = False) -> None:
    try:
        subprocess.run(["osascript", "-e", f'display notification {json.dumps(text[:220])} with title {json.dumps("Pigeon: " + title)}'],
                       timeout=5, capture_output=True)
    except Exception:
        pass
    topic = cfg.get("ntfy_topic")
    if topic:
        try:
            req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=text.encode()[:3500],
                                         headers={"Title": ("Pigeon: " + title).encode("ascii", "ignore").decode(),
                                                  "Priority": "high" if urgent else "default"})
            urllib.request.urlopen(req, timeout=10).read()
        except Exception:
            pass
