"""Things that happen at the same time: forms fill while other jobs are still being scored,
and Claude works on a form's questions while Simplify fills it. Neither may change what is
filled, or cost a second request."""
import asyncio
import json
import random
import re
import threading
import time
from pathlib import Path

import pytest

from autoapply.browser.fill import fill_many
from autoapply.config import BrowserCfg
from autoapply.ledger import ENRICHED, FILLING, READY, SCORED
from autoapply.llm import LLMUnavailable
from autoapply.pipeline import Feed, RunStats, fill_candidates, look_further, run, score
import autoapply.pipeline as pl
from tests.conftest import CHROMIUM, default_responder
from tests.test_browser import ASHBY, FORMS, GH, LEVER, bctx, seed, simplify_mock  # noqa: F401

needs_browser = pytest.mark.skipif(not Path(CHROMIUM).exists(), reason="needs Playwright Chromium")


def enriched(ctx, jobs):
    """jobs: [(company, fit score)], newest first. Returns the keys."""
    keys = []
    for i, (company, fit) in enumerate(jobs):
        k = f"greenhouse:c{i}:{1000 + i}"
        ctx.ledger.upsert_discovered(k, {
            "source_name": ctx.profile.sources[0].label, "source_ref": k, "company": company, "ats": "greenhouse",
            "title": f"Engineer {i} fit {fit}", "role": "backend", "posted_at": f"2026-10-{28 - i % 28:02d}"})
        ctx.ledger.save_details(k, "Build Python services", [])
        ctx.ledger.set_state(k, ENRICHED)
        keys.append(k)
    return keys


def fit_from_title(delay=lambda n: 0.0, calls=None):
    def respond(params):
        text = str(params["messages"])
        if calls is not None:
            calls.append(text)
        time.sleep(delay(len(calls or ())))
        return {**default_responder(params), "score": int(re.search(r"fit (\d+)", text).group(1))}
    return respond


@pytest.fixture
def quiet_run(monkeypatch):
    """run() on what is in the ledger: nothing synced or fetched."""
    for name in ("sync", "release_low_fit", "enrich", "retry_stuck"):
        monkeypatch.setattr(pl, name, lambda *a, **k: None)


def filler(led, keys_out, on_key=None):
    """A stand-in for the browser: takes each posting as it comes and fills it."""
    def fill(ctx, feed, stats):
        for k in feed:
            keys_out.append(k)
            led.set_state(k, FILLING)
            if on_key:
                on_key(k)
            led.set_state(k, READY)
            stats[READY] += 1
    return fill


# ---- filling while scoring ------------------------------------------------------------

def test_the_first_form_starts_while_the_rest_is_scored(make_ctx, transport, quiet_run):
    ctx = make_ctx()
    enriched(ctx, [(f"Co {i}", 80) for i in range(24)])
    calls, seen = [], []
    transport.responder = fit_from_title(lambda n: 0.05, calls)
    got = []
    counts = run(ctx, fill_runner=filler(ctx.ledger, got, lambda k: seen.append(len(calls))))
    assert len(got) == 24 == len(set(got))
    assert seen[0] < 24                                  # not all scored when the first was filled
    assert counts["scored"] == 24 and counts["ready"] == 24
    assert {"scoring", "filling", "total"} <= set(counts["timing"])


@pytest.mark.parametrize("trial", range(8))
def test_it_fills_what_scoring_everything_first_would_fill(make_ctx, transport, quiet_run, trial):
    rnd = random.Random(trial)
    limit = None if trial % 2 else 5
    # with a number, later rounds look at more postings, so there each company has one
    jobs = [(f"Co {rnd.randrange(9) if limit is None else i}", rnd.choice([30, 60, 75, 80, 90, 95])) for i in range(30)]
    ctx = make_ctx()
    ctx.profile.limits.per_company_per_run = rnd.choice([1, 1, 2, None])
    ctx.profile.limits.company_max = rnd.choice([None, 2])
    keys = enriched(ctx, jobs)
    led = ctx.ledger
    transport.responder = fit_from_title(lambda n: rnd.random() / 50)
    stats = RunStats()
    score(ctx, stats, limit)
    if limit:
        look_further(ctx, stats, limit)
    want = fill_candidates(ctx, limit)
    assert want
    for k in keys:                                       # the same postings again, unscored
        led.db.execute("UPDATE postings SET state=? WHERE posting_key=?", (ENRICHED, k))
    led.db.execute("DELETE FROM scores")
    got = []
    run(ctx, limit=limit, fill_runner=filler(led, got, lambda k: time.sleep(rnd.random() / 50)))
    assert sorted(got) == sorted(want)


def test_a_company_waits_until_its_best_fit_is_known(make_ctx):
    ctx = make_ctx()
    ctx.profile.limits.per_company_per_run = 1
    a, b, other = enriched(ctx, [("Acme", 70), ("Acme", 90), ("Beta", 80)])
    led = ctx.ledger
    for k, fit in ((a, 70), (other, 80)):
        led.save_score(k, {"score": fit, "blockers": []}, "m", "v", "h")
        led.set_state(k, SCORED)
    feed = Feed(ctx, None)
    feed.offer([led.get(b)])
    assert feed.take() == [other]                        # Acme's second posting may fit better
    led.save_score(b, {"score": 90, "blockers": []}, "m", "v", "h")
    led.set_state(b, SCORED)
    led.set_state(other, FILLING)
    feed.finish(RunStats())
    assert feed.take() == [b] and a not in feed.started


def test_with_a_number_only_what_is_sure_to_be_among_them_starts(make_ctx):
    ctx = make_ctx()
    new, old = enriched(ctx, [("Acme", 80), ("Beta", 80)])
    led = ctx.ledger
    led.save_score(old, {"score": 80, "blockers": []}, "m", "v", "h")
    led.set_state(old, SCORED)
    feed = Feed(ctx, 1)
    feed.offer([led.get(new)])
    assert feed.take() == []                             # the newer one takes the only place if it passes
    feed.finish(RunStats())
    assert feed.take() == [old]


def test_ctrl_c_ends_the_scoring_too(make_ctx, transport, quiet_run):
    ctx = make_ctx()
    enriched(ctx, [(f"Co {i}", 80) for i in range(60)])
    calls = []
    transport.responder = fit_from_title(lambda n: 0.03, calls)

    def fill(ctx_, feed, stats):
        next(iter(feed))
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        run(ctx, fill_runner=fill)
    assert len(calls) < 40
    assert not [t for t in threading.enumerate() if t.name == "scoring"]
    assert len(ctx.ledger.postings_in([ENRICHED])) >= 20  # scored by the next run


def test_a_browser_that_fails_loses_no_score(make_ctx, transport, quiet_run):
    ctx = make_ctx()
    enriched(ctx, [(f"Co {i}", 80) for i in range(12)])
    transport.responder = fit_from_title(lambda n: 0.01)

    def fill(ctx_, feed, stats):
        raise RuntimeError("no browser")
    with pytest.raises(RuntimeError, match="no browser"):
        run(ctx, fill_runner=fill)
    assert len(ctx.ledger.postings_in([SCORED])) == 12


def test_scoring_that_crashes_is_reported_after_the_open_forms_finish(make_ctx, transport, quiet_run, monkeypatch):
    ctx = make_ctx()
    enriched(ctx, [(f"Co {i}", 80) for i in range(12)])
    transport.responder = fit_from_title(lambda n: 0.02)
    real, got = pl.decide, []

    def decide(ctx_, key, *a):
        if key.startswith("greenhouse:c9:"):
            raise OSError("disk full")
        return real(ctx_, key, *a)
    monkeypatch.setattr(pl, "decide", decide)
    with pytest.raises(OSError, match="disk full"):
        run(ctx, fill_runner=filler(ctx.ledger, got))
    assert not ctx.ledger.postings_in([FILLING])


def test_nothing_passes_no_browser_opens(make_ctx, transport, quiet_run):
    ctx = make_ctx()
    enriched(ctx, [("Co", 20), ("Co 2", 10)])
    transport.responder = fit_from_title()

    def fill(*a):
        raise AssertionError("opened the browser for nothing")
    assert run(ctx, fill_runner=fill)["held"] == 2


def test_one_threads_rollback_leaves_the_others_writes(make_ctx):
    led = make_ctx().ledger
    led.upsert_discovered("greenhouse:a:1", {"source_name": "s", "source_ref": "1", "company": "A"})
    inside, wrote = threading.Event(), threading.Event()

    def other():
        inside.wait(5)
        led.set_state("greenhouse:a:1", ENRICHED)
        wrote.set()
    t = threading.Thread(target=other)
    t.start()
    with pytest.raises(ZeroDivisionError):
        with led.tx():
            led.event("greenhouse:a:1", "mine", None)
            inside.set()
            assert not wrote.wait(0.3)                    # it waits for this one to end
            1 / 0
    t.join(5)
    assert led.get("greenhouse:a:1").state == ENRICHED
    assert "mine" not in [e["event"] for e in led.events("greenhouse:a:1")]


def test_five_forms_at_once_by_default():
    assert BrowserCfg().parallel_tabs == 5


# ---- Claude while Simplify fills ------------------------------------------------------

def blanks(params) -> list[dict]:
    return json.loads(params["messages"][0]["content"].split("Blank fields:\n", 1)[1].split("\n\nThese are")[0])


def recorder(log):
    def respond(params):
        log.append(("claude", [x["label"] for x in blanks(params)]))
        return default_responder(params)
    return respond


def slow_simplify(log, js=None):
    inner = simplify_mock()

    async def mock(page):
        await asyncio.sleep(0.8)
        await inner(page)
        if js:
            await page.evaluate(js)
        log.append(("simplify", None))
    return mock


@needs_browser
@pytest.mark.browser
@pytest.mark.parametrize("key", [GH, ASHBY, LEVER])
def test_one_request_and_it_goes_out_before_simplify_is_done(bctx, transport, key):  # noqa: F811
    log = []
    transport.responder = recorder(log)
    bctx.simplify_mock = slow_simplify(log)
    seed(bctx, key)
    asyncio.run(fill_many(bctx, [key], RunStats()))
    assert [what for what, _ in log] == ["claude", "simplify"]
    assert bctx.ledger.application(key)["lane"] in ("ready", "needs_input")


@needs_browser
@pytest.mark.browser
def test_simplifys_answer_stays_and_is_not_asked_about_next_time(bctx, transport):  # noqa: F811
    log = []
    transport.responder = recorder(log)
    bctx.simplify_mock = slow_simplify(log, "() => { document.querySelector('#question_103').value = '7'; }")
    gh2 = "greenhouse:other:2002"
    bctx.form_url_for = lambda k: (FORMS / "greenhouse.html").resolve().as_uri()
    bctx.profile.browser.parallel_tabs = 1
    seed(bctx, GH)
    seed(bctx, gh2, "Other")
    asyncio.run(fill_many(bctx, [GH, gh2], RunStats()))
    for k in (GH, gh2):
        python = next(p for p in bctx.ledger.application(k)["fill_plan"] if "Python" in p["label"])
        assert (python["value"], python["source"]) == ("7", "simplify")
    first, second = [labels for what, labels in log if what == "claude"]
    assert any("Python" in x for x in first) and not any("Python" in x for x in second)


@needs_browser
@pytest.mark.browser
def test_a_question_that_changed_is_asked_again(bctx, transport):  # noqa: F811
    log = []
    transport.responder = recorder(log)
    bctx.simplify_mock = slow_simplify(
        log, "() => { document.querySelector('[for=question_103]').textContent = 'How many years of Python at work?*'; }")
    seed(bctx, GH)
    asyncio.run(fill_many(bctx, [GH], RunStats()))
    assert [what for what, _ in log] == ["claude", "simplify", "claude"]
    assert log[2][1] == ["How many years of Python at work?*"]         # only that one


@needs_browser
@pytest.mark.browser
def test_an_early_request_that_fails_is_made_again(bctx, transport):  # noqa: F811
    log = []
    good = recorder(log)

    def respond(params):
        if not log:
            log.append(("failed", None))
            raise LLMUnavailable("busy")
        return good(params)
    transport.responder = respond
    bctx.simplify_mock = slow_simplify(log)
    seed(bctx, GH)
    stats = RunStats()
    asyncio.run(fill_many(bctx, [GH], stats))
    assert [what for what, _ in log] == ["failed", "simplify", "claude"]
    assert "stopped" not in stats and bctx.ledger.application(GH)["fill_plan"]


@needs_browser
@pytest.mark.browser
def test_a_page_that_never_goes_quiet_does_not_hold_up_the_form(bctx, tmp_path):  # noqa: F811
    import http.server
    from autoapply.browser.fill import open_form
    from autoapply.browser.launch import BrowserSession
    html = (FORMS / "greenhouse.html").read_text(encoding="utf-8").replace(
        "</body>", "<script>setInterval(() => fetch('/ping'), 200);"
        "setTimeout(() => document.querySelector('form').insertAdjacentHTML('beforeend', '<input id=late>'), 900)</script></body>")

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"ok" if self.path == "/ping" else html.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    async def go():
        async with BrowserSession(bctx) as bs:
            page = await bs.new_page()
            t = time.monotonic()
            await open_form(page, f"http://127.0.0.1:{srv.server_port}/", {}, 20, typing=False)
            return time.monotonic() - t, await page.locator("#late").count()
    try:
        took, late = asyncio.run(go())
    finally:
        srv.shutdown()
    assert took < 6 and late == 1                         # not the 8 s limit, but after the form was whole


@needs_browser
@pytest.mark.browser
def test_stop_during_scoring_counts_what_is_left(bctx):  # noqa: F811
    for k, c in ((GH, "Acme"), (ASHBY, "Gamma")):
        seed(bctx, k, c)
    feed = Feed(bctx, None)
    feed._hand_over([GH])
    bctx.stop_requested = True
    threading.Timer(1.0, lambda: (feed._hand_over([ASHBY]), feed.close())).start()
    stats = RunStats()
    asyncio.run(fill_many(bctx, feed, stats))
    assert stats["stopped_by_you"] == 2


@needs_browser
@pytest.mark.browser
def test_nothing_is_asked_when_the_card_says_already_applied(bctx, transport, tmp_path):  # noqa: F811
    from tests.test_browser import APPLIED_CARD_JS
    card = APPLIED_CARD_JS.replace("(when) => {", "(() => { const when = 'Sep 2, 2026';", 1)
    page = tmp_path / "applied.html"
    page.write_text((FORMS / "greenhouse.html").read_text(encoding="utf-8").replace(
        "</body>", f"<script>{card})()</script></body>"), encoding="utf-8")
    bctx.form_url_for = lambda key: page.resolve().as_uri()
    seed(bctx, GH)
    asyncio.run(fill_many(bctx, [GH], RunStats()))
    assert bctx.ledger.get(GH).state == "submitted_manual" and transport.calls == []


def test_the_top_bar_gives_no_total_while_it_still_scores(make_ctx):
    from autoapply.review.server import Session
    ctx = make_ctx()
    s = Session.__new__(Session)
    s.ctx, s.refilling = ctx, False
    ctx.fill_progress = {"done": 2, "total": 3, "more": True}
    assert s.short_status() == "Filling 2…"
    ctx.fill_progress = {"done": 2, "total": 10, "more": False}
    assert s.short_status() == "2 of 10 filled"
