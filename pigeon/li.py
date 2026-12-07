"""LinkedIn accounts, each in its own Chrome window with remote debugging on 127.0.0.1."""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

JS = "\n".join(l for l in Path(__file__).with_name("li.js").read_text().splitlines()
               if not l.lstrip().startswith("//")).strip().rstrip(";")
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


class Blocked(Exception):
    """LinkedIn showed a warning, captcha, 429 or 999. Stop the account."""


def port_up(port: int) -> bool:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2).read()
        return True
    except Exception:
        return False


def kill_chrome(profile_dir: str) -> None:
    """Quit the Chrome instance that uses this profile folder (only ours: matched by its --user-data-dir)."""
    d = os.path.expanduser(profile_dir)
    subprocess.run(["pkill", "-f", f"user-data-dir={d}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(20):
        if subprocess.run(["pgrep", "-f", f"user-data-dir={d}"], stdout=subprocess.DEVNULL).returncode != 0:
            break
        time.sleep(0.5)
    else:
        subprocess.run(["pkill", "-9", "-f", f"user-data-dir={d}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1)
    try:  # Chrome refuses to start if the old instance left its lock behind
        for f in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
            p = Path(d) / f
            if p.is_symlink() or p.exists():
                p.unlink()
    except Exception:
        pass


def launch_chrome(port: int, profile_dir: str, url: str = "https://www.linkedin.com/messaging/") -> None:
    """Start a separate Chrome instance for one account (its own profile folder, its own sign-in)."""
    if port_up(port):
        return
    d = os.path.expanduser(profile_dir)
    os.makedirs(d, exist_ok=True)
    exe = CHROME if os.path.exists(CHROME) else shutil.which("google-chrome") or CHROME
    subprocess.Popen([exe, f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1",
                      f"--user-data-dir={d}", "--no-first-run", "--no-default-browser-check",
                      "--disable-background-timer-throttling", "--disable-renderer-backgrounding", url],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(40):
        if port_up(port):
            return
        time.sleep(0.5)
    raise RuntimeError(f"Chrome on port {port} did not start")


class Account:
    def __init__(self, pw, name: str, cfg: dict):
        self.pw, self.name, self.cfg = pw, name, cfg
        self.browser = None
        self.page = None
        self.me = None

    def reset(self):
        """Forget the connection (after the Mac sleeps it goes stale); the next call reconnects."""
        try:
            if self.browser is not None:
                self.browser.close()
        except Exception:
            pass
        self.browser, self.page = None, None

    def _connect(self):
        url = f"http://127.0.0.1:{self.cfg['port']}"
        try:
            return self.pw.chromium.connect_over_cdp(url, timeout=40000)
        except Exception:
            # Chrome is up but not answering (usually after sleep): quit it and start it again
            kill_chrome(self.cfg["profile_dir"])
            launch_chrome(self.cfg["port"], self.cfg["profile_dir"])
            time.sleep(3)
            return self.pw.chromium.connect_over_cdp(url, timeout=60000)

    def _page(self):
        if self.page is not None and not self.page.is_closed():
            try:
                if self.browser is not None and self.browser.is_connected():
                    return self.page
            except Exception:
                pass
            self.reset()
        launch_chrome(self.cfg["port"], self.cfg["profile_dir"])
        self.browser = self._connect()
        ctx = self.browser.contexts[0] if self.browser.contexts else self.browser.new_context()
        # our own background tab, never the one the person is looking at
        pg = None
        for p in ctx.pages:
            if p.url.startswith("https://www.linkedin.com/robots.txt"):
                pg = p
        if pg is None:
            pg = ctx.new_page()
            # a fresh Chrome has no JSESSIONID yet (it's a session cookie), so load a real page first,
            # otherwise every API call gets a 403 that looks like LinkedIn pushing back
            if "JSESSIONID" not in {c.get("name") for c in ctx.cookies("https://www.linkedin.com")}:
                pg.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded", timeout=60000)
                pg.wait_for_timeout(4000)
            pg.goto("https://www.linkedin.com/robots.txt", wait_until="domcontentloaded", timeout=45000)
        self.page = pg
        return pg

    def _ev(self, expr: str, arg=None):
        pg = self._page()
        try:
            pg.evaluate(JS)
        except Exception as e:
            if "closed" in str(e).lower() or "disconnected" in str(e).lower():
                self.reset()
                pg = self._page()
                pg.evaluate(JS)
            else:
                raise
        try:
            return pg.evaluate(expr, arg)
        except Exception as e:  # playwright wraps JS errors
            msg = str(e)
            if "BLOCKED" in msg:
                raise Blocked(msg[:300])
            if "Execution context was destroyed" in msg:
                self.page = None
            elif "closed" in msg.lower() or "disconnected" in msg.lower():
                self.reset()
            raise

    def whoami(self) -> dict:
        self.me = self._ev("() => window.__pg.me()")
        return self.me

    def check_identity(self) -> bool:
        me = self.whoami()
        return self.cfg["expect_name"].lower() in (me.get("name") or "").lower()

    def convs(self, since_ms: int, max_pages: int = 3) -> list:
        return self._ev("([s,p]) => window.__pg.convs(s,p)", [since_ms, max_pages])

    def msgs(self, urn: str) -> list:
        return self._ev("(u) => window.__pg.msgs(u)", urn)

    def send(self, urn: str, text: str, file_path: str | None = None) -> dict:
        f = None
        if file_path:
            p = Path(file_path)
            mime = ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" if p.suffix == ".xlsx"
                    else "application/pdf" if p.suffix == ".pdf" else "application/octet-stream")
            f = {"b64": base64.b64encode(p.read_bytes()).decode(), "name": p.name, "mime": mime}
        r = self._ev("([u,t,f]) => window.__pg.send(u,t,f)", [urn, text, f])
        if r.get("status") in (429, 999):
            raise Blocked(f"send {r.get('status')}")
        return r

    def connections(self, pages: int = 2) -> list:
        return self._ev("(p) => window.__pg.connections(p)", pages)

    def invite(self, slug: str) -> dict:
        return self._ev("(s) => window.__pg.invite(s)", slug)

    def send_new(self, profile_urn: str, text: str) -> dict:
        r = self._ev("([u,t]) => window.__pg.sendNew(u,t)", [profile_urn, text])
        if r.get("status") in (429, 999):
            raise Blocked(f"send {r.get('status')}")
        return r

    def close(self):
        try:
            if self.page is not None and not self.page.is_closed():
                self.page.close()
        except Exception:
            pass
        self.page = None
