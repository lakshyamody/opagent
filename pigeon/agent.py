"""Pigeon live agent: runs all the time on Lakshya's Mac (launchd keeps it alive).

Every cycle (default 90 s), on both LinkedIn accounts:
  - new replies -> triage -> call link right away / plain-yes template (if on) / won -> invoice + agreement / phone alert
  - Calendly -> new-booking alerts and the call reminder about 2 hours before
  - queued no-reply follow-ups (FU1..FU5), one per account per gap, inside send hours
  - scheduled jobs: Kestrel daily client runs + trackers, Mon/Sat client reports and team update,
    weekly learning review, demo lists from ~/Pigeon/demolists
"""
from __future__ import annotations

import argparse
import json
import shutil
import logging
import logging.handlers
import os
import random
import re
import subprocess
import sys
import time
from zoneinfo import ZoneInfo
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import brain, mail, rules, sheet, templates as T
from .services import Calendly, notify, send_email, upcoming_calls
from .store import Store

APP = Path(__file__).resolve().parent.parent
HOME = Path(os.path.expanduser("~/Pigeon"))
log = logging.getLogger("pigeon")


class ClaudeUnavailable(Exception):
    pass


def now_ms() -> int:
    return int(time.time() * 1000)


class Agent:
    def __init__(self, cfg: dict, dry: bool = False, cfg_path: str = ""):
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.proc = None  # running worker process (opener checks, list building)
        self.once = False
        self.dry = dry or cfg.get("dry_run", False)
        self.jobs = cfg.get("jobs", {})
        self.store = Store(str(HOME / ("pigeon-dry.db" if self.dry else "pigeon.db")))  # a dry run never marks anything as done for the live agent
        # prospect list (names, companies) stays on this Mac, never in the repo
        tp = next((p for p in (Path("~/.pigeon-live/targets.json").expanduser(), APP / "data" / "targets.json") if p.exists()), None)
        self.targets = json.loads(tp.read_text()) if tp else []
        self.accounts = {}
        self.cal = None
        c = cfg.get("calendly") or {}
        if c.get("token"):
            self.cal = Calendly(c["token"], c["user_uri"])
        self.has_claude = brain.available(cfg.get("claude_cmd", "claude"))
        if cfg.get("claude_oauth_token"):  # long-lived token from `claude setup-token`, for running unattended
            brain.ENV["CLAUDE_CODE_OAUTH_TOKEN"] = cfg["claude_oauth_token"].strip()
        self.conv_cache = {}  # account -> (fetched_at, [convs])

    # ------------------------------------------------------------------ helpers
    def doing(self, text: str):
        """what the agent is doing right now, for the dashboard"""
        try:
            tmp = HOME / "now.json.tmp"
            tmp.write_text(json.dumps({"text": text, "at": time.time()}))
            tmp.replace(HOME / "now.json")
        except Exception:
            pass

    def say(self, title: str, text: str, urgent: bool = False):
        log.info("NOTIFY %s: %s", title, text)
        notify(self.cfg, title, text, urgent)

    def brand_for(self, full_name: str) -> str:
        n = rules.norm(full_name)
        for t in self.targets:
            if rules.norm(t.get("name")) == n and t.get("company"):
                return t["company"]
        return ""

    def is_d2c_target(self, full_name: str) -> bool:
        """On a connect-target list (all D2C brands) and not marked as a non-D2C skip."""
        n = rules.norm(full_name)
        return any(rules.norm(t.get("name")) == n for t in self.targets) and n not in (self.store.get("non_d2c") or [])

    def paused(self, acct: str) -> bool:
        return (self.store.get(f"pause:{acct}") or 0) > time.time()

    def pause(self, acct: str, why: str, hours: float = 12):
        self.store.set(f"pause:{acct}", time.time() + hours * 3600)
        self.store.event(acct, "blocked", "", why)
        self.say(f"{acct} paused", f"LinkedIn pushed back on {acct}'s account ({why[:120]}). Paused {hours:.0f}h. Nothing more goes out from it.", True)

    def in_hours(self) -> bool:
        a, b = self.cfg.get("send_hours_ist", [9, 21])
        return a <= rules.ist().hour < b

    def thread_text(self, msgs: list) -> str:
        return "\n".join(("US: " if m["mine"] else "THEM: ") + m["text"].replace("\n", " ") for m in rules.live(msgs))

    def _send(self, acc, urn: str, text: str, kind: str, name: str, min_gap: float = 20, file: str | None = None) -> bool:
        a = acc.name
        if self.paused(a):
            return False
        wait = (self.store.get(f"last_send:{a}") or 0) + min_gap - time.time()
        if wait > 0:
            time.sleep(wait)
        self.doing(f"Sending {kind} to {name} ({a})")
        if self.dry:
            log.info("[dry run] %s -> %s (%s): %s", a, name, kind, text[:160])
            self.store.event(a, "dry_" + kind, name, text)
            return True
        r = acc.send(urn, text, file)
        self.store.set(f"last_send:{a}", time.time())
        if not r.get("ok"):
            self.store.event(a, "send_failed", name, text, kind=kind, status=r.get("status"), err=r.get("err"))
            self.say("send failed", f"{a} -> {name} ({kind}) failed: {r.get('status')} {r.get('err', '')[:120]}", True)
            return False
        self.store.event(a, kind, name, text, urn=urn)
        log.info("SENT %s -> %s (%s)", a, name, kind)
        return True

    # ------------------------------------------------------------------ accounts
    def account(self, name: str):
        if name not in self.accounts:
            from .li import Account
            self.accounts[name] = Account(self.pw, name, self.cfg["accounts"][name])
        return self.accounts[name]

    def ready(self, name: str):
        if self.paused(name):
            return None
        acc = self.account(name)
        self.login_ok = getattr(self, "login_ok", {})
        try:
            ok = acc.check_identity()
            self.login_ok[name] = ok
            if not ok:
                if not self.store.get(f"warned_login:{name}"):
                    self.say("login needed", f"The {name} Chrome window isn't signed in as {name} (it shows {acc.me.get('name') if acc.me else 'nobody'}). Run: pigeon login")
                    self.store.set(f"warned_login:{name}", True)
                return None
            self.store.set(f"warned_login:{name}", False)
            return acc
        except Exception as e:
            from .li import Blocked
            if isinstance(e, Blocked):
                self.pause(name, str(e))
            else:
                log.warning("%s not reachable: %s", name, e)
                acc.page = None
            return None

    def recent_convs(self, acc, days: int = 30, ttl: int = 1800) -> list:
        at, cs = self.conv_cache.get(acc.name, (0, []))
        if time.time() - at > ttl:
            cs = acc.convs(now_ms() - days * 86400000, max_pages=12)
            self.conv_cache[acc.name] = (time.time(), cs)
        return cs

    # ------------------------------------------------------------------ 1. replies
    def check_inbox(self, acc):
        a = acc.name
        since = self.store.get(f"since:{a}") or now_ms() - 2 * 3600 * 1000
        started = now_ms()
        self.doing(f"Checking {a}'s inbox")
        for c in acc.convs(since - 5 * 60 * 1000, max_pages=3):
            msgs = acc.msgs(c["urn"])
            w = rules.waiting_on_us(msgs)
            if not w or rules.opener_index(rules.live(msgs)) < 0:
                continue  # last word is ours, or we never wrote to them
            key = f"{a}:{c['urn']}:{w[-1]['at']}"
            if self.store.done("seen", key):
                continue
            self.doing(f"Reading {c['first']} {c['last']}'s reply ({a})")
            try:
                self.handle_reply(acc, c, msgs, w)
            except ClaudeUnavailable:
                return  # keep since where it was, so these replies come back next time
            self.store.mark("seen", key)
            time.sleep(random.uniform(1.0, 2.5))
        self.store.set(f"since:{a}", started)
        if self.store.get("claude_down_since"):
            self.store.set("claude_down_since", 0)
            self.say("claude back", "Claude is answering again; replies and lists are back to normal.", True)

    def claude_down(self, err: str):
        if not self.store.get("claude_down_since"):
            self.store.set("claude_down_since", time.time())
        if time.time() - (self.store.get("warned_claude") or 0) > 6 * 3600:
            self.store.set("warned_claude", time.time())
            self.say("claude down", "Claude isn't answering, so replies and lists are on hold (follow-ups still go). "
                                    f"Nothing is dropped. {err[:300]}", True)

    def handle_reply(self, acc, c, msgs, w):
        a = acc.name
        name = f"{c['first']} {c['last']}".strip()
        first = rules.first_name(name)
        new = "\n".join(m["text"] for m in w)
        dnc = rules.is_dnc(name, c["headline"], self.cfg.get("do_not_contact")) or self.store.done("dnc", f"{a}:{c['urn']}")
        if self.has_claude:
            tri = brain.triage(self.thread_text(msgs), new, self.cfg.get("claude_cmd", "claude"), c.get("headline", ""))
        else:
            tri = {}
        if "claude -p failed" in str((tri or {}).get("error", "")):
            # Claude itself is down: leave this reply unread so it's answered properly once Claude works again
            self.claude_down(tri["error"])
            raise ClaudeUnavailable(tri["error"])
        if not tri or "error" in tri:
            tri = {"call_request": rules.looks_like_call(new), "proposed_time": rules.mentions_time(new),
                   "plain_yes": rules.looks_like_plain_yes(new), "list_request": rules.looks_like_plain_yes(new),
                   "stop": rules.looks_like_stop(new), "won": False, "needs_lakshya": True, "summary": new[:120]}
        self.store.event(a, "reply", name, new, triage=tri, urn=c["urn"])
        did = []

        if tri.get("stop"):
            self.store.mark("dnc", f"{a}:{c['urn']}", {"name": name})
            dnc = True
            did.append("marked do-not-contact")

        if not dnc and tri.get("call_request") and self.jobs.get("call_links", True):
            booked = self.booked(name)
            if rules.sent_marker(msgs, T.MARK_CALLBOOK):
                did.append("asked for a call again (link was already sent, left for you)")
            elif booked:
                did.append("asked for a call (already booked on Calendly)")
            else:
                when = (tri.get("time_text") or "").strip().rstrip(".?!")
                if tri.get("proposed_time"):
                    text = T.CALLBOOK_PROPOSED.format(time=when or "that", my=T.my(a), link=T.CALENDLY)
                else:
                    text = T.fill(T.CALLBOOK, first, self.brand_for(name), my=T.my(a), link=T.CALENDLY)
                fresh = acc.msgs(c["urn"])  # re-read right before sending
                if rules.waiting_on_us(fresh) and not rules.sent_marker(fresh, T.MARK_CALLBOOK):
                    if self._send(acc, c["urn"], text, "callbook", name):
                        did.append("call link sent")

        # chat flow: interest in the list -> qualifying question 1, then 2, then 3 (the list builds meanwhile and never waits)
        if not dnc and self.jobs.get("qual_flow", True) and not tri.get("stop") and not tri.get("needs_lakshya") \
                and not any(x == "call link sent" for x in did) and not rules.sent_marker(msgs, T.MARK_LIST):
            step = None
            if tri.get("list_request") and not rules.sent_marker(msgs, T.MARK_QUAL1):
                step = ("qual1", T.fill(T.QUAL1, first, self.brand_for(name)))
            elif rules.last_ours_has(msgs, T.MARK_QUAL1) and not rules.sent_marker(msgs, T.MARK_QUAL2):
                step = ("qual2", T.QUAL2)
            elif rules.last_ours_has(msgs, T.MARK_QUAL2) and not rules.sent_marker(msgs, T.MARK_QUAL3):
                step = ("qual3", T.fill(T.QUAL3, first, self.brand_for(name)))
            if step:
                fresh = acc.msgs(c["urn"])
                if rules.waiting_on_us(fresh) and self._send(acc, c["urn"], step[1], step[0], name):
                    did.append(f"{step[0]} question sent")

        if tri.get("list_request"):
            self.store.event(a, "list_request", name, new)
            did.append("wants the list")
            if not dnc and self.jobs.get("auto_lists", True) and not rules.sent_marker(msgs, T.MARK_LIST) \
                    and not self.store.done("listq", f"{a}:{c['urn']}"):
                self.queue_list(a, c, msgs)
                did.append("list being built")

        sent_now = any(x == "call link sent" or x.endswith("question sent") for x in did)
        if not dnc and not sent_now and not tri.get("stop") and self.jobs.get("auto_reply", True) and self.has_claude:
            did.append(self.auto_reply(acc, c, msgs, new, name))

        if tri.get("won"):
            did.append(self.won(acc, c, msgs, name))

        addr = mail.find_email(new)
        if addr and not dnc:
            self.store.set(f"email:{a}:{c['urn']}", addr)
            lf = self.store.get(f"listfile:{a}:{c['urn']}")
            if lf and not self.store.done("list_emailed", f"{a}:{c['urn']}"):
                did.append(self.email_list(a, c["urn"], name, lf))
        if not dnc or tri.get("stop"):
            self.sheet_reply(a, name, new, tri, did)

        head = f"{name} ({a})"
        body = (tri.get("summary") or new)[:200]
        if did:
            body += "\n-> " + "; ".join(did)
        if self.jobs.get("reply_alerts", True):
            self.say(head, body, urgent=bool(tri.get("won") or tri.get("call_request") or tri.get("needs_lakshya")))

    def target(self, name: str) -> dict:
        n = rules.norm(name)
        return next((t for t in self.targets if rules.norm(t.get("name")) == n), {})

    def sheet_reply(self, a, name, new, tri, did):
        """One row per reply in Lakshya's replies sheet: prospects on our lists, or anyone asking for a list or a call."""
        t = self.target(name)
        if not (t or tri.get("list_request") or tri.get("call_request")):
            return
        msg = " ".join(new.split())[:180]
        latest = f"{sheet.stamp()}: '{msg}'"
        done = [x for x in did if x and x != "no reply needed"]
        if done:
            latest += " -> " + "; ".join(done)[:200]
        yes = ""
        if tri.get("stop"):
            nxt, yes = "Stop: not interested", "No"
        elif "call link sent" in did:
            nxt, yes = "Wait for their booking on Aman's Calendly", "Yes"
        elif tri.get("call_request"):
            nxt, yes = "Book the call with Aman", "Yes"
        elif any(x.startswith("NEEDS YOU") for x in did) or (tri.get("needs_lakshya") and not any(x.startswith("replied") for x in did)):
            nxt = "Lakshya replies"
        elif tri.get("list_request"):
            nxt, yes = "List being built (Lakshya's demo-list process)", "Yes"
        else:
            nxt = "Agent handling"
        icp = ", ".join(x for x in (t.get("sells"), t.get("country")) if x)
        sheet.push(self.cfg, {"account": a, "founder": name, "company": t.get("company") or self.brand_for(name),
                              "icp": icp, "latest": latest, "next": nxt, "yes": yes})

    def email_list(self, a, urn, name, lf: dict) -> str:
        """Email a sent list to the address they gave us (once). lf = {"path", "brand", "count"}."""
        to = self.store.get(f"email:{a}:{urn}")
        c = self.cfg.get("composio") or {}
        if not to or not c.get("api_key") or not c.get("email_lists"):
            return ""
        if self.store.done("list_emailed", f"{a}:{urn}"):
            return "list already emailed"
        subject, body = mail.list_email(rules.first_name(name), lf.get("brand", ""), lf.get("count"), a)
        try:
            mail.send(self.cfg, to, subject, body, lf.get("path"))
        except Exception as e:
            self.say("email failed", f"{name}: list to {to} not sent ({str(e)[:150]})", urgent=True)
            return f"email to {to} failed"
        self.store.mark("list_emailed", f"{a}:{urn}", {"to": to})
        self.store.event(a, "email", name, f"list emailed to {to}: {Path(lf.get('path', '')).name}")
        sheet.push(self.cfg, {"account": a, "founder": name, "latest": f"{sheet.stamp()}: list emailed to {to}"})
        return f"list emailed to {to}"

    def after_list_sent(self, a, urn, name, path, count, brand="", keep=""):
        """path: where the file is now; keep: where it will live afterwards (approved lists move to sent/)."""
        lf = {"path": str(path), "count": count, "brand": brand}
        self.store.set(f"listfile:{a}:{urn}", dict(lf, path=keep or str(path)))
        self.sheet_list_sent(a, name, Path(path).name, count, brand)
        r = self.email_list(a, urn, name, lf)
        if r:
            log.info("%s: %s", name, r)

    def sheet_list_sent(self, a, name, file_name, count, brand=""):
        n = f", {count} threads" if count else ""
        sheet.push(self.cfg, {"account": a, "founder": name, "company": brand,
                              "latest": f"List sent {sheet.stamp()} ({file_name}{n}) from {a} with list message",
                              "next": "Wait for feedback; book call with Aman", "yes": "Yes"})

    def auto_reply(self, acc, c, msgs, new, name) -> str:
        a = acc.name
        role = "Pigeon founder" if a == "Lakshya" else "on the Pigeon team"
        p = (APP / "prompts" / "reply.md").read_text().replace("{{FAQ}}", (APP / "prompts" / "chatflow.md").read_text()) \
            .replace("{{ACCOUNT}}", a).replace("{{ROLE}}", role).replace("{{MY}}", T.my(a)) \
            .replace("{{HEADLINE}}", c.get("headline", "")).replace("{{BRAND}}", self.brand_for(name) or "unknown") \
            .replace("{{THREAD}}", self.thread_text(msgs)[-6000:]).replace("{{NEW}}", new[-2000:])
        try:
            r = brain._json(brain.run(p, self.cfg.get("claude_cmd", "claude"), timeout=180))
        except Exception as e:
            return f"reply not written ({e})"[:80]
        if r.get("action") == "reply" and r.get("text"):
            fresh = acc.msgs(c["urn"])
            if not rules.waiting_on_us(fresh):
                return "already answered"
            if self._send(acc, c["urn"], r["text"].strip(), "reply", name):
                return "replied: " + r["text"][:80]
            return "reply failed"
        if r.get("action") == "flag":
            self.store.event(a, "flag", name, new, reason=r.get("reason"))
            return "NEEDS YOU: " + (r.get("reason") or "")[:100]
        return "no reply needed"

    # ------------------------------------------------------------------ slow jobs in a worker process
    def queue_job(self, job: dict):
        q = self.store.get("jobs") or []
        job.setdefault("id", f"{job['type']}-{int(time.time() * 1000)}-{random.randint(100, 999)}")
        job.setdefault("due", time.time())
        q.append(job)
        self.store.set("jobs", q)

    def queue_list(self, a, c, msgs, delay_min: float | None = None, src: str = "live"):
        name = f"{c['first']} {c['last']}".strip()
        if any(rules.norm(name) == rules.norm(x) for x in self.cfg.get("lists_already_sent", [])) or \
                rules.norm(name) in (self.store.get("lists_removed") or []):
            self.store.mark("listq", f"{a}:{c['urn']}", {"name": name, "skipped": "already sent"})
            return
        t = next((t for t in self.targets if rules.norm(t.get("name")) == rules.norm(name)), {})
        if self.cfg.get("list_source", "claude") == "raw":
            # Lakshya's demo-list process: he drops the raw <brand>demolist.xlsx, the agent does the rest and sends it
            w = self.store.get("waiting_lists") or []
            if not any(x["urn"] == c["urn"] for x in w):
                brand = t.get("company", "") or self.brand_for(name)
                w.append({"acct": a, "urn": c["urn"], "name": name, "first": c["first"], "headline": c.get("headline", ""),
                          "brand": brand, "at": time.time(), "src": src})
                self.store.set("waiting_lists", w)
                self.store.mark("listq", f"{a}:{c['urn']}", {"name": name})
                self.store.event(a, "list_waiting", name, brand or c.get("headline", ""))
                self.say("raw list needed", f"{name} ({brand or c.get('headline', '')[:60]}) wants a list. Drop {brand or 'the brand'}demolist.xlsx in ~/Pigeon/demolists/inbox and it goes out by itself.")
            return
        if any(j.get("type") == "list" and j.get("urn") == c["urn"] for j in (self.store.get("jobs") or [])):
            return  # already queued
        d = self.cfg.get("list_delay_min", 30) if delay_min is None else delay_min
        self.store.mark("listq", f"{a}:{c['urn']}", {"name": name})
        self.queue_job({"type": "list", "acct": a, "urn": c["urn"], "name": name, "first": c["first"], "headline": c.get("headline", ""),
                        "brand": t.get("company", "") or self.brand_for(name), "website": "", "thread": self.thread_text(msgs),
                        "due": time.time() + d * 60, "src": src})

    def run_jobs(self):
        jd = HOME / "jobs"
        jd.mkdir(parents=True, exist_ok=True)
        if self.proc is not None:
            if self.proc.poll() is None:
                return
            job = self.store.get("job_running")
            self.proc = None
            self.store.set("job_running", None)
            if job:
                rp = jd / f"{job['id']}.result.json"
                res = json.loads(rp.read_text()) if rp.exists() else {"error": "worker died"}
                try:
                    if job["type"] == "demolist":
                        from .jobs import demolist_done
                        demolist_done(self, job, res)
                    else:
                        (self.on_opener if job["type"] == "opener" else self.on_list)(job, res)
                except Exception as e:
                    log.error("job result %s: %s\n%s", job["id"], e, traceback.format_exc())
        if self.dry or self.once:
            return
        q = self.store.get("jobs") or []
        due = [j for j in q if j["type"] in ("opener", "list", "demolist") and j["due"] <= time.time()]
        if not due:
            return
        r = self.cfg.get("reddit") or {}
        if self.cfg.get("list_source", "claude") in ("raw", "hold"):  # hold: keep the queue, build nothing
            due = [j for j in due if j["type"] != "list"]
            if not due:
                return
        elif self.cfg.get("list_source", "claude") == "claude":
            pass
        elif self.cfg.get("list_source") == "leads":
            if not (self.cfg.get("leads") or {}).get("vm"):
                if not self.store.get("warned_leads"):
                    self.store.set("warned_leads", True)
                    self.say("lists waiting", "Lists are queued for Kestrel's reddit-leads. Put the reader VM's ssh address in config.json (leads.vm).", True)
                due = [j for j in due if j["type"] != "list"]
                if not due:
                    return
        elif self.cfg.get("list_source") == "kestrel" and not (self.cfg.get("kestrel") or {}).get("demo_profile_id"):
            if not self.store.get("warned_kestrel"):
                self.store.set("warned_kestrel", True)
                self.say("lists waiting", "Lists are queued for Kestrel. Put your demo profile's id in config.json (kestrel.demo_profile_id) and restart.", True)
            due = [j for j in due if j["type"] != "list"]
            if not due:
                return
        elif self.cfg.get("list_source") != "kestrel" and not (r.get("client_id") and r.get("client_secret")):
            if any(j["type"] == "list" for j in due) and not self.store.get("warned_reddit"):
                self.store.set("warned_reddit", True)
                self.say("lists waiting", "Lists are queued. Put the id of the Kestrel profile to search Reddit with in config.json (kestrel.search_profile_id) and run pigeon restart.", True)
            due = [j for j in due if j["type"] != "list"]
            if not due:
                return
        job = sorted(due, key=lambda j: (j["type"] != "list", j["due"]))[0]
        self.store.set("jobs", [j for j in q if j["id"] != job["id"]])
        job["config"] = self.cfg_path
        job["out_dir"] = str(HOME / "lists" / "sent")
        if job["type"] == "list" and not job.get("thread"):
            try:  # fill in the conversation so Claude sees their ICP and what they asked for
                acc = self.ready(job["acct"])
                if acc:
                    job["thread"] = self.thread_text(acc.msgs(job["urn"]))
            except Exception:
                pass
        job["seen_users"] = self.store.get("list_users") or []
        (jd / f"{job['id']}.json").write_text(json.dumps(job, ensure_ascii=False))
        self.store.set("job_running", job)
        self.doing({"list": "Building list for ", "demolist": "Building the demo list from your raw file: "}.get(job["type"], "Checking website for opener: ") + job.get("name", ""))
        self.proc = subprocess.Popen([sys.executable, "-m", "pigeon.worker", str(jd / f"{job['id']}.json")], cwd=str(APP))
        log.info("worker started: %s %s", job["type"], job.get("name"))

    def on_list(self, job, res):
        a, name = job["acct"], job["name"]
        if "claude -p failed" in (res.get("error") or ""):
            self.claude_down(res["error"])
            res = dict(res, retry=True)
        if res.get("retry"):  # the reader or Claude was down: keep their place and try again later, nobody is dropped
            self.queue_job(dict(job, due=time.time() + 1800))
            if "claude -p failed" not in (res.get("error") or "") and time.time() - (self.store.get("warned_reader") or 0) > 6 * 3600:
                self.store.set("warned_reader", time.time())
                self.say("lists waiting", f"Can't reach Pigeon's reader, so lists are on hold and will retry every 30 min. {res.get('error', '')[:200]}", True)
            return
        if not res.get("error") and self.cfg.get("lists_review"):
            # hold for a look first: the file waits in demolists/review; moving it (and its .txt) to approved/ sends it
            rv = HOME / "demolists" / "review"
            rv.mkdir(parents=True, exist_ok=True)
            src = Path(res["path"])
            shutil.move(str(src), str(rv / src.name))
            (rv / (src.stem + ".txt")).write_text(name + "\n")
            if res.get("verdict"):
                (rv / f"{src.stem} verdict.md").write_text(res["verdict"])
            self.store.event(a, "list_review", name, f"{src.name} waiting in review ({res.get('count') or '?'} rows)")
            self.say("list ready to check", f"{src.name} for {name} ({a}) is in ~/Pigeon/demolists/review. Move it and its .txt to approved/ to send.", True)
            return
        if res.get("error"):
            self.store.event(a, "list_failed", name, res["error"])
            self.say("list not built", f"{name} ({a}): {res['error']}. You'll need to send this one yourself.", True)
            return
        acc = self.ready(a) if self.in_hours() else None
        if not acc:  # account busy or outside sending hours: send it later
            self.queue_job(dict(job, due=time.time() + 600, type="list_send", result=res))
            return
        self.send_list(acc, job, res)

    def send_list(self, acc, job, res):
        a, name = acc.name, job["name"]
        msgs = acc.msgs(job["urn"])
        if rules.sent_marker(msgs, T.MARK_LIST):
            return
        text = T.fill(T.LIST, rules.first_name(job.get("name") or job["first"]), res.get("brand") or job.get("brand"))
        if self._send(acc, job["urn"], text, "list", name, file=res["path"]):
            self.after_list_sent(acc.name, job["urn"], name, res["path"], res.get("count"), res.get("brand") or job.get("brand", ""))
            self.store.set("list_users", (self.store.get("list_users") or []) + res.get("users", []))
            self.say("list sent", f"{name} ({a}): {res.get('count')} threads for {res.get('brand') or 'them'}.\n{res.get('verdict', '')[:300]}")

    def on_opener(self, job, res):
        a, name = job["acct"], job["name"]
        if "claude -p failed" in str(res.get("error", "")):  # Claude down, not a bad fit: try again later
            self.claude_down(res["error"])
            self.queue_job(dict(job, due=time.time() + 1800))
            return
        if res.get("error") or not res.get("fit") or not (res.get("specific") or "").strip():
            self.store.mark("opener", job["profile"], {"skipped": res.get("reason") or res.get("error", "")})
            self.store.event(a, "opener_skipped", name, res.get("reason") or res.get("error", ""))
            return
        if a == "Thea" and "norway" in (res.get("country") or "").lower():
            self.store.mark("opener", job["profile"], {"skipped": "Norway"})
            return
        cap = int(self.cfg.get("caps", {}).get("openers_per_account_per_day", 20))
        if self.store.count_since("opener", time.time() - 86400, a + ":") >= cap:
            self.queue_job(dict(job, due=time.time() + 6 * 3600, type="opener_send", result=res))
            return
        acc = self.ready(a)
        if not acc:
            return
        self.send_opener(acc, job, res)

    def send_opener(self, acc, job, res):
        a = acc.name
        # skip if EITHER account already talks to them (e.g. Thea messaged them, now they connected with Lakshya too)
        for a2 in self.cfg["accounts"]:
            acc2 = acc if a2 == a else self.ready(a2)
            if acc2 and any(rules.norm(f"{c['first']} {c['last']}") == rules.norm(job["name"]) for c in self.recent_convs(acc2, days=90, ttl=300)):
                self.store.mark("opener", job["profile"], {"skipped": f"conversation exists on {a2}"})
                return
        if any(rules.norm(job["name"]) == rules.norm(x) for x in self.cfg.get("openers_hold", [])):
            self.store.mark("opener", job["profile"], {"skipped": "held for Lakshya"})
            return
        text = T.opener(a, rules.first_name(job.get("name") or job["first"]), res.get("brand", ""), res["specific"])
        if self.dry:
            log.info("[dry run] opener %s -> %s: %s", a, job["name"], text[:120])
            return
        r = acc.send_new(job["profile"], text)
        self.store.set(f"last_send:{a}", time.time())
        if r.get("ok"):
            self.store.mark("opener", job["profile"], {"name": job["name"]})
            self.store.mark("opener", f"{a}:{job['profile']}")
            self.store.event(a, "opener", job["name"], text, brand=res.get("brand"), site=res.get("website"))
        else:
            self.store.event(a, "send_failed", job["name"], text, kind="opener", status=r.get("status"), err=r.get("err"))

    def deferred_sends(self):
        """openers held back by the daily cap, lists finished while the account was busy"""
        q = self.store.get("jobs") or []
        keep, sent_msg = [], False
        for j in q:
            if j["type"] == "msg_send" and not sent_msg and j["due"] <= time.time() and self.in_hours() \
                    and time.time() - (self.store.get("last_msg_send") or 0) > 200:
                sent_msg = True  # one queued message at a time, a few minutes apart, so they never go out in a burst
                self.store.set("last_msg_send", time.time())
                acc = self.ready(j["acct"])
                if acc:
                    self.send_queued_msg(acc, j)
                    continue
            if j["type"] in ("opener_send", "list_send") and j["due"] <= time.time() and self.in_hours():
                acc = self.ready(j["acct"])
                if acc:
                    (self.send_opener if j["type"] == "opener_send" else self.send_list)(acc, j, j["result"])
                    continue
            keep.append(j)
        if len(keep) != len(q):
            self.store.set("jobs", keep)

    def send_invites(self):
        """One queued connection request per account per turn, spaced out, in sending hours, under a daily cap.
        LinkedIn's own weekly limit pauses invites (only) for that account; any real pushback pauses the account."""
        q = self.store.get("invites") or []
        if not q or not self.in_hours():
            return
        cap = int(self.cfg.get("caps", {}).get("invites_per_account_per_day", 60))
        gap = float(self.cfg.get("caps", {}).get("invite_gap_min", 6)) * 60
        from .li import Blocked
        for a in self.cfg["accounts"]:
            mine = [i for i in q if i.get("acct") == a]
            if not mine or time.time() < (self.store.get(f"invite_pause:{a}") or 0):
                continue
            if time.time() - (self.store.get(f"last_invite:{a}") or 0) < gap * random.uniform(0.8, 1.4):
                continue
            if self.store.count_since("invite", time.time() - 86400, a + ":") >= cap:
                continue
            acc = self.ready(a)
            if not acc:
                continue
            i = mine[0]
            self.store.set(f"last_invite:{a}", time.time())
            try:
                r = acc.invite(i["slug"])
            except Blocked as e:
                self.pause(a, str(e))
                continue
            except Exception as e:
                log.warning("invite %s: %s", i["name"], e)
                r = {"ok": False, "err": str(e)[:200]}
            if r.get("limit"):
                self.store.set(f"invite_pause:{a}", time.time() + 12 * 3600)
                self.say("invite limit", f"LinkedIn's invitation limit reached on {a}'s account; connection requests resume in 12 hours "
                                         f"({len(mine)} still queued). Messages and replies carry on.", True)
                continue
            q = [x for x in (self.store.get("invites") or []) if x["slug"] != i["slug"]]
            self.store.set("invites", q)
            if r.get("ok"):
                self.store.mark("invite", f"{a}:{i['slug']}", {"name": i["name"]})
                self.store.event(a, "invite", i["name"], f"{i.get('company', '')} ({i.get('country', '')})")
                log.info("INVITE %s -> %s (%s)", a, i["name"], i.get("company", ""))
            else:
                self.store.event(a, "invite_skipped", i["name"], str(r.get("err") or r.get("body") or r.get("status"))[:200])

    def send_queued_msg(self, acc, j):
        """A message queued from the control file: skipped if they've written since (we no longer spoke last)."""
        name = j["name"]
        if rules.is_dnc(name, "", self.cfg.get("do_not_contact")):
            return
        hit = [c for c in acc.convs(now_ms() - 90 * 86400000, max_pages=15) if rules.norm(f"{c['first']} {c['last']}") == rules.norm(name)]
        if not hit:
            self.store.event(acc.name, "skipped", name, "queued message: no conversation found")
            return
        msgs = acc.msgs(hit[0]["urn"])
        if rules.waiting_on_us(msgs):
            self.store.event(acc.name, "skipped", name, "queued message: they replied, so it wasn't sent")
            return
        text = j["text"]
        if "{brand}" in text:
            m = None
            for x in reversed(msgs):
                if x.get("mine"):
                    m = re.search(r"(?:the list for|found for|conversations for) ([^\n.!?]{2,40}?)(?:[.!?\n]|$)", x.get("text", ""))
                    if m:
                        break
            brand = m.group(1).strip() if m else ""
            text = text.replace("for {brand}", f"for {brand}" if brand else "for you").replace("{brand}", brand or "you")
        if "{first}" in text:
            text = text.replace("{first}", rules.first_name(f"{hit[0]['first']} {hit[0]['last']}"))
        self._send(acc, hit[0]["urn"], text, j.get("kind", "manual"), name)

    def scan_openers(self, acc):
        a = acc.name
        self.doing(f"Checking {a}'s new connections")
        since = self.store.get("openers_since")
        if not since:
            since = int((time.time() - 3 * 86400) * 1000)
            self.store.set("openers_since", since)
        queued = {j.get("profile") for j in (self.store.get("jobs") or [])}
        for p in acc.connections(2):
            if p["at"] < since or self.store.done("opener", p["urn"]) or p["urn"] in queued:
                continue
            name = f"{p['first']} {p['last']}".strip()
            if rules.is_dnc(name, p["headline"], self.cfg.get("do_not_contact")):
                self.store.mark("opener", p["urn"], {"skipped": "dnc"})
                continue
            t = next((t for t in self.targets if (p["slug"] and t.get("slug") == p["slug"]) or rules.norm(t.get("name")) == rules.norm(name)), {})
            if a == "Thea" and (t.get("country") or "").lower() == "norway":
                self.store.mark("opener", p["urn"], {"skipped": "Norway"})
                continue
            self.queue_job({"type": "opener", "acct": a, "profile": p["urn"], "name": name, "first": p["first"],
                            "headline": p["headline"], "company": t.get("company", ""), "sells": t.get("sells", "")})

    def scan_list_backlog(self, acc):
        """D2C founders who asked for a list since `list_backlog_since` (Lakshya, Dec 2: last week and this week) and never got one."""
        a = acc.name
        n = 0
        since_ms = int(datetime.fromisoformat(self.cfg.get("list_backlog_since", "2026-11-23") + "T00:00:00+05:30").timestamp() * 1000)
        self.doing(f"Looking for people still owed a list ({a})")
        for c in acc.convs(since_ms, max_pages=15):
            key = f"{a}:{c['urn']}"
            if self.store.done("listq", key) or self.store.done("dnc", key):
                continue
            name = f"{c['first']} {c['last']}".strip()
            if rules.is_dnc(name, c["headline"], self.cfg.get("do_not_contact")):
                continue
            self.doing(f"Owed a list? Checking {name} ({a})")
            msgs = rules.live(acc.msgs(c["urn"]))
            if rules.opener_index(msgs) < 0 or not rules.they_replied_after_opener(msgs) or rules.sent_marker(msgs, T.MARK_LIST):
                continue
            fi = rules.opener_index(msgs)
            replies = [m for m in msgs[fi + 1:] if not m["mine"]]
            if not replies or replies[-1]["at"] < since_ms:
                continue  # they last wrote before the window
            theirs = "\n".join(m["text"] for m in msgs if not m["mine"])
            if not (rules.sent_marker(msgs, T.MARK_PLAIN_YES) or re.search(r"\b(yes|yeah|sure|ok|okay|please|share|send|go ahead|would love|interested)\b", theirs, re.I)):
                continue
            tri = brain.triage(self.thread_text(msgs), theirs, self.cfg.get("claude_cmd", "claude"), c.get("headline", "")) if self.has_claude else {}
            if tri.get("list_request") and not tri.get("stop") and tri.get("d2c_founder"):
                self.queue_list(a, c, msgs, delay_min=0, src="backlog")
                n += 1
            time.sleep(random.uniform(1, 2))
        if n:
            self.say("lists queued", f"{a}: {n} people still owed a list. Building them now, one at a time.")

    def booked(self, name: str) -> bool:
        if not self.cal:
            return False
        try:
            n = rules.norm(name)
            return any(rules.norm(x["name"]) == n for x in self.calls())
        except Exception:
            return False

    # ------------------------------------------------------------------ 2. won -> invoice + agreement
    def won(self, acc, c, msgs, name) -> str:
        a = acc.name
        key = f"{a}:{c['urn']}"
        if self.store.done("won", key):
            return "won (docs already handled)"
        self.store.event(a, "won", name, "")
        b = self.cfg.get("billing") or {}
        if not self.jobs.get("won_docs") or not b.get("entity") or not b.get("agreement_approved"):
            return "WON: invoice + agreement not sent (turn on won_docs and fill billing in config.json)"
        email = self.find_email(name, msgs)
        if not email:
            return "WON: no email for them yet, invoice + agreement ready to send once you have it"
        from .docs import agreement, invoice
        n = (self.store.get("invoice_no") or int(b.get("first_invoice_no", 1)) - 1) + 1
        number = f"{b.get('invoice_prefix', 'PGN-')}{n:04d}"
        out = HOME / "won" / re.sub(r"[^\w\- ]", "", name)
        out.mkdir(parents=True, exist_ok=True)
        client = {"name": name, "company": self.brand_for(name), "email": email}
        plan = b.get("default_plan", "starter")
        inv = invoice(b, client, plan, number, out)
        agr = agreement(b, client, plan, out)
        body = (b.get("email_body") or "Hi {first},\n\nGreat to have you on board! Attached are your invoice ({number}) and our services agreement.\n\nOnce the invoice is paid we'll get started. Reply here with any questions.\n\nLakshya, Pigeon").format(first=rules.first_name(name), number=number)
        if self.dry:
            log.info("[dry run] would email %s invoice %s", email, number)
        else:
            send_email(self.cfg, email, b.get("email_subject", "Pigeon: invoice and agreement"), body, [str(inv), str(agr)])
            self.store.set("invoice_no", n)
        self.store.mark("won", key, {"email": email, "invoice": number})
        self.store.event(a, "docs_sent", name, number, email=email)
        return f"WON: invoice {number} + agreement emailed to {email}"

    def find_email(self, name: str, msgs: list) -> str:
        for m in reversed(rules.live(msgs)):
            if not m["mine"]:
                e = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", m["text"])
                if e:
                    return e.group(0)
        if self.cal:
            n = rules.norm(name)
            for x in self.calls():
                if rules.norm(x["name"]) == n and x.get("email"):
                    return x["email"]
        return ""

    # ------------------------------------------------------------------ 3. Calendly: bookings + reminders
    def calls(self) -> list:
        at, cs = self.store.get("calls_cache") or (0, [])
        if time.time() - at > 240:
            cs = upcoming_calls(self.cal)
            self.store.set("calls_cache", [time.time(), cs])
        return cs

    def check_calendly(self):
        if not self.cal:
            return
        now = datetime.now(timezone.utc)
        for x in self.calls():
            start = datetime.fromisoformat(x["start"].replace("Z", "+00:00"))
            if start < now:
                continue
            if not self.store.done("booking", x["uuid"]):
                self.store.mark("booking", x["uuid"], x)
                self.store.event("", "call_booked", x["name"], x["start"], email=x["email"])
                self.say("call booked", f"{x['name']} booked Aman for {rules.ist(start.timestamp() * 1000):%a %d %b, %I:%M %p} IST. {x['note'][:100]}", True)
            if not self.jobs.get("reminders", True) or self.store.done("reminder", x["uuid"]):
                continue
            # the reminder says "our call tomorrow", so it goes the day before, 10am to 8pm in their time zone
            local = now.astimezone(ZoneInfo(x.get("tz") or "Asia/Kolkata"))
            if rules.is_tomorrow(x["start"], x.get("tz"), now):
                if 10 <= local.hour < 20:
                    self.remind(x)
            elif (start - now).total_seconds() < 86400 and not self.store.done("booking_sameday", x["uuid"]):
                self.store.mark("booking_sameday", x["uuid"], {})
                self.store.mark("reminder", x["uuid"], {"skipped": "booked for today, no 'tomorrow' reminder possible"})
                self.say("no reminder", f"{x['name']} booked a call for today, so the 'tomorrow' reminder can't go. Remind them yourself if needed.")

    def remind(self, x):
        name, first = x["name"], rules.first_name(x["name"])
        text = rules.reminder_text(first, x["start"], x["tz"])
        hits = []
        for a in self.cfg["accounts"]:
            acc = self.ready(a)
            if not acc:
                continue
            for c in self.recent_convs(acc):
                if rules.norm(f"{c['first']} {c['last']}") == rules.norm(name):
                    hits.append((acc, c))
        if any(rules.is_dnc(name, c["headline"], self.cfg.get("do_not_contact")) for _, c in hits):
            self.store.mark("reminder", x["uuid"], {"skipped": "do not contact"})
            return
        created_ms = int(datetime.fromisoformat((x.get("created") or x["start"]).replace("Z", "+00:00")).timestamp() * 1000)
        if len(hits) == 1:
            acc, c = hits[0]
            msgs = acc.msgs(c["urn"])
            if rules.sent_marker(msgs, T.MARK_REMINDER, created_ms):
                self.store.mark("reminder", x["uuid"], {"already": True})
                return
            if self._send(acc, c["urn"], text, "reminder", name):
                self.store.mark("reminder", x["uuid"], {"account": acc.name})
            return
        if len(hits) > 1:
            self.say("reminder not sent", f"{name} matches conversations on both accounts. Send it yourself: {text}", True)
            self.store.mark("reminder", x["uuid"], {"ambiguous": True})
            return
        if x.get("email") and (self.cfg.get("gmail") or {}).get("app_password"):
            if not self.dry:
                send_email(self.cfg, x["email"], "our call today", text)
            self.store.event("email", "reminder", name, text)
            self.store.mark("reminder", x["uuid"], {"channel": "email"})
        else:
            self.say("reminder not sent", f"No LinkedIn thread or email for {name}. Call at {x['start']}.", True)
            self.store.mark("reminder", x["uuid"], {"failed": "no channel"})

    # ------------------------------------------------------------------ 4. no-reply sequence
    def scan_followups(self, acc):
        a = acc.name
        self.doing(f"Finding follow-ups due on {a}")
        seq_start = int(datetime.fromisoformat(self.cfg.get("sequence_start", "2026-11-10") + "T00:00:00+05:30").timestamp() * 1000)
        now = now_ms()
        queue = []
        for c in acc.convs(now - 26 * 86400000, max_pages=20):
            if c["at"] > now - rules.FU_GAP_MS or c["at"] < seq_start:
                continue
            name = f"{c['first']} {c['last']}".strip()
            if rules.is_dnc(name, c["headline"], self.cfg.get("do_not_contact")) or self.store.done("dnc", f"{a}:{c['urn']}"):
                continue
            if self.cfg.get("followups_d2c_only", True) and not self.is_d2c_target(name):
                continue  # Lakshya, Dec 2: follow-ups only to D2C founders (people on the connect-target lists)
            msgs = acc.msgs(c["urn"])
            step = rules.fu_step_due(msgs, now, seq_start)
            if step:
                queue.append({"urn": c["urn"], "name": name, "first": c["first"], "step": step, "opener": rules.live(msgs)[rules.opener_index(rules.live(msgs))]["at"]})
            time.sleep(random.uniform(1.2, 2.8))
        queue.sort(key=lambda q: q["opener"])  # oldest openers first
        cap = int(self.cfg.get("caps", {}).get("followups_per_account_per_day", 30))
        self.store.set(f"fuq:{a}", queue[:cap])
        log.info("%s: %d follow-ups due, queued %d", a, len(queue), min(cap, len(queue)))

    def send_one_followup(self, acc):
        a = acc.name
        q = self.store.get(f"fuq:{a}") or []
        if not q or not self.in_hours():
            return
        lo, hi = self.cfg.get("gap_seconds", [60, 150])
        if time.time() - (self.store.get(f"last_send:{a}") or 0) < random.uniform(lo, hi):
            return
        item = q.pop(0)
        self.store.set(f"fuq:{a}", q)
        seq_start = int(datetime.fromisoformat(self.cfg.get("sequence_start", "2026-11-10") + "T00:00:00+05:30").timestamp() * 1000)
        fresh = acc.msgs(item["urn"])
        if rules.fu_step_due(fresh, now_ms(), seq_start) != item["step"]:
            return  # they replied or something changed since the scan
        if self.cfg.get("followups_d2c_only", True) and not self.is_d2c_target(item["name"]):
            return
        text = T.fu_text(item["step"], rules.first_name(item.get("name") or item["first"]), self.brand_for(item["name"]))
        self._send(acc, item["urn"], text, f"FU{item['step']}", item["name"])

    # ------------------------------------------------------------------ scheduled jobs
    def due(self, slot: str, hhmm: str, days: list | None = None) -> bool:
        t = rules.ist()
        if days and t.strftime("%a") not in days:
            return False
        h, m = map(int, hhmm.split(":"))
        if (t.hour, t.minute) < (h, m):
            return False
        k = f"ran:{slot}:{t:%Y-%m-%d}"
        if self.store.get(k):
            return False
        self.store.set(k, True)
        return True

    def scheduled(self):
        from . import jobs
        if self.once:
            return  # `pigeon test`: inbox, replies and Calendly only, so it stays quick
        if self.jobs.get("followup_sequence", True):
            for i, hhmm in enumerate(self.cfg.get("followup_scan_ist", ["10:40", "17:40"])):
                if self.due(f"fuscan{i}", hhmm):
                    for a in self.cfg["accounts"]:
                        acc = self.ready(a)
                        if acc:
                            self.scan_followups(acc)
        if (self.cfg.get("composio") or {}).get("api_key") and time.time() - getattr(self, "_sheet_at", 0) > 600:
            self._sheet_at = time.time()

            def _flush():
                try:
                    r = sheet.flush(self.cfg, HOME)
                    if r:
                        log.info("sheet: %s", r)
                except Exception as e:
                    log.warning("sheet sync failed: %s", e)
            import threading
            threading.Thread(target=_flush, daemon=True).start()
        bk = f"backlogdone:{rules.ist():%Y-%m-%d}"
        if self.jobs.get("auto_lists", True) and self.has_claude and not self.store.get(bk):
            for a in self.cfg["accounts"]:
                if self.store.get(f"{bk}:{a}"):
                    continue
                acc = self.ready(a)
                if acc:
                    self.scan_list_backlog(acc)
                    self.store.set(f"{bk}:{a}", True)
            self.store.set(bk, True)
        if self.jobs.get("openers", True) and self.has_claude and self.in_hours() and \
                time.time() - (self.store.get("openers_scan_at") or 0) > 20 * 60:
            self.store.set("openers_scan_at", time.time())
            for a in self.cfg["accounts"]:
                acc = self.ready(a)
                if acc:
                    self.scan_openers(acc)
        k = self.cfg.get("kestrel") or {}
        if self.jobs.get("kestrel") and self.due("kestrel", k.get("run_at_ist", "10:15")):
            jobs.kestrel_daily(self)
        r = self.cfg.get("reports") or {}
        if self.jobs.get("reports", True) and self.due("reports", r.get("time_ist", "10:00"), r.get("days", ["Mon", "Sat"])):
            jobs.reports(self)
        if self.jobs.get("learning", True) and self.due("learning", "20:30", ["Sun"]):
            jobs.learning(self)
        if self.jobs.get("demolists", True):
            jobs.demolists(self)

    # ------------------------------------------------------------------ control file (~/Pigeon/control.json)
    def code_stamp(self):
        """mtimes of the agent's own code and config, to notice an update and reload without a manual restart."""
        files = list((APP / "pigeon").glob("*.py")) + [APP / "pigeon" / "li.js"]
        if getattr(self, "cfg_path", None):
            files.append(Path(self.cfg_path))
        out = []
        for f in files:
            try:
                out.append((f.name, f.stat().st_mtime))
            except OSError:
                pass
        return tuple(sorted(out))

    def control(self):
        """~/Pigeon/control.json, applied once then renamed:
        {"remove_lists": ["Name"], "add_lists": [{"name", "acct"}], "messages": [{"name", "acct", "text"}]}"""
        f = HOME / "control.json"
        if not f.exists():
            return
        try:
            cmd = json.loads(f.read_text())
        except Exception as e:
            log.error("control.json unreadable: %s", e)
            return
        done = []
        rm = {rules.norm(n) for n in cmd.get("remove_lists", [])}
        if rm:
            q = self.store.get("jobs") or []
            keep = [j for j in q if not (j.get("type") == "list" and rules.norm(j.get("name")) in rm)]
            self.store.set("jobs", keep)
            self.store.set("lists_removed", sorted(set((self.store.get("lists_removed") or []) + list(rm))))
            done.append(f"removed {len(q) - len(keep)} from the list queue")
        for item in cmd.get("add_lists", []):
            name, a = item["name"], item.get("acct", "Lakshya")
            acc = self.ready(a)
            if not acc:
                done.append(f"{name}: {a} not ready")
                continue
            hit = [c for c in acc.convs(now_ms() - 90 * 86400000, max_pages=15) if rules.norm(f"{c['first']} {c['last']}") == rules.norm(name)]
            if not hit:
                done.append(f"{name}: no conversation found on {a}")
                continue
            c = hit[0]
            self.store.unmark("listq", f"{a}:{c['urn']}")
            self.store.set("lists_removed", [x for x in (self.store.get("lists_removed") or []) if x != rules.norm(name)])
            self.queue_list(a, c, acc.msgs(c["urn"]), delay_min=0, src="manual")
            done.append(f"{name}: queued")
        for item in cmd.get("messages", []):
            # {"name": "Full Name", "acct": "Lakshya", "text": "..."}: sent only if their message is still the last one
            name, a, text = item["name"], item.get("acct", "Lakshya"), item.get("text", "").strip()
            acc = self.ready(a)
            if not acc or not text:
                done.append(f"{name}: {a} not ready" if text else f"{name}: no text")
                continue
            hit = [c for c in acc.convs(now_ms() - 90 * 86400000, max_pages=15) if rules.norm(f"{c['first']} {c['last']}") == rules.norm(name)]
            if not hit:
                done.append(f"{name}: no conversation found on {a}")
                continue
            msgs = acc.msgs(hit[0]["urn"])
            if not rules.waiting_on_us(msgs) and not item.get("force"):
                done.append(f"{name}: skipped, we already spoke last")
                continue
            ok = self._send(acc, hit[0]["urn"], text, "manual", name)
            done.append(f"{name}: {'sent' if ok else 'send failed'}")
            if ok:
                sheet.push(self.cfg, {"account": a, "founder": name,
                                      "latest": f"{sheet.stamp()}: we replied: '{' '.join(text.split())[:150]}'"})
        gap = 0
        for item in cmd.get("queue_messages", []):
            # {"name", "acct", "text", "kind"?}: sent later by the agent, spaced out, only if we still spoke last
            gap += float(cmd.get("spacing_min", 4)) * 60 * random.uniform(0.8, 1.3)
            self.queue_job({"type": "msg_send", "acct": item.get("acct", "Lakshya"), "name": item["name"], "text": item["text"],
                            "kind": item.get("kind", "manual"), "due": time.time() + gap})
            done.append(f"{item['name']}: queued")
        if cmd.get("queue_invites"):
            # [{"slug","name","company","sells","country","acct"}]: connection requests the agent sends itself, paced,
            # and the people join targets.json so openers and follow-ups know them as D2C founders
            q = self.store.get("invites") or []
            have = {i["slug"] for i in q} | {t.get("slug") for t in self.targets}
            new = [i for i in cmd["queue_invites"] if i.get("slug") and i["slug"] not in have]
            self.store.set("invites", q + new)
            tp = Path("~/.pigeon-live/targets.json").expanduser()
            try:
                T = json.loads(tp.read_text()) if tp.exists() else []
                T += [{"account": i["acct"], "slug": i["slug"], "name": i["name"], "company": i.get("company", ""),
                       "sells": i.get("sells", ""), "country": i.get("country", "")} for i in new]
                tp.write_text(json.dumps(T, ensure_ascii=False, indent=1))
                self.targets = T
            except Exception as e:
                log.error("targets.json: %s", e)
            done.append(f"{len(new)} connection requests queued")
        for fn in cmd.get("requeue_jobs", []):
            # job files from ~/Pigeon/jobs (e.g. lists that failed while Claude was down)
            try:
                j = json.loads((HOME / "jobs" / Path(fn).name).read_text())
                j.pop("id", None)
                self.queue_job(dict(j, due=time.time()))
                done.append(f"{j.get('name', fn)}: requeued")
            except Exception as e:
                done.append(f"{fn}: not requeued ({str(e)[:80]})")
        for item in cmd.get("rehandle", []):
            # {"name", "acct"}: a reply that was read while Claude was down; handle it again now if it's still unanswered
            acc = self.ready(item.get("acct", "Lakshya"))
            hit = [c for c in acc.convs(now_ms() - 30 * 86400000, max_pages=10) if rules.norm(f"{c['first']} {c['last']}") == rules.norm(item["name"])] if acc else []
            if not hit:
                done.append(f"{item['name']}: not found")
                continue
            msgs = acc.msgs(hit[0]["urn"])
            w = rules.waiting_on_us(msgs)
            if not w:
                done.append(f"{item['name']}: already answered")
                continue
            try:
                self.handle_reply(acc, hit[0], msgs, w)
                done.append(f"{item['name']}: handled")
            except ClaudeUnavailable:
                done.append(f"{item['name']}: Claude still down")
        if cmd.get("diag_claude"):
            d = brain.diagnose(self.cfg.get("claude_cmd", "claude"))
            (HOME / "claude_diag.json").write_text(json.dumps(d, indent=1))
            done.append(f"claude diag: exit {d.get('exit')}")
        for a in cmd.get("unpause", []):
            # only after a person checked the account is fine (e.g. a false alarm right after Chrome restarted)
            if a in self.cfg["accounts"]:
                self.store.set(f"pause:{a}", 0)
                self.store.event(a, "unpaused", "", "unpaused by control file")
                done.append(f"{a}: unpaused")
        for item in cmd.get("emails", []):
            # {"to", "subject", "body", "file"?, "name"?}: sent once, from Lakshya's Gmail
            try:
                mail.send(self.cfg, item["to"], item.get("subject", ""), item.get("body", ""), item.get("file"))
                self.store.event("Lakshya", "email", item.get("name") or item["to"], f"{item.get('subject', '')} -> {item['to']}")
                if item.get("name"):
                    sheet.push(self.cfg, {"founder": item["name"], "latest": f"{sheet.stamp()}: emailed {item['to']}: {item.get('subject', '')}"})
                done.append(f"email to {item['to']}: sent")
            except Exception as e:
                done.append(f"email to {item.get('to')}: failed ({str(e)[:120]})")
        f.rename(HOME / f"control.done-{int(time.time())}.json")
        self.say("control file done", "; ".join(done) or "nothing to do")

    # ------------------------------------------------------------------ loop
    def cycle(self):
        try:
            self.control()
        except Exception as e:
            log.error("control: %s\n%s", e, traceback.format_exc())
        for a in self.cfg["accounts"]:
            acc = self.ready(a)
            if not acc:
                continue
            try:
                self.check_inbox(acc)
                if self.jobs.get("followup_sequence", True):
                    self.send_one_followup(acc)
            except Exception as e:
                from .li import Blocked
                if isinstance(e, Blocked):
                    self.pause(a, str(e))
                else:
                    log.error("%s cycle error: %s\n%s", a, e, traceback.format_exc())
                    acc.page = None
        try:
            self.send_invites()
        except Exception as e:
            log.error("invites: %s\n%s", e, traceback.format_exc())
        try:
            self.run_jobs()
            self.deferred_sends()
        except Exception as e:
            log.error("jobs: %s\n%s", e, traceback.format_exc())
        try:
            self.check_calendly()
        except Exception as e:
            log.error("calendly: %s", e)
        try:
            self.scheduled()
        except Exception as e:
            log.error("scheduled: %s\n%s", e, traceback.format_exc())
        (HOME / "status.json").write_text(json.dumps({
            "at": rules.ist().isoformat(timespec="seconds"), "dry_run": self.dry, "claude": self.has_claude,
            "calendly": bool(self.cal),
            "accounts": {a: {"paused_until": self.store.get(f"pause:{a}") or 0, "fu_queue": len(self.store.get(f"fuq:{a}") or []),
                             "login": getattr(self, "login_ok", {}).get(a)}
                         for a in self.cfg["accounts"]}}, indent=1))

    def run(self, once: bool = False):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            self.pw = pw
            self.once = once
            if not once and self.cfg.get("web_port", 8787):
                try:
                    from .web import start
                    start(HOME, "pigeon-dry.db" if self.dry else "pigeon.db", int(self.cfg.get("web_port", 8787)))
                    log.info("dashboard on http://127.0.0.1:%s", self.cfg.get("web_port", 8787))
                except OSError as e:
                    log.warning("dashboard not started: %s", e)
            jr = self.store.get("job_running")
            if jr:  # a worker from before the restart was stopped with it
                if jr.get("src") and jr.get("type") in ("list", "opener"):
                    self.queue_job(dict(jr, due=time.time()))
                elif jr.get("type") == "list":
                    self.store.unmark("listq", f"{jr['acct']}:{jr['urn']}")
                self.store.set("job_running", None)
            if self.cfg.get("list_source", "claude") != "raw" and self.store.get("waiting_lists"):
                for w in self.store.get("waiting_lists"):  # people waiting on a raw file: build theirs now
                    if any(rules.norm(w["name"]) == rules.norm(x) for x in self.cfg.get("lists_already_sent", [])):
                        continue
                    self.queue_job({"type": "list", "acct": w["acct"], "urn": w["urn"], "name": w["name"], "first": w["first"],
                                    "headline": w.get("headline", ""), "brand": w.get("brand", ""), "website": "", "thread": "", "src": w.get("src", "backlog"),
                                    "due": time.time()})
                self.store.set("waiting_lists", [])
            if self.store.get("mig_backlog_v2") and not self.store.get("mig_raw_v3") and self.cfg.get("list_source", "claude") == "raw":
                q = self.store.get("jobs") or []
                w = self.store.get("waiting_lists") or []
                for j in [j for j in q if j.get("type") == "list" and j.get("src")]:
                    w.append({k: j.get(k, "") for k in ("acct", "urn", "name", "first", "headline", "brand", "src")} | {"at": time.time()})
                self.store.set("jobs", [j for j in q if j.get("type") != "list"])
                self.store.set("waiting_lists", w)
                self.store.set("mig_raw_v3", True)
            if not self.store.get("mig_backlog_v2"):
                q = self.store.get("jobs") or []
                keep = []
                for j in q:
                    if j.get("type") == "list" and not j.get("src"):
                        self.store.unmark("listq", f"{j['acct']}:{j['urn']}")
                    else:
                        keep.append(j)
                self.store.set("jobs", keep)
                for k in [r[0] for r in self.store.db.execute("select k from kv where k like 'backlogdone:%'").fetchall()]:
                    self.store.db.execute("delete from kv where k=?", (k,))
                self.store.db.commit()
                self.store.set("mig_backlog_v2", True)
                log.info("list queue: dropped %d early backlog jobs to re-check them (D2C founders since %s only)", len(q) - len(keep),
                         self.cfg.get("list_backlog_since", "2026-11-23"))
            self.say("running", f"Live agent started{' (DRY RUN: nothing will be sent)' if self.dry else ''}.")
            stamp0 = self.code_stamp()
            while True:
                t0 = time.time()
                try:
                    self.cycle()
                except Exception as e:
                    log.error("cycle: %s\n%s", e, traceback.format_exc())
                if once:
                    return
                if not self.dry and self.code_stamp() != stamp0:
                    # new code or config on disk: exit between cycles and launchd (KeepAlive) starts the new version
                    self.say("updating", "New code or config found, restarting myself to load it.")
                    logging.shutdown()
                    os._exit(0)
                self.doing(f"Waiting for the next check (every {self.cfg.get('poll_seconds', 90)}s)")
                time.sleep(max(15, self.cfg.get("poll_seconds", 90) + random.uniform(-15, 15) - (time.time() - t0)))


def setup_logging():
    (HOME / "logs").mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(HOME / "logs" / "agent.log", maxBytes=5_000_000, backupCount=5)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h)
    log.addHandler(logging.StreamHandler(sys.stdout))
    log.setLevel(logging.INFO)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(Path("~/.pigeon-live/config.json").expanduser()))
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    setup_logging()
    cfg = json.loads(Path(a.config).read_text())
    if cfg.get("keep_awake", True) and not a.once:
        subprocess.Popen(["caffeinate", "-is", "-w", str(os.getpid())])
    Agent(cfg, dry=a.dry_run, cfg_path=a.config).run(once=a.once)


if __name__ == "__main__":
    main()
