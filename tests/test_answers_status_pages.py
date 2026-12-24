"""Review app Answers and Status pages."""
import re

import pytest
from fastapi.testclient import TestClient

from autoapply import health
from autoapply.health import Report
from autoapply.review.server import create_app

from .test_browser import seed


@pytest.fixture
def aclient(make_ctx):
    ctx = make_ctx(secrets={"GITHUB_TOKEN": "t"})
    app = create_app(ctx, port=8765)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        c.ctx, c.csrf, c.sess = ctx, app.state.session.csrf, app.state.session
        yield c


def flash(r) -> str:
    m = re.search(r'class="flash">([^<]*)', r.text)
    return m.group(1) if m else ""


def test_answers_are_listed_edited_and_deleted(aclient):
    bank = aclient.ctx.answers
    bank.add("Are you willing to work onsite 5 days a week?", "yes_no", "Yes")
    bank.add("Desired salary?", "short_text", "$120,000")
    page = aclient.get("/answers").text
    assert "Are you willing to work onsite 5 days a week?" in page and "$120,000" in page
    assert '<input type="radio" name="answer" value="Yes" checked>' in page     # a yes/no answer is picked
    onsite = next(a for a in bank.items if a.kind == "yes_no")
    r = aclient.post("/answers/save", data={"csrf": aclient.csrf, "question": onsite.question,
                                            "kind": "yes_no", "answer": "No"})
    assert flash(r).startswith("Saved:")
    assert "answer: 'No'" in aclient.ctx.paths.answers.read_text() or "answer: No" in aclient.ctx.paths.answers.read_text()
    assert (aclient.ctx.paths.root / "answers.yaml.bak").exists()
    assert bank.lookup("Are you willing to work onsite 5 days a week?", "yes_no") == "No"
    sal = next(a for a in bank.items if a.kind == "short_text")
    assert "cannot be empty" in flash(aclient.post("/answers/save", data={
        "csrf": aclient.csrf, "question": sal.question, "kind": "short_text", "answer": " "}))
    r = aclient.post("/answers/delete", data={"csrf": aclient.csrf, "question": sal.question, "kind": "short_text"})
    assert flash(r).startswith("Deleted:")
    assert "Desired salary" not in aclient.ctx.paths.answers.read_text()
    assert "already gone" in flash(aclient.post("/answers/delete", data={
        "csrf": aclient.csrf, "question": sal.question, "kind": "short_text"}))
    assert aclient.post("/answers/delete", data={"csrf": "x", "question": "q", "kind": "k"}).status_code == 403


def test_answers_page_when_empty(aclient):
    assert "No saved answers yet" in aclient.get("/answers").text


def test_status_page_shows_counts_and_runs_a_health_check(aclient, monkeypatch):
    seed(aclient.ctx, "greenhouse:acme:1", company="Acme")
    page = aclient.get("/status").text
    assert "Not checked in this session yet." in page and "No run yet." in page
    assert re.search(r"<td>scored</td><td class=\"num\">1</td>", page)

    def fake(ctx_, probe_browser=True, review=False):
        assert probe_browser is False
        rep = Report()
        rep.add("profile", True, "ok")
        rep.add("github", False, "token rejected (expired?)")
        return rep
    monkeypatch.setattr(health, "run_health", fake)
    r = aclient.post("/status/health", data={"csrf": aclient.csrf})
    assert flash(r) == "Failed: github: token rejected (expired?)"
    assert ">FAIL</span>" in r.text and ">PASS</span>" in r.text and "token rejected" in r.text
    assert aclient.sess.health_ok is False

    monkeypatch.setattr(health, "run_health", lambda ctx_, probe_browser=True, review=False: Report())
    assert flash(aclient.post("/status/health", data={"csrf": aclient.csrf})) == "Everything passed."
    assert aclient.sess.health_ok is True                   # Fill next will not check again


def test_status_shows_the_last_run(aclient):
    import json
    led = aclient.ctx.ledger
    run_id = led.start_run("run")
    led.end_run(run_id, {"new": 12, "scored": 5, "ready": 3, "timing": {"total": 65.0}})
    page = aclient.get("/status").text
    assert "3 application(s) added to the review queue" in page
    assert "Claude cost" in page
    assert json  # noqa
