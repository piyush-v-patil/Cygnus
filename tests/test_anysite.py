"""The general form filler (browser/anysite.py) on stand-ins for the kinds of pages it meets:
Oracle (sections, emailed PIN, custom lists, answer buttons), web components with shadow
roots (SmartRecruiters), a form in an iframe behind a sign-in (iCIMS), and a page it has no
entry for."""
import asyncio
from pathlib import Path

import pytest

from autoapply.browser import anysite
from autoapply.browser.fill import fill_many
from autoapply.browser.launch import BrowserSession
from autoapply.browser.submit import enter_code, submit
from autoapply.ledger import ENRICHED, NEEDS_INPUT, READY, SCORED, STUCK, SUBMITTED
from autoapply.pipeline import RunStats

from .conftest import CHROMIUM

FORMS = Path(__file__).parent / "fixtures" / "forms"
ORACLE = "oracle:acme.fa.us2.oraclecloud.com:CX_1/4237"
SMART = "smartrecruiters:Acme:744000158313717"
ICIMS = "icims:careers-acme.icims.com:1234"
WEB = "web:northwind.example:careers/backend"
CONTACT = {"First Name": "Jane", "Last Name": "Doe", "Email": "jane@example.com", "Phone": "5125550100",
           "Country": "United States", "State": "Texas", "Address": "1 Main St", "GitHub": "https://github.com/janedoe"}
pytestmark = [pytest.mark.browser, pytest.mark.skipif(not Path(CHROMIUM).exists(), reason="needs Playwright Chromium")]


def seed(ctx, key, company="Acme"):
    led = ctx.ledger
    led.upsert_discovered(key, {"source_name": ctx.profile.sources[0].label, "source_ref": key, "company": company,
                                "title": "Backend Engineer", "role": "backend", "posted_at": "2026-12-20"})
    led.set_state(key, ENRICHED)
    led.save_details(key, "Build Python backend services at Acme.", [])
    led.save_score(key, {"score": 80, "role_family": "backend", "reasons": ["match"], "blockers": []}, "m", "score-v1", "h")
    led.set_state(key, SCORED)


def earlier_form(ctx):
    """A form filled before, as Simplify filled it: where the contact details come from."""
    key = "greenhouse:old:1"
    seed(ctx, key, "Old Co")
    ctx.ledger.upsert_application(key, fill_plan=[{"key": k, "label": k, "kind": "text", "value": v, "source": "simplify"}
                                                  for k, v in CONTACT.items()])


@pytest.fixture
def actx(make_ctx, tmp_path):
    def _make(page, test_mode=False, bank=None):
        ctx = make_ctx(test_mode=test_mode)
        ctx.browser_overrides = {"headless": True, "extension": False, "user_data_dir": tmp_path / "bp"}
        ctx.form_url_for = lambda key: (FORMS / page.split("?")[0]).resolve().as_uri() + \
            ("?" + page.split("?")[1] if "?" in page else "")

        async def nothing(p):
            return None
        ctx.simplify_mock = nothing
        ctx.keep_tabs = True
        earlier_form(ctx)
        for q, kind, a in bank or []:
            ctx.answers.add(q, kind, a)
        return ctx
    return _make


def go(ctx, key, *after):
    """Fill `key`, then run each `after(ctx, bs, tab)`; returns their results."""
    async def run():
        out = []
        async with BrowserSession(ctx) as bs:
            await fill_many(ctx, [key], RunStats(), session=bs)
            for f in after:
                out.append(await f(ctx, bs, ctx.open_tabs.get(key)))
        return out
    seed(ctx, key)
    return asyncio.run(run())


def values(ctx, key):
    return {e["label"].rstrip(" *"): (e["value"], e["source"]) for e in ctx.ledger.application(key)["fill_plan"]}


async def approve(ctx, bs, tab):
    return await submit(ctx, bs, next(k for k in ctx.open_tabs), raise_window=False)


TERMS = ("I agree with the terms and conditions", "yes_no", "Yes")


def test_oracle_from_the_job_page_to_submit(actx):
    ctx = actx("oracle.html?nopin&review", bank=[TERMS])

    async def sent(ctx, bs, tab):
        return await tab.evaluate("[window.sent, document.querySelector('#hp-1').value]")
    before, res = go(ctx, ORACLE, sent, approve)
    assert before == [False, ""]                    # filled to the end, not sent; the robot trap left alone
    v = values(ctx, ORACLE)
    assert v["Email Address"] == ("jane@example.com", "contact")
    assert v["First Name"][0] == "Jane" and v["Country"][0] == "United States"
    assert v["Upload Resume"] == ("backend.txt", "resume")
    assert v["Address Line 1"][0] == "1 Main St"      # it came up only after the country
    assert next(x for k, x in v.items() if "sponsorship" in k) == ("Yes", "profile")
    assert v["Why do you want to work here?"][1] == "claude"
    assert res["state"] == SUBMITTED, (res, ctx.ledger.application(next(iter(k for k in (ORACLE, SMART, ICIMS, WEB) if ctx.ledger.get(k))))["missing"])


def test_oracle_signature_is_left_to_you(actx):
    ctx = actx("oracle.html?nopin&sign", bank=[TERMS, ("Full Name", "short_text", "Jane Doe")])

    async def state(ctx, bs, tab):
        return await tab.evaluate("[document.querySelector('#fullName-7').value, window.sent, log.includes('terms opened')]")
    got, = go(ctx, ORACLE, state)
    assert ctx.ledger.get(ORACLE).state == NEEDS_INPUT and got == ["", False, False]
    m, = ctx.ledger.application(ORACLE)["missing"]
    assert m["label"].startswith("Full Name") and "signature" in m["reason"]


def by_hand(ctx, key, script, change=None):
    """The review session with a form open: do `script` in the tab, and let the watcher look."""
    from autoapply.review.server import create_app
    seed(ctx, key)

    async def run():
        sess = create_app(ctx, port=1).state.session
        bs = await sess.browser()
        try:
            await fill_many(ctx, [key], RunStats(), session=bs)
            assert ctx.ledger.get(key).state == STUCK, ctx.ledger.application(key)
            before = [await sess.go_on_past_stops() for _ in range(3)]
            await ctx.open_tabs[key].evaluate(script)
            if ctx.user_activity is not None:
                ctx.user_activity.idle_s = 0
            after = []
            for _ in range(4):
                after += await sess.go_on_past_stops()
                await asyncio.sleep(0.3)
            return before, after
        finally:
            await sess.close()
    return asyncio.run(run())


TYPE_CODE = """[...'482913'].forEach((c, i) => document.querySelector('#pin-code-' + (i + 1)).value = c);
               document.querySelector('#verify').click()"""


def test_oracle_code_typed_on_the_site_goes_on_filling(actx):
    ctx = actx("oracle.html", bank=[TERMS])
    before, after = by_hand(ctx, ORACLE, TYPE_CODE)
    assert before == [[], [], []] and after == [ORACLE]
    assert ctx.ledger.get(ORACLE).state == READY, ctx.ledger.application(ORACLE)
    v = values(ctx, ORACLE)
    assert v["Address Line 1"][0] == "1 Main St" and v["Upload Resume"][0] == "backend.txt"


def oracle_mail(code="482913", pod="acme", text=""):
    from .mailfake import message
    return message(f"{pod}.fa.sender@workflow.mail.us2.cloud.oracle.com", "Confirm Your Identity",
                   text or f"Hello,\nUse this one-time pass code to confirm your identity and continue your job application: {code}")


def test_oracle_codes_from_mail_one_form_at_a_time(actx):
    """Two Oracle forms of one company at once: each gets the code that was sent for it."""
    ctx = actx("oracle.html", bank=[TERMS])
    other = ORACLE + "2"
    ctx.profile.mail.enabled, ctx.profile.mail.wait_s = True, 20
    asked, order = [], []

    def fetch(since):
        # a mail for whichever form asked last, and one of another employer's Oracle
        return [oracle_mail("111111", pod="globex")] + ([oracle_mail()] if asked else [])
    ctx.mail_fetch = fetch
    from autoapply.browser import submit as submit_mod
    real = submit_mod.find_code

    async def spy(ctx_, key, *a, **k):
        asked.append(key)
        order.append(("ask", key))
        ctx.used_codes.clear()                       # the fake mails share one Message-ID
        code = await real(ctx_, key, *a, **k)
        order.append(("got", key))
        return code
    submit_mod.find_code = spy
    try:
        seed(ctx, ORACLE)
        seed(ctx, other)

        async def run():
            async with BrowserSession(ctx) as bs:
                await fill_many(ctx, [ORACLE, other], RunStats(), session=bs)
        asyncio.run(run())
    finally:
        submit_mod.find_code = real
    assert [ctx.ledger.get(k).state for k in (ORACLE, other)] == [READY, READY], order
    assert [w for w, _ in order] == ["ask", "got", "ask", "got"]
    assert not any(lock.locked() for lock in ctx.code_turns.values())


def test_oracle_code_typed_on_the_site_while_the_mail_is_awaited(actx):
    ctx = actx("oracle.html", bank=[TERMS])
    ctx.profile.mail.enabled, ctx.profile.mail.wait_s = True, 60
    ctx.mail_fetch = lambda since: []

    async def run():
        async with BrowserSession(ctx) as bs:
            task = asyncio.create_task(fill_many(ctx, [ORACLE], RunStats(), session=bs))
            while not task.done():
                for p in bs.context.pages:
                    if await p.locator("#pin-code-1:visible").count():
                        await p.evaluate(TYPE_CODE)
                        return await asyncio.wait_for(task, 50)
                await asyncio.sleep(0.5)
    seed(ctx, ORACLE)
    asyncio.run(run())
    assert ctx.ledger.get(ORACLE).state == READY, ctx.ledger.application(ORACLE)


def test_oracle_code_typed_on_the_card_goes_on_filling(actx):
    ctx = actx("oracle.html", bank=[TERMS])

    async def wrong(ctx, bs, tab):
        assert ctx.ledger.get(ORACLE).state == STUCK
        assert ctx.ledger.get(ORACLE).reason.startswith("email_code")
        return await enter_code(ctx, ORACLE, "12")

    async def right(ctx, bs, tab):
        return await enter_code(ctx, ORACLE, "482913")
    bad, good = go(ctx, ORACLE, wrong, right)
    assert bad["state"] == STUCK and "6 characters" in bad["detail"]
    assert good["state"] == READY, good
    assert values(ctx, ORACLE)["Email Address"][0] == "jane@example.com"      # the page before the code is kept


def test_a_consent_box_is_yours_and_filling_goes_on_after_it(actx):
    ctx = actx("oracle.html?nopin&extra")

    async def mine(ctx, bs, tab):
        a = ctx.ledger.application(ORACLE)
        assert ctx.ledger.get(ORACLE).state == NEEDS_INPUT
        assert [m["label"] for m in a["missing"]] == ["I agree with the terms and conditions"]
        await tab.evaluate("document.querySelector('#legal-disclaimer-checkbox').click()")
        return await anysite.resume(ctx, tab, ORACLE)
    ready, = go(ctx, ORACLE, mine)
    assert ready is False                            # the question that appeared after an answer is asked, not skipped
    assert [m["label"] for m in ctx.ledger.application(ORACLE)["missing"]] == ["What is your favourite shift? *"]


def test_web_components_with_shadow_roots(actx):
    ctx = actx("shadow.html", bank=[("Favourite language", "choice", "Python")])
    res, = go(ctx, SMART, approve)
    v = values(ctx, SMART)
    assert v["First name"][0] == "Jane" and v["Email"][0] == "jane@example.com"
    assert v["Are you legally authorized to work in the United States?"] == ("Yes", "profile")
    assert v["Favourite language"] == ("Python", "answer_bank")
    assert "backend.txt" in [x[0] for x in v.values()]
    assert res["state"] == SUBMITTED, (res, ctx.ledger.application(next(iter(k for k in (ORACLE, SMART, ICIMS, WEB) if ctx.ledger.get(k))))["missing"])


def test_a_form_in_a_frame_behind_a_sign_in_with_submit_on_every_page(actx):
    ctx = actx("framed.html?login")

    async def signed_in(ctx, bs, tab):
        assert ctx.ledger.get(ICIMS).reason.startswith("login_required")
        await tab.frames[1].locator(".go").click()
        return await anysite.resume(ctx, tab, ICIMS)

    async def answer(ctx, bs, tab):
        await tab.frames[1].get_by_text("No", exact=True).click()
        return await anysite.resume(ctx, tab, ICIMS)
    ok, first, answered, second = go(ctx, ICIMS, signed_in, approve, answer, approve)
    assert ok is True
    assert first["state"] == NEEDS_INPUT and "another" in first["detail"], first     # the page it took was not the last
    assert ctx.ledger.application(ICIMS)["submitted_at"]
    assert answered is True and second["state"] == SUBMITTED, second
    v = values(ctx, ICIMS)
    assert v["State"][0] == "Texas" and v["Do you have a driving licence?"][0] == "No"


def test_a_page_nobody_wrote_an_entry_for(actx):
    ctx = actx("anywhere.html", bank=[("I agree to the privacy policy", "yes_no", "Yes"), ("Notice period", "choice", "None")])

    async def page(ctx, bs, tab):
        return await tab.evaluate("[window.sent, window.file, document.querySelector('[name=hp]').value, "
                                  "document.querySelector('footer input').value, window.declined]")
    state, res = go(ctx, WEB, page, approve)
    assert state == [False, "backend.txt", "", "", True], ctx.ledger.application(WEB)   # the robot trap and newsletter untouched
    v = values(ctx, WEB)
    assert v["Address"] == ("1 Main St", "contact")               # not where the site thinks you are
    assert v["Please leave your GitHub link if you have one:"][0] == "https://github.com/janedoe"
    assert v["Name"] == ("Jane Doe", "contact") and v["Phone"][0] == "5125550100"
    assert v["How many years of Python experience do you have?"][0] == "3"
    assert v["Notice period"][0] == "None" and v["Will you need visa sponsorship in the future?"][0] == "Yes, I will"
    assert res["state"] == SUBMITTED, (res, ctx.ledger.application(next(iter(k for k in (ORACLE, SMART, ICIMS, WEB) if ctx.ledger.get(k))))["missing"])


def test_a_lost_tab_is_filled_again_and_shown_before_it_is_sent(actx):
    ctx = actx("shadow.html", bank=[("Favourite language", "choice", "Python")])

    async def closed(ctx, bs, tab):
        await tab.close()
        return await submit(ctx, bs, SMART, raise_window=False)
    first, second = go(ctx, SMART, closed, approve)
    assert first["state"] == READY and "Check it" in first["detail"]
    assert second["state"] == SUBMITTED


def test_a_button_keeps_its_number_and_a_hidden_one_is_never_clicked(actx):
    """Two readings of a changing page must not give one number to two buttons."""
    from autoapply.browser.fill import Stuck
    ctx = actx("shadow.html")

    async def run():
        async with BrowserSession(ctx) as bs:
            page = await bs.new_page()
            await page.set_content("<main><button id=a onclick='window.hit=1'>Apply now</button></main>")
            old = (await anysite.look(page, {})).apply
            await page.evaluate("a.hidden = true; document.querySelector('main').insertAdjacentHTML('beforeend', "
                                "'<form><input required aria-label=Name><button type=button onclick=\"window.hit=2\">Next</button></form>')")
            new = (await anysite.look(page, {})).next
            with pytest.raises(Stuck):
                await anysite.click(page, old)
            assert await page.evaluate("window.hit") is None
            await anysite.click(page, new)
            assert await page.evaluate("window.hit") == 2
            # a short form that ends in "Apply": that button sends it, so it is Submit, not the way in
            await page.set_content("<h1>Engineer</h1><form><input required aria-label=Email><button type=button>Apply</button></form>")
            lk = await anysite.look(page, {})
            assert lk.final and lk.submit.text == "Apply" and lk.apply is None
    asyncio.run(run())


def test_answers_from_the_card_go_into_the_open_form(actx):
    """Type the answer into the tab, then go on (what Save does for these sites)."""
    from autoapply.browser.submit import type_into_tab
    ctx = actx("oracle.html?nopin", bank=[])

    async def save(ctx, bs, tab):
        m = ctx.ledger.application(ORACLE)["missing"][0]
        assert await type_into_tab(ctx, ORACLE, [{**m, "value": "Yes", "source": "user"}])
        return await anysite.resume(ctx, tab, ORACLE)
    ready, = go(ctx, ORACLE, save)
    assert ready is True and values(ctx, ORACLE)["First Name"][0] == "Jane"
