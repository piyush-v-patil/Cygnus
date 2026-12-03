"""Review app Companies page: pause and resume without the command line."""
import re

import pytest
from fastapi.testclient import TestClient

from autoapply.companies import paused
from autoapply.review.server import create_app

from .test_browser import seed


@pytest.fixture
def cclient(make_ctx):
    ctx = make_ctx()
    app = create_app(ctx, port=8765)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        c.ctx, c.csrf = ctx, app.state.session.csrf
        yield c


def flash(r) -> str:
    m = re.search(r'class="flash">([^<]*)', r.text)
    return m.group(1) if m else ""


def test_lists_waiting_companies_to_pick_from(cclient):
    seed(cclient.ctx, "greenhouse:acme:1", company="Acme")
    seed(cclient.ctx, "greenhouse:acme:2", company="Acme")
    seed(cclient.ctx, "greenhouse:beta:3", company="Beta Labs")
    page = cclient.get("/companies").text
    assert "No company is paused." in page
    assert '<option value="Acme">' in page and '<option value="Beta Labs">' in page     # to pick, not type
    assert re.search(r'Acme</td>\s*<td class="num">2</td>', page)
    assert ">Companies</a>" in page


def test_pause_and_resume_from_the_page(cclient):
    seed(cclient.ctx, "greenhouse:acme:1", company="Capital One Financial")
    r = cclient.post("/companies/pause", data={"csrf": cclient.csrf, "name": "capital one", "days": "14"})
    assert "capital one paused until" in flash(r)
    assert paused(cclient.ctx, "Capital One Financial") is not None
    page = cclient.get("/companies").text
    assert re.search(r"Capital One Financial<span class=\"flag warn\">paused</span>", page)
    r = cclient.post("/companies/resume", data={"csrf": cclient.csrf, "name": "capital one"})
    assert "pause ended" in flash(r)
    assert paused(cclient.ctx, "Capital One Financial") is None
    assert "was not paused" in flash(cclient.post("/companies/resume", data={"csrf": cclient.csrf, "name": "x"}))


def test_pause_checks_its_input_and_csrf(cclient):
    assert "Pick a company" in flash(cclient.post("/companies/pause", data={"csrf": cclient.csrf, "name": " "}))
    assert "Pick a company" in flash(cclient.post("/companies/pause",
                                                  data={"csrf": cclient.csrf, "name": "a", "days": "0"}))
    assert cclient.post("/companies/pause", data={"csrf": "no", "name": "a"}).status_code == 403
    assert cclient.ctx.state_get("paused_companies") in (None, {})
