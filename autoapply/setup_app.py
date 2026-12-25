"""The app's setup screens: what `autoapply setup` asks in a terminal, as a page.

Shown until everything a session needs is in place, and again from Settings → Accounts and
setup. While a session starts, the same page says so.
"""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import setup_wizard as wiz
from . import updates
from .config import ConfigError, Paths, load_profile, load_secrets, read_yaml, save_secret

log = logging.getLogger(__name__)
VISA = {"citizen_gc": "US citizen or green card holder", "opt_stem_opt": "On OPT or STEM OPT",
        "needs_sponsorship_now": "Need visa sponsorship now"}
SPONSOR = {"skip_no_record": "Skip companies with no H-1B record", "known_filers_only": "Only companies known to sponsor",
           "off": "Don't filter on sponsorship"}
MAX_PDF = 20 * 1024 * 1024


def python_exe() -> str:
    """python.exe next to pythonw.exe: its output can be read."""
    exe = Path(sys.executable)
    return str(exe.with_name("python.exe")) if exe.name.lower() == "pythonw.exe" else str(exe)


def chromium_ready(paths: Paths) -> bool:
    try:
        own = load_profile(paths).browser.executable_path
    except ConfigError:
        own = None
    if own:
        return Path(own).exists()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        return Path(pw.chromium.executable_path).exists()


class Setup:
    def __init__(self, desk, error: str = ""):
        self.desk, self.paths, self.error = desk, desk.paths, error
        self.mode = "starting"               # starting | waiting (a scheduled run is on) | setup
        self.note = "Starting…"
        self.browser_ok, self.browser_pct, self.browser_error = False, 0, ""
        self.go = threading.Event()          # Start was clicked
        self.login: threading.Event | None = None      # set() ends the open sign-in browser

    # ---- what is in place ----
    def steps(self) -> dict[str, bool]:
        from .browser.simplify import extension_version
        have = load_secrets(self.paths)
        prof = self.profile()
        return {"browser": self.browser_ok, "resume": bool(self.resumes()), "key": bool(have.get("ANTHROPIC_API_KEY")),
                "profile": bool(prof and prof.visa.confirmed), "simplify": extension_version(self.paths.extension) is not None}

    def profile(self):
        try:
            return load_profile(self.paths)
        except ConfigError:
            return None

    def resumes(self) -> list[str]:
        return sorted(p.name for p in self.paths.resumes.glob("*.pdf"))

    # ---- the tool's browser ----
    def get_browser(self) -> None:
        self.browser_error = ""
        try:
            p = subprocess.Popen([python_exe(), "-m", "playwright", "install", "--no-shell", "chromium"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, encoding="utf-8", errors="replace",
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            last = ""
            for line in p.stdout:
                m = re.search(r"(\d+)% of", line)
                if m:
                    self.browser_pct = int(m.group(1))
                elif line.strip():
                    last = line.strip()
            if p.wait() != 0:
                raise RuntimeError(last or f"exit code {p.returncode}")
            self.browser_ok = chromium_ready(self.paths)
            if not self.browser_ok:
                raise RuntimeError("the browser is missing after the download")
        except Exception as e:  # noqa: BLE001 - shown on the page, with Try again
            log.warning("browser download: %s", e)
            self.browser_error = f"The download did not work ({str(e)[:200]})."

    # ---- saving ----
    def save_profile(self, filters: dict, visa: dict, job_monitor: dict | None) -> None:
        old = (read_yaml(self.paths.profile) or {}) if self.paths.profile.exists() else {}
        have = load_secrets(self.paths)
        allowed = (old.get("filters") or {}).get("ats_allowed") or ["greenhouse", "ashby", "lever"]
        if have.get("WORKDAY_PASSWORD") and "workday" not in allowed:
            allowed = [*allowed, "workday"]
        sources = [s for s in old.get("sources") or [] if s.get("type") != "jobmonitor"]
        if job_monitor:
            before = next((s for s in old.get("sources") or [] if s.get("type") == "jobmonitor"), {})
            sources.insert(0, {**before, **job_monitor})
        files = self.resumes()
        mine = old.get("resumes") or {}
        data = {"sources": sources or [{"type": "csv", "path": str(self.paths.root / "jobs.csv")}],
                "filters": {**filters, "ats_allowed": allowed}, "visa": visa,
                "resumes": {**mine, "default": mine.get("default") if mine.get("default") in files else files[0]}}
        if not old:
            data |= {"fit": {"cutoff": 65, "order": "newest_first"},
                     "browser": {"parallel_tabs": 3, "headless": False, "simplify_consent": "essentials"},
                     "schedule": {"mode": "manual", "times": ["08:00"]},
                     "notifications": {"discord": bool(have.get("DISCORD_WEBHOOK_URL"))},
                     "mail": {"enabled": bool(have.get("MAIL_APP_PASSWORD"))}}
        wiz.write_profile(self.paths, data)
        if not self.paths.answers.exists():
            self.paths.answers.write_text("[]\n", encoding="utf-8")

    def turn_on(self, partial: dict) -> None:
        """A login was added: switch on what uses it (a profile written later does it itself)."""
        if self.paths.profile.exists():
            wiz.update_profile(self.paths, partial)

    def open_login(self) -> None:
        done = threading.Event()
        self.login = done
        prof = self.profile()

        def go():
            try:
                wiz.login_browser(self.paths, wiz.IO(ask=lambda p: "" if done.wait() else "", say=log.info),
                                  executable_path=prof.browser.executable_path if prof else None,
                                  consent=prof.browser.simplify_consent if prof else "essentials")
            except Exception as e:  # noqa: BLE001 - closed by hand is fine too
                log.info("the sign-in browser ended: %s", e)
            finally:
                if self.login is done:
                    self.login = None
        threading.Thread(target=go, daemon=True).start()


def create_setup_app(st: Setup) -> FastAPI:
    from .desktop import add_routes
    from .review.server import ICON_SVG, TEMPLATES
    from .review.settings_page import _options
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    csrf = secrets.token_urlsafe(24)
    hosts = {f"127.0.0.1:{st.desk.port}", f"localhost:{st.desk.port}"}

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.headers.get("host", "") not in hosts or (
                request.method == "POST" and origin and origin.split("://", 1)[-1] not in hosts):
            return HTMLResponse("Forbidden", status_code=403)
        return await call_next(request)

    def check(token: str) -> None:
        if not secrets.compare_digest(token.encode(), csrf.encode()):
            raise HTTPException(403, "stale page - reload and try again")

    def back(section: str, msg: str = "", bad: bool = False) -> RedirectResponse:
        q = f"?{'bad' if bad else 'ok'}={quote(msg)}&at={section}" if msg else ""
        return RedirectResponse(f"/setup{q}#{section}", 303)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, e: Exception):
        log.error("setup: %s failed", request.url.path, exc_info=e)
        return back("top", f"That did not work ({type(e).__name__}: {str(e)[:200]}).", True)

    add_routes(app, st.desk, csrf)

    @app.get("/icon.svg")
    def icon():
        from fastapi.responses import Response
        return Response(ICON_SVG, media_type="image/svg+xml")

    @app.get("/setup/state")
    def state():
        return JSONResponse({"mode": st.mode, "note": st.note, "pct": st.browser_pct, "browser_error": st.browser_error,
                             "steps": st.steps(), "login": st.login is not None})

    @app.get("/setup", response_class=HTMLResponse)
    def page(request: Request, ok: str = "", bad: str = "", at: str = ""):
        have, prof, opts = load_secrets(st.paths), st.profile(), _options()
        jm = next((s for s in prof.sources if s.type == "jobmonitor"), None) if prof else None
        steps = st.steps()
        return TEMPLATES.TemplateResponse(request, "setup.html", {
            "csrf": csrf, "mode": st.mode, "note": st.note, "error": st.error, "ok": ok, "bad": bad, "at": at,
            "steps": steps, "ready": all(steps.values()), "left": sum(not v for v in steps.values()),
            "pct": st.browser_pct, "browser_error": st.browser_error, "resumes": st.resumes(),
            "default_resume": prof.resumes.default if prof else "", "p": prof, "jm": jm,
            "tiers": opts.get("filters.tiers") or {t: t for t in wiz.TIERS},
            "roles": opts.get("filters.roles") or {r: r for r in wiz.ROLES},
            "locations": opts.get("filters.location") or {}, "visa": VISA, "sponsor": SPONSOR,
            "saved": {k: bool(have.get(k)) for k in ("GITHUB_TOKEN", "DISCORD_WEBHOOK_URL", "MAIL_APP_PASSWORD", "WORKDAY_PASSWORD")},
            "mail_address": have.get("MAIL_ADDRESS") or have.get("WORKDAY_EMAIL") or "",
            "workday_email": have.get("WORKDAY_EMAIL") or "", "login": st.login is not None})

    @app.post("/setup/browser")
    def browser(csrf: str = Form("")):
        check(csrf)
        threading.Thread(target=st.get_browser, daemon=True).start()
        return back("browser")

    @app.post("/setup/resume")
    def resume(csrf: str = Form(""), file: UploadFile = File(...)):
        from .resumes import extract_text
        check(csrf)
        name = re.sub(r"[^\w .()-]+", "_", Path((file.filename or "").replace("\\", "/")).name).strip(" .")
        body = file.file.read(MAX_PDF + 1)
        if not name.lower().endswith(".pdf") or not body.startswith(b"%PDF") or len(body) > MAX_PDF:
            return back("resume", "Choose a PDF file (up to 20 MB).", True)
        new = st.paths.resumes / ("new-" + name)          # a bad file never replaces a good one
        new.write_bytes(body)
        try:
            words = len(extract_text(new).split())
            shutil.move(new, st.paths.resumes / name)
        except ConfigError as e:
            return back("resume", str(e).replace("new-", "", 1), True)
        finally:
            new.unlink(missing_ok=True)
            new.with_suffix(".txt").unlink(missing_ok=True)
        return back("resume", f"Added {name} ({words} words read).")

    @app.post("/setup/default-resume")
    def default_resume(csrf: str = Form(""), name: str = Form("")):
        check(csrf)
        if name not in st.resumes():
            return back("resume", "That file is gone.", True)
        wiz.update_profile(st.paths, {"resumes": {"default": name}})
        return back("resume", f"{name} is now the default.")

    @app.post("/setup/key")
    def key(csrf: str = Form(""), value: str = Form("")):
        check(csrf)
        value = value.strip()
        try:
            from .llm import AnthropicTransport
            AnthropicTransport(value).ping("claude-haiku-5-5")
        except Exception as e:  # noqa: BLE001
            log.info("the Claude key was refused: %s", type(e).__name__)
            return back("key", f"That key did not work ({type(e).__name__}). It was not saved.", True)
        save_secret(st.paths, "ANTHROPIC_API_KEY", value)
        return back("key", "The key works and is saved.")

    @app.post("/setup/profile")
    async def profile(request: Request):
        f = await request.form()
        check(str(f.get("csrf") or ""))
        return await asyncio.to_thread(save_profile, f)

    def save_profile(f) -> RedirectResponse:
        if not st.resumes():
            return back("resume", "Add your resume first.", True)
        tiers, roles, status = f.getlist("tiers"), f.getlist("roles"), f.get("status")
        if not tiers or not roles:
            return back("profile", "Choose at least one level and one kind of role.", True)
        if status not in VISA:
            return back("profile", "Choose your work authorization.", True)
        if f.get("confirmed") != "yes":
            return back("profile", "Tick the box that confirms your work authorization. Nothing was saved.", True)
        metros = [m.strip() for m in str(f.get("metros") or "").split(",") if m.strip()]
        filters = {"tiers": tiers, "roles": roles, "location": f.get("location"), "metros": metros}
        visa = {"status": status, "confirmed": True, "skip_us_person_roles": f.get("skip_us") == "yes",
                "needs_sponsorship_future": status == "needs_sponsorship_now" or (
                    status == "opt_stem_opt" and f.get("future") == "yes"),
                "sponsor_filter": "off" if status == "citizen_gc" else f.get("sponsor_filter")}
        jm, note = None, ""
        if f.get("use_jm") == "yes":
            repo = str(f.get("repo") or "").strip().removeprefix("https://github.com/").strip("/")
            if not wiz.REPO_RE.fullmatch(repo):
                return back("profile", "The job-monitor repository looks like owner/name.", True)
            token = str(f.get("token") or "").strip()
            if token:
                save_secret(st.paths, "GITHUB_TOKEN", token)
            wb = f.get("writeback") == "yes"
            if wb and not load_secrets(st.paths).get("GITHUB_TOKEN"):
                wb, note = False, " Marking jobs back in job-monitor is off: it needs a GitHub token."
            jm = {"type": "jobmonitor", "repo": repo, "branch": str(f.get("branch") or "main").strip(), "writeback": wb}
        try:
            st.save_profile(filters, visa, jm)
        except ValueError as e:
            return back("profile", f"Not saved: {str(e).splitlines()[0]}", True)
        return back("profile", "Saved." + note)

    @app.post("/setup/simplify")
    def simplify(csrf: str = Form("")):
        from .browser.simplify import EXTENSION_ID
        check(csrf)
        try:
            found = wiz.find_installed_simplify(EXTENSION_ID)
            if found:
                v, where = wiz.install_extension(found[1], st.paths.extension), f"copied from {found[0]}"
            else:
                v, where = wiz.download_extension(EXTENSION_ID, st.paths.extension), "downloaded from the Chrome Web Store"
        except Exception as e:  # noqa: BLE001
            return back("simplify", f"Could not get Simplify ({type(e).__name__}). Install Simplify Copilot in Chrome "
                                    "or Edge, then try again.", True)
        return back("simplify", f"Simplify {v} added ({where}). Now sign in.")

    @app.post("/setup/login")
    def login(csrf: str = Form(""), done: str = Form("")):
        check(csrf)
        if done:
            if st.login:
                st.login.set()
            return back("simplify", "Signed in. Cygnus checks it when it starts.")
        if st.login is None:
            st.open_login()
        return back("simplify")

    @app.post("/setup/mail")
    def mail(csrf: str = Form(""), address: str = Form(""), password: str = Form("")):
        from .mailbox import MailError, Mailbox
        check(csrf)
        address, password = address.strip(), password.replace(" ", "")
        if "@" not in address or not password:
            return back("mail", "Type the email address and its app password.", True)
        prof = st.profile()
        try:
            Mailbox(prof.mail.imap_host if prof else "imap.gmail.com", address, password).check()
        except MailError:
            return back("mail", "Gmail refused that. Use an app password, not your normal password.", True)
        save_secret(st.paths, "MAIL_ADDRESS", address)
        save_secret(st.paths, "MAIL_APP_PASSWORD", password)
        st.turn_on({"mail": {"enabled": True}})
        return back("mail", "Connected. Emailed codes will pop up in the app.")

    @app.post("/setup/workday")
    def workday(csrf: str = Form(""), address: str = Form(""), password: str = Form("")):
        from .browser.workday import password_problems
        check(csrf)
        weak = password_problems(password)
        if "@" not in address or weak:
            return back("workday", f"Workday passwords need {', '.join(weak)}." if weak else "Type an email address.", True)
        save_secret(st.paths, "WORKDAY_EMAIL", address.strip())
        save_secret(st.paths, "WORKDAY_PASSWORD", password)
        prof = st.profile()
        if prof and "workday" not in prof.filters.ats_allowed:
            st.turn_on({"filters": {"ats_allowed": [*prof.filters.ats_allowed, "workday"]}})
        return back("workday", "Saved. Cygnus will apply on Workday sites too.")

    @app.post("/setup/discord")
    def discord(csrf: str = Form(""), url: str = Form("")):
        import requests
        check(csrf)
        url = url.strip()
        try:
            ok = re.match(r"https://(\w+\.)?discord(app)?\.com/api/webhooks/", url) and requests.get(url, timeout=15).ok
        except requests.RequestException:
            ok = False
        if not ok:
            return back("discord", "Discord does not know that webhook URL.", True)
        save_secret(st.paths, "DISCORD_WEBHOOK_URL", url)
        st.turn_on({"notifications": {"discord": True}})
        return back("discord", "Connected.")

    @app.post("/setup/start")
    def start(csrf: str = Form("")):
        check(csrf)
        if not all(st.steps().values()):
            return back("top", "Finish the steps without a check mark first.", True)
        if st.login:
            st.login.set()
        st.mode, st.note, st.error = "starting", "Starting…", ""
        st.go.set()
        return back("top")

    @app.get("/{rest:path}")
    def anywhere(rest: str):
        return RedirectResponse("/setup", 303)
    return app


def run_setup(desk, redo: bool = False, error: str = ""):
    """Serve the setup screens until a session can start. The context for it, or None when
    the app is to end (desk.reason)."""
    import uvicorn

    from .cli import LockHeld, RunLock, setup_logging
    from .context import Context
    from .health import run_health
    st = Setup(desk, error)
    app = create_setup_app(st)
    server = app.state.server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=desk.port, log_level="warning", log_config=None, loop="asyncio",
        timeout_graceful_shutdown=5))
    ready: list = []

    def prepare(redo: bool) -> None:
        while not server.should_exit and desk.lock is None:
            lock = RunLock(desk.paths.lock)
            try:
                lock.__enter__()
                desk.lock = lock
            except LockHeld:
                st.mode, st.note = "waiting", "A scheduled fill is running. Cygnus opens when it is done."
                st.go.wait(5)
        st.browser_ok = chromium_ready(desk.paths)
        if not st.browser_ok and not server.should_exit:
            st.mode = "setup"
            st.get_browser()
        while not server.should_exit:
            if redo or not all(st.steps().values()):
                st.mode = "setup"
                while not st.go.wait(0.5):
                    if server.should_exit:
                        return
            st.go.clear()
            while st.login is not None:                 # one browser on this profile at a time
                threading.Event().wait(0.2)
            st.mode, st.note = "starting", "Checking your accounts and Simplify. This takes about half a minute…"
            setup_logging(desk.paths, False, "app")     # hides the keys saved since the last one
            try:
                ctx = Context(desk.paths)
                rep = run_health(ctx, probe_browser=True, review=True)
                from .review.server import remember_health
                remember_health(ctx, rep)
                problem = "" if rep.ok else rep.first_failure()
            except Exception as e:  # noqa: BLE001 - shown on the page
                log.exception("starting failed")
                problem = f"{type(e).__name__}: {str(e)[:300]}"
            if not problem:
                ctx.desktop = desk
                ready.append(ctx)
                server.should_exit = True
                return
            st.error, st.mode, redo = f"Cygnus could not start. {problem}", "setup", True

    async def go():
        async def then():
            while not server.started:
                await asyncio.sleep(0.05)
            if desk.root is not None:
                await asyncio.to_thread(updates.started_fine, desk.root)
            if desk.window:
                desk.window = False                    # one window for the whole time the app is open
                await asyncio.to_thread(desk.show)
            try:
                await asyncio.to_thread(prepare, redo)
            except Exception as e:  # noqa: BLE001
                log.exception("setup failed")
                st.error, st.mode = f"{type(e).__name__}: {str(e)[:300]}", "setup"
        task = asyncio.create_task(then())
        await server.serve()
        st.go.set()
        if st.login:
            st.login.set()
        await task
    asyncio.run(go())
    return ready[0] if ready else None
