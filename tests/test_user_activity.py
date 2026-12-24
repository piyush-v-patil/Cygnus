"""The fill opens no tab and takes no front while the user works in a finished form."""
import asyncio
import time
from pathlib import Path

import pytest

import autoapply.browser.fill as fill
from autoapply.browser.activity import UserActivity
from autoapply.browser.fill import fill_many
from autoapply.browser.launch import BrowserSession
from autoapply.pipeline import RunStats

from .conftest import CHROMIUM
from .test_browser import GH, LEVER, seed
from .test_live_tabs import lctx  # noqa: F401 - shared fixture

needs_browser = pytest.mark.skipif(not Path(CHROMIUM).exists(), reason="needs Playwright Chromium")


def test_the_wait_ends_after_a_pause_and_is_not_filling_time():
    async def go():
        user, track = UserActivity(0.6), {}
        fill._user.set(user)
        fill._turn_track.set(track)
        await fill.let_user_finish()
        assert track == {}                                   # nobody is typing: no wait
        user.last = time.monotonic()
        start = time.monotonic()
        async with fill.my_turn("waiting"):
            pass
        return time.monotonic() - start, track
    took, track = asyncio.run(go())
    assert took >= 0.5 and track["waited"] >= 0.5 and "waiting_since" not in track


def test_what_the_user_started_never_waits():
    async def go():
        assert fill._user.get() is None                      # Open form / Approve run outside fill_many
        await asyncio.wait_for(fill.let_user_finish(), 0.1)
    asyncio.run(go())


@needs_browser
@pytest.mark.browser
def test_only_real_input_in_a_watched_tab_counts(tmp_path, make_ctx):
    ctx = make_ctx()
    ctx.browser_overrides = {"headless": True, "extension": False, "user_data_dir": tmp_path / "bp"}

    async def go():
        async with BrowserSession(ctx) as bs:
            user = UserActivity(5)
            other, page = await bs.new_page(), await bs.new_page()
            for p in (other, page):
                await p.goto("data:text/html,<input id=a>")
            await user.watch(page)
            await other.type("#a", "x")                                      # not watched
            await page.evaluate("document.querySelector('#a').dispatchEvent(new Event('input'))")   # the site's script
            await page.wait_for_timeout(300)
            assert not user.busy()
            assert await page.evaluate("typeof cygnusActive + typeof __cygnusListening") == "undefinedundefined"
            await page.type("#a", "x")
            await page.wait_for_timeout(300)
            assert user.busy()
            user.last = None
            await page.goto("data:text/html,<input id=b>")                   # still watched on the next page
            await page.type("#b", "x")
            await page.wait_for_timeout(300)
            assert user.busy()
    asyncio.run(go())


@needs_browser
@pytest.mark.browser
def test_forms_kept_from_an_earlier_batch_are_watched_too(lctx):  # noqa: F811
    seed(lctx, GH)

    async def go():
        async with BrowserSession(lctx) as bs:
            await fill_many(lctx, [GH], RunStats(), session=bs)
            await fill_many(lctx, [], RunStats(), session=bs)            # the next batch
            assert not lctx.user_activity.busy() and fill._user.get() is None
            await lctx.open_tabs[GH].type("#question_101", "x")
            await asyncio.sleep(0.3)
            assert lctx.user_activity.busy()
    asyncio.run(go())


@needs_browser
@pytest.mark.browser
def test_the_next_form_waits_while_the_user_types_in_a_finished_one(lctx, monkeypatch):  # noqa: F811
    lctx.profile.browser.parallel_tabs = 1
    lctx.profile.browser.wait_while_you_type_s = 1.5
    seed(lctx, GH)
    seed(lctx, LEVER, company="Beta", role="software")
    typed, opened = [], []

    async def type_a_while(page):
        for _ in range(8):                                   # ~3 s of typing, no pause over 0.4 s
            await page.type("#question_101", "x")
            typed.append(time.monotonic())
            await asyncio.sleep(0.4)

    async def go():
        tasks = []
        watch = UserActivity.watch

        async def watch_then_type(self, page):
            await watch(self, page)
            if not tasks:
                tasks.append(asyncio.create_task(type_a_while(page)))
                while not typed:                             # the user is already typing
                    await asyncio.sleep(0.02)
                await page.wait_for_timeout(200)
        monkeypatch.setattr(UserActivity, "watch", watch_then_type)
        async with BrowserSession(lctx) as bs:
            new_page = bs.new_page

            async def spy(*a):
                opened.append(time.monotonic())
                return await new_page(*a)
            bs.new_page = spy
            await fill_many(lctx, [GH, LEVER], RunStats(), session=bs)
            await tasks[0]
    asyncio.run(go())
    assert len(opened) == 2
    assert opened[1] - typed[-1] >= 1.0                      # only after the typing stopped
    assert lctx.ledger.get(LEVER).state in ("ready", "needs_input")
