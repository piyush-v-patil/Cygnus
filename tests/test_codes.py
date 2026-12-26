"""The popup with codes job sites email you: which mail counts, for whom, and in the page."""
import asyncio
import logging
import socket
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import autoapply.codes as codes
from autoapply.codes import CodeWatch, company_in, job_code, may_have_code
from autoapply.mailbox import Mailbox, now_utc
from autoapply.review.server import create_app

from .conftest import CHROMIUM
from .mailfake import greenhouse_code, inbox, message

ASHBY = "Ashby <no-reply@ashbyhq.com>"


def _code(m):
    return job_code(m) if may_have_code(m) else None


@pytest.mark.parametrize("msg,code,company", [
    (greenhouse_code("ABCD1234", "Acme")(), "ABCD1234", "Acme"),
    (message(ASHBY, "Your verification code", "Your verification code is: 482913"), "482913", "A company on Ashby"),
    (message("Beta Careers <no-reply@beta.example>", "482913 is your verification code",
             "Use it to finish your job application."), "482913", "Beta"),
    (message("Workday <acme@myworkday.com>", "Verify your account", "Your verification code: 7H2K9Q"), "7H2K9Q", "Acme"),
])
def test_codes_about_applications(msg, code, company):
    assert _code(msg) == code and company_in(msg, [], []) == company


@pytest.mark.parametrize("msg", [
    message("My Bank <alerts@bank.example>", "Your verification code", "Your verification code is: 482913"),
    message("Shop <hi@shop.example>", "Your code for 20% off", "Use code SAVE20NOW at checkout"),
    message(ASHBY, "Thanks for applying to Acme", "We received your application on 2026-12-20."),
    message("Greenhouse <no-reply@us.greenhouse-mail.io>", "Interview", "Bring your access badge. Room 4021."),
])
def test_other_mail_is_left_out(msg):
    assert _code(msg) is None


def test_the_company_is_one_of_yours_when_the_mail_names_it():
    m = message(ASHBY, "Your verification code", "Acme Robotics asked us to verify you. Your verification code is: 482913")
    assert company_in(m, ["Acme", "Acme Robotics", "Beta"], []) == "Acme Robotics"
    nameless = message(ASHBY, "Your verification code", "Your verification code is: 482913")
    assert company_in(nameless, ["Acme", "Beta"], ["Beta"]) == "Beta"        # the one form waiting for a code


def test_each_code_once_not_old_ones_and_never_in_the_log(make_ctx, caplog):
    w = CodeWatch(make_ctx())
    old = message("Greenhouse <no-reply@us.greenhouse-mail.io>", "Security code for your application to Old",
                  "Copy and paste this code: OLDCODE1", when=now_utc() - timedelta(hours=1))
    m = greenhouse_code("ABCD1234")()
    with caplog.at_level(logging.DEBUG):
        assert [c["company"] for c in w.take([old, m])] == ["Acme"]
        assert w.take([m]) == [] and w.version == 1
    assert "Acme sent you a code" in caplog.text and "ABCD1234" not in caplog.text
    w.dismiss(w.codes[0]["id"])
    assert w.current() == [] and w.take([m]) == []                           # dismissed stays dismissed


class FakeImap:
    """Just enough IMAP: uid search / fetch over a dict of messages."""

    def __init__(self, mail):
        self.mail, self.opened = mail, []

    def noop(self):
        pass

    def shutdown(self):
        pass

    def uid(self, cmd, *args):
        if cmd == "search":
            uids = sorted(self.mail)
            if args[1] == "UID":                         # "n:*" names the newest one in any case
                n = int(args[2].split(":")[0])
                uids = [u for u in uids if u >= n] or uids[-1:]
            return "OK", [b" ".join(str(u).encode() for u in uids)]
        uid, what = int(args[0]), args[1]
        assert "PEEK" in what                            # nothing is ever marked read
        if "HEADER" not in what:
            self.opened.append(uid)
        return "OK", [(b"", self.mail[uid].as_bytes())]


def test_only_new_mail_that_may_carry_a_code_is_opened(make_ctx, monkeypatch):
    conn = FakeImap({5: message("Mum <mum@home.example>", "Dinner?", "at 8"), 7: greenhouse_code("ABCD1234")()})
    box = Mailbox("imap.example", "jane@example.com", "x")
    monkeypatch.setattr(box, "_connect", lambda: conn)
    w = CodeWatch(make_ctx())
    assert [c["code"] for c in w.take(w._new_mail(box))] == ["ABCD1234"] and conn.opened == [7]
    assert w._new_mail(box) == [] and conn.opened == [7]                     # nothing new: nothing opened
    conn.mail[9] = greenhouse_code("NEWCODE2", "Beta")()
    assert [c["company"] for c in w.take(w._new_mail(box))] == ["Beta"] and conn.opened == [7, 9]


def test_routes(make_ctx):
    ctx = make_ctx()
    app = create_app(ctx, port=8765)
    sess = app.state.session
    c = TestClient(app, base_url="http://127.0.0.1:8765")
    assert 'id="codes"' not in c.get("/queue").text                          # mail is off: no popup, no polling
    ctx.profile.mail.enabled = True
    assert 'id="codes"' in c.get("/queue").text
    sess.codes.take([greenhouse_code()()])
    got = c.get("/codes?v=0&wait=20").json()                                 # answers at once: there is something new
    assert got["codes"][0]["company"] == "Acme" and got["codes"][0]["code"] == "ABCD1234"
    assert c.post("/codes/dismiss", data={"id": got["codes"][0]["id"]}).status_code == 403
    c.post("/codes/dismiss", data={"id": got["codes"][0]["id"], "csrf": sess.csrf})
    assert c.get("/codes").json()["codes"] == []


@pytest.mark.browser
@pytest.mark.skipif(not Path(CHROMIUM).exists(), reason="needs Playwright Chromium")
def test_the_popup_appears_in_an_open_page(make_ctx, monkeypatch):
    import uvicorn
    from playwright.async_api import async_playwright
    monkeypatch.setattr(codes, "POLL_S", 0.3)
    ctx = make_ctx()
    ctx.profile.mail.enabled = True
    ctx.mail_fetch = inbox()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = create_app(ctx, port=port)
    sess = app.state.session

    async def go():
        srv = app.state.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        task = asyncio.create_task(srv.serve())
        async with async_playwright() as pw, sess.watching():
            b = await pw.chromium.launch(executable_path=CHROMIUM)
            page = await b.new_page(device_scale_factor=2, viewport={"width": 1100, "height": 620})
            await page.goto(f"http://127.0.0.1:{port}/queue")
            sent = greenhouse_code("ABCD1234", "<b>Acme</b>")()
            del sent["Date"]
            sent["Date"] = (now_utc() - timedelta(minutes=3, seconds=5)).strftime("%a, %d %b %Y %H:%M:%S +0000")
            ctx.mail_fetch = None
            sess.codes.take([sent, greenhouse_code("QWER5678", "Beta Labs")()])
            await page.wait_for_selector(".code-pop", timeout=5000)
            pops = await page.locator(".code-pop").all_inner_texts()
            assert "Beta Labs" in pops[0] and "QWER5678" in pops[0] and "just now" in pops[0]
            assert "3 min ago" in pops[1] and await page.locator(".code-pop b b").count() == 0
            await b.contexts[0].grant_permissions(["clipboard-read", "clipboard-write"])
            await page.locator(".code-pop button:has-text(\"Copy code\")").first.click()
            assert await page.evaluate("navigator.clipboard.readText()") == "QWER5678"
            await page.locator(".code-pop button[title=Dismiss]").first.click()
            await page.reload()
            await page.wait_for_selector(".code-pop")
            assert await page.locator(".code-pop").count() == 1              # still dismissed on the next page
            start = asyncio.get_running_loop().time()
            srv.should_exit = True                                           # Ctrl+C with the page open
            await asyncio.wait_for(task, 10)
            assert asyncio.get_running_loop().time() - start < 5
            await b.close()
    asyncio.run(go())


def test_the_popup_on_the_screen_gets_every_change(make_ctx, monkeypatch, tmp_path):
    """The window program itself is tested on Windows (packaging/smoke_popup.py); here a stand-in."""
    import base64
    import sys

    import autoapply.popup as popup
    out = tmp_path / "got"
    fake = tmp_path / "fake"
    fake.write_text(f"#!{sys.executable}\nimport sys\nfor line in sys.stdin:\n"
                    f"    open({str(out)!r}, 'a').write(line)\n    print('x1', flush=True)\n")
    fake.chmod(0o755)
    monkeypatch.setattr(popup, "PROGRAM", [str(fake)])
    gone = []
    p = popup.ScreenPopup(gone.append)
    p.off = False
    code = {"id": "x1", "company": "Acme\tInc", "code": "ABCD1234", "at": "1970-01-01T00:01:00Z"}
    p.show([code])
    p.show([code])                                       # no change: not sent again
    p.show([])
    p.close()
    sent = [base64.b64decode(x).decode() for x in out.read_text().split("\n")[:-1]]
    assert sent == ["x1\tAcme Inc\tABCD1234\t60", ""] and "x1" in gone

    from autoapply.popup_window import Code, ago, colour, read_codes
    assert read_codes(popup.encode([code, {**code, "id": "x2", "company": "Müller"}]).decode()) == [
        Code("x1", "Acme Inc", "ABCD1234", 60), Code("x2", "Müller", "ABCD1234", 60)]
    assert read_codes(popup.encode([]).decode()) == []
    assert (ago(100, 130), ago(100, 230)) == ("just now", "2 min ago") and colour(0x1F6FEB) == 0xEB6F1F


def _oracle(text, pod="acme", frm=None, subject="Confirm Your Identity"):
    return message(frm or f"{pod}.fa.sender@workflow.mail.us2.cloud.oracle.com", subject, text)


ASK = "Use this one-time pass code to confirm your identity for your job application: 482913"


@pytest.mark.parametrize("msg,code", [
    (_oracle(ASK), "482913"),
    (_oracle(ASK, pod="globex"), None),                                          # another employer's Oracle
    (_oracle(ASK, frm="Acme Careers <jobs@acme.example>"), "482913"),            # the employer's own address
    (_oracle(ASK + " at Globex", frm="Careers <jobs@globex.example>"), None),    # names another company of yours
    (_oracle(ASK, frm="Ashby <no-reply@ashbyhq.com>"), None),                    # another job site, does not say whose
    (_oracle("Confirm your identity for your job application: 482913 or 551200"), None),      # which one? not guessed
    (_oracle("Your verification code for your job application is 4829"), None),  # not the length asked for
    (_oracle("Your sign-in code is 482913", frm="Bank <info@bank.example>", subject="Sign-in code"), None),
])
def test_only_a_code_meant_for_this_form_is_typed(msg, code):
    from autoapply.codes import code_for
    assert code_for(msg, "Acme", "oracle", "acme.fa.us2.oraclecloud.com", 6, ["Acme", "Globex"]) == code


def test_waiting_for_mail_can_be_stopped():
    import threading
    import time
    from autoapply.mailbox import Mailbox, now_utc
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()
    t = time.monotonic()
    box = Mailbox("imap.example", "jane@example.com", "x", fetch=lambda since: [], poll_s=5)
    assert box.wait_for(lambda m: None, now_utc(), 30, stop=stop) is None and time.monotonic() - t < 3


def test_a_code_email_is_used_once(make_ctx, monkeypatch):
    """Two Oracle forms of one company: the second must wait for its own email."""
    import asyncio
    from autoapply.browser import submit

    async def six(page):
        return [], 6
    monkeypatch.setattr(submit, "code_fields", six)
    ctx = make_ctx()
    ctx.profile.mail.enabled = True
    ctx.mail_fetch = lambda since: [_oracle(ASK)]
    keys = ["oracle:acme.fa.us2.oraclecloud.com:CX_1/1", "oracle:acme.fa.us2.oraclecloud.com:CX_1/2"]
    for k in keys:
        ctx.ledger.upsert_discovered(k, {"source_name": "s", "source_ref": k, "company": "Acme", "title": "Engineer",
                                         "role": "backend", "posted_at": "2026-12-20"})
    from datetime import timedelta
    from autoapply.mailbox import now_utc
    since = now_utc() - timedelta(seconds=30)
    got = [asyncio.run(submit.find_code(ctx, k, None, since, timeout_s=0.2)) for k in keys]
    assert got == ["482913", None]
