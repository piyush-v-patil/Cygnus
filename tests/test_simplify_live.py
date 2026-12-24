"""The real Simplify extension, offline: parallel fill, triggerFill, import.

Simplify ships a sample job application inside the extension (assets/tutorial) that it fills
with its demo profile without signing in, so the fill itself runs here for real. Its API
(api.simplify.jobs) is served by the test.

Needs a copy of the extension (not in this repo): SIMPLIFY_EXTENSION=<folder with
manifest.json>, else the tool's own copy in ~/.autoapply/extensions/simplify. Skipped without.
"""
import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest

from autoapply.browser import simplify

from .conftest import CHROMIUM


def _source() -> Path | None:
    for p in (os.environ.get("SIMPLIFY_EXTENSION"), Path.home() / ".autoapply" / "extensions" / "simplify"):
        if p and (Path(p) / "manifest.json").exists() and (Path(p) / simplify.MAIN_SCRIPT).exists():
            return Path(p)
    return None


SRC = _source()
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(not Path(CHROMIUM).exists(), reason="needs Playwright Chromium"),
              pytest.mark.skipif(SRC is None, reason="needs the Simplify extension (set SIMPLIFY_EXTENSION)")]

TUTORIAL = "assets/tutorial/tutorial.html"
VALUES = "() => ['first_name', 'last_name', 'email'].map(i => document.getElementById(i)?.value || '')"
# makes every page look hidden to the extension's scripts (a background tab in a real browser)
HIDE = 'Object.defineProperty(Document.prototype,"visibilityState",{get(){return "hidden"},configurable:true});\n'


def _copy(dst: Path, patched: bool, hidden: bool = False) -> Path:
    shutil.copytree(SRC, dst)
    simplify.patch_hidden_pause(dst, on=False)          # whatever the source was: start from Simplify's own
    if patched:
        assert simplify.patch_hidden_pause(dst) == "patched"
    if hidden:
        cs = dst / "content-scripts" / "content.js"
        cs.write_text(HIDE + cs.read_text(encoding="utf-8"), encoding="utf-8")
    return dst


async def _launch(p, ext: Path, profile: Path):
    ctx = await p.chromium.launch_persistent_context(
        str(profile), headless=True, executable_path=CHROMIUM, no_viewport=True,
        args=[f"--disable-extensions-except={ext}", f"--load-extension={ext}"],
        ignore_default_args=["--disable-extensions"])
    if not ctx.service_workers:
        await ctx.wait_for_event("serviceworker", timeout=15000)
    return ctx


def _url(context, i) -> str:
    ext_id = simplify._worker(context).url.split("/")[2]
    return f"chrome-extension://{ext_id}/{TUTORIAL}?tab={i}"


async def _start(page, within_s=25.0) -> str:
    loop = asyncio.get_running_loop()
    end = loop.time() + within_s
    while True:
        r = await simplify.trigger_fill(page)
        if r == "started" or loop.time() > end:
            return r
        await asyncio.sleep(0.5)


async def _hidden_run(ext: Path, profile: Path, tabs: int = 2):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        ctx = await _launch(p, ext, profile)
        pages = []
        for i in range(tabs):
            pg = await ctx.new_page()
            await pg.goto(_url(ctx, i))
            pages.append(pg)
        hidden = [await pg.evaluate("document.visibilityState") for pg in pages]
        started = await asyncio.gather(*(_start(pg) for pg in pages))
        await asyncio.sleep(12)
        values = [await pg.evaluate(VALUES) for pg in pages]
        await ctx.close()
    return hidden, started, values


def test_background_tabs_fill_only_with_the_patch(tmp_path):
    """The reason for the patch: Simplify stops filling a tab while it is hidden."""
    async def both():
        return await asyncio.gather(
            _hidden_run(_copy(tmp_path / "orig", patched=False, hidden=True), tmp_path / "p1"),
            _hidden_run(_copy(tmp_path / "patched", patched=True, hidden=True), tmp_path / "p2"))
    (h1, s1, v1), (h2, s2, v2) = asyncio.run(both())
    assert h1 == h2 == ["hidden", "hidden"]
    assert s1 == s2 == ["started", "started"]               # the message was taken in both
    assert v1 == [["", "", ""]] * 2                          # Simplify's own: waits for the tab to show
    assert all(v[0] and v[1] and "@" in v[2] for v in v2), v2   # patched: every hidden tab filled


def test_browser_session_fills_three_forms_at_once_by_message(make_ctx, tmp_path, monkeypatch):
    """The tool's own path: the session patches its copy, autofill starts each fill by message,
    three forms fill together without being brought to the front."""
    from autoapply.browser.launch import BrowserSession
    ctx = make_ctx()
    _copy(ctx.paths.extension, patched=False)
    ctx.browser_overrides = {"headless": True, "user_data_dir": tmp_path / "prof"}
    how = []
    real = simplify.trigger_fill

    async def spy(page):
        r = await real(page)
        how.append(r)
        return r
    monkeypatch.setattr(simplify, "trigger_fill", spy)

    async def go():
        async with BrowserSession(ctx) as bs:
            assert ctx.simplify_parallel and simplify.hidden_pause_state(ctx.paths.extension) == "patched"
            pages = []
            for i in range(3):
                pg = await bs.new_page()
                await pg.goto(_url(bs.context, i))
                pages.append(pg)
            t0 = asyncio.get_running_loop().time()
            snaps = await asyncio.gather(*(simplify.autofill(pg, {}, timeout_s=40) for pg in pages))
            took = asyncio.get_running_loop().time() - t0
            return snaps, [await pg.evaluate(VALUES) for pg in pages], took
    snaps, values, took = asyncio.run(go())
    assert all(v[0] and v[1] and "@" in v[2] for v in values), values
    assert how.count("started") == 3                          # started by message, not by the button
    assert all(snaps)
    print(f"three forms filled together in {took:.1f}s")


def test_import_reads_simplify_saved_answers_and_profile(make_ctx, tmp_path):
    from autoapply.browser.launch import BrowserSession
    from autoapply.simplify_import import import_from_simplify
    ctx = make_ctx()
    ctx.profile.visa.status = "opt_stem_opt"
    ctx.profile.visa.needs_sponsorship_future = True
    _copy(ctx.paths.extension, patched=False)
    ctx.browser_overrides = {"headless": True, "user_data_dir": tmp_path / "prof"}
    pages = {None: {"items": [{"id": "1", "question_title": "Why do you want to work here?",
                               "question_type": "textarea", "answer": "The mission."},
                              {"id": "2", "question_title": "Do you require visa sponsorship?",
                               "question_type": "radio", "answer": "Yes", "answer_choices": ["Yes", "No"]}],
                    "next_cursor": "page2"},
             "page2": {"items": [{"id": "3", "question_title": "Preferred first name",
                                  "question_type": "text", "answer": "Jay"}]}}
    seen = []

    async def api(route):
        from urllib.parse import parse_qs, urlparse
        u = urlparse(route.request.url)
        seen.append(u.path + ("?" + u.query if u.query else ""))
        if u.path.startswith("/v3/copilot/answers"):
            cur = (parse_qs(u.query).get("cursor") or [None])[0]
            return await route.fulfill(status=200, content_type="application/json", body=json.dumps(pages[cur]))
        if u.path.startswith("/v2/candidate/me"):
            return await route.fulfill(status=200, content_type="application/json", body=json.dumps(
                {"user_id": "u1", "first_name": "Jane", "last_name": "Doe", "email": "jane@example.com",
                 "work_auth_us": True, "sponsorship": False}))
        return await route.fulfill(status=404, content_type="application/json", body="{}")

    async def go():
        async with BrowserSession(ctx) as bs:
            await bs.context.route("https://api.simplify.jobs/**", api)
            # signed out: Simplify itself says so, and nothing is imported
            out = await import_from_simplify(ctx, bs.context)
            # signed in (its session cookie)
            await bs.context.add_cookies([{"name": "refresh", "value": "test", "domain": ".simplify.jobs",
                                           "path": "/", "secure": True}])
            return out, await import_from_simplify(ctx, bs.context)
    signed_out, res = asyncio.run(go())
    assert signed_out.added == 0 and "Sign in to Simplify" in (signed_out.error or "")
    assert res.error is None and res.added == 2, res.message()
    assert res.plan.protected == 1                            # sponsorship: your profile answers it
    assert any("cursor=page2" in s for s in seen)            # the second page was asked for
    assert ctx.answers.lookup("Why do you want to work here?", "long_text") == "The mission."
    assert ctx.answers.lookup("Preferred first name", "short_text") == "Jay"
    assert res.account == "Jane Doe <jane@example.com>"
    assert res.visa and "do not need visa sponsorship" in res.visa[0]
