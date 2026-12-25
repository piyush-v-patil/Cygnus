"""What keeps a run fast: background tabs drawn at full speed, Claude calls back to back."""
import asyncio
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from autoapply.browser import launch
from autoapply.browser.launch import BrowserSession, drawing, keep_drawing, let_rest
from autoapply.ledger import ENRICHED
from autoapply.llm import LLMUnavailable
from autoapply.pipeline import RunStats, score

from .conftest import CHROMIUM, default_responder

browser = pytest.mark.skipif(not Path(CHROMIUM).exists(), reason="needs Playwright Chromium")


# ------------------------------------------------------------ background tabs --
@pytest.mark.browser
@browser
def test_work_tabs_keep_drawing_until_they_rest(make_ctx, tmp_path):
    ctx = make_ctx()
    ctx.browser_overrides = {"headless": True, "extension": False, "user_data_dir": tmp_path / "bp"}

    async def go():
        async with BrowserSession(ctx) as bs:
            page = await bs.new_page()
            assert page in launch._drawing
            cdp = launch._drawing[page]
            await keep_drawing(page)                    # again: nothing changes
            assert launch._drawing[page] is cdp
            async with drawing(page):
                pass
            assert page in launch._drawing              # it was before, so it still is
            await let_rest(page)
            await let_rest(page)
            assert page not in launch._drawing
            async with drawing(page):
                assert page in launch._drawing
            assert page not in launch._drawing
            await page.close()
            await keep_drawing(page)                    # a closed tab is not an error
            assert page not in launch._drawing
    asyncio.run(go())


@pytest.mark.browser
@browser
@pytest.mark.skipif(not shutil.which("xvfb-run"), reason="needs a virtual display")
def test_background_tab_clicks_are_fast_in_a_visible_browser():
    """Headless Chromium does not slow tabs down, so this one runs a visible one (also run on
    Windows by the workflow)."""
    smoke = Path(__file__).parent.parent / "packaging" / "smoke_tabs.py"
    r = subprocess.run(["xvfb-run", "-a", sys.executable, str(smoke), CHROMIUM],
                       capture_output=True, text=True, timeout=90)
    assert r.returncode == 0 and "ok:" in r.stdout, r.stdout + r.stderr


# ------------------------------------------------------------------- scoring --
def seed(ctx, n):
    keys = [f"greenhouse:co{i}:{1000 + i}" for i in range(n)]
    for i, k in enumerate(keys):
        ctx.ledger.upsert_discovered(k, {"source_name": "s", "source_ref": k, "company": f"Co{i}",
                                         "title": f"Backend Engineer {i}", "role": "backend"})
        ctx.ledger.save_details(k, f"Python services {i}", [])
        ctx.ledger.set_state(k, ENRICHED)
    return keys


def test_one_slow_answer_does_not_hold_up_the_other_calls(make_ctx, transport):
    ctx = make_ctx()
    keys = seed(ctx, 9)
    lock, others = threading.Lock(), []
    all_others = threading.Event()

    def respond(params):
        if "Title: Backend Engineer 0\n" in params["messages"][0]["content"]:
            assert all_others.wait(10), "the other calls waited for the slow one"
        else:
            with lock:
                others.append(1)
                if len(others) == 8:
                    all_others.set()
        return default_responder(params)

    transport.responder = respond
    assert ctx.profile.llm.parallel_calls == 4
    assert score(ctx, RunStats()) == keys                # and still decided in order


def test_never_more_calls_at_once_than_set(make_ctx, transport):
    ctx = make_ctx()
    ctx.profile.llm.parallel_calls = 3
    seed(ctx, 12)
    lock, now, most = threading.Lock(), [0], [0]

    def respond(params):
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.02)
        with lock:
            now[0] -= 1
        return default_responder(params)

    transport.responder = respond
    stats = RunStats()
    score(ctx, stats, 10)
    assert stats["scored"] == 10 and most[0] == 3


def test_no_new_calls_once_claude_is_unavailable(make_ctx, transport):
    ctx = make_ctx()
    ctx.profile.llm.parallel_calls = 2
    seed(ctx, 30)
    calls = []

    def respond(params):
        calls.append(1)
        if len(calls) > 4:
            raise LLMUnavailable("down")
        return default_responder(params)

    transport.responder = respond
    stats = RunStats()
    score(ctx, stats)
    assert stats["stopped"] == "down" and stats["scored"] == 4
    assert len(calls) <= 6                               # at most the ones already on their way
    assert len(ctx.ledger.postings_in([ENRICHED])) == 26 # asked again next run, no error recorded
