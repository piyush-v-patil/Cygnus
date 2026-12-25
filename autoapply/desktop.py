"""The Windows app: no terminal. An icon near the clock, the review app in its own window,
setup screens until everything is in place (setup_app.py), and updates from GitHub.

`python -m autoapply.desktop` is what the Cygnus icon starts. One process does everything: it
serves the setup screens, then the review app, on the same local address, so the window
stays open across both.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests
from fastapi import Request          # FastAPI looks route annotations up in the module

from . import __version__, updates
from .config import ConfigError, Paths, load_profile

log = logging.getLogger(__name__)
CHECK_EVERY_S = 6 * 3600
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def icon_image(size: int = 64):
    """The app icon (server.ICON_SVG) as a picture, for the tray, the shortcuts and the installer."""
    from PIL import Image, ImageDraw
    k = 4                                              # drawn larger, then scaled down: smooth edges
    s = size * k / 64
    img = Image.new("RGBA", (size * k, size * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, size * k - 1, size * k - 1), radius=14 * s, fill="#1f6feb")

    def curve(p0, p1, p2, p3, n=24):
        for i in range(n + 1):
            t = i / n
            yield tuple(s * ((1 - t) ** 3 * a + 3 * (1 - t) ** 2 * t * b + 3 * (1 - t) * t * t * c + t ** 3 * e)
                        for a, b, c, e in zip(p0, p1, p2, p3))
    pts = [*curve((14, 40), (22, 38), (28, 32), (32, 22)), *curve((32, 22), (34, 30), (40, 36), (50, 38)),
           *curve((50, 38), (41, 39), (35, 43), (32, 50)), *curve((32, 50), (29, 44), (23, 41), (14, 40))]
    d.polygon(pts, fill="white")
    return img.resize((size, size), Image.LANCZOS)


def free_port(want: int, wait_s: float = 0) -> int:
    """`want` if it can be used (waiting for the previous process to let go of it), else any."""
    end = time.monotonic() + wait_s
    while True:
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", want))
                return want
            except OSError:
                if time.monotonic() < end:
                    time.sleep(0.3)
                    continue
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]


class Running:
    """desktop.json in the profile folder: how a second start finds the app already open."""

    def __init__(self, paths: Paths):
        self.file = paths.root / "desktop.json"

    def write(self, port: int, token: str) -> None:
        self.file.write_text(json.dumps({"pid": os.getpid(), "port": port, "token": token}), encoding="utf-8")

    def clear(self) -> None:
        self.file.unlink(missing_ok=True)

    def ask(self, what: str) -> bool:
        """Tell the app that is already open to `show` its window or `quit`. False: none is open."""
        try:
            d = json.loads(self.file.read_text(encoding="utf-8"))
            r = requests.post(f"http://127.0.0.1:{int(d['port'])}/app/tell",
                              data={"token": d["token"], "what": what}, timeout=5)
            if r.status_code != 200:
                return False
        except (OSError, ValueError, KeyError, TypeError, requests.RequestException):
            return False
        if what == "quit":
            wait_gone(int(d["pid"]), 60)
        return True


def wait_gone(pid: int, timeout_s: float) -> None:
    from .cli import _pid_alive
    end = time.monotonic() + timeout_s
    while _pid_alive(pid) and time.monotonic() < end:
        time.sleep(0.3)


class Desktop:
    def __init__(self, paths: Paths, port: int | None = None, window: bool = True, wait_port_s: float = 0):
        self.paths = paths
        self.root = updates.install_root()
        if port is None:
            try:
                port = load_profile(paths).review.port
            except ConfigError:
                port = 8765
        self.port = free_port(port, wait_port_s)
        self.token = secrets.token_urlsafe(24)
        self.window = window
        self.reason: str | None = None       # why the page being served should end: quit, setup, restart
        self.lock = None                     # the one-run-at-a-time lock, once it is ours
        self.app = None                      # the FastAPI app being served
        self.busy = lambda: False            # is the review app doing something that must not be cut off?
        self.update: dict | None = None      # manifest of a newer release
        self.phase = ""                      # of an update: downloading, waiting, restarting
        self.pct = 0
        self.update_error = ""

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def show(self) -> None:
        from .review.appwindow import open_app_window
        open_app_window(self.url)

    def stop(self, reason: str) -> None:
        self.reason = reason
        server = getattr(self.app.state, "server", None) if self.app is not None else None
        if server is not None:
            server.should_exit = True

    # ---- updates ----
    def check(self) -> str:
        """Look for a newer release; what to tell you."""
        if self.root is None:
            return "This copy runs from a git folder: update it with `git pull`."
        try:
            self.update = updates.find_update()
        except updates.UpdateError as e:
            return str(e)
        if self.update:
            log.info("Cygnus %s is available", self.update["version"])
            return f"Cygnus {self.update['version']} is available."
        return f"You have the newest version ({__version__})."

    def _check_forever(self) -> None:
        while True:
            try:
                self.check()
            except Exception as e:  # noqa: BLE001 - the next look may work
                log.info("the update check failed: %s", e)
            time.sleep(CHECK_EVERY_S)

    def start_update(self) -> None:
        if self.root is None or not self.update or self.phase:
            return
        self.phase, self.pct, self.update_error = "downloading", 0, ""
        threading.Thread(target=self._update, daemon=True).start()

    def _update(self) -> None:
        try:
            updates.install_update(self.root, self.update, lambda pct: setattr(self, "pct", pct))
        except Exception as e:  # noqa: BLE001 - shown on the update page
            log.warning("the update failed: %s", e)
            self.phase, self.update_error = "", str(e)
            return
        self.phase = "waiting"                         # a batch or a Submit is never cut off
        while self.busy():
            time.sleep(1)
        self.phase = "restarting"
        time.sleep(1.5)                                # the page reads this before the server goes
        self.stop("restart")

    def state(self) -> dict:
        return {"version": __version__, "newer": (self.update or {}).get("version"), "phase": self.phase,
                "pct": self.pct, "error": self.update_error}

    # ---- the session ----
    def run(self) -> int:
        from .setup_app import run_setup
        if self.root is not None:
            threading.Thread(target=self._check_forever, daemon=True).start()
        redo, error = False, ""
        while True:
            self.reason, self.busy = None, lambda: False
            ctx = run_setup(self, redo=redo, error=error)
            redo, error = False, ""
            if ctx is not None and self.reason is None:
                from .review.server import serve
                try:
                    serve(ctx, port=self.port, open_browser=False)
                except Exception as e:  # noqa: BLE001 - back to a page that says so
                    log.exception("the session ended with an error")
                    error = f"Cygnus stopped ({type(e).__name__}: {str(e)[:200]}). Start it again below."
                    redo = True
                    continue
                finally:
                    ctx.ledger.close()
            if self.reason == "setup":
                redo = True
                continue
            return 0


def add_routes(app, desk: Desktop, csrf: str) -> None:
    """/app/...: what the pages (with their csrf token) and a second start (with the app's
    own token) can ask of the app."""
    from fastapi import Form, HTTPException
    from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

    from .review.server import TEMPLATES
    desk.app = app

    def check(token: str, want: str = csrf) -> None:
        if not secrets.compare_digest(token.encode(), want.encode()):
            raise HTTPException(403, "stale page - reload and try again")

    @app.post("/app/tell")
    def tell(token: str = Form(""), what: str = Form("")):
        check(token, desk.token)
        if what == "show":
            desk.show()
        elif what == "quit":
            desk.stop("quit")
        return JSONResponse({"ok": True})

    @app.get("/app/state")
    def state():
        return JSONResponse(desk.state())

    @app.post("/app/check")
    def check_updates(csrf: str = Form("")):
        from urllib.parse import quote
        check(csrf)
        return RedirectResponse(f"/status?msg={quote(desk.check())}", 303)

    @app.post("/app/update")
    def update(csrf: str = Form("")):
        check(csrf)
        desk.start_update()
        return RedirectResponse("/app/update", 303)

    @app.get("/app/update", response_class=HTMLResponse)
    def update_page(request: Request):
        return TEMPLATES.TemplateResponse(request, "update.html", {"s": desk.state()})

    @app.post("/app/setup")
    def setup(csrf: str = Form("")):
        from urllib.parse import quote
        check(csrf)
        if desk.busy():
            return RedirectResponse("/settings?msg=" + quote("Cygnus is filling or sending right now. Try again when it is done."), 303)
        desk.stop("setup")
        return HTMLResponse('<!doctype html><title>Cygnus</title><p style="font:14px system-ui;padding:24px">Opening setup…'
                            '<script>setInterval(function(){fetch("/setup/state").then(function(r){if(r.ok)location.href="/setup"})'
                            '.catch(function(){})},700)</script>')


def _tray(desk: Desktop):
    """The icon near the clock. Windows only."""
    if sys.platform != "win32":
        return None
    try:
        import pystray

        def quit_(icon, item):
            desk.stop("quit")
        icon = pystray.Icon("Cygnus", icon_image(64), "Cygnus", pystray.Menu(
            pystray.MenuItem("Open Cygnus", lambda icon, item: desk.show(), default=True),
            pystray.MenuItem(lambda item: f"Update to {desk.update['version']}" if desk.update else "",
                             lambda icon, item: (desk.start_update(), desk.show()),
                             visible=lambda item: bool(desk.update)),
            pystray.MenuItem("Quit", quit_)))
        icon.run_detached()
        return icon
    except Exception as e:  # noqa: BLE001 - the window works without it
        log.warning("no tray icon: %s", e)
        return None


def _tell_user(text: str) -> None:
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "Cygnus", 0x10)
    else:
        print(text, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="Cygnus")
    ap.add_argument("--profile-dir")
    ap.add_argument("--port", type=int)
    ap.add_argument("--no-window", action="store_true", help="only the icon near the clock")
    ap.add_argument("--after", type=int, help="wait for this process to end first (a restart)")
    ap.add_argument("--quit", action="store_true", help="close the app that is open")
    args = ap.parse_args(argv)
    paths = Paths.resolve(args.profile_dir)
    running = Running(paths)
    if args.quit:
        running.ask("quit")
        return 0
    if args.after:
        wait_gone(args.after, 90)
    if running.ask("show"):
        return 0
    paths.ensure()
    from .cli import setup_logging
    logfile = setup_logging(paths, False, "app")
    desk = icon = None
    try:
        desk = Desktop(paths, args.port, window=not args.no_window, wait_port_s=15 if args.after else 0)
        running.write(desk.port, desk.token)
        icon = _tray(desk)
        return desk.run()
    except Exception as e:  # noqa: BLE001 - there is no terminal to show it
        log.exception("Cygnus stopped")
        if not (desk and desk.root and (desk.root / "previous.txt").exists()):   # else the launcher goes back a version
            _tell_user(f"Cygnus stopped: {type(e).__name__}: {e}\n\nDetails: {logfile}")
        return 1
    finally:
        import faulthandler
        log.info("closing (%s)", desk.reason if desk else "never opened")
        stuck = open(paths.logs / "closing.txt", "w", encoding="utf-8")      # empty, unless closing hangs
        faulthandler.dump_traceback_later(15, file=stuck)
        running.clear()
        if desk is not None and desk.lock is not None:
            desk.lock.__exit__()
        if icon is not None:
            icon.stop()
        if desk is not None and desk.reason == "restart":
            subprocess.Popen([*updates.launcher(desk.root), "--after", str(os.getpid()), "--no-window",
                              "--profile-dir", str(paths.root), "--port", str(desk.port)], close_fds=True)


if __name__ == "__main__":
    sys.exit(main())
