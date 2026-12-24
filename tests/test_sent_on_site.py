"""Submitting in the form's own tab is recorded by itself; approving shows the tab and leaves it open."""
import asyncio
import logging
import socket

import pytest

import autoapply.browser.launch as launch
import autoapply.review.server as server
from autoapply.browser.fill import fill_many
from autoapply.pipeline import RunStats
from autoapply.review.server import create_app

from .test_browser import GH
from .test_submit_confirm import _serve, pytestmark, sctx  # noqa: F401 - shared fixture and marks


async def _send_by_hand(ctx):
    tab = ctx.open_tabs[GH]
    await tab.click("#submit")
    await tab.wait_for_selector(".confirmation__content")
    return tab


@pytest.fixture
def raised(monkeypatch):
    seen = []

    async def show(page):
        seen.append((page, await page.locator("#submit").count()))
    monkeypatch.setattr(launch, "show_window", show)
    return seen


def test_a_submit_on_the_site_is_recorded_without_a_click(sctx, caplog):  # noqa: F811
    ctx = sctx("ok")
    c, sess, app_id = _serve(ctx)
    try:
        assert c.portal.call(sess.record_sent_tabs) == []                    # only filled so far
        assert c.get("/live").json()["waiting"] == [app_id]
        tab = c.portal.call(_send_by_hand, ctx)
        with caplog.at_level(logging.INFO):
            assert c.portal.call(sess.record_sent_tabs) == [GH]
        assert "submitted on the site, recorded" in caplog.text              # the terminal
        assert ctx.ledger.get(GH).state == "submitted_manual" and sess.manual == 1
        assert ctx.ledger.pending_writebacks(ctx.profile.sources[0].label)[-1]["change"]["status"] == "applied"
        assert sess.auto_armed                                               # counts as working through the queue
        st = c.get("/live?since=0").json()
        assert st["waiting"] == [] and len(st["events"]) == 1
        assert c.get("/live?since=1").json()["events"] == []
        assert not tab.is_closed()
        assert c.portal.call(sess.record_sent_tabs) == [] and sess.manual == 1       # once
        c.portal.call(sess.close)
    finally:
        c.__exit__(None, None, None)


def test_a_submit_on_the_site_is_recorded_while_a_batch_fills(sctx):  # noqa: F811
    ctx = sctx("ok")
    c, sess, _ = _serve(ctx)
    try:
        c.portal.call(_send_by_hand, ctx)

        async def during_a_batch():
            sess.filling = True                       # a batch holds the lock until it is done
            async with sess.lock:
                got = await asyncio.wait_for(sess.record_sent_tabs(), 20)
            sess.filling = False
            return got
        assert c.portal.call(during_a_batch) == [GH]
        assert ctx.ledger.get(GH).state == "submitted_manual"
        c.portal.call(sess.close)
    finally:
        c.__exit__(None, None, None)


def test_finishing_a_submit_cygnus_started_counts_as_submitted(sctx):  # noqa: F811
    """Approve ran into the emailed code; you typed it on the site instead of the card."""
    ctx = sctx("code")
    c, sess, app_id = _serve(ctx)
    try:
        c.post(f"/app/{app_id}/approve", data={"csrf": sess.csrf, "lane": "ready"})
        assert ctx.ledger.get(GH).state == "stuck"
        assert c.portal.call(sess.record_sent_tabs) == []                    # asking for a code is not sent

        async def type_code():
            for i, ch in enumerate("ABCD1234"):
                await ctx.open_tabs[GH].fill(f"#security-input-{i}", ch)
            await _send_by_hand(ctx)
        c.portal.call(type_code)
        assert c.portal.call(sess.record_sent_tabs) == [GH]
        assert ctx.ledger.get(GH).state == "submitted" and sess.submitted == 1
        c.portal.call(sess.close)
    finally:
        c.__exit__(None, None, None)


def test_an_address_that_only_looks_like_a_confirmation_is_not_one(sctx):  # noqa: F811
    ctx = sctx("ok")
    c, sess, _ = _serve(ctx)
    try:
        async def odd_url():
            await ctx.open_tabs[GH].evaluate("history.pushState({}, '', '#/success/jobs/1')")
            return ctx.open_tabs[GH].url
        assert "/success/" in c.portal.call(odd_url)
        assert c.portal.call(sess.record_sent_tabs) == [] and ctx.ledger.get(GH).state == "ready"
        c.portal.call(sess.close)
    finally:
        c.__exit__(None, None, None)


def test_approve_shows_the_tab_before_submitting_and_leaves_it_open(sctx, raised):  # noqa: F811
    ctx = sctx("ok")
    c, sess, app_id = _serve(ctx)
    try:
        tab = ctx.open_tabs[GH]
        c.post(f"/app/{app_id}/approve", data={"csrf": sess.csrf, "lane": "ready"})
        assert ctx.ledger.get(GH).state == "submitted"
        assert raised == [(tab, 1)]                                          # in front while still a form

        async def heading():
            return await tab.inner_text("h1")
        assert not tab.is_closed() and "Thank you" in c.portal.call(heading)
        c.portal.call(sess.close)
    finally:
        c.__exit__(None, None, None)


def test_the_open_review_page_updates_by_itself(sctx, monkeypatch):  # noqa: F811
    """The whole thing as `autoapply review` runs it: watcher, server and page together."""
    import uvicorn
    monkeypatch.setattr(server, "WATCH_EVERY_S", 0.3)
    ctx = sctx("ok")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = create_app(ctx, port=port)
    sess = app.state.session

    async def go():
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        task = asyncio.create_task(srv.serve())
        try:
            async with sess.watching():
                bs = await sess.browser()
                await fill_many(ctx, [GH], RunStats(), session=bs)
                review = await bs.new_page()
                await review.goto(f"http://127.0.0.1:{port}/queue")
                sess.auto_blocked = True              # no next batch from here
                assert await review.locator(".card").count() == 1
                await _send_by_hand(ctx)
                await review.wait_for_selector(".empty", timeout=10000)
                assert "submitted on the site, recorded" in await review.inner_text(".flash")
                assert await review.inner_text(".chip-f.c-ready b") == "0"
        finally:
            srv.should_exit = True
            await task
            await sess.close()
    asyncio.run(go())
    assert ctx.ledger.get(GH).state == "submitted_manual"
