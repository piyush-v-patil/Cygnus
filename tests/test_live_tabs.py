"""`autoapply run --review`: filled forms stay open and are approved as they stand."""
import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import autoapply.browser.submit as submit_mod
from autoapply.browser.fill import fill_many
from autoapply.browser.launch import BrowserSession
from autoapply.browser.submit import submit
from autoapply.pipeline import RunStats
from autoapply.review.server import create_app

from .conftest import CHROMIUM
from .test_browser import ASHBY, FORMS, GH, LEVER, seed, simplify_mock

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(not Path(CHROMIUM).exists(), reason="needs Playwright Chromium")]

FORM_FOR = {GH: "greenhouse.html", ASHBY: "ashby.html", LEVER: "lever.html"}


@pytest.fixture
def lctx(make_ctx, tmp_path):
    ctx = make_ctx(test_mode=True)
    ctx.browser_overrides = {"headless": True, "extension": False, "user_data_dir": tmp_path / "bp"}
    ctx.form_url_for = lambda key: (FORMS / FORM_FOR[key]).resolve().as_uri()
    ctx.simplify_mock = simplify_mock()
    ctx.keep_tabs = True
    return ctx


def no_replay(monkeypatch):
    calls = []

    async def fake(ctx, bs, app):
        calls.append(app["posting_key"])
        raise AssertionError("refilled although a good tab was open")
    monkeypatch.setattr(submit_mod, "replay", fake)
    return calls


def test_filled_tabs_are_kept_up_to_the_cap(lctx):
    lctx.profile.browser.keep_tabs_max = 1
    lctx.profile.browser.parallel_tabs = 1
    seed(lctx, GH)
    seed(lctx, LEVER, company="Beta", role="software")

    async def go():
        async with BrowserSession(lctx) as bs:
            await fill_many(lctx, [GH, LEVER], RunStats(), session=bs)
            return sorted(lctx.live_tabs())
    assert asyncio.run(go()) == [GH]                      # the second form closed: cap of 1


def test_live_tab_is_submitted_as_it_stands_with_hand_edits(lctx, monkeypatch):
    lctx.answers.add("Are you willing to work onsite 5 days a week?", "yes_no", "Yes")
    seed(lctx, GH)
    no_replay(monkeypatch)

    async def go():
        async with BrowserSession(lctx) as bs:
            await fill_many(lctx, [GH], RunStats(), session=bs)
            assert lctx.ledger.get(GH).state == "ready"
            tab = lctx.open_tabs[GH]
            await tab.fill("#question_101", "https://linkedin.com/in/jane-edited")   # a hand edit
            return await submit(lctx, bs, GH)
    result = asyncio.run(go())
    assert result["state"] == "would_submit", result
    sent = json.loads((Path(lctx.ledger.application(GH)["submission_dir"]) / "fields.json").read_text())
    assert {f["label"]: f["value"] for f in sent}["LinkedIn Profile"] == "https://linkedin.com/in/jane-edited"


def _spy_replay(monkeypatch):
    refilled = []
    real_replay = submit_mod.replay

    async def spy(ctx, bs, app):
        refilled.append(app["posting_key"])
        return await real_replay(ctx, bs, app)
    monkeypatch.setattr(submit_mod, "replay", spy)
    return refilled


def _sent(ctx):
    sent = json.loads((Path(ctx.ledger.application(GH)["submission_dir"]) / "fields.json").read_text())
    return {f["label"]: f["value"] for f in sent}


def test_a_field_emptied_in_the_kept_tab_is_filled_in_place(lctx, monkeypatch):
    """No reload: the plan's value goes back into the field that lost it, and a hand edit
    elsewhere in the form stays."""
    lctx.answers.add("Are you willing to work onsite 5 days a week?", "yes_no", "Yes")
    seed(lctx, GH)
    refilled = _spy_replay(monkeypatch)

    async def go():
        async with BrowserSession(lctx) as bs:
            await fill_many(lctx, [GH], RunStats(), session=bs)
            tab = lctx.open_tabs[GH]
            await tab.fill("#question_101", "https://linkedin.com/in/jane-edited")   # a hand edit
            await tab.fill("#email", "")                                             # lost a value
            return await submit(lctx, bs, GH)
    result = asyncio.run(go())
    assert refilled == [] and result["state"] == "would_submit", result
    sent = _sent(lctx)
    assert sent["LinkedIn Profile"] == "https://linkedin.com/in/jane-edited"
    email = next(e["value"] for e in lctx.ledger.application(GH)["fill_plan"] if e.get("label", "").startswith("Email"))
    assert email and sent["Email*"] == email


def test_a_required_field_nobody_has_an_answer_for_is_left_to_you(lctx, monkeypatch):
    lctx.answers.add("Are you willing to work onsite 5 days a week?", "yes_no", "Yes")
    seed(lctx, GH)
    refilled = _spy_replay(monkeypatch)

    async def go():
        async with BrowserSession(lctx) as bs:
            await fill_many(lctx, [GH], RunStats(), session=bs)
            plan = [e for e in lctx.ledger.application(GH)["fill_plan"] if not e.get("label", "").startswith("Email")]
            lctx.ledger.upsert_application(GH, fill_plan=plan)
            await lctx.open_tabs[GH].fill("#email", "")
            result = await submit(lctx, bs, GH)
            return result, lctx.has_live_tab(GH)
    result, kept = asyncio.run(go())
    assert refilled == [] and kept                       # the form stays open, as you left it
    assert result["state"] == "ready" and "Email" in result["detail"], result


def test_a_too_old_tab_is_refilled(lctx, monkeypatch):
    lctx.answers.add("Are you willing to work onsite 5 days a week?", "yes_no", "Yes")
    seed(lctx, GH)
    refilled = _spy_replay(monkeypatch)

    async def go():
        async with BrowserSession(lctx) as bs:
            await fill_many(lctx, [GH], RunStats(), session=bs)
            lctx.profile.browser.tab_max_age_min = 0
            return await submit(lctx, bs, GH)
    result = asyncio.run(go())
    assert refilled == [GH] and result["state"] == "would_submit", result


def test_review_answers_are_typed_into_the_open_tab(lctx):
    seed(lctx, GH)
    app = create_app(lctx, port=8765)
    sess = app.state.session
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        async def fill():
            bs = await sess.browser()
            await fill_many(lctx, [GH], RunStats(), session=bs)
        c.portal.call(fill)
        assert lctx.ledger.get(GH).state == "needs_input" and lctx.has_live_tab(GH)
        assert "open tab" in c.get("/lane/needs_input").text
        a = lctx.ledger.application(GH)
        key = a["missing"][0]["key"]
        r = c.post(f"/app/{a['id']}/answers", data={"csrf": sess.csrf, f"a__{key}": "Yes", "then": "save"})
        assert "Typed into its open tab." in r.text
        tab = lctx.open_tabs[GH]

        async def shown():
            return await tab.evaluate("""() => document.querySelector('#question_105')
                .closest('.select__container').querySelector('.select__single-value').textContent""")
        assert c.portal.call(shown) == "Yes"
        assert lctx.ledger.get(GH).state == "ready"
        c.portal.call(sess.close)


def test_answers_typed_into_the_form_are_picked_up(lctx):
    seed(lctx, GH)
    app = create_app(lctx, port=8765)
    sess = app.state.session
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        async def fill():
            bs = await sess.browser()
            await fill_many(lctx, [GH], RunStats(), session=bs)
        c.portal.call(fill)
        a = lctx.ledger.application(GH)
        assert lctx.ledger.get(GH).state == "needs_input"
        r = c.post(f"/app/{a['id']}/from-form", data={"csrf": sess.csrf})
        assert "None of the questions" in r.text

        from autoapply.browser.fields import fill_field, enumerate_fields

        async def answer_by_hand():
            tab = lctx.open_tabs[GH]
            f = next(f for f in await enumerate_fields(tab) if f.key == a["missing"][0]["key"])
            await fill_field(tab, f, "Yes")
        c.portal.call(answer_by_hand)
        r = c.post(f"/app/{a['id']}/from-form", data={"csrf": sess.csrf})
        assert "Read 1 answer(s) from the form" in r.text, r.text[:2000]
        assert lctx.ledger.get(GH).state == "ready" and lctx.has_live_tab(GH)
        assert lctx.answers.lookup(a["missing"][0]["label"], "yes_no") == "Yes"     # learned for next time
        r = c.post(f"/app/{a['id']}/approve", data={"csrf": sess.csrf, "lane": "ready"})
        assert "would_submit" in r.text
        c.portal.call(sess.close)


def test_run_review_fills_then_serves_with_tabs_open(lctx, monkeypatch):
    import autoapply.pipeline as pl
    import autoapply.review.server as server

    def fake_run(ctx, limit=None, no_fill=False, fill_runner=None):
        seed(ctx, GH)
        stats = RunStats()
        fill_runner(ctx, [GH], stats)                    # bridges into the session's browser
        return stats.as_dict()

    seen = {}

    async def fake_serve(app, port, open_browser):
        seen["live"] = sorted(lctx.live_tabs())
        seen["state"] = lctx.ledger.get(GH).state

    monkeypatch.setattr(pl, "run", fake_run)
    monkeypatch.setattr(server, "_serve", fake_serve)
    lctx.keep_tabs = False                               # run_and_review must turn it on itself
    assert server.run_and_review(lctx, open_browser=False) == 0
    assert seen == {"live": [GH], "state": "needs_input"}


def test_open_form_reopens_from_the_plan_without_waiting_for_simplify(lctx, monkeypatch):
    """Open form / Save & open on a form whose tab is gone: the saved plan is typed in whole."""
    import autoapply.browser.replay as replay_mod
    lctx.answers.add("Are you willing to work onsite 5 days a week?", "yes_no", "Yes")
    seed(lctx, GH)

    async def go():
        async with BrowserSession(lctx) as bs:
            await fill_many(lctx, [GH], RunStats(), session=bs)
            tab, _ = lctx.take_tab(GH)
            await tab.close()                                  # the tab is gone (new session, cap, age)
            app = lctx.ledger.application(GH)
            assert any(e["source"] == "simplify" for e in app["fill_plan"])
            simplify_runs = []
            real = replay_mod.run_simplify

            async def counting(ctx, page, hints):
                simplify_runs.append(1)
                await real(ctx, page, hints)
            monkeypatch.setattr(replay_mod, "run_simplify", counting)
            page = await replay_mod.replay(lctx, bs, app, quick=True)
            assert simplify_runs == []                         # no Simplify turn
            assert await replay_mod.verify_plan(page, app["fill_plan"], {}) == []
            # a plan the page no longer matches: the usual refill, Simplify and all
            broken = dict(app, fill_plan=app["fill_plan"] + [{"key": "id:gone", "label": "Gone", "kind": "text",
                                                              "value": "x", "source": "simplify"}])
            with pytest.raises(Exception):
                await replay_mod.replay(lctx, bs, broken, quick=True)
            assert simplify_runs == [1]
    asyncio.run(go())


def test_save_types_into_other_open_forms_in_the_background(lctx):
    gh2 = GH.rsplit(":", 1)[0].replace("acme", "beta") + ":999"
    FORM_FOR[gh2] = FORM_FOR[GH]                                # the same form, so the same question
    seed(lctx, GH)
    seed(lctx, gh2, company="Beta")
    app = create_app(lctx, port=8765)
    sess = app.state.session
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        async def fill():
            bs = await sess.browser()
            await fill_many(lctx, [GH, gh2], RunStats(), session=bs)
        c.portal.call(fill)
        a = lctx.ledger.application(GH)
        assert lctx.ledger.get(gh2).state == "needs_input" and lctx.has_live_tab(gh2)
        key = a["missing"][0]["key"]
        r = c.post(f"/app/{a['id']}/answers", data={"csrf": sess.csrf, f"a__{key}": "Yes", "then": "save"})
        assert "Typed into its open tab." in r.text
        assert "Typing it into 1 other open form(s) in the background." in r.text
        assert lctx.ledger.get(gh2).state == "ready"              # saved for it at once

        async def typed():
            await sess.bg
            return await lctx.open_tabs[gh2].evaluate("""() => document.querySelector('#question_105')
                .closest('.select__container').querySelector('.select__single-value').textContent""")
        assert c.portal.call(typed) == "Yes"
        c.portal.call(sess.close)
