"""Local review web app (§10), bound to 127.0.0.1 and driving the tool's browser.

One asyncio loop runs both uvicorn and Playwright, so "Approve & submit"
replays the form in the visible browser and clicks Submit there.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import secrets
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ..ats import form_hints, is_walk, parse_key
from ..ledger import FILTERED_OUT, LANES, NEEDS_INPUT, READY, SCORED, STUCK, SUBMITTED, SUBMITTED_MANUAL, WOULD_SUBMIT
from . import actions

log = logging.getLogger(__name__)
_REFERER: contextvars.ContextVar[str] = contextvars.ContextVar("review_referer", default="")
ICON_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" '
            'fill="#1f6feb"/><path d="M14 40c8-2 14-8 18-18 2 8 8 14 18 16-9 1-15 5-18 12-3-6-9-9-18-10z" '
            'fill="#fff"/></svg>')
TEMPLATES =Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
# a job source's link is only ever shown as a web link
TEMPLATES.env.filters["web_url"] = lambda u: u if isinstance(u, str) and u.lower().startswith(("https://", "http://")) else ""
WATCH_EVERY_S = 1.5       # how often open tabs are checked for a confirmation page
LANE_TITLES = {READY: "Ready", NEEDS_INPUT: "Needs input", STUCK: "Stuck"}
SOURCE_LABEL = {"simplify": "Simplify", "answer_bank": "Saved answer", "claude": "Claude", "user": "You",
                "profile": "Your visa answers", "work_prefs": "Your work preferences",
                "workday": "Workday account", "contact": "Your earlier forms", "site": "The site itself",
                "resume": "Resume", "cover_letter": "Claude (cover letter)"}


def _ago(ts: str | None) -> str:
    if not ts:
        return ""
    try:
        t = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return ts
    s = (datetime.now(timezone.utc) - t).total_seconds()
    if s < 3600:
        return f"{int(s // 60)} min"
    if s < 86400:
        return f"{int(s // 3600)} h"
    return f"{int(s // 86400)} d"


class Session:
    """Browser + bookkeeping for one review session (shared with the fill in `run --review`)."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.bs = None
        self.lock = asyncio.Lock()
        self.submitted = 0
        self.manual = 0
        self.csrf = secrets.token_urlsafe(24)
        self.started_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        # "Fill next N": one batch at a time, filled in this session's browser
        self.batch_size = 10
        self.filling = False
        self.batch_note = ""               # how the last batch went (or that one is running)
        self.batch_task = None
        self.bg = None                     # answers being typed into other open forms
        self.checking = False              # a health check from the Status page is running
        # automatic batches: with "Keep going" on (your choice, shown as a switch), the next batch
        # starts when Ready and Needs input are empty. auto_armed is the tool's part: set by Fill
        # next, or by working through the queue (approve, reject, ...), never by just opening the
        # app. auto_blocked: nothing left to fill, the budget, the health check or Stop said
        # no; only Fill next, or switching Keep going on again, lifts it.
        self.keep_going = True
        self.auto_armed = False
        self.auto_blocked = False
        self.auto_off_reason = ""          # why auto_blocked, for the batch row
        self.empty_batches = 0             # batches in a row that filled nothing (their jobs missed the cutoff)
        self.refilling = False             # the running batch is "Fill again" (these jobs, now)
        self.refill_queue: list[str] = []  # Fill again clicked while a batch was filling: next up
        self.pending_typing: dict[str, list[dict]] = {}  # answers saved mid-batch, typed in after it
        self.health_ok = False             # the full health check passed once this session
        self.events: list[str] = []        # recorded without a click here; open pages show them
        self._unrecordable: set[str] = set()
        self.go_on = None                  # create_app: go on filling from the page a tab is on
        self._passed: dict[str, tuple] = {}     # stopped forms whose tab got past what stopped them
        self._went_on: dict[str, int] = {}
        from ..codes import CodeWatch
        self.codes = CodeWatch(ctx)        # codes job sites emailed you, for the popup

    @property
    def stop_after(self) -> bool:
        """Older name: "Stop after this batch" is Keep going switched off."""
        return not self.keep_going

    @stop_after.setter
    def stop_after(self, on: bool) -> None:
        self.keep_going = not on

    def short_status(self) -> str:
        """A few words for the top bar while a batch runs (its width stays the same)."""
        if getattr(self.ctx, "stop_requested", False):
            return "Stopping…"
        p = getattr(self.ctx, "fill_progress", None)
        if p and p.get("total"):
            if p.get("more"):                      # still scoring: how many there will be is not known yet
                return f"Filling {max(1, min(p['done'], p['total']))}…"
            return f"{min(p['done'], p['total'])} of {p['total']} {'filled again' if self.refilling else 'filled'}"
        return "Starting…" if self.refilling else "Finding jobs…"

    async def browser(self):
        if self.bs is not None and self.bs.closed:
            log.info("the browser window was closed: opening a new one")
            try:
                await self.bs.__aexit__(None, None, None)
            except Exception:  # noqa: BLE001 - already gone
                pass
            self.bs = None
            self.ctx.live_tabs()                      # forget the tabs that went with it
        if self.bs is None:
            from ..browser.launch import BrowserSession
            self.bs = await BrowserSession(self.ctx).__aenter__()
        return self.bs

    async def close(self):
        if self.bs is not None:
            await self.bs.__aexit__(None, None, None)
            self.bs = None

    def worked(self) -> None:
        """You are working through the queue: with Keep going on, emptying it starts the next batch
        (also in a session opened with the app icon, where you have not clicked Fill next yet)."""
        if self.keep_going and not self.auto_blocked:
            self.auto_armed = True

    async def record_sent_tabs(self) -> list[str]:
        """Record the applications whose open tab now shows the board's confirmation: you
        clicked Submit on the site itself. Returns the posting keys recorded."""
        from ..ats import form_hints, parse_key
        from ..browser.submit import record_sent_tab, shows_confirmation
        led, done = self.ctx.ledger, []
        for key, tab in list(self.ctx.live_tabs().items()):
            if key in self._unrecordable or led.get(key).state not in LANES:
                continue
            ats = parse_key(key).ats
            # looked at without the lock, so a tab that hangs never holds up your clicks
            try:
                if not await asyncio.wait_for(shows_confirmation(tab, ats, form_hints(ats), strict=True), 5):
                    continue
            except asyncio.TimeoutError:
                continue
            # a batch holds the lock from start to end but leaves the finished forms alone (and
            # every action that would touch them is refused meanwhile): no waiting for it
            async with contextlib.nullcontext() if self.filling else self.lock:
                # an Approve that was running may have recorded it, or replaced the tab
                if led.get(key).state not in LANES or self.ctx.open_tabs.get(key) is not tab:
                    continue
                try:
                    res = await record_sent_tab(self.ctx, key, tab)
                except Exception as e:  # noqa: BLE001 - its card stays, with "I submitted it"
                    self._unrecordable.add(key)
                    log.error("could not record %s as submitted: %s: %s", key, type(e).__name__, e, exc_info=e)
                    continue
            if res["state"] == SUBMITTED:
                self.submitted += 1
            else:
                self.manual += 1
            self.worked()
            p = led.get(key)
            msg = f"{p.get('company')} - {p.get('title')}: submitted on the site, recorded"
            log.info("%s", msg)
            self.events.append(msg)
            done.append(key)
        return done

    async def go_on_past_stops(self) -> list[str]:
        """You typed the emailed code, signed in or solved the CAPTCHA in the open tab itself:
        go on filling from there, without a click on Keep filling. Returns the keys gone on with."""
        from ..ats import SITES, form_hints, parse_key
        from ..browser.anysite import look
        done = []
        for key, tab in list(self.ctx.live_tabs().items()):
            if self.filling or self.lock.locked() or self.go_on is None:
                break
            row, ats = self.ctx.ledger.get(key), parse_key(key).ats
            why = str(row.reason or "").partition(":")[0]
            if row.state != STUCK or ats not in SITES or why not in ("email_code", "login_required", "captcha") \
                    or self.ctx.ledger.submit_clicked(key) or self._went_on.get(key, 0) >= 3:
                continue
            try:
                lk = await asyncio.wait_for(look(tab, form_hints(ats), applied=True), 5)
            except asyncio.TimeoutError:
                continue
            user = self.ctx.user_activity
            now = (lk.state, lk.mark)
            if lk.state != "form" or self._passed.get(key) != now or user is not None and user.busy():
                self._passed[key] = now                  # the same page twice in a row, and you are not typing
                continue
            self._passed.pop(key, None)
            self._went_on[key] = self._went_on.get(key, 0) + 1
            msg = f"{row.get('company')} - {row.get('title')}: {await self.go_on(key)}"
            log.info("%s", msg)
            self.events.append(msg)
            done.append(key)
        return done

    async def watch(self) -> None:
        """record_sent_tabs, over and over, for as long as the session lasts."""
        while True:
            await asyncio.sleep(WATCH_EVERY_S)
            try:
                await self.record_sent_tabs()
                await self.go_on_past_stops()
            except Exception as e:  # noqa: BLE001 - e.g. the browser is closing; look again later
                log.debug("looking for submitted tabs failed: %s: %s", type(e).__name__, e)

    @contextlib.asynccontextmanager
    async def watching(self):
        tasks = [asyncio.create_task(self.watch()), asyncio.create_task(self.codes.run())]
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


def create_app(ctx, session: Session | None = None, port: int = 8765) -> FastAPI:
    ctx.keep_tabs = True
    sess = session or Session(ctx)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.session = sess
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost", "testserver"}

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.headers.get("host", "")
        if host not in allowed_hosts:
            return HTMLResponse("Forbidden host", status_code=403)
        ref = request.headers.get("referer", "")
        _REFERER.set(ref if ref.split("://", 1)[-1].split("/", 1)[0] in allowed_hosts else "")
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin and origin.split("://", 1)[-1] not in allowed_hosts:
                return HTMLResponse("Forbidden origin", status_code=403)
        return await call_next(request)

    desk = ctx.desktop
    if desk is not None:
        from ..desktop import add_routes
        desk.busy = lambda: sess.filling or sess.lock.locked()
        add_routes(app, desk, sess.csrf)

    class Busy(Exception):
        """An action that needs the tool's browser, while a batch is filling there."""

    @contextlib.asynccontextmanager
    async def held():
        if sess.filling:
            raise Busy()
        async with sess.lock:
            yield

    @app.exception_handler(Busy)
    async def busy(request: Request, e: Busy):
        ref = request.headers.get("referer", "")
        lane = next((ln for ln in LANES if f"/lane/{ln}" in ref), READY)
        return _back(lane, "The next batch is still filling in the tool's browser. Try again when it is done "
                           "(the top of this page says when).")

    class Gone(Exception):
        """A card acted on after its application moved on (another tab, an older page)."""

        def __init__(self, key: str, state: str):
            p = ctx.ledger.get(key)
            super().__init__(f"{p.get('company')} - {p.get('title')} is already {state.replace('_', ' ')}; "
                             "nothing was changed.")
            self.lane = state if state in LANES else READY

    @app.exception_handler(Gone)
    async def gone(request: Request, e: Gone):
        return _back(e.lane, str(e))

    @app.exception_handler(Exception)
    async def unexpected(request: Request, e: Exception):
        log.error("review: %s %s failed: %s: %s", request.method, request.url.path, type(e).__name__, e,
                  exc_info=e)
        return _back(READY, f"That did not work ({type(e).__name__}: {str(e)[:200]}). "
                            "Details are in the log; nothing was submitted by this error.")

    def _active(key: str) -> str:
        """`key`, if its application is still in a review lane."""
        state = ctx.ledger.get(key).state
        if state not in LANES:
            raise Gone(key, state)
        return key

    def check_csrf(token: str):
        if not secrets.compare_digest(token or "", sess.csrf):
            raise HTTPException(403, "stale page - reload and try again")

    def suggest(missing: list[dict], company: str, resume_file: str | None) -> list[dict]:
        """Needs-input questions with a pre-filled answer where one is close at hand:
        your work preferences, else the saved answer to a question worded differently.
        Shown with where it came from; saving the card is what accepts it."""
        from ..questions import near_answer, protected, standing_value
        resume_text = None
        out = []
        for m in missing:
            m = dict(m)
            out.append(m)
            if m.get("suggested") or m.get("no_bank") or protected(m.get("label", "")) \
                    or m.get("kind") in ("checkbox", "checkbox_group", "file"):
                continue
            opts = m.get("options") or None
            if resume_text is None:
                try:
                    resume_text = ctx.resumes.text(resume_file) if resume_file else ""
                except Exception:  # noqa: BLE001 - a moved resume only costs the employer rule
                    resume_text = ""
            hit = standing_value(m["label"], m.get("answer_kind", ""), opts, ctx.profile.work,
                                 company, resume_text)
            if hit is not None:
                m["suggested"], m["from"] = hit[0], f"your work preferences: {hit[1]}"
                continue
            near = near_answer(ctx.answers.items, m["label"], m.get("answer_kind", ""), opts)
            if near is not None:
                m["suggested"], m["from"] = near[0], f"your answer to “{near[1]}”"
        return out

    def view(app_row: dict) -> dict:
        led = ctx.ledger
        key = app_row["posting_key"]
        p = led.get(key)
        sc = led.score(key) or {}
        from ..companies import paused, until_text
        pause = paused(ctx, p.get("company") if p else None)
        return {"app": app_row, "p": p.data if p else {}, "state": p.state if p else "",
                "paused": until_text(pause, p.get("company")) if pause else None,
                "live": ctx.has_live_tab(key),
                # a general form that stopped (sign-in, CAPTCHA, ...) goes on from the page you leave it on
                "can_go_on": bool(form_hints(parse_key(key).ats).get("walk")) and ctx.has_live_tab(key)
                and not ctx.ledger.submit_clicked(key),
                "score": sc, "waited": _ago(app_row.get("updated_at")),
                "plan": app_row.get("fill_plan") or [],
                "missing": suggest(app_row.get("missing") or [], p.get("company", "") if p else "",
                                   app_row.get("resume_file"))}

    def page(request: Request, name: str, **kw):
        led = ctx.ledger
        counts = {lane: len(led.applications_in_lane(lane)) for lane in LANES}
        maybe_auto()                               # the queue you just emptied starts the next batch
        rv = ctx.profile.review
        today = sent_today(ctx)
        return TEMPLATES.TemplateResponse(request, name, {
            "counts": counts, "lane_titles": LANE_TITLES, "spend": led.month_spend(),
            "budget": ctx.profile.llm.monthly_budget_usd, "csrf": sess.csrf, "source_label": SOURCE_LABEL,
            "test_mode": ctx.never_submit, "flash": request.query_params.get("msg"),
            "mail_on": ctx.profile.mail.enabled, "desk": desk.state() if desk is not None else None,
            "show_codes": ctx.profile.mail.enabled and ctx.profile.mail.show_codes,
            "screen_popup": not sess.codes.popup.off,
            "filling": sess.filling, "batch_note": sess.batch_note, "batch_size": sess.batch_size,
            "keep_going": sess.keep_going, "auto_armed": sess.auto_armed, "auto_blocked": sess.auto_blocked,
            "auto_status": auto_status(),
            "today": today,
            "batch_short": sess.short_status() if sess.filling else "", "refill_queue": len(sess.refill_queue),
            "goal": rv.daily_goal, "streak": streak(sent_by_day(ctx), rv.daily_goal) if rv.daily_goal else 0,
            "notify_ready_at": rv.notify_ready_at, "n_questions": len(question_groups()),
            "live_tabs": len(ctx.live_tabs()), "events_seen": len(sess.events), **kw})

    def queue_cards(only: str | None = None) -> list[dict]:
        """Every card waiting for you, in one list: Ready first (quick approvals), then
        Needs input, then Stuck. `only` keeps one of them."""
        cards = []
        for ln in LANES:
            if only in LANES and ln != only:
                continue
            for a in ctx.ledger.applications_in_lane(ln):
                c = view(a)
                c["lane"] = ln
                cards.append(c)
        return cards

    def away_note() -> str | None:
        """What a run filled before this session started (an overnight schedule, say)."""
        import json
        last = ctx.ledger.last_run()
        if not last or not last.get("ended_at") or last["ended_at"] >= sess.started_at:
            return None
        ended = datetime.strptime(last["ended_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if (datetime.now(timezone.utc) - ended).total_seconds() > 18 * 3600:
            return None
        counts = json.loads(last.get("counts_json") or "{}")
        n = batch_filled(counts)
        if not n:
            return None
        when = ended.astimezone().strftime("%H:%M")
        return f"While you were away (run ended {when}): {n} filled — {counts.get(READY, 0)} ready, " \
               f"{counts.get(NEEDS_INPUT, 0)} need your answers, {counts.get(STUCK, 0)} stuck."

    def off_sites() -> dict | None:
        """Wanted jobs on sites Cygnus can fill that are switched off in Settings."""
        from ..ats import NEW_SITES, site_label
        on = set(ctx.profile.filters.ats_allowed)
        rows = ctx.ledger.db.execute("SELECT ats, COUNT(*) FROM postings WHERE state=? AND reason='ats_not_allowed' "
                                     "GROUP BY ats ORDER BY 2 DESC", (FILTERED_OUT,)).fetchall()
        rows = [(a, n) for a, n in rows if a in NEW_SITES and a not in on]
        n = sum(n for _, n in rows)
        if not n or ctx.state_get("sites_offer_off"):
            return None
        return {"n": n, "names": ", ".join(site_label(a) for a, _ in rows[:4]) + (" and others" if len(rows) > 4 else "")}

    def queue_page(request: Request, only: str | None):
        only = only if only in LANES else None
        return page(request, "queue.html", lane="queue", only=only, cards=queue_cards(only), away=away_note(),
                    off_sites=off_sites(), roles=sorted(ctx.profile.resumes.map))

    @app.post("/sites-offer")
    async def sites_offer(csrf: str = Form(""), yes: str = Form("")):
        """Turn on every site Cygnus can fill, or stop offering it."""
        check_csrf(csrf)
        if not yes:
            ctx.state_set("sites_offer_off", True)
            return _back(READY, "Fine. They stay off; Settings, Job sites turns them on one by one.")
        if sess.filling:
            return _back(READY, "A batch is filling: turn them on when it is done.")
        from ..ats import NEW_SITES
        from ..setup_wizard import update_profile
        allowed = list(ctx.profile.filters.ats_allowed)
        backup = update_profile(ctx.paths, {"filters": {"ats_allowed": allowed + [s for s in NEW_SITES if s not in allowed]}})
        ctx.reload_profile()
        return _back(READY, f"Turned on. The next batch picks from those jobs too. {backup}")

    @app.post("/try-link")
    async def try_link(csrf: str = Form(""), url: str = Form(""), role: str = Form("")):
        """Fill one application you picked by its link (trylink.py)."""
        check_csrf(csrf)
        from .. import trylink
        try:
            key, url = await asyncio.to_thread(trylink.read_link, ctx, url)
            det = await asyncio.to_thread(trylink.fetch, key)
            trylink.take(ctx, key, url, det, role if role in ctx.profile.resumes.map else None)
        except trylink.LinkError as e:
            return _back(READY, str(e))
        row = ctx.ledger.get(key)
        name = f"{row.get('company')} — {row.get('title')}"
        if sess.filling:
            sess.refill_queue += [key] if key not in sess.refill_queue else []
            return _back(READY, f"{name}: filled as soon as the batch that is running is done.")
        start_refill([key])
        return _back(READY, f"Filling {name} in the tool's browser. Its card shows up here when it is done; "
                            "nothing is sent without your Approve.")

    @app.get("/", response_class=HTMLResponse)
    async def index():
        return RedirectResponse("/queue", 303)

    @app.get("/queue", response_class=HTMLResponse)
    async def queue_view(request: Request, only: str = ""):
        return queue_page(request, only)

    @app.get("/lane/{lane}", response_class=HTMLResponse)
    async def lane_view(request: Request, lane: str):
        """The queue with one kind of card (older links, and where actions land without a referrer)."""
        if lane not in LANES:
            raise HTTPException(404)
        return queue_page(request, lane)

    @app.get("/focus", response_class=HTMLResponse)
    async def focus_view(request: Request, skip: str = ""):
        """One card at a time, in queue order. Skip for now moves past a card without changing it."""
        cards = queue_cards()
        skipped = {int(x) for x in skip.split(",") if x.strip().isdigit()}
        live_ids = {c["app"]["id"] for c in cards}
        skipped &= live_ids                                  # drop ones that are done since
        rest = [c for c in cards if c["app"]["id"] not in skipped]
        card = rest[0] if rest else None
        pos = (cards.index(card) + 1) if card else 0
        skip_more = ",".join(str(i) for i in sorted(skipped | ({card["app"]["id"]} if card else set())))
        return page(request, "focus.html", lane="focus", card=card, pos=pos, total=len(cards),
                    skipped=len(skipped), skip=",".join(map(str, sorted(skipped))), skip_more=skip_more)

    @app.get("/manifest.webmanifest")
    async def manifest():
        return JSONResponse({"name": "Cygnus", "short_name": "Cygnus", "start_url": "/queue", "display": "standalone",
                             "background_color": "#f5f6f8", "theme_color": "#1f6feb",
                             "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]},
                            media_type="application/manifest+json")

    @app.get("/icon.svg")
    async def icon():
        from fastapi.responses import Response
        return Response(ICON_SVG, media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})

    @app.get("/live")
    async def live(since: int = 0):
        """Polled by open pages with cards: the applications still waiting, and what was
        recorded from the site's own tab since the page last asked."""
        return JSONResponse({"waiting": [a["id"] for ln in LANES for a in ctx.ledger.applications_in_lane(ln)],
                             "events": sess.events[max(0, since):], "seen": len(sess.events)})

    @app.get("/codes")
    async def codes(v: int = -1, wait: float = 0):
        """The emailed codes to show. Held open up to `wait` seconds until they differ from
        version `v`: a reply arrives at once, while a timer in a covered window may be
        slowed down to once a minute."""
        end = asyncio.get_running_loop().time() + min(max(wait, 0), 30)
        while sess.codes.version == v and asyncio.get_running_loop().time() < end:
            if getattr(getattr(app.state, "server", None), "should_exit", False):
                break                                  # Ctrl+C must not wait for this
            await asyncio.sleep(0.3)
        return JSONResponse({"v": sess.codes.version, "codes": sess.codes.current()})

    @app.post("/codes/dismiss")
    async def codes_dismiss(csrf: str = Form(""), id: str = Form("")):
        check_csrf(csrf)
        sess.codes.dismiss(id)
        return JSONResponse({"ok": True})

    @app.get("/history", response_class=HTMLResponse)
    async def history(request: Request, q: str = ""):
        cards = [view(a) for a in ctx.ledger.submitted_applications(q.strip())]
        return page(request, "history.html", cards=cards, q=q, lane="history")

    @app.get("/app/{app_id}/screenshot")
    async def screenshot(app_id: int):
        a = ctx.ledger.application(app_id=app_id)
        if not a or not a.get("screenshot_path") or not Path(a["screenshot_path"]).exists():
            raise HTTPException(404)
        return FileResponse(a["screenshot_path"])

    @app.get("/app/{app_id}/file/{name}")
    async def saved_file(app_id: int, name: str):
        a = ctx.ledger.application(app_id=app_id)
        if not a or not a.get("submission_dir"):
            raise HTTPException(404)
        base = Path(a["submission_dir"]).resolve()
        f = (base / name).resolve()
        if base not in f.parents or not f.exists():
            raise HTTPException(404)
        return FileResponse(f)

    def _back(lane: str, msg: str, app_id: int | None = None) -> RedirectResponse:
        """Back to the page the action came from (the queue, a filter of it, or Focus mode),
        with `msg` shown on top; `/lane/<lane>` when the request names no page."""
        from urllib.parse import parse_qs, quote, urlencode, urlsplit
        ref = urlsplit(_REFERER.get())
        keep = {k: v[0] for k, v in parse_qs(ref.query).items() if k in ("only", "skip") and v}
        if ref.path in ("/queue", "/focus"):
            base = ref.path
        elif ref.path.startswith("/lane/") and ref.path[6:] in LANES:
            base = ref.path
        else:
            base = f"/lane/{lane}"
        query = urlencode(keep, quote_via=quote)
        anchor = f"#app{app_id}" if app_id is not None and base != "/focus" else ""
        return RedirectResponse(f"{base}?{query + '&' if query else ''}msg={quote(msg)}{anchor}", 303)

    def _lane_of(key: str) -> str:
        state = ctx.ledger.get(key).state
        return state if state in LANES else NEEDS_INPUT

    async def _show(key: str) -> str:
        """Bring the application's tab to the front, or reopen + refill it. Returns a note."""
        from ..browser.fill import AlreadyApplied, Stuck
        from ..browser.replay import replay
        from ..browser.submit import record_already_applied
        from ..browser.workday import NeedsInputError
        async with held():
            _active(key)                               # never reopen (and refill) a sent application
            bs = await sess.browser()
            tab = ctx.open_tabs.get(key) if ctx.has_live_tab(key) else None
            note = "The form is in front in the tool's browser."
            if tab is None or tab.is_closed():
                try:
                    tab = await replay(ctx, bs, ctx.ledger.application(key), quick=True)
                    note = "Reopened and refilled the form in the tool's browser."
                except NeedsInputError as e:
                    tab = getattr(e, "page", None)
                    led = ctx.ledger
                    led.upsert_application(key, missing=e.missing, fill_plan=e.plan, lane=NEEDS_INPUT)
                    if led.get(key).state != NEEDS_INPUT:
                        led.set_state(key, NEEDS_INPUT, None, "the site asked more questions")
                    note = f"Reopened; the site asks {len(e.missing)} more question(s) - answer them here."
                except AlreadyApplied as e:
                    await record_already_applied(ctx, key, e, getattr(e, "page", None))
                    return f"{e}: recorded as submitted (see History), not filled again."
                except Stuck as e:
                    tab = getattr(e, "page", None)
                    if e.reason == "posting_gone":
                        from ..browser.fill import record_gone
                        record_gone(ctx, key, str(e))
                        if tab is not None:
                            await tab.close()
                        return "The job was removed from the board: skipped it for good."
                    note = f"Reopened the form; finish it by hand ({e})."
                except Exception as e:  # noqa: BLE001
                    tab = getattr(e, "page", None)
                    note = f"Reopened the form; finish it by hand ({type(e).__name__})."
                if tab is not None:
                    ctx.remember_tab(key, tab)
            if tab is not None:
                from ..browser.launch import show_window
                await show_window(tab)               # in front of the review page, not only inside its window
        return note

    async def _go_on(key: str) -> str:
        """An application of several pages stops on the page with questions (or a sign-in); once
        that is done, the walk goes on in the same tab, to the last page or the next questions."""
        from ..ats import site_label
        from ..browser.fill import AlreadyApplied, Stuck, walker
        from ..browser.submit import _stuck, record_already_applied
        async with held():
            _active(key)
            if not ctx.has_live_tab(key):
                return "The tab with this form is gone: click Open form."
            page = ctx.open_tabs[key]
            ref = parse_key(key)
            site = site_label(ref.ats)
            try:
                if await walker(form_hints(ref.ats)).resume(ctx, page, key):
                    return f"{site}: " + ("went on to the Review page." if ref.ats == "workday" else "filled up to the last page.")
                n = len((ctx.ledger.application(key) or {}).get("missing") or [])
                return f"{site} asked {n} more question(s) on a later page; answer them here."
            except AlreadyApplied as e:
                await record_already_applied(ctx, key, e, page)
                return f"{e}: recorded as submitted (see History)."
            except Stuck as e:
                _stuck(ctx, key, e, page)
                return f"{site} stopped: {e}"

    sess.go_on = _go_on

    async def _after_answers(key: str, res: dict, show: bool) -> str:
        """Type new answers into open tabs, optionally show this form; the flash message."""
        msg = f"Saved. {res['still_missing']} question(s) left." if res["still_missing"] else "Saved."
        added = {k: v for k, v in (res.get("added") or {}).items() if v}
        if sess.filling:                         # saved; the browser is busy with a batch
            live = {k: v for k, v in added.items() if ctx.has_live_tab(k)}
            if live:
                queue_typing(live)
                msg += f" Typed into {len(live)} open form(s) as soon as this batch is done (nothing is refilled)."
            if show:
                msg += " Open the form when the batch is done."
            return msg
        from ..browser.submit import type_into_tab
        if added.get(key) and ctx.has_live_tab(key):        # this card's form first: you look at it next
            missed: list[str] = []
            async with held():
                if await type_into_tab(ctx, key, added[key], missed):
                    msg += " Typed into its open tab."
                elif missed:
                    msg += (" The open form did not take " + _labels(missed) + ": put it in there by hand"
                            " (the form is kept as it is, nothing is refilled).")
        elsewhere = {k: v for k, v in added.items() if k != key and ctx.has_live_tab(k)}
        if elsewhere:
            # the other open forms that ask the same question: typed in after this reply, so
            # Save (and Save & open) does not wait for them
            async def type_elsewhere():
                try:
                    async with sess.lock:
                        for k, entries in elsewhere.items():
                            await type_into_tab(ctx, k, entries)
                except Exception:  # noqa: BLE001 - a form that misses it is refilled on approval
                    log.exception("typing answers into other open forms failed")
            sess.bg = asyncio.create_task(type_elsewhere())
            msg += f" Typing it into {len(elsewhere)} other open form(s) in the background."
        others = [k for k in res["ready"] if k != key]
        if others:
            msg += f" {len(others)} other application(s) moved to Ready."
        if is_walk(key) and ctx.ledger.get(key).state == READY and ctx.has_live_tab(key):
            msg += " " + await _go_on(key)
        if show:
            msg += " " + await _show(key)
        if ctx.ledger.get(key).state == READY:
            msg += " Check every field in the form, then click Approve & submit here."
        return msg

    def _labels(problems: list[str]) -> str:
        """The field names in apply_plan's problems, for a message."""
        names = []
        for pr in problems:
            parts = pr.split("'")
            names.append(f"\"{parts[1]}\"" if len(parts) > 2 else pr)
        return ", ".join(dict.fromkeys(names)) or "an answer"

    def _key(app_id: int) -> str:
        a = ctx.ledger.application(app_id=app_id)
        if a is None:
            raise HTTPException(404)
        return _active(a["posting_key"])

    async def _submit(key: str, force: bool = False, raise_window: bool = True) -> str:
        from ..browser.submit import submit
        async with held():
            _active(key)                               # another click may have finished it meanwhile
            bs = await sess.browser()
            res = await submit(ctx, bs, key, force=force, raise_window=raise_window)
        if res["state"] == SUBMITTED:
            sess.submitted += 1
        elif res["state"] == SUBMITTED_MANUAL:
            sess.manual += 1
        p = ctx.ledger.get(key)
        return f"{p.get('company')} — {p.get('title')}: {res['state']} ({res['detail']})"

    @app.post("/app/{app_id}/approve")
    async def approve(app_id: int, csrf: str = Form(""), lane: str = Form(READY), force: str = Form("")):
        """force=1: you checked and it was not sent, so Submit may be clicked again."""
        check_csrf(csrf)
        _worked()
        return _back(lane if lane in LANES else READY, await _submit(_key(app_id), force=force == "1"))

    @app.post("/approve-all")
    async def approve_all(csrf: str = Form(""), ids: str = Form("")):
        check_csrf(csrf)
        _worked()
        from ..companies import pauses, paused_in
        active = pauses(ctx)
        msgs, held = [], []
        for i in [int(x) for x in ids.split(",") if x.strip().isdigit()]:
            a = ctx.ledger.application(app_id=i)
            if a is None or ctx.ledger.get(a["posting_key"]).state != READY:
                continue
            company = ctx.ledger.get(a["posting_key"]).get("company")
            if paused_in(active, company):         # paused (by you, or at its limit): only its own Approve sends it
                held.append(company or a["posting_key"])
                continue
            try:                                       # each still submits on its own
                # the window comes up once; after that only the tabs change inside it
                msgs.append(await _submit(a["posting_key"], raise_window=not msgs))
                active = pauses(ctx)               # that one may have taken it to limits.company_max
            except Gone:
                continue
            except Exception as e:  # noqa: BLE001 - one failure must not lose the others' results
                log.error("approve-all: %s failed: %s: %s", a["posting_key"], type(e).__name__, e, exc_info=e)
                msgs.append(f"{a['posting_key']}: not submitted ({type(e).__name__})")
        note = (f" Left for you (company paused): {', '.join(sorted(set(held)))}." if held else "")
        return _back(READY, f"{len(msgs)} processed: " + " | ".join(msgs) + note)

    @app.post("/app/{app_id}/reject")
    async def reject(app_id: int, csrf: str = Form(""), lane: str = Form(READY)):
        check_csrf(csrf)
        _worked()
        key = _key(app_id)
        async with held():
            actions.reject(ctx, _active(key))
        tab, _ = ctx.take_tab(key)
        if tab is not None:
            await tab.close()
        return _back(lane, "Rejected.")

    @app.post("/app/{app_id}/answers")
    async def answers(request: Request, app_id: int):
        form = await request.form()
        check_csrf(form.get("csrf", ""))
        key = _key(app_id)
        vals: dict[str, str] = {}
        for k in form.keys():
            if k.startswith("a__"):
                many = form.getlist(k)
                vals[k[3:]] = "; ".join(v for v in many if v) if len(many) > 1 else (many[0] or "")
        res = actions.save_answers(ctx.ledger, ctx.answers, key, vals)
        # never submits from here: answering leads to the real form, approval happens after checking it
        msg = await _after_answers(key, res, show=form.get("then") in ("show", "submit"))
        return _back(_lane_of(key), msg, app_id)

    @app.post("/app/{app_id}/from-form")
    async def from_form(app_id: int, csrf: str = Form("")):
        """The user answered the questions in the form itself: read them back from the tab."""
        check_csrf(csrf)
        key = _key(app_id)
        from ..browser.submit import read_tab_answers
        async with held():
            got = await read_tab_answers(ctx, key)
        if got is None:
            return _back(NEEDS_INPUT, "That form is not open. Click Open form, answer the questions there, "
                                      "then click “I answered in the form” again.", app_id)
        vals, attached = got
        if not vals and not attached:
            return _back(NEEDS_INPUT, "None of the questions listed here are answered in the form yet.", app_id)
        res = actions.save_answers(ctx.ledger, ctx.answers, key, vals, attached=attached)
        res["added"] = {k: v for k, v in res["added"].items() if k != key}   # already in this tab
        msg = await _after_answers(key, res, show=False)
        return _back(_lane_of(key), f"Read {len(vals) + len(attached)} answer(s) from the form. " + msg, app_id)

    @app.post("/app/{app_id}/open")
    async def open_form(app_id: int, csrf: str = Form(""), lane: str = Form(STUCK)):
        """Bring the tab to the front, or reopen + replay the plan for the user to finish."""
        check_csrf(csrf)
        return _back(lane if lane in LANES else STUCK, await _show(_key(app_id)), app_id)

    @app.post("/app/{app_id}/continue")
    async def keep_filling(app_id: int, csrf: str = Form(""), lane: str = Form(STUCK)):
        """You signed in, solved the CAPTCHA or got past the page it stopped on: go on from there."""
        check_csrf(csrf)
        key = _key(app_id)
        if ctx.ledger.submit_clicked(key) or not is_walk(key):
            return _back(lane if lane in LANES else STUCK, "Submit was already clicked here: check the open tab.", app_id)
        return _back(lane if lane in LANES else STUCK, await _go_on(key), app_id)

    @app.post("/app/{app_id}/code")
    async def code(app_id: int, csrf: str = Form(""), code: str = Form("")):
        """The security code a board emailed after Submit: type it in the kept tab and submit."""
        check_csrf(csrf)
        key = _key(app_id)
        from ..browser.launch import show_window
        from ..browser.submit import enter_code
        async with held():
            _active(key)
            if ctx.has_live_tab(key):
                await show_window(ctx.open_tabs[key])
            res = await enter_code(ctx, key, code)
        if res["state"] == SUBMITTED:
            sess.submitted += 1
        p = ctx.ledger.get(key)
        lane = STUCK if res["state"] == STUCK else READY
        return _back(lane, f"{p.get('company')} - {p.get('title')}: {res['state']} ({res['detail']})", app_id)

    @app.post("/app/{app_id}/code-from-mail")
    async def code_from_mail(app_id: int, csrf: str = Form("")):
        """Read the code from your mailbox (mail.enabled) instead of typing it."""
        check_csrf(csrf)
        key = _key(app_id)
        from datetime import datetime, timedelta, timezone

        from ..browser.launch import show_window
        from ..browser.submit import enter_code, find_code
        if not ctx.has_live_tab(key):
            return _back(STUCK, "The tab with this form is gone.", app_id)
        clicked = (ctx.ledger.application(key) or {}).get("submit_clicked_at")
        since = (datetime.strptime(clicked, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if clicked
                 else datetime.now(timezone.utc) - timedelta(hours=1))
        async with held():
            got = await find_code(ctx, _active(key), ctx.open_tabs[key], since, timeout_s=60)
            if not got:
                return _back(STUCK, "No code email found (mail off, or nothing arrived yet). Type the code instead.",
                             app_id)
            await show_window(ctx.open_tabs[key])
            res = await enter_code(ctx, key, got)
        if res["state"] == SUBMITTED:
            sess.submitted += 1
        p = ctx.ledger.get(key)
        return _back(STUCK if res["state"] == STUCK else READY,
                     f"{p.get('company')} - {p.get('title')}: {res['state']} ({res['detail']})", app_id)

    @app.post("/app/{app_id}/manual")
    async def manual(app_id: int, csrf: str = Form(""), lane: str = Form(STUCK)):
        """You sent it yourself in the form's tab (e.g. after a code or check there)."""
        check_csrf(csrf)
        _worked()
        from ..browser.submit import mark_manual
        key = _key(app_id)
        async with held():                  # no browser needed: it records, and screenshots an open tab
            await mark_manual(ctx, None, _active(key))
        sess.manual += 1
        return _back(lane if lane in LANES else STUCK, "Recorded as submitted by hand.")

    async def _refill(keys: list[str]) -> tuple[int, int]:
        """(queued again, skipped because Submit was already clicked for them)."""
        clicked = [k for k in keys if ctx.ledger.submit_clicked(k)]
        keys = [k for k in keys if k not in clicked]
        for k in keys:
            tab, _ = ctx.take_tab(k)
            if tab is not None and not tab.is_closed():
                await tab.close()
        from ..browser.workday import clear_accounts
        clear_accounts(ctx, keys)              # a Workday sign-in that stopped gets another try
        return len(ctx.ledger.requeue_keys(keys)), len(clicked)

    @app.post("/app/{app_id}/retry")
    async def retry(app_id: int, csrf: str = Form(""), lane: str = Form(STUCK)):
        """Fill this one again from scratch, now (after you fixed the cause, or saved answers that
        cover its questions); right after the running batch if one is filling."""
        check_csrf(csrf)
        key = _active(_key(app_id))
        return _back(lane if lane in LANES else STUCK, await fill_again([key]))

    @app.post("/retry-lane/{lane}")
    async def retry_all(lane: str, csrf: str = Form("")):
        check_csrf(csrf)
        if lane not in (STUCK, NEEDS_INPUT):
            raise HTTPException(404)
        return _back(lane, await fill_again([a["posting_key"] for a in ctx.ledger.applications_in_lane(lane)]))

    @app.post("/app/{app_id}/gone")
    async def job_gone(app_id: int, csrf: str = Form(""), lane: str = Form(STUCK)):
        """The job was taken down: skip it here for good and mark it skipped in the job tracker."""
        check_csrf(csrf)
        _worked()
        key = _key(app_id)
        async with held():
            actions.job_removed(ctx, _active(key))
        tab, _ = ctx.take_tab(key)
        if tab is not None:
            await tab.close()
        return _back(lane if lane in LANES else STUCK, "Skipped it: the job was removed.")

    @app.post("/app/{app_id}/giveup")
    async def giveup(app_id: int, csrf: str = Form("")):
        check_csrf(csrf)
        _worked()
        key = _key(app_id)
        async with held():
            actions.give_up(ctx, _active(key))
        tab, _ = ctx.take_tab(key)
        if tab is not None:
            await tab.close()
        return _back(STUCK, "Gave up on it.")

    # ---- Answers: the answer bank -----------------------------------------------------
    KIND_LABELS = {"yes_no": "Yes / No", "choice": "Choice", "number": "Number", "short_text": "Short text",
                   "long_text": "Long text"}

    @app.get("/answers", response_class=HTMLResponse)
    async def answers_view(request: Request, q: str = ""):
        bank = ctx.answers
        items = sorted(bank.items, key=lambda a: (a.added, a.original.lower()), reverse=True)
        return page(request, "answers.html", lane="answers", q=q, items=items, kinds=KIND_LABELS,
                    unreadable=len(bank._unreadable), answers_path=str(ctx.paths.answers))

    def _to_answers(msg: str, q: str = "") -> RedirectResponse:
        from urllib.parse import quote
        return RedirectResponse(f"/answers?msg={quote(msg)}" + (f"&q={quote(q)}" if q else ""), 303)

    def _answer(question: str, kind: str):
        return next((a for a in ctx.answers.items if a.question == question and a.kind == kind), None)

    def _backup_answers() -> None:
        p = ctx.paths.answers
        if p.exists():
            p.with_name("answers.yaml.bak").write_text(p.read_text(encoding="utf-8"), encoding="utf-8")

    @app.post("/answers/save")
    async def answer_save(csrf: str = Form(""), question: str = Form(""), kind: str = Form(""),
                          answer: str = Form(""), q: str = Form("")):
        check_csrf(csrf)
        a = _answer(question, kind)
        if a is None:
            return _to_answers("That answer is gone (deleted, or changed in answers.yaml). Nothing was changed.", q)
        answer = answer.strip()
        if not answer:
            return _to_answers("An answer cannot be empty; use Delete to remove it.", q)
        if answer == a.answer:
            return _to_answers("Nothing changed.", q)
        _backup_answers()
        a.answer = answer
        ctx.answers.save()
        return _to_answers(f"Saved: “{a.original[:80]}” → {answer[:80]}. Used from the next form.", q)

    @app.post("/answers/delete")
    async def answer_delete(csrf: str = Form(""), question: str = Form(""), kind: str = Form(""),
                            q: str = Form("")):
        check_csrf(csrf)
        a = _answer(question, kind)
        if a is None:
            return _to_answers("That answer was already gone.", q)
        _backup_answers()
        ctx.answers.items.remove(a)
        ctx.answers.save()
        return _to_answers(f"Deleted: “{a.original[:80]}”. The question goes to Needs input again "
                           "(the previous file is kept as answers.yaml.bak).", q)

    @app.post("/answers/import-simplify")
    async def answers_import_simplify(csrf: str = Form("")):
        check_csrf(csrf)
        from ..simplify_import import import_from_simplify
        if sess.filling:
            return _to_answers("A batch is filling in the tool's browser; import from Simplify when it is done.")
        async with sess.lock:
            try:
                bs = await sess.browser()
                res = await import_from_simplify(ctx, bs.context)
            except Exception as e:  # noqa: BLE001 - the browser could not start or Simplify is not loaded
                log.exception("import from Simplify failed")
                return _to_answers(f"Could not read Simplify: {type(e).__name__}: {str(e).splitlines()[0][:200]}")
        return _to_answers(res.message())

    # ---- Status: counts, spend, last run, health ---------------------------------------
    @app.get("/status", response_class=HTMLResponse)
    async def status_view(request: Request):
        import json

        from ..pipeline import cost_line, run_breakdown, time_line
        led = ctx.ledger
        last = led.last_run()
        run = None
        if last:
            counts = json.loads(last["counts_json"]) if last.get("counts_json") else {}
            run = {"started": last["started_at"], "ended": last.get("ended_at"), "error": last.get("error"),
                   "lines": [ln.strip() for ln in run_breakdown(counts)],
                   "time": time_line(counts["timing"]) if counts.get("timing") else "",
                   "cost": cost_line(led.run_spend(last))}
        states = sorted(led.counts().items(), key=lambda kv: -kv[1])
        reasons = list(led.reason_counts().items())[:12]
        pending = led.db.execute("SELECT COUNT(*) FROM writeback_queue WHERE done_at IS NULL").fetchone()[0]
        sent = led.db.execute(
            "SELECT COUNT(*) FROM applications a JOIN postings p USING(posting_key) "
            "WHERE p.state IN ('submitted', 'submitted_manual') AND a.submitted_at >= ?",
            (datetime.now(timezone.utc).strftime("%Y-%m-01"),)).fetchone()[0]
        health = getattr(ctx, "last_health", None)
        return page(request, "status.html", lane="status", run=run, states=states, reasons=reasons,
                    pending=pending, sent_month=sent, health=health, checking=sess.checking,
                    sched=ctx.profile.schedule, windows=sys.platform == "win32")

    @app.post("/status/health")
    async def status_health(csrf: str = Form("")):
        check_csrf(csrf)
        from urllib.parse import quote

        from ..health import run_health
        if sess.checking:
            return RedirectResponse("/status?msg=" + quote("A check is already running."), 303)
        sess.checking = True
        try:
            # the session's browser is open, so it is not started a second time to probe Simplify
            rep = await asyncio.to_thread(run_health, ctx, False)
        finally:
            sess.checking = False
        remember_health(ctx, rep)
        if rep.ok:
            sess.health_ok = True
        msg = "Everything passed." if rep.ok and not rep.warnings else (
            "Passed, with notes below." if rep.ok else f"Failed: {rep.first_failure()}")
        return RedirectResponse("/status?msg=" + quote(msg), 303)

    # ---- Companies: pause and resume -------------------------------------------------
    @app.get("/companies", response_class=HTMLResponse)
    async def companies_view(request: Request, q: str = ""):
        from ..companies import pauses, until_text
        from ..companies_cmd import company_rows
        active = sorted(pauses(ctx).values(), key=lambda v: v["until"])
        return page(request, "companies.html", lane="companies", q=q, rows=company_rows(ctx),
                    paused=[dict(v, text=until_text(v)) for v in active],
                    days=[7, 14, 30, 60, 90])

    def _to_companies(msg: str, q: str = "") -> RedirectResponse:
        from urllib.parse import quote
        return RedirectResponse(f"/companies?msg={quote(msg)}" + (f"&q={quote(q)}" if q else ""), 303)

    @app.post("/companies/pause")
    async def company_pause(csrf: str = Form(""), name: str = Form(""), days: str = Form("30"),
                            q: str = Form("")):
        check_csrf(csrf)
        from ..companies import pause, until_text
        name = name.strip()
        try:
            n = int(days)
        except ValueError:
            n = 0
        if not name or not 1 <= n <= 365:
            return _to_companies("Pick a company and how many days (1-365).", q)
        entry = pause(ctx, name, n)
        return _to_companies(f"{until_text(entry)}. Its postings are still scored but not filled until then.", q)

    @app.post("/companies/resume")
    async def company_resume(csrf: str = Form(""), name: str = Form(""), q: str = Form("")):
        check_csrf(csrf)
        from ..companies import resume
        done = resume(ctx, name.strip())
        return _to_companies(f"{name}: pause ended; its postings fill from the next batch." if done
                             else f"{name} was not paused.", q)

    # ---- Settings: every setting, editable --------------------------------------------
    @app.get("/settings", response_class=HTMLResponse)
    async def settings_view(request: Request):
        from ..config import read_yaml
        from .settings_page import sections
        given = read_yaml(ctx.paths.profile) or {}
        return page(request, "settings.html", lane="settings", sections=sections(ctx.profile, given),
                    profile_path=str(ctx.paths.profile))

    @app.post("/settings")
    async def settings_save(request: Request):
        from urllib.parse import quote

        from ..config import read_yaml
        from ..setup_wizard import update_profile
        from .settings_page import SettingsError, changes, check, restart_note
        form = await request.form()
        check_csrf(form.get("csrf", ""))
        if sess.filling:
            msg = "Not saved: a batch is filling. Save when it is done (your changes are still on the page)."
            return RedirectResponse(f"/settings?msg={quote(msg)}", 303)
        try:
            partial = changes(ctx.profile, read_yaml(ctx.paths.profile) or {}, form)
            if not partial:
                msg = "Nothing changed."
            else:
                check(ctx.paths, partial)
                backup = update_profile(ctx.paths, partial)
                ctx.reload_profile()
                n = sum(len(v) for v in partial.values())
                msg = (f"Saved {n} setting(s); the next batch uses them. {backup}" + restart_note(partial))
        except SettingsError as e:
            msg = str(e)
        return RedirectResponse(f"/settings?msg={quote(msg)}", 303)

    # ---- Fill next N: another batch in this session's browser --------------------------
    async def _health_ok() -> bool:
        """The full health check, once per session; the browser is already open, so it is not
        probed again. False (with the reason in the batch note) when it failed."""
        from ..health import run_health
        if sess.health_ok:
            return True
        rep = await asyncio.to_thread(run_health, ctx, False)
        remember_health(ctx, rep)
        if not rep.ok:
            sess.batch_note = f"Not filled: the health check failed ({rep.first_failure()})."
            return False
        sess.health_ok = True
        return True

    async def _batch(n: int) -> None:
        from ..browser.fill import fill_many
        from ..pipeline import run as run_pipeline
        loop = asyncio.get_running_loop()
        try:
            async with sess.lock:
                if not await _health_ok():
                    _auto_off("the health check failed (see Status)")
                    return
                bs = await sess.browser()

                def fill_in_this_session(ctx_, keys, stats):
                    asyncio.run_coroutine_threadsafe(fill_many(ctx_, keys, stats, session=bs), loop).result()

                counts = await asyncio.to_thread(run_pipeline, ctx, n, False, fill_in_this_session)
            sess.batch_note = batch_note(counts, n)
            sess.empty_batches = 0 if batch_filled(counts) else sess.empty_batches + 1
            if sess.empty_batches >= EMPTY_BATCHES_MAX:
                sess.batch_note += f" {EMPTY_BATCHES_MAX} batches in a row filled nothing."
            if counts.get("stopped"):              # the budget, Claude or Simplify
                _auto_off(f"the last batch stopped ({str(counts['stopped'])[:120]})")
            elif counts.get("stopped_by_you"):
                _auto_off("you clicked Stop")
            elif not batch_moved(counts):
                _auto_off("nothing was left to fill")
            elif sess.empty_batches >= EMPTY_BATCHES_MAX:
                _auto_off(f"{EMPTY_BATCHES_MAX} batches in a row filled nothing")
        except Exception as e:  # noqa: BLE001 - what is already queued can still be reviewed
            log.exception("the batch failed")
            sess.batch_note = f"The batch stopped early ({type(e).__name__}: {str(e)[:200]})."
            _auto_off(f"the last batch failed ({type(e).__name__})")
        finally:
            _batch_over()

    def queue_typing(added: dict[str, list[dict]]) -> None:
        for k, entries in added.items():
            if entries:
                sess.pending_typing.setdefault(k, []).extend(entries)

    async def _type_pending() -> None:
        """The answers you saved while a batch filled, into the forms that are open now."""
        from ..browser.submit import type_into_tab
        todo, sess.pending_typing = sess.pending_typing, {}
        try:
            async with sess.lock:
                for k, entries in todo.items():
                    if ctx.has_live_tab(k):
                        await type_into_tab(ctx, k, entries)
        except Exception:  # noqa: BLE001 - Approve fills a field still empty, in place
            log.exception("typing saved answers into open forms failed")

    def _batch_over() -> None:
        sess.filling = sess.refilling = False
        ctx.stop_requested = False
        ctx.fill_progress = None
        if sess.pending_typing:                     # answers saved while this batch ran
            sess.bg = asyncio.create_task(_type_pending())
        if sess.refill_queue:                       # Fill again, clicked while this batch ran
            keys, sess.refill_queue = sess.refill_queue, []
            start_refill(keys)

    def _auto_off(reason: str) -> None:
        if sess.keep_going and not getattr(ctx, "stop_requested", False):
            sess.batch_note += " No next batch starts by itself; Fill next looks again."
        sess.auto_armed = False
        sess.auto_blocked = True
        sess.auto_off_reason = reason

    def _worked() -> None:
        sess.worked()

    def _begin() -> None:
        sess.filling = True
        ctx.stop_requested = False
        ctx.fill_progress = None

    def start_batch(n: int) -> None:
        sess.batch_size = n
        _begin()
        sess.batch_note = f"Filling the next {n}..."
        sess.batch_task = asyncio.create_task(_batch(n))

    async def _refill_now(keys: list[str]) -> None:
        """Fill again: these applications, from the start, right now in this session's browser."""
        from ..browser.fill import fill_many
        from ..pipeline import RunStats
        try:
            async with sess.lock:
                if not await _health_ok():
                    return
                await _refill(keys)                     # still on a card (queued meanwhile): back to scored
                ready = [k for k in keys if (r := ctx.ledger.get(k)) is not None and r.state == SCORED]
                if not ready:
                    sess.batch_note = ("Nothing to fill again: they were sent, filled or removed meanwhile, or "
                                       "wait for the next batch (their job pages are read first).")
                    return
                ctx.fill_progress = {"done": 0, "total": len(ready)}
                bs = await sess.browser()
                stats = RunStats()
                await fill_many(ctx, ready, stats, session=bs)
                counts = stats.as_dict()
            sess.batch_note = batch_note(counts).replace("Batch done: filled", "Filled again:", 1)
        except Exception as e:  # noqa: BLE001
            log.exception("fill again failed")
            sess.batch_note = f"Filling again stopped early ({type(e).__name__}: {str(e)[:200]})."
        finally:
            _batch_over()

    def start_refill(keys: list[str]) -> None:
        _begin()
        sess.refilling = True
        sess.batch_note = f"Filling {len(keys)} again..."
        sess.batch_task = asyncio.create_task(_refill_now(keys))

    async def fill_again(keys: list[str]) -> str:
        """Fill these again now, or right after the batch that is filling. Returns the message."""
        clicked = [k for k in keys if ctx.ledger.submit_clicked(k)]
        keys = [k for k in keys if k not in clicked]
        msg = ""
        if keys and sess.filling:
            sess.refill_queue += [k for k in keys if k not in sess.refill_queue]
            msg = (f"{'It' if len(keys) == 1 else f'These {len(keys)}'} will be filled again as soon as the batch "
                   "that is filling now is done (before any next batch).")
        elif keys:
            await _refill(keys)                         # off the queue at once: the card goes away now
            ready = [k for k in keys if (r := ctx.ledger.get(k)) is not None and r.state == SCORED]
            later = len(keys) - len(ready)
            if ready:
                start_refill(ready)
                msg = (f"Filling {'it' if len(ready) == 1 else f'{len(ready)} applications'} again now in the "
                       "tool's browser, with your saved answers. The card comes back when it is done.")
            if later:
                msg += (f" {later} had never been scored: the next batch reads and fills "
                        f"{'it' if later == 1 else 'them'}.")
        if clicked:
            msg += (f" {len(clicked)} not filled again: Submit was already clicked for "
                    f"{'it' if len(keys) + len(clicked) == 1 else 'them'}, so refilling could send it twice. "
                    "Check, then use I submitted it or Submit it again.")
        return msg.strip() or "Nothing to fill again."

    def left_to_review() -> int:
        """Cards that hold up the next batch: Ready and Needs input, and a form open in the tool's
        browser waiting for the one-time code from your email (the code expires; a batch would
        keep the browser busy). Other Stuck cards do not count, nor a Ready card of a paused
        company (Approve all leaves it; it waits for the pause)."""
        from ..companies import paused_in, pauses
        active = pauses(ctx)
        ready = [a for a in ctx.ledger.applications_in_lane(READY)
                 if not (active and paused_in(active, (ctx.ledger.get(a["posting_key"]) or {}).get("company")))]
        def code_wait(key: str) -> bool:
            row = ctx.ledger.get(key)
            return row is not None and str(row.reason or "").startswith("email_code") and ctx.has_live_tab(key)
        codes = [a for a in ctx.ledger.applications_in_lane(STUCK) if code_wait(a["posting_key"])]
        return len(ready) + len(ctx.ledger.applications_in_lane(NEEDS_INPUT)) + len(codes)

    def auto_status() -> str:
        """What starts the next batch, in a few words for the batch row."""
        if sess.filling:
            return ""
        if not sess.keep_going:
            return "Keep going is off: Fill next starts the next batch."
        if sess.auto_blocked:
            return f"Automatic batches are off: {sess.auto_off_reason or 'the last batch stopped'}. Fill next starts them again."
        left = left_to_review()
        if left > ctx.profile.review.prefill_at:
            return f"Next batch: once the {left} card(s) in Ready / Needs input are done."
        if not sess.auto_armed:
            return "Next batch: click Fill next (or approve / reject a card)."
        return "Next batch: starting…"

    def maybe_auto(counts: dict | None = None) -> bool:
        """Start the next batch when the review queue is empty, or down to review.prefill_at
        (Stuck and paused companies' cards do not count)."""
        if not (sess.auto_armed and sess.keep_going and not sess.filling):
            return False
        left = left_to_review()
        if left <= ctx.profile.review.prefill_at:
            start_batch(sess.batch_size)
            sess.batch_note = (f"Review queue empty: filling the next {sess.batch_size}..." if not left else
                               f"{left} left to review: filling the next {sess.batch_size} meanwhile...")
            return True
        return False

    @app.post("/keep-going")
    async def keep_going(csrf: str = Form(""), on: str = Form("")):
        """The Keep going switch: on, the next batch starts by itself once the queue is empty."""
        check_csrf(csrf)
        sess.keep_going = on in ("1", "true", "on")
        if sess.keep_going:
            sess.auto_blocked, sess.auto_off_reason = False, ""   # switched on: working through the queue arms it
        return JSONResponse({"keep_going": sess.keep_going, "stop_after": sess.stop_after})

    @app.post("/stop-after")
    async def stop_after(csrf: str = Form(""), on: str = Form("")):
        """Older form of /keep-going (on = stop after this batch)."""
        check_csrf(csrf)
        sess.stop_after = on in ("1", "true", "on")
        return JSONResponse({"keep_going": sess.keep_going, "stop_after": sess.stop_after})

    @app.post("/stop-batch")
    async def stop_batch(request: Request, csrf: str = Form("")):
        """Stop: the forms already open in the tool's browser finish, no new one starts, and no
        next batch follows. The rest wait for the next Fill next."""
        check_csrf(csrf)
        if not sess.filling:
            msg = "Nothing is filling."
        else:
            ctx.stop_requested = True
            sess.auto_armed = False
            sess.auto_blocked, sess.auto_off_reason = True, "you clicked Stop"
            sess.refill_queue = []
            msg = "Stopping: the forms already open finish, no new ones start."
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"stopping": sess.filling, "note": msg})
        return _back(READY, msg)

    @app.post("/fill-next")
    async def fill_next(csrf: str = Form(""), n: str = Form(""), lane: str = Form(READY)):
        check_csrf(csrf)
        lane = lane if lane in LANES else READY
        if sess.filling:
            return _back(lane, "A batch is already filling.")
        try:
            size = int(n)
        except ValueError:
            size = 0
        if not 1 <= size <= 200:
            return _back(lane, "How many to fill: a number from 1 to 200.")
        start_batch(size)
        sess.auto_armed, sess.auto_blocked, sess.empty_batches, sess.auto_off_reason = True, False, 0, ""
        return _back(lane, f"Filling the next {size} application(s) in the tool's browser. "
                           "This page tells you when they are done."
                           + (" Keep going is on: the next batch starts by itself when you have reviewed these."
                              if sess.keep_going else ""))

    @app.get("/batch")
    async def batch_status(idle: str = ""):
        """Polled by every open page. idle=1 (a page with nothing filling): also the check that
        starts the next batch when the queue was emptied without a page being drawn after it
        (a Fill again ended, another tab)."""
        goal = ctx.profile.review.daily_goal
        if idle:
            maybe_auto()
        return JSONResponse({"filling": sess.filling, "note": sess.batch_note, "today": sent_today(ctx),
                             "auto_status": auto_status(),
                             "short": sess.short_status() if sess.filling else "", "keep_going": sess.keep_going,
                             "goal": goal, "streak": streak(sent_by_day(ctx), goal) if goal else 0,
                             "counts": {ln: len(ctx.ledger.applications_in_lane(ln)) for ln in LANES}})

    # ---- Questions: every open question, once ------------------------------------------
    def question_groups() -> list[dict]:
        """Needs-input questions across all cards, one entry per question (same wording and kind).
        A question whose choices differ between forms is listed per form instead."""
        from ..normalize import normalize_question
        groups: dict[tuple, dict] = {}
        for a in ctx.ledger.applications_in_lane(NEEDS_INPUT):
            p = ctx.ledger.get(a["posting_key"])
            for m in a.get("missing") or []:
                if m.get("kind") in ("file", "checkbox_group") or m.get("no_bank"):
                    continue                     # uploads and repeated sections stay on their card
                opts = tuple(m.get("options") or ())
                q = m.get("question") or normalize_question(m["label"])
                gk = (q, m.get("answer_kind"), opts)
                g = groups.setdefault(gk, {"id": f"g{len(groups)}", "label": m["label"], "kind": m.get("answer_kind"),
                                           "field_kind": m.get("kind"), "options": list(opts), "items": []})
                g["items"].append({"key": a["posting_key"], "field": m["key"], "app_id": a["id"],
                                   "company": p.get("company") if p else a["posting_key"]})
        out = sorted(groups.values(), key=lambda g: (-len(g["items"]), g["label"].lower()))
        for g in out:                            # a pre-filled answer, as on the cards
            first = g["items"][0]
            app_row = ctx.ledger.application(first["key"]) or {}
            m = next((m for m in app_row.get("missing") or [] if m["key"] == first["field"]), None)
            if m is not None:
                s = suggest([m], first["company"] or "", app_row.get("resume_file"))[0]
                g["suggested"], g["from"] = s.get("suggested"), s.get("from")
        return out

    @app.get("/questions", response_class=HTMLResponse)
    async def questions_view(request: Request):
        return page(request, "questions.html", lane="questions", groups=question_groups())

    @app.post("/questions/save")
    async def questions_save(request: Request):
        form = await request.form()
        check_csrf(form.get("csrf", ""))
        groups = {g["id"]: g for g in question_groups()}
        led, answered, moved = ctx.ledger, 0, set()
        added: dict[str, list] = {}
        for gid, g in groups.items():
            val = (form.get(gid) or "").strip()
            if not val:
                continue
            answered += 1
            for it in g["items"]:                # each form that asks it (saving the first teaches the rest)
                if led.get(it["key"]).state != NEEDS_INPUT:
                    continue
                if not any(m["key"] == it["field"] for m in (led.application(it["key"]) or {}).get("missing") or []):
                    continue                     # already filled in from an earlier save in this loop
                res = actions.save_answers(led, ctx.answers, it["key"], {it["field"]: val})
                moved.update(res["ready"])
                for k, v in (res.get("added") or {}).items():
                    added.setdefault(k, []).extend(v)
        if not answered:
            return _back(NEEDS_INPUT, "Nothing to save: no answer was filled in.")
        msg = f"Saved {answered} answer(s). {len(moved)} application(s) moved to Ready."
        live = {k: v for k, v in added.items() if v and ctx.has_live_tab(k)}
        if live and sess.filling:
            queue_typing(live)
            msg += f" They go into {len(live)} open form(s) as soon as this batch is done."
        elif live:
            from ..browser.submit import type_into_tab

            async def type_all():
                try:
                    async with sess.lock:
                        for k, entries in live.items():
                            await type_into_tab(ctx, k, entries)
                except Exception:  # noqa: BLE001 - a form that misses it is refilled on approval
                    log.exception("typing answers into open forms failed")
            sess.bg = asyncio.create_task(type_all())
            msg += f" Typing them into {len(live)} open form(s) in the background."
        from urllib.parse import quote
        return RedirectResponse(f"/questions?msg={quote(msg)}", 303)

    # ---- Overnight fill: the Windows scheduled task, from the Status page ---------------
    @app.post("/status/schedule")
    async def status_schedule(csrf: str = Form(""), action: str = Form("")):
        check_csrf(csrf)
        from urllib.parse import quote

        from ..scheduler_windows import run_schedule
        if action == "overnight":
            from ..setup_wizard import update_profile
            if sess.filling:
                return RedirectResponse("/status?msg=" + quote("A batch is filling: try again when it is done."), 303)
            update_profile(ctx.paths, {"schedule": {"mode": "daily", "times": ["06:30"], "limit": 50}})
            ctx.reload_profile()
            action = "install"
        if action not in ("install", "remove"):
            raise HTTPException(400)
        ok, out = await asyncio.to_thread(run_schedule, action, ctx)
        msg = (out or ("Done." if ok else "That did not work.")).strip()
        return RedirectResponse("/status?msg=" + quote(msg[:400]), 303)

    return app


def sent_today(ctx) -> int:
    """Applications sent since local midnight (in test mode: approved without sending)."""
    from datetime import time as dtime
    start = datetime.combine(datetime.now().date(), dtime.min).astimezone(timezone.utc)
    states = ("would_submit",) if ctx.never_submit else ("submitted", "submitted_manual")
    return ctx.ledger.db.execute(
        f"SELECT COUNT(*) FROM applications a JOIN postings p USING(posting_key) "
        f"WHERE p.state IN ({','.join('?' * len(states))}) AND a.submitted_at >= ?",
        (*states, start.strftime("%Y-%m-%dT%H:%M:%SZ"))).fetchone()[0]


def sent_by_day(ctx, days: int = 120) -> dict:
    """{local date: applications sent that day} for the last `days` days (test mode: approved)."""
    from datetime import timedelta
    states = ("would_submit",) if ctx.never_submit else ("submitted", "submitted_manual")
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = ctx.ledger.db.execute(
        f"SELECT a.submitted_at FROM applications a JOIN postings p USING(posting_key) "
        f"WHERE p.state IN ({','.join('?' * len(states))}) AND a.submitted_at >= ?", (*states, since)).fetchall()
    out: dict = {}
    for (ts,) in rows:
        try:
            d = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone().date()
        except (TypeError, ValueError):
            continue
        out[d] = out.get(d, 0) + 1
    return out


def streak(by_day: dict, goal: int | None, today=None) -> int:
    """Days in a row that reached the goal, up to today (today counts once it is reached;
    until then the streak is the one that ended yesterday)."""
    from datetime import timedelta
    if not goal:
        return 0
    day = today or datetime.now().date()
    if by_day.get(day, 0) < goal:
        day -= timedelta(days=1)
    n = 0
    while by_day.get(day, 0) >= goal:
        n += 1
        day -= timedelta(days=1)
    return n


def batch_filled(counts: dict) -> int:
    return sum(counts.get(k, 0) for k in (READY, NEEDS_INPUT, STUCK))


EMPTY_BATCHES_MAX = 3      # batches in a row that filled nothing before automatic batches stop


def batch_moved(counts: dict) -> bool:
    """The batch got through postings: filled some, found them removed, or scored new ones (none
    passed your cutoff: the next ones may) - worth another one."""
    return bool(batch_filled(counts) or counts.get("closed") or counts.get(SCORED))


def remember_health(ctx, rep) -> None:
    """The latest health check, for the Status page."""
    ctx.last_health = {"at": datetime.now().strftime("%b %d, %H:%M"), "ok": rep.ok,
                       "checks": [{"name": c.name, "ok": c.ok, "warn": c.warn_only, "message": c.message}
                                  for c in rep.checks]}


SKIP_WORDS = {"low_fit": "below your fit cutoff", "role": "outside your roles",
              "us_person_required": "need US citizenship or a clearance",
              "us_person_company": "at US-person-only employers", "no_sponsorship": "no visa sponsorship",
              "no_h1b_record": "employer with no H-1B record", "yoe": "need more years of experience",
              "blocker_other": "other blockers in the description"}


def why_fewer(counts: dict) -> str:
    """Where the postings of a batch went that were not filled, e.g. "5 below your fit cutoff,
    1 removed job"."""
    parts: Counter = Counter()
    parts["below your fit cutoff"] += counts.get("held", 0)
    for reason, n in (counts.get("skipped_by_reason") or {}).items():
        word = SKIP_WORDS.get(reason) or ("could not be read" if reason.startswith("failed_") else
                                          reason.replace("_", " "))
        parts[word] += n
    parts["removed job(s)"] += counts.get("closed", 0)
    parts["over the per-company limit for one batch"] += counts.get("company_run_cap", 0)
    parts["company at its limit"] += counts.get("company_limit", 0)
    parts["waiting on a paused company"] += counts.get("company_paused", 0)
    parts["outside your filters now"] += counts.get("not_targeted", 0)
    return ", ".join(f"{n} {word}" for word, n in parts.most_common() if n)


def batch_note(counts: dict, asked: int | None = None) -> str:
    """One line on what a batch did; with `asked` (the number you typed), why fewer were filled."""
    filled = batch_filled(counts)
    if counts.get("stopped"):
        return f"The batch stopped: {counts['stopped']}"
    why = why_fewer(counts)
    capped = (" Cygnus looked at as many as Settings → Run & company limits → Look further when few pass allows."
              if counts.get("look_capped") else "")
    if not filled and counts.get("closed") and not counts.get("scored"):
        return (f"Nothing filled in this batch: {counts['closed']} job(s) had been removed from the board "
                "and were skipped. The next batch takes the next ones.")
    if not filled:
        if why and counts.get("scored"):
            return f"Nothing filled in this batch: {why}.{capped} Fill next looks at the next ones."
        if counts.get("scored"):
            return (f"Nothing filled in this batch: none of the {counts['scored']} posting(s) scored passed "
                    "your fit cutoff (or your company limits). Fill next looks at the next ones.")
        return "Nothing left to fill: every posting that fits is already filled, sent or skipped."
    parts = [f"{counts.get(READY, 0)} ready", f"{counts.get(NEEDS_INPUT, 0)} need your answers",
             f"{counts.get(STUCK, 0)} stuck"]
    if asked and filled < asked:
        rest = f" The rest: {why}." if why else " No more postings were waiting to be filled."
        head = f"filled {filled} of {asked} ({', '.join(parts)}).{rest}{capped}"
    else:
        gone = f" {counts['closed']} removed job(s) skipped." if counts.get("closed") else ""
        head = f"filled {filled} ({', '.join(parts)}).{gone}"
    if counts.get("stopped_by_you"):
        return f"Stopped: {head} {counts['stopped_by_you']} not started; Fill next takes them."
    return f"Batch done: {head}"


def session_cost(ctx, sess: Session) -> str:
    from ..pipeline import cost_line, duration
    took = (datetime.now(timezone.utc) - datetime.strptime(sess.started_at, "%Y-%m-%dT%H:%M:%SZ")
            .replace(tzinfo=timezone.utc)).total_seconds()
    return f"Review took {duration(took)}. " + cost_line(ctx.ledger.spend_between(sess.started_at), "during review")


def finish_session(ctx, sess: Session) -> None:
    if ctx.writeback is not None:
        n = ctx.writeback.flush()
        log.info("wrote %d status change(s) back to job-monitor", n)
    if sess.submitted or sess.manual:
        ctx.notifier.review_summary(sess.submitted, sess.manual)
    run_id = ctx.ledger.start_run("review")
    ctx.ledger.end_run(run_id, {"submitted": sess.submitted, "submitted_manual": sess.manual})


async def _serve(app, port: int, open_browser: bool) -> None:
    import uvicorn
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", loop="asyncio",
                            **({"log_config": None} if sys.stdout is None else {}))      # no terminal: the Windows app
    server = app.state.server = uvicorn.Server(config)
    url = f"http://127.0.0.1:{port}/"
    print(f"Review queue: {url}  (Ctrl+C to end the session)")
    if open_browser:
        from .appwindow import open_app_window      # its own window, not one more tab
        asyncio.get_running_loop().call_later(1.0, open_app_window, url)
    await server.serve()


def run_and_review(ctx, limit: int | None = None, port: int = 8765, open_browser: bool = True) -> int:
    """`autoapply run --review`: fill in the tool's browser, keep the filled tabs open,
    then serve the review queue in the same session so approval submits those tabs
    as they stand (anything without a live tab is refilled as usual)."""
    from ..browser.fill import fill_many
    from ..pipeline import run as run_pipeline

    sess = Session(ctx)
    sess.health_ok = True                        # `autoapply run` checked it before this
    sess.auto_armed = True                       # you started a batch: the next follows an empty queue
    sess.batch_size = limit or sess.batch_size
    app = create_app(ctx, sess, port)            # sets ctx.keep_tabs

    async def main():
        loop = asyncio.get_running_loop()
        bs = await sess.browser()

        def fill_in_this_session(ctx_, keys, stats):
            # the pipeline runs in a worker thread; the browser lives on this loop
            asyncio.run_coroutine_threadsafe(fill_many(ctx_, keys, stats, session=bs), loop).result()

        try:
            async with sess.watching():          # also while the rest is still being filled
                try:
                    counts = await asyncio.to_thread(run_pipeline, ctx, limit, False, fill_in_this_session)
                    from ..cli import _summary
                    from ..pipeline import time_line
                    print(_summary(counts))
                    sess.batch_note = batch_note(counts, limit)
                    if counts.get("stopped") or not batch_moved(counts):
                        sess.auto_armed, sess.auto_blocked = False, True   # nothing came of it: no automatic next batch
                    if counts.get("timing"):
                        print(time_line(counts["timing"]))
                except Exception as e:  # noqa: BLE001 - what is already queued can still be reviewed
                    log.exception("the run failed")
                    print(f"The run stopped early ({type(e).__name__}: {e}); opening the review queue anyway.")
                    sess.auto_armed, sess.auto_blocked = False, True
                from ..pipeline import cost_line
                last = ctx.ledger.last_run()
                if last:
                    print(cost_line(ctx.ledger.run_spend(last)))
                sess.started_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")   # the review part from here
                kept = len(ctx.live_tabs())
                print(f"{kept} filled form(s) are open in the tool's browser and will be submitted as they stand "
                      "when you approve them" + (" (test mode: nothing is submitted)." if ctx.never_submit else "."))
                await _serve(app, port, open_browser)
        finally:
            await sess.close()

    try:
        asyncio.run(main())
    finally:
        finish_session(ctx, sess)
        print(f"Session over: {sess.submitted} submitted, {sess.manual} recorded as submitted by hand. "
              + session_cost(ctx, sess))
    return 0


def serve(ctx, port: int = 8765, open_browser: bool = True) -> int:
    sess = Session(ctx)
    app = create_app(ctx, sess, port)

    async def main():
        try:
            async with sess.watching():
                await _serve(app, port, open_browser)
        finally:
            await sess.close()

    try:
        asyncio.run(main())
    finally:
        finish_session(ctx, sess)
        print(f"Session over: {sess.submitted} submitted, {sess.manual} recorded as submitted by hand. "
              + session_cost(ctx, sess))
    return 0


__all__ = ["create_app", "serve", "Session", "SUBMITTED_MANUAL", "WOULD_SUBMIT"]
