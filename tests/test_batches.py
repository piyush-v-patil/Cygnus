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
    assert b["note"] == ("Batch done: filled 3 of 7 (2 ready, 1 need your answers, 0 stuck). "
                         "No more postings were waiting to be filled.")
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


def test_keep_going_switch(bclient):
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "4"}, follow_redirects=False)
    r = bclient.post("/keep-going", data={"csrf": bclient.csrf, "on": "0"})
    assert r.json() == {"keep_going": False, "stop_after": True}
    wait_done(bclient)
    page = bclient.get("/lane/ready").text
    assert 'id="keep-going" role="switch" >' in page                # shown off, as it is
    assert bclient.calls["runs"] == [4]                              # no next batch
    bclient.post("/keep-going", data={"csrf": bclient.csrf, "on": "1"})
    bclient.get("/lane/ready")                                       # on again: it carries on
    wait_done(bclient)
    assert bclient.calls["runs"] == [4, 4]
    assert 'id="keep-going" role="switch" checked' in bclient.get("/lane/needs_input").text
    assert bclient.post("/keep-going", data={"csrf": "x", "on": "1"}).status_code == 403
    assert bclient.post("/stop-after", data={"csrf": bclient.csrf, "on": "1"}).json()["keep_going"] is False


def test_keep_going_off_from_the_start_never_starts_a_batch_by_itself(bclient):
    bclient.post("/keep-going", data={"csrf": bclient.csrf, "on": "0"})
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "3"}, follow_redirects=False)
    wait_done(bclient)
    bclient.get("/lane/ready")
    bclient.post("/keep-going", data={"csrf": bclient.csrf, "on": "1"})
    assert bclient.calls["runs"] == [3]          # turning it on later does not start one on its own


def test_stop_button(bclient):
    bclient.gate.clear()
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "5"})
    try:
        page = bclient.get("/lane/ready").text
        assert 'id="stopbtn"' in page and 'id="batchshort"' in page
        r = bclient.post("/stop-batch", data={"csrf": bclient.csrf}, headers={"accept": "application/json"})
        assert r.json()["stopping"] is True and bclient.ctx.stop_requested
        assert bclient.get("/batch").json()["short"] == "Stopping…"
    finally:
        bclient.gate.set()
    wait_done(bclient)
    assert bclient.ctx.stop_requested is False                       # the next batch starts clean
    bclient.get("/lane/ready")                                       # no automatic next batch
    assert bclient.calls["runs"] == [5]
    assert "Nothing is filling" in bclient.post("/stop-batch", data={"csrf": bclient.csrf}).text
    assert bclient.post("/stop-batch", data={"csrf": "x"}).status_code == 403


def test_stopped_batch_note():
    assert batch_note({"ready": 2, "stopped_by_you": 3}) == (
        "Stopped: filled 2 (2 ready, 0 need your answers, 0 stuck). 3 not started; Fill next takes them.")


def test_short_status_while_filling(bclient):
    bclient.gate.clear()
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "5"})
    try:
        bclient.ctx.fill_progress = {"done": 2, "total": 5}
        assert bclient.get("/batch").json()["short"] == "2 of 5 filled"
    finally:
        bclient.gate.set()
    wait_done(bclient)
    assert bclient.ctx.fill_progress is None


# ---- Fill again: now, or right after the batch that is filling ---------------------

@pytest.fixture
def refills(bclient, monkeypatch):
    """fill_many as the Fill again path calls it: records the keys, puts each on Ready."""
    import autoapply.browser.fill as fill_mod
    done = []

    async def fake_fill_many(ctx_, keys, stats, session=None):
        done.append(list(keys))
        for k in keys:
            ctx_.ledger.set_state(k, "filling")
            ctx_.ledger.set_state(k, "ready", "filled again")
            stats["ready"] += 1
    monkeypatch.setattr(fill_mod, "fill_many", fake_fill_many)
    return done


def test_fill_again_fills_now(bclient, refills):
    needs_input_app(bclient.ctx, "greenhouse:a:1", "Acme")
    app_id = bclient.ctx.ledger.application("greenhouse:a:1")["id"]
    r = bclient.post(f"/app/{app_id}/retry", data={"csrf": bclient.csrf, "lane": "needs_input"})
    assert "Filling it again now" in r.text
    b = wait_done(bclient)
    assert refills == [["greenhouse:a:1"]] and b["note"].startswith("Filled again: 1")
    assert bclient.ctx.ledger.get("greenhouse:a:1").state == "ready"
    assert bclient.calls["runs"] == []                               # not a whole batch


def test_fill_again_during_a_batch_waits_for_it(bclient, refills):
    needs_input_app(bclient.ctx, "greenhouse:a:1", "Acme")
    app_id = bclient.ctx.ledger.application("greenhouse:a:1")["id"]
    bclient.gate.clear()
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "5"})
    try:
        r = bclient.post(f"/app/{app_id}/retry", data={"csrf": bclient.csrf, "lane": "needs_input"})
        assert "as soon as the batch" in r.text and refills == []
        assert "1 to fill again next" in bclient.get("/lane/ready").text
    finally:
        bclient.gate.set()
    end = time.monotonic() + 5
    while not refills and time.monotonic() < end:
        time.sleep(0.05)
    wait_done(bclient)
    assert refills == [["greenhouse:a:1"]] and bclient.calls["runs"] == [5]


def test_answers_saved_during_a_batch_go_into_the_open_form_after_it(bclient, monkeypatch):
    import autoapply.browser.submit as submit_mod
    typed = []

    async def fake_type(ctx_, key, entries, problems_out=None):
        typed.append((key, [e["value"] for e in entries]))
        return True
    monkeypatch.setattr(submit_mod, "type_into_tab", fake_type)
    needs_input_app(bclient.ctx, "greenhouse:a:1", "Acme")
    monkeypatch.setattr(bclient.ctx, "has_live_tab", lambda k: k == "greenhouse:a:1")
    app_id = bclient.ctx.ledger.application("greenhouse:a:1")["id"]
    bclient.gate.clear()
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "5"})
    try:
        r = bclient.post(f"/app/{app_id}/answers", data={"csrf": bclient.csrf, "a__id:q105": "Yes", "then": "save"})
        assert "as soon as this batch is done" in r.text and typed == []
    finally:
        bclient.gate.set()
    wait_done(bclient)
    end = time.monotonic() + 5
    while not typed and time.monotonic() < end:
        time.sleep(0.05)
    assert typed == [("greenhouse:a:1", ["Yes"])]


def test_a_batch_that_fills_nothing_turns_automatic_batches_off(bclient, monkeypatch):
    def empty_run(ctx_, limit=None, no_fill=False, fill_runner=None):
        bclient.calls["runs"].append(limit)
        return {}
    monkeypatch.setattr(pipeline, "run", empty_run)
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "4"}, follow_redirects=False)
    note = wait_done(bclient)["note"]
    assert note.startswith("Nothing left to fill") and "No next batch starts by itself" in note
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
    assert re.search(r"Sent today <b>2</b>", page)
    assert bclient.get("/batch").json()["today"] == 2


# ---- Keep going in a session opened with the app icon (no Fill next yet) -----------

def _reject(c, key):
    app_id = c.ctx.ledger.application(key)["id"]
    return c.post(f"/app/{app_id}/reject", data={"csrf": c.csrf, "lane": "needs_input"})


def test_working_through_the_queue_starts_the_next_batch_without_fill_next(bclient):
    needs_input_app(bclient.ctx, "greenhouse:a:1", "Acme")
    needs_input_app(bclient.ctx, "greenhouse:b:2", "Beta")
    bclient.get("/lane/needs_input")
    _reject(bclient, "greenhouse:a:1")
    assert bclient.calls["runs"] == []                           # one still waiting for you
    _reject(bclient, "greenhouse:b:2")                           # the queue is empty now
    wait_done(bclient)
    assert bclient.calls["runs"] == [bclient.sess.batch_size]


def test_keep_going_off_or_stop_means_working_through_the_queue_starts_nothing(bclient):
    bclient.post("/keep-going", data={"csrf": bclient.csrf, "on": "0"})
    needs_input_app(bclient.ctx, "greenhouse:a:1", "Acme")
    _reject(bclient, "greenhouse:a:1")
    assert bclient.calls["runs"] == []
    bclient.post("/keep-going", data={"csrf": bclient.csrf, "on": "1"})
    bclient.gate.clear()
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "2"})
    bclient.post("/stop-batch", data={"csrf": bclient.csrf})
    bclient.gate.set()
    wait_done(bclient)
    needs_input_app(bclient.ctx, "greenhouse:b:2", "Beta")
    _reject(bclient, "greenhouse:b:2")                           # stopped: stays stopped
    assert bclient.calls["runs"] == [2]
    bclient.post("/keep-going", data={"csrf": bclient.csrf, "on": "0"})
    bclient.post("/keep-going", data={"csrf": bclient.csrf, "on": "1"})   # switched on again
    needs_input_app(bclient.ctx, "greenhouse:c:3", "Gamma")
    _reject(bclient, "greenhouse:c:3")
    wait_done(bclient)
    assert bclient.calls["runs"] == [2, bclient.sess.batch_size]


def test_batches_whose_jobs_miss_the_cutoff_carry_on_up_to_three_in_a_row(bclient, monkeypatch):
    def scored_only(ctx_, limit=None, no_fill=False, fill_runner=None):
        bclient.calls["runs"].append(limit)
        return {"scored": 4}
    monkeypatch.setattr(pipeline, "run", scored_only)
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "4"}, follow_redirects=False)
    for _ in range(4):
        wait_done(bclient)
        bclient.get("/lane/ready")                               # the page reloads when a batch is done
    note = wait_done(bclient)["note"]
    assert bclient.calls["runs"] == [4, 4, 4]
    assert "3 batches in a row filled nothing" in note and "No next batch starts by itself" in note


def test_a_paused_companys_ready_card_does_not_hold_up_the_next_batch(bclient):
    from autoapply.companies import pause

    from .test_browser import seed
    seed(bclient.ctx, "greenhouse:p:9", company="Paused Co")
    led = bclient.ctx.ledger
    led.set_state("greenhouse:p:9", "filling")
    led.upsert_application("greenhouse:p:9", lane="ready", fill_plan=[], missing=[])
    led.set_state("greenhouse:p:9", "ready")
    assert "once the 1 card(s)" in bclient.get("/lane/ready").text
    pause(bclient.ctx, "Paused Co")
    bclient.sess.auto_armed = True
    bclient.get("/lane/ready")
    wait_done(bclient)
    assert bclient.calls["runs"] == [bclient.sess.batch_size]


def test_the_batch_row_says_what_the_next_batch_waits_for(bclient):
    needs_input_app(bclient.ctx, "greenhouse:a:1", "Acme")
    assert "Next batch: once the 1 card(s) in Ready / Needs input are done." in bclient.get("/queue").text
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "2"})
    wait_done(bclient)
    bclient.gate.clear()
    bclient.post("/fill-next", data={"csrf": bclient.csrf, "n": "2"})
    bclient.post("/stop-batch", data={"csrf": bclient.csrf})
    bclient.gate.set()
    wait_done(bclient)
    assert "Automatic batches are off: you clicked Stop. Fill next starts them again." in bclient.get("/queue").text
    bclient.post("/keep-going", data={"csrf": bclient.csrf, "on": "0"})
    assert "Keep going is off: Fill next starts the next batch." in bclient.get("/queue").text
    assert bclient.get("/batch").json()["auto_status"].startswith("Keep going is off")


def test_the_idle_page_check_starts_the_next_batch(bclient):
    bclient.sess.auto_armed = True                  # e.g. a Fill again ended after you emptied the queue
    assert bclient.get("/batch").json()["filling"] is False          # the batch-row poll changes nothing
    assert bclient.get("/batch?idle=1").json()["filling"] is True
    wait_done(bclient)
    assert bclient.calls["runs"] == [bclient.sess.batch_size]


def test_a_form_waiting_for_its_emailed_code_holds_the_next_batch(bclient, monkeypatch):
    from autoapply.ledger import STUCK
    led = bclient.ctx.ledger
    needs_input_app(bclient.ctx, "greenhouse:a:1", "Acme")
    led.upsert_application("greenhouse:a:1", lane=STUCK)
    led.set_state("greenhouse:a:1", STUCK, "email_code: a code was sent to jane@example.com")
    monkeypatch.setattr(bclient.ctx, "has_live_tab", lambda k: k == "greenhouse:a:1")
    bclient.sess.auto_armed = True
    assert "once the 1 card(s)" in bclient.get("/lane/stuck").text
    assert bclient.calls["runs"] == []                   # the code goes in first
    monkeypatch.setattr(bclient.ctx, "has_live_tab", lambda k: False)   # its form is gone: Stuck as any
    bclient.get("/lane/stuck")
    wait_done(bclient)
    assert bclient.calls["runs"] == [bclient.sess.batch_size]
