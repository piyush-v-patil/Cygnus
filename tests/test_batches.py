"""Review page "Fill next N": another batch in the same session, health checked once."""
import re
import threading
import time

import pytest
from fastapi.testclient import TestClient

from autoapply import health, pipeline
from autoapply.health import Report
from autoapply.review import server
from autoapply.review.server import Session, batch_note, create_app

from .test_review import needs_input_app


@pytest.fixture
def bclient(make_ctx, monkeypatch):
    ctx = make_ctx(secrets={"GITHUB_TOKEN": "t"})
    sess = Session(ctx)
    calls = {"health": 0, "runs": []}
    gate = threading.Event()
    gate.set()

    def fake_health(ctx_, probe_browser=True, review=False):
        calls["health"] += 1
        assert probe_browser is False            # the session's browser is already open
        return Report()

    def fake_run(ctx_, limit=None, no_fill=False, fill_runner=None):
        calls["runs"].append(limit)
        gate.wait(5)
        return {"ready": 2, "needs_input": 1}

    async def no_browser():
        return object()

    monkeypatch.setattr(health, "run_health", fake_health)
    monkeypatch.setattr(pipeline, "run", fake_run)
    monkeypatch.setattr(sess, "browser", no_browser)
    app = create_app(ctx, sess, port=8765)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        c.ctx, c.sess, c.calls, c.gate = ctx, sess, calls, gate
        c.csrf = sess.csrf
        yield c


def wait_done(c, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        b = c.get("/batch").json()
        if not b["filling"]:
            return b
        time.sleep(0.05)
    raise AssertionError("the batch did not finish")


def test_fill_next_runs_batches_with_one_health_check(bclient):
    r = bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "7"}, follow_redirects=False)
    assert r.status_code == 303 and "Filling+the+next+7" in r.headers["location"].replace("%20", "+")
    b = wait_done(bclient)
    assert b["note"] == "Batch done: filled 3 (2 ready, 1 need your answers, 0 stuck)."
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "7"}, follow_redirects=False)
    wait_done(bclient)
    assert bclient.calls["runs"] == [7, 7]
    assert bclient.calls["health"] == 1                       # once per session, not per batch
    bclient.sess.stop_after = True
    page = bclient.get("/lane/ready").text
    assert 'name="n" min="1" max="200" value="7"' in page    # the size is remembered


def test_one_batch_at_a_time_and_browser_actions_wait(bclient):
    needs_input_app(bclient.ctx, "greenhouse:a:1", "Acme")
    app_id = bclient.ctx.ledger.application("greenhouse:a:1")["id"]
    bclient.gate.clear()
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "5"})
    try:
        assert bclient.get("/batch").json()["filling"] is True
        page = bclient.get("/lane/needs_input").text
        assert 'id="batch"' in page and "Fill next</button>" not in page
        r = bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "5"})
        assert "already filling" in r.text
        r = bclient.post(f"/app/{app_id}/open", data={"csrf": bclient.csrf, "lane": "needs_input"},
                         headers={"referer": "http://127.0.0.1:8765/lane/needs_input"})
        assert "still filling" in r.text
    finally:
        bclient.gate.set()
    wait_done(bclient)
    assert len(bclient.calls["runs"]) == 1


def test_fill_next_checks_its_number_and_csrf(bclient):
    assert "a number from 1 to 200" in bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "0"}).text
    assert "a number from 1 to 200" in bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "x"}).text
    assert bclient.post("/fill-next", data={"csrf": "nope", "n": "3"}).status_code == 403
    assert bclient.calls["runs"] == []


def test_a_failed_health_check_fills_nothing(bclient, monkeypatch):
    def failing(ctx_, probe_browser=True, review=False):
        rep = Report()
        rep.add("github", False, "token rejected (expired?)")
        return rep
    monkeypatch.setattr(health, "run_health", failing)
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "3"})
    assert "health check failed (github: token rejected" in wait_done(bclient)["note"]
    assert bclient.calls["runs"] == []


def test_batch_note_wording():
    assert batch_note({"scored": 4}).startswith("Nothing filled in this batch: none of the 4")
    assert batch_note({}).startswith("Nothing left to fill")
    assert batch_note({"stopped": "budget reached"}) == "The batch stopped: budget reached"
    assert server.batch_note({"stuck": 1}) == "Batch done: filled 1 (0 ready, 0 need your answers, 1 stuck)."


def test_answers_are_saved_while_a_batch_fills(bclient):
    needs_input_app(bclient.ctx, "greenhouse:a:1", "Acme")
    app_id = bclient.ctx.ledger.application("greenhouse:a:1")["id"]
    bclient.gate.clear()
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "5"})
    try:
        r = bclient.post(f"/app/{app_id}/answers", data={"csrf": bclient.csrf, "a__id:q105": "Yes", "then": "show"})
        assert "Saved." in r.text and "Open the form when the batch is done." in r.text
    finally:
        bclient.gate.set()
    wait_done(bclient)
    assert bclient.ctx.ledger.get("greenhouse:a:1").state == "ready"


# ---- automatic batches: the next starts when Ready and Needs input are empty --------

def test_opening_the_app_does_not_start_filling(bclient):
    bclient.get("/lane/ready")
    bclient.get("/settings")
    assert bclient.calls["runs"] == [] and bclient.get("/batch").json()["filling"] is False


def test_an_empty_queue_starts_the_next_batch(bclient):
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "4"}, follow_redirects=False)
    wait_done(bclient)
    page = bclient.get("/lane/ready").text                 # you emptied the queue: the next batch starts
    assert "Review queue empty: filling the next 4" in page
    wait_done(bclient)
    assert bclient.calls["runs"] == [4, 4]
    assert bclient.calls["health"] == 1


def test_a_waiting_application_holds_the_next_batch(bclient):
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "4"}, follow_redirects=False)
    wait_done(bclient)
    needs_input_app(bclient.ctx, "greenhouse:a:1", "Acme")   # still waiting for you
    bclient.get("/lane/needs_input")
    assert bclient.calls["runs"] == [4]


def test_stop_after_this_batch(bclient):
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "4"}, follow_redirects=False)
    r = bclient.post("/stop-after", data={"csrf": bclient.csrf, "on": "1"})
    assert r.json() == {"stop_after": True}
    wait_done(bclient)
    page = bclient.get("/lane/ready").text
    assert 'id="stop-after" checked' in page
    assert bclient.calls["runs"] == [4]
    bclient.post("/stop-after", data={"csrf": bclient.csrf, "on": "0"})
    bclient.get("/lane/ready")                              # unticked: it carries on
    wait_done(bclient)
    assert bclient.calls["runs"] == [4, 4]
    assert bclient.post("/stop-after", data={"csrf": "x", "on": "1"}).status_code == 403


def test_a_batch_that_fills_nothing_turns_automatic_batches_off(bclient, monkeypatch):
    def empty_run(ctx_, limit=None, no_fill=False, fill_runner=None):
        bclient.calls["runs"].append(limit)
        return {}
    monkeypatch.setattr(pipeline, "run", empty_run)
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "4"}, follow_redirects=False)
    note = wait_done(bclient)["note"]
    assert note.startswith("Nothing left to fill") and "Automatic batches are off" in note
    bclient.get("/lane/ready")
    assert bclient.calls["runs"] == [4]                     # no endless empty batches


def test_sent_today_counter(bclient):
    from datetime import datetime, timedelta, timezone

    from .test_browser import seed
    led = bclient.ctx.ledger
    now = datetime.now(timezone.utc)
    for i, (state, when) in enumerate([("submitted", now), ("submitted_manual", now),
                                        ("submitted", now - timedelta(days=2))]):
        key = f"greenhouse:c{i}:{i}"
        seed(bclient.ctx, key, company=f"C{i}")
        led.upsert_application(key, submitted_at=when.strftime("%Y-%m-%dT%H:%M:%SZ"))
        led.db.execute("UPDATE postings SET state=? WHERE posting_key=?", (state, key))
    page = bclient.get("/lane/ready").text
    assert re.search(r"Sent today: <b>2</b>", page)
    assert bclient.get("/batch").json()["today"] == 2
