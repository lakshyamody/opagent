"""Daily and weekly jobs: Kestrel client runs + trackers, reports, learning, demo lists."""
from __future__ import annotations

import csv
import json
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import brain, rules, templates as T
from .services import send_email

HOME = Path("~/Pigeon").expanduser()
PROMPTS = Path(__file__).resolve().parent.parent / "prompts"


# ------------------------------------------------------------------ Kestrel: one session per client per day + tracker row
def slug(s: str) -> str:
    return re.sub(r"[^\w-]", "_", s)


def _count(text: str, word: str) -> int:
    return len(re.findall(rf"\b{word}\b", text, re.I))


def kestrel_daily(agent) -> None:
    k = agent.cfg.get("kestrel") or {}
    cmd = k.get("cmd", "kestrel")
    if not shutil.which(cmd):
        agent.say("kestrel", f"'{cmd}' isn't installed or not on PATH, so today's client runs were skipped.", True)
        return
    (HOME / "trackers").mkdir(parents=True, exist_ok=True)
    lines = []
    for cl in k.get("clients", []):
        name, tag = cl["name"], cl.get("tag") or cl["name"]
        args = [cmd, "agent", "run-all", "--tag", tag, "--mode", cl.get("mode", "find"), "--headless"]
        if cl.get("minutes"):
            args += ["--minutes", str(cl["minutes"])]
        t0 = time.time()
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=int(cl.get("timeout_min", 240)) * 60)
            out, ok = (r.stdout + "\n" + r.stderr)[-20000:], r.returncode == 0
        except subprocess.TimeoutExpired:
            out, ok = "timed out", False
        b = subprocess.run([cmd, "agent", "brain", "--days", "1", "--events", "--limit", "500"], capture_output=True, text=True, timeout=300)
        ev = b.stdout
        row = {"date": rules.ist().strftime("%Y-%m-%d"), "dms": _count(ev, "dm"), "comments": _count(ev, "comment"),
               "posts": _count(ev, "post"), "replies": _count(out, "replied"), "minutes": round((time.time() - t0) / 60),
               "status": "ok" if ok else "FAILED", "notes": "" if ok else out.strip().splitlines()[-1][:200] if out.strip() else ""}
        f = HOME / "trackers" / f"{slug(name)}.csv"
        new = not f.exists()
        with f.open("a", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(row))
            if new:
                w.writeheader()
            w.writerow(row)
        (HOME / "logs" / f"kestrel-{name}-{row['date']}.log").write_text(out)
        agent.store.event("kestrel", "client_run", name, json.dumps(row))
        lines.append(f"{name}: {row['status']}, {row['dms']} DMs, {row['comments']} comments, {row['posts']} posts")
    if lines:
        agent.say("client runs done", "\n".join(lines), any("FAILED" in x for x in lines))


# ------------------------------------------------------------------ Mon/Sat: client reports + team update
def reports(agent) -> None:
    r = agent.cfg.get("reports") or {}
    day = rules.ist().strftime("%a")
    since = time.time() - (2 if day == "Mon" else 5) * 86400  # Sat covers Mon-Fri, Mon covers the weekend
    out_dir = HOME / "reports" / rules.ist().strftime("%Y-%m-%d")
    out_dir.mkdir(parents=True, exist_ok=True)
    # client reports
    for cl in (agent.cfg.get("kestrel") or {}).get("clients", []):
        f = HOME / "trackers" / f"{slug(cl['name'])}.csv"
        if not f.exists():
            continue
        cut = (datetime.now() - timedelta(seconds=time.time() - since)).strftime("%Y-%m-%d")
        rows = [x for x in csv.DictReader(f.open()) if x["date"] >= cut]
        if not rows:
            continue
        p = (PROMPTS / "report.md").read_text().replace("{{KIND}}", "Monday" if day == "Mon" else "Saturday") \
            .replace("{{CLIENT}}", cl["name"]).replace("{{PERIOD}}", f"{rows[0]['date']} to {rows[-1]['date']}") \
            .replace("{{ROWS}}", "\n".join(",".join(x.values()) for x in rows))
        try:
            mail = brain.run(p, agent.cfg.get("claude_cmd", "claude"))
        except Exception as e:
            agent.say("report failed", f"{cl['name']}: {e}", True)
            continue
        (out_dir / f"{cl['name']}.txt").write_text(mail)
        subj, _, body = mail.partition("\n")
        subj = subj.replace("Subject:", "").strip() or f"Pigeon update for {cl['name']}"
        if r.get("auto_send") and cl.get("report_email") and not agent.dry:
            send_email(agent.cfg, cl["report_email"], subj, body.strip())
            agent.store.event("email", "client_report", cl["name"], subj)
    # team update for Lakshya and Aman: wins, issues, missed
    ev = agent.store.events_since(since)
    c = lambda k: sum(1 for e in ev if e["kind"] == k)
    fus = sum(1 for e in ev if e["kind"].startswith("FU"))
    wins = [e["name"] for e in ev if e["kind"] in ("won", "docs_sent")]
    issues = [f"{e['account']}: {e['kind']} {e['name']} {e.get('err', '')}"[:120] for e in ev if e["kind"] in ("send_failed", "blocked")]
    missed = [e["name"] for e in ev if e["kind"] == "reply" and (e.get("triage") or {}).get("needs_lakshya")]
    text = (f"Since {datetime.fromtimestamp(since):%a %d %b}:\n"
            f"replies {c('reply')}, call links {c('callbook')}, calls booked {c('call_booked')}, reminders {c('reminder')}, "
            f"follow-ups {fus}, list requests {c('list_request')}\n"
            f"Wins: {', '.join(wins) or 'none'}\n"
            f"Issues: {'; '.join(issues) or 'none'}\n"
            f"Replies that needed you: {', '.join(sorted(set(missed))) or 'none'}")
    (out_dir / "team-update.txt").write_text(text)
    if r.get("team_email") and not agent.dry:
        try:
            send_email(agent.cfg, r["team_email"], f"Pigeon {day} update", text)
        except Exception as e:
            text += f"\n(email failed: {e})"
    agent.say(f"{day} update", text)


# ------------------------------------------------------------------ weekly learning review (suggests; never changes templates)
def learning(agent) -> None:
    ev = agent.store.events_since(time.time() - 7 * 86400)
    if not ev or not agent.has_claude:
        return
    lines = "\n".join(json.dumps({k: v for k, v in e.items() if k != "at"}, ensure_ascii=False)[:400] for e in ev[-600:])
    note = brain.run((PROMPTS / "learning.md").read_text().replace("{{EVENTS}}", lines), agent.cfg.get("claude_cmd", "claude"), timeout=300)
    d = HOME / "learning"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{rules.ist():%Y-%m-%d}.md").write_text(note)
    agent.say("weekly lessons", f"This week's ICP and funnel review is in ~/Pigeon/learning/{rules.ist():%Y-%m-%d}.md")


# ------------------------------------------------------------------ demo lists
# inbox/<brand>demolist.xlsx  -> Claude builds "<Brand> Demo List.xlsx" into review/ (his demo-list process)
# approved/<Brand> Demo List.xlsx -> sent on LinkedIn with his list message, then moved to sent/
def demolists(agent) -> None:
    base = HOME / "demolists"
    for sub in ("inbox", "review", "approved", "sent", "work"):
        (base / sub).mkdir(parents=True, exist_ok=True)
    for raw in sorted((base / "inbox").glob("*.xlsx")):
        if agent.store.done("demolist_built", raw.name) or not agent.has_claude:
            continue
        agent.store.mark("demolist_built", raw.name)
        brand = re.sub(r"(?i)[ _-]*demo[ _-]*list.*$", "", raw.stem).strip() or raw.stem
        sq = rules.norm(brand).replace(" ", "")
        for w in agent.store.get("waiting_lists") or []:  # use the brand's real spelling ("gudgum" -> "Gud Gum")
            if w.get("brand") and rules.norm(w["brand"]).replace(" ", "") == sq:
                brand = w["brand"]
                break
        website, notes = _site_from_raw(raw), ""
        side = raw.with_suffix(".txt")
        if side.exists():
            notes = side.read_text()[:3000]
        work = base / "work" / f"{brand}-{int(time.time())}"
        work.mkdir(parents=True)
        shutil.copy(raw, work / raw.name)
        shutil.copy(PROMPTS / "demolists_process.md", work / "demolists_process.md")
        out_name = f"{brand} Demo List.xlsx"
        p = (PROMPTS / "demolist.md").read_text().replace("{{RAW}}", raw.name).replace("{{BRAND}}", brand) \
            .replace("{{WEBSITE}}", website or "see the Company website column").replace("{{NOTES}}", notes) \
            .replace("{{DELIVERED}}", str(base / "sent")).replace("{{OUT}}", out_name)
        agent.queue_job({"type": "demolist", "acct": "", "name": brand, "brand": brand, "work": str(work), "out_name": out_name, "prompt": p,
                         "raw_stem": raw.stem})
        agent.say("raw list received", f"Building the {brand} list from {raw.name} now.")

    if not agent.in_hours():  # approved lists go out in sending hours, like everything else
        return
    for f in sorted((base / "approved").glob("*.xlsx")):
        brand = re.sub(r"(?i)\s*demo\s*list$", "", f.stem).strip()
        who = [t for t in agent.targets if rules.norm(t.get("company")) == rules.norm(brand)]
        side = f.with_suffix(".txt")  # optional: "Firstname Lastname" on line 1 when the brand isn't in the targets
        if side.exists():
            n = side.read_text().strip().splitlines()[0]
            who = [{"name": n, "company": brand, "account": ""}]
        if len(who) != 1:
            if not agent.store.done("demolist_ask", f.name):
                agent.store.mark("demolist_ask", f.name)
                agent.say("who gets this list?", f"Couldn't tell who {f.name} is for. Put their full name in '{f.stem}.txt' next to it.", True)
            continue
        t = who[0]
        sent = False
        for a in ([t["account"]] if t.get("account") in agent.cfg["accounts"] else list(agent.cfg["accounts"])):
            acc = agent.ready(a)
            if not acc:
                continue
            for c in agent.recent_convs(acc, days=60):
                if rules.norm(f"{c['first']} {c['last']}") == rules.norm(t["name"]):
                    msgs = acc.msgs(c["urn"])
                    if rules.sent_marker(msgs, T.MARK_LIST, now_cut(30)):
                        sent = True
                        break
                    text = T.fill(T.LIST, rules.first_name(f"{c['first']} {c['last']}"), brand)
                    n = _rows(f)
                    if n:  # say how many conversations the file really has
                        text = text.replace("picked out 10 Reddit conversations", f"picked out {n} Reddit conversations")
                    if agent._send(acc, c["urn"], text, "list", t["name"], file=str(f)):
                        sent = True
                        agent.after_list_sent(a, c["urn"], t["name"], str(f), n, brand, keep=str(base / "sent" / f.name))
                    break
            if sent:
                break
        if sent:
            shutil.move(str(f), str(base / "sent" / f.name))
            agent.say("list sent", f"{f.name} sent to {t['name']}.")


def _rows(path) -> int:
    try:
        from openpyxl import load_workbook
        ws = load_workbook(str(path), read_only=True).active
        return sum(1 for r in ws.iter_rows(min_row=2, values_only=True) if any(v not in (None, "") for v in r))
    except Exception:
        return 0


def demolist_done(agent, job: dict, res: dict) -> None:
    """Worker finished a list from Lakshya's raw file: send it to whoever asked for that brand, else leave it in review/."""
    base = HOME / "demolists"
    work, out_name, brand = Path(job["work"]), job["out_name"], job["brand"]
    if res.get("error") or not (work / out_name).exists():
        agent.say("demo list failed", f"{brand}: {res.get('error') or 'no file produced'}. Work folder: {work}", True)
        agent.store.event("", "list_failed", brand, res.get("error") or "no file produced")
        return
    shutil.copy(work / out_name, base / "review" / out_name)
    verdict = (work / "verdict.md").read_text()[:600] if (work / "verdict.md").exists() else ""
    if verdict:
        shutil.copy(work / "verdict.md", base / "review" / f"{brand} verdict.md")
    agent.store.event("", "demolist_ready", brand, verdict)
    waiting = agent.store.get("waiting_lists") or []
    b = rules.norm(brand).replace(" ", "")
    hits = [w for w in waiting if w.get("brand") and (rules.norm(w["brand"]).replace(" ", "") in b or b in rules.norm(w["brand"]).replace(" ", ""))]
    side = base / "inbox" / (job.get("raw_stem", "") + ".txt")
    if not hits and side.exists():
        who = rules.norm(side.read_text().strip().splitlines()[0]) if side.read_text().strip() else ""
        hits = [w for w in waiting if rules.norm(w["name"]) == who]
    if len(hits) == 1 and agent.cfg.get("lists_auto_send", True):
        w = hits[0]
        acc = agent.ready(w["acct"])
        if acc:
            path = base / "sent" / out_name
            shutil.copy(base / "review" / out_name, path)
            agent.send_list(acc, w, {"path": str(path), "brand": w.get("brand") or brand, "verdict": verdict})
            (base / "review" / out_name).unlink(missing_ok=True)
            agent.store.set("waiting_lists", [x for x in waiting if x is not w and x.get("urn") != w["urn"]])
            return
    who = "nobody waiting matched" if not hits else f"{len(hits)} people match"
    agent.say("demo list ready", f"{out_name} is in ~/Pigeon/demolists/review ({who}). Move it to approved/ to send it.\n{verdict[:200]}", True)


def now_cut(days: int) -> int:
    return int((time.time() - days * 86400) * 1000)


def _site_from_raw(p: Path) -> str:
    try:
        from openpyxl import load_workbook
        ws = load_workbook(p, read_only=True).active
        rows = ws.iter_rows(values_only=True)
        head = [str(h or "").strip().lower() for h in next(rows)]
        if "company website" in head:
            i = head.index("company website")
            for r in rows:
                if r[i]:
                    return str(r[i])
    except Exception:
        pass
    return ""
