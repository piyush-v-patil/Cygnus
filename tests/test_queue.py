"""One colored queue, Focus mode, Questions page, daily goal + streak, look-ahead batches,
overnight fill on the Status page, and the app window."""
import asyncio
import socket
import threading
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from autoapply.ledger import NEEDS_INPUT, READY, STUCK
from autoapply.review import appwindow, server
from autoapply.review.actions import save_answers
from autoapply.review.server import Session, create_app, streak

from .conftest import CHROMIUM
from .test_review import needs_input_app

SALARY = {"key": "id:sal", "label": "Desired salary?", "kind": "text", "answer_kind": "short_text",
          "options": [], "required": True, "reason": "", "question": "desired salary"}


@pytest.fixture
def client(make_ctx):
    ctx = make_ctx(secrets={"GITHUB_TOKEN": "t"})
    app = create_app(ctx, port=8765)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        c.ctx = ctx
        c.csrf = app.state.session.csrf
        c.sess = app.state.session
        yield c


def three_colors(ctx):
    """One card of each kind: a=Ready, b=Needs input, c=Stuck."""
    led = ctx.ledger
    needs_input_app(ctx, "greenhouse:a:1", "Alpha")
    save_answers(led, ctx.answers, "greenhouse:a:1", {"id:q105": "Yes"})
    needs_input_app(ctx, "greenhouse:b:2", "Beta", extra_missing=[SALARY])
    needs_input_app(ctx, "greenhouse:c:3", "Gamma", extra_missing=[SALARY])
    led.upsert_application("greenhouse:c:3", lane=STUCK, stuck_reason="captcha: a CAPTCHA")
    led.set_state("greenhouse:c:3", STUCK, "captcha")
    return {k: led.application(k)["id"] for k in ("greenhouse:a:1", "greenhouse:b:2", "greenhouse:c:3")}


def test_one_queue_colors_each_card_and_puts_ready_first(client):
    ids = three_colors(client.ctx)
    assert client.get("/", follow_redirects=False).headers["location"] == "/queue"
    page = client.get("/queue").text
    pos = [page.index(f'id="app{i}"') for i in ids.values()]
    assert pos == sorted(pos)                                          # green, yellow, blue
    for lane, label in (("ready", "Ready to send"), ("needs_input", "Needs your answer"), ("stuck", "Do it by hand")):
        assert f"st-{lane}" in page and label in page
    assert page.count('<span class="m-') == 3                         # the Queue tab's colored counts
    only = client.get("/queue?only=stuck").text
    assert f'id="app{ids["greenhouse:c:3"]}"' in only and f'id="app{ids["greenhouse:a:1"]}"' not in only
    assert ">↻ Fill all 1 again now</button>" in only


def test_actions_go_back_to_the_page_they_came_from(client):
    ids = three_colors(client.ctx)
    b = ids["greenhouse:b:2"]
    r = client.post(f"/app/{b}/reject", data={"csrf": client.csrf, "lane": "needs_input"},
                    headers={"referer": "http://127.0.0.1:8765/queue?only=needs_input&msg=old"}, follow_redirects=False)
    assert r.headers["location"].startswith("/queue?only=needs_input&msg=Rejected")
    c = ids["greenhouse:c:3"]
    r = client.post(f"/app/{c}/gone", data={"csrf": client.csrf, "lane": "stuck"},
                    headers={"referer": "http://127.0.0.1:8765/focus?skip=1"}, follow_redirects=False)
    assert r.headers["location"].startswith("/focus?skip=1&msg=")
    r = client.post(f"/app/{ids['greenhouse:a:1']}/reject", data={"csrf": client.csrf, "lane": "ready"},
                    headers={"referer": "https://evil.example/queue"}, follow_redirects=False)
    assert r.status_code == 403 or r.headers["location"].startswith("/lane/ready?")


def test_focus_mode_shows_one_card_and_skip_moves_on(client):
    ids = three_colors(client.ctx)
    a, b, c = ids.values()
    page = client.get("/focus").text
    assert page.count('class="card st-') == 1 and f'id="app{a}"' in page
    assert "Card <b>1</b> of <b>3</b>" in page and f'href="/focus?skip={a}"' in page
    assert "card st-ready open focus" in page                          # always open, big buttons
    page = client.get(f"/focus?skip={a}").text
    assert f'id="app{b}"' in page and "1 skipped for now" in page
    page = client.get(f"/focus?skip={a},{b},{c}").text
    assert "Go through them again" in page
    for k in ids:
        client.ctx.ledger.set_state(k, "rejected_by_user", "x") if client.ctx.ledger.get(k).state != STUCK else None
    client.ctx.ledger.set_state("greenhouse:c:3", "rejected_by_user", "x")
    assert "All done" in client.get("/focus").text


def test_questions_page_answers_every_form_at_once(client):
    led = client.ctx.ledger
    for k, co in (("greenhouse:a:1", "Alpha"), ("greenhouse:b:2", "Beta"), ("greenhouse:c:3", "Gamma")):
        needs_input_app(client.ctx, k, co, extra_missing=[SALARY] if co != "Gamma" else [])
    page = client.get("/questions").text
    assert "asked by 3 forms" in page and "asked by 2 forms" in page
    assert '<span class="badge">2</span>' in page                      # 2 distinct questions in the nav
    groups = {g["label"]: g["id"] for g in server_groups(client)}
    r = client.post("/questions/save", data={"csrf": client.csrf, groups["Are you willing to work onsite 5 days a week?*"]: "Yes"},
                    follow_redirects=False)
    assert "1%20answer" in r.headers["location"] and "1%20application" in r.headers["location"]
    assert led.get("greenhouse:c:3").state == READY                    # it only asked that one
    assert led.get("greenhouse:a:1").state == NEEDS_INPUT              # salary still open
    r = client.post("/questions/save", data={"csrf": client.csrf, server_groups(client)[0]["id"]: "150000"})
    assert {led.get(k).state for k in ("greenhouse:a:1", "greenhouse:b:2")} == {READY}
    assert "No open questions" in client.get("/questions").text


def server_groups(client):
    import re
    page = client.get("/questions").text
    return [{"id": m.group(2), "label": m.group(1).strip()}
            for m in re.finditer(r'<label for="(?:g\d+)">([^<]+?) <span class="why">.*?name="(g\d+)"', page, re.S)]


def test_streak_counts_days_that_reached_the_goal():
    today = date(2026, 12, 3)
    d = lambda n: today - timedelta(days=n)  # noqa: E731
    days = {d(1): 10, d(2): 12, d(3): 4, d(4): 20}
    assert streak(days, 10, today) == 2                               # today not reached yet: up to yesterday
    assert streak({**days, today: 10}, 10, today) == 3
    assert streak(days, None, today) == 0 and streak({}, 5, today) == 0


def test_goal_meter_and_streak_in_the_header(client, monkeypatch):
    from autoapply.setup_wizard import update_profile
    update_profile(client.ctx.paths, {"review": {"daily_goal": 5}})
    client.ctx.reload_profile()
    monkeypatch.setattr(server, "sent_today", lambda ctx: 3)
    monkeypatch.setattr(server, "sent_by_day", lambda ctx, days=120: {date.today() - timedelta(days=1): 6,
                                                                       date.today() - timedelta(days=2): 5})
    page = client.get("/queue").text
    assert '<b>3</b><span class="of">/5</span>' in page and "60% of today" in page and "2-day streak" in page
    assert '<span class="streak">🔥 2</span>' in page
    assert client.get("/batch").json()["streak"] == 2


def test_settings_offer_the_goal_and_look_ahead(client):
    page = client.get("/settings").text
    assert "Daily goal" in page and "30 a day" in page and "When 5 or fewer are left" in page


def test_look_ahead_starts_the_next_batch_before_the_queue_is_empty(client, monkeypatch):
    from autoapply import pipeline
    from autoapply.setup_wizard import update_profile
    three_colors(client.ctx)                                          # 2 waiting (Ready + Needs input)
    sess = client.sess
    started = []
    monkeypatch.setattr(pipeline, "run", lambda *a, **k: started.append(1) or {"ready": 1})

    async def no_browser():
        return object()
    monkeypatch.setattr(sess, "browser", no_browser)
    sess.auto_armed = sess.health_ok = True
    client.get("/queue")                                              # prefill_at 0: waits for an empty queue
    time.sleep(0.3)
    assert not started
    update_profile(client.ctx.paths, {"review": {"prefill_at": 2}})
    client.ctx.reload_profile()
    client.get("/queue")
    for _ in range(50):
        if started:
            break
        time.sleep(0.1)
    assert started


def test_overnight_fill_card_on_the_status_page(client, monkeypatch):
    page = client.get("/status").text
    assert "Overnight fill" in page
    calls = []
    import autoapply.scheduler_windows as sw
    monkeypatch.setattr(sw, "run_schedule", lambda action, ctx: calls.append((action, ctx.profile.schedule.times))
                        or (True, "Overnight fill is on"))
    import sys
    monkeypatch.setattr(sys, "platform", "win32")                     # the Windows buttons
    page = client.get("/status").text
    assert "Turn on: every day at 06:30" in page
    r = client.post("/status/schedule", data={"csrf": client.csrf, "action": "overnight"}, follow_redirects=False)
    assert "Overnight%20fill%20is%20on" in r.headers["location"]
    assert calls == [("install", ["06:30"])] and client.ctx.profile.schedule.mode == "daily"


def test_run_schedule_off_windows_says_so(make_ctx, monkeypatch):
    from autoapply.scheduler_windows import run_schedule
    ctx = make_ctx()
    ok, msg = run_schedule("install", ctx)
    assert not ok and "Pick once or twice a day" in msg


def test_away_note_after_an_overnight_run(client):
    led = client.ctx.ledger
    rid = led.db.execute("INSERT INTO runs (started_at, ended_at, kind, counts_json) VALUES (?,?,?,?)",
                         ("2000-01-01T00:00:00Z", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600)),
                          "run", '{"ready": 4, "needs_input": 2}')).lastrowid
    client.sess.started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    assert rid and "While you were away" in client.get("/queue").text and "6 filled" in client.get("/queue").text


def test_manifest_and_icon(client):
    m = client.get("/manifest.webmanifest").json()
    assert m["display"] == "standalone" and m["start_url"] == "/queue"
    assert client.get("/icon.svg").text.startswith("<svg")
    assert 'rel="manifest"' in client.get("/queue").text


def test_app_window_uses_a_chromium_default_else_edge(monkeypatch):
    assert appwindow._exe_from_command('"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" -- "%1"') \
        == "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"
    assert appwindow.is_chromium("ChromeHTML", None) and appwindow.is_chromium("MSEdgeHTM", None)
    assert appwindow.is_chromium("BraveHTML", None) and not appwindow.is_chromium("FirefoxURL-308046B0AF4A39CB", None)
    assert appwindow.is_chromium(None, "C:\\x\\brave.exe")
    assert appwindow.app_command("chrome", "http://127.0.0.1:8765/")[1] == "--app=http://127.0.0.1:8765/"
    opened = []
    monkeypatch.setattr(appwindow, "app_browser", lambda: None)
    monkeypatch.setattr(appwindow.webbrowser, "open", lambda url: opened.append(url))
    assert appwindow.open_app_window("http://x/") == "tab" and opened == ["http://x/"]
    started = []
    monkeypatch.setattr(appwindow, "app_browser", lambda: "/usr/bin/chromium")
    monkeypatch.setattr(appwindow.subprocess, "Popen", lambda cmd, **kw: started.append(cmd))
    assert appwindow.open_app_window("http://x/") == "app" and started[0][1] == "--app=http://x/"


def test_firefox_default_falls_back_to_edge(monkeypatch):
    monkeypatch.setattr(appwindow.sys, "platform", "win32")
    monkeypatch.setattr(appwindow, "_windows_default", lambda: ("FirefoxURL-1", "C:\\ff\\firefox.exe"))
    monkeypatch.setattr(appwindow, "_edge", lambda: "C:\\edge\\msedge.exe")
    assert appwindow.app_browser() == "C:\\edge\\msedge.exe"


# ---- keys, in a real browser ------------------------------------------------------------
def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.browser
@pytest.mark.skipif(not Path(CHROMIUM).exists(), reason="needs Playwright Chromium")
def test_keys_move_between_cards_and_act(make_ctx):
    import uvicorn
    from playwright.sync_api import sync_playwright
    ctx = make_ctx()
    ids = three_colors(ctx)
    port = _free_port()
    app = create_app(ctx, Session(ctx), port=port)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=lambda: asyncio.run(srv.serve()), daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    try:
        with sync_playwright() as p:
            b = p.chromium.launch(executable_path=CHROMIUM, headless=True)
            page = b.new_page()
            page.goto(f"http://127.0.0.1:{port}/queue")
            assert page.title() == "(2) Cygnus"                         # Ready + Needs input waiting
            first = f'#app{ids["greenhouse:a:1"]}'
            assert "focused" in page.get_attribute(first, "class")
            page.keyboard.press("j")
            second = f'#app{ids["greenhouse:b:2"]}'
            assert "focused" in page.get_attribute(second, "class")
            page.keyboard.press("r")                                     # reject the Needs-input one
            page.wait_for_url("**/queue?msg=Rejected*")
            assert ctx.ledger.get("greenhouse:b:2").state == "rejected_by_user"
            third = f'#app{ids["greenhouse:c:3"]}'                     # the card after it has the focus
            assert "focused" in page.get_attribute(third, "class")
            page.on("dialog", lambda d: d.accept())
            page.keyboard.press("x")                                     # job removed (asks first)
            page.wait_for_url("**msg=Skipped*")
            assert ctx.ledger.get("greenhouse:c:3").state == "closed"
            page.keyboard.press("f")
            page.wait_for_url("**/focus")
            assert page.locator(".card").count() == 1
            page.keyboard.press("?")
            assert page.locator("#keyhelp").is_visible()
            b.close()
    finally:
        srv.should_exit = True
        th.join(5)
