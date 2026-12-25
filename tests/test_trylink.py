""""Try this link", Keep filling and the offer to switch more sites on, in the review app."""
import re
import time

import pytest
from fastapi.testclient import TestClient

from autoapply import trylink
from autoapply.ats.base import JobDetails
from autoapply.ledger import CLOSED, DISCOVERED, FILTERED_OUT, NEEDS_INPUT, READY, SCORED, SKIPPED, SUBMITTED_MANUAL
from autoapply.review.server import create_app

from .test_anysite import actx, pytestmark as needs_browser, seed  # noqa: F401 - a fixture

LINK = "https://careers.northwind.example/jobs/backend?utm_source=x#top"
KEY = "web:careers.northwind.example:jobs/backend"


def open_app(ctx):
    app = create_app(ctx, port=8765)
    return TestClient(app, base_url="http://127.0.0.1:8765"), app.state.session


@pytest.mark.parametrize("url", ["https://www.linkedin.com/jobs/view/123", "https://www.indeed.com/viewjob?jk=1",
                                 "javascript:alert(1)", "file:///etc/passwd", "two links https://a.example", ""])
def test_links_that_are_refused(make_ctx, url):
    with pytest.raises(trylink.LinkError):
        trylink.read_link(make_ctx(), url)


def test_a_link_is_known_by_its_job(make_ctx):
    ctx = make_ctx()
    assert trylink.read_link(ctx, LINK) == (KEY, LINK)
    assert trylink.read_link(ctx, "boards.greenhouse.io/acme/jobs/12")[0] == "greenhouse:acme:12"


def test_your_link_goes_past_filters_but_never_past_a_sent_application(make_ctx):
    ctx = make_ctx()
    led = ctx.ledger
    det = JobDetails(description_text="Build things.", title="Engineer", company="Northwind")
    led.upsert_discovered(KEY, {"company": "Northwind", "title": "Engineer"})
    led.set_state(KEY, SKIPPED, "no_sponsorship")
    trylink.take(ctx, KEY, LINK, det)
    assert led.get(KEY).state == SCORED
    led.set_state(KEY, "filling")
    led.upsert_application(KEY, lane=NEEDS_INPUT)
    led.set_state(KEY, NEEDS_INPUT)
    with pytest.raises(trylink.LinkError, match="already in your queue"):
        trylink.take(ctx, KEY, LINK, det)
    led.requeue_keys([KEY])
    assert led.get(KEY).state == SCORED                    # Fill again fills it, it does not wait for a score
    led.set_state(KEY, "filling")
    led.set_state(KEY, SUBMITTED_MANUAL)
    with pytest.raises(trylink.LinkError, match="already applied"):
        trylink.take(ctx, KEY, LINK, det)


def test_a_closed_job_is_not_taken(make_ctx):
    ctx = make_ctx()
    with pytest.raises(trylink.LinkError, match="closed"):
        trylink.take(ctx, KEY, LINK, JobDetails(closed=True))
    assert ctx.ledger.get(KEY) is None


@needs_browser[0]
@needs_browser[1]
def test_try_this_link_from_the_page_to_the_card(actx, monkeypatch):  # noqa: F811
    ctx = actx("anywhere.html", bank=[("Notice period", "choice", "None")])
    monkeypatch.setattr(trylink, "fetch", lambda key: JobDetails())      # its page is only readable in a browser
    client, sess = open_app(ctx)
    sess.health_ok = True
    with client as c:
        assert "Try this link" in c.get("/queue").text
        r = c.post("/try-link", data={"csrf": sess.csrf, "url": LINK}, follow_redirects=False)
        assert r.status_code == 303 and "Filling" in r.headers["location"]
        for _ in range(120):
            if ctx.ledger.get(KEY).state in (READY, NEEDS_INPUT, "stuck") and not sess.filling:
                break
            time.sleep(0.5)
        row = ctx.ledger.get(KEY)
        assert row.state == NEEDS_INPUT, (row.state, row.reason)          # the privacy box is yours to tick
        assert row.get("title") == "Backend Engineer" or "Backend Engineer" in row.get("title")
        assert "Northwind builds Python services" in ctx.ledger.details(KEY)["description_text"]
        page = c.get("/queue").text
        assert "Your earlier forms" in page and "privacy policy" in page
        app_id = ctx.ledger.application(KEY)["id"]
        r = c.post("/try-link", data={"csrf": sess.csrf, "url": LINK}, follow_redirects=False)
        assert "already" in r.headers["location"]
        field = re.search(r'name="(a__[^"]+)"', page).group(1)
        c.post(f"/app/{app_id}/answers", data={"csrf": sess.csrf, field: "Yes", "then": "save"})
        assert ctx.ledger.get(KEY).state == READY, ctx.ledger.application(KEY)


@needs_browser[0]
@needs_browser[1]
def test_keep_filling_after_you_signed_in(actx):  # noqa: F811
    ctx = actx("framed.html?login")
    key = "icims:careers-acme.icims.com:1234"
    seed(ctx, key)
    client, sess = open_app(ctx)
    sess.health_ok = True
    with client as c:
        ctx.ledger.upsert_application(key, lane="stuck", stuck_reason="login_required: sign in")
        ctx.ledger.set_state(key, "filling")
        ctx.ledger.set_state(key, "stuck", "login_required: sign in")
        app_id = ctx.ledger.application(key)["id"]
        assert "Keep filling" not in c.get("/queue").text                # no open tab yet
        c.post(f"/app/{app_id}/open", data={"csrf": sess.csrf, "lane": "stuck"})
        assert "Keep filling" in c.get("/queue").text
        tab = ctx.open_tabs[key]
        c.portal.call(lambda: tab.frames[1].locator(".go").click())
        c.post(f"/app/{app_id}/continue", data={"csrf": sess.csrf, "lane": "stuck"})
        assert ctx.ledger.get(key).state == READY, ctx.ledger.get(key).reason


def test_the_offer_to_switch_more_sites_on(make_ctx):
    ctx = make_ctx()
    for i, ats in enumerate(["oracle", "oracle", "icims", "workday"]):
        k = f"{ats}:x:{i}"
        ctx.ledger.upsert_discovered(k, {"company": "X", "title": "E", "ats": ats})
        ctx.ledger.set_state(k, FILTERED_OUT, "ats_not_allowed")
    client, sess = open_app(ctx)
    with client as c:
        page = c.get("/queue").text
        assert "3 more jobs" in page and "Oracle, iCIMS" in page
        c.post("/sites-offer", data={"csrf": sess.csrf, "yes": "1"})
        assert {"oracle", "icims", "greenhouse"} <= set(ctx.profile.filters.ats_allowed)
        assert "workday" not in ctx.profile.filters.ats_allowed          # that one needs a login: its own switch
        assert "more jobs" not in c.get("/queue").text


def test_the_offer_stays_away_once_declined(make_ctx):
    ctx = make_ctx()
    ctx.ledger.upsert_discovered("oracle:x:1", {"company": "X", "title": "E", "ats": "oracle"})
    ctx.ledger.set_state("oracle:x:1", FILTERED_OUT, "ats_not_allowed")
    client, sess = open_app(ctx)
    with client as c:
        assert "1 more job<" in c.get("/queue").text
        c.post("/sites-offer", data={"csrf": sess.csrf})
        assert "more job" not in c.get("/queue").text
        assert ctx.ledger.get("oracle:x:1").state not in (DISCOVERED, CLOSED)
