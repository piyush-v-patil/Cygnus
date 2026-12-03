"""Import from Simplify: its saved answers into the answer bank, its visa answers compared."""
import asyncio

import pytest

from autoapply import simplify_import
from autoapply.simplify_import import ImportResult, entry, import_from_simplify, plan_import, visa_notes


def item(title, answer, qtype="text", **kw):
    return {"id": title[:8], "question_title": title, "question_type": qtype, "answer": answer, **kw}


@pytest.mark.parametrize("it, want", [
    (item("Why do you want to work here?", "Because the work matters.", "textarea"),
     ("Why do you want to work here?", "long_text", "Because the work matters.")),
    (item("Preferred first name", "Jay"), ("Preferred first name", "short_text", "Jay")),
    (item("Are you willing to relocate?", "Yes", "radio", answer_choices=["Yes", "No"]),
     ("Are you willing to relocate?", "yes_no", "Yes")),
    (item("How did you hear about us?", ["LinkedIn"], "select", answer_choices=["LinkedIn", "Other"]),
     ("How did you hear about us?", "choice", "LinkedIn")),
    (item("Years of Python", 5), ("Years of Python", "short_text", "5")),
    (item("Tell us more", "x" * 300), ("Tell us more", "long_text", "x" * 300)),
])
def test_entry_kinds(it, want):
    assert entry(it) == want


@pytest.mark.parametrize("it", [
    item("Old question", "Yes", archived=True),
    item("Empty", ""),
    item("Which languages?", ["Go", "Rust"], "checkbox"),
    item("", "an answer"),
])
def test_unusable_entries(it):
    assert entry(it) is None


def test_plan_keeps_yours_and_leaves_legal_to_the_profile(make_ctx):
    ctx = make_ctx()
    ctx.answers.add("Preferred first name", "short_text", "Mine")
    plan = plan_import(ctx.answers, [
        item("Preferred first name", "Theirs"),                                   # yours wins
        item("Will you now or in the future require sponsorship?", "No", "radio"),  # profile answers it
        item("What is your gender?", "Prefer not to say", "select"),
        item("Why do you want to work here?", "Mission.", "textarea"),
        item("Why do you want to work here", "Duplicate.", "textarea"),           # same question twice
        item("Archived one", "x", archived=True),
    ])
    assert plan.new == [("Why do you want to work here?", "long_text", "Mission.")]
    assert (plan.have, plan.protected, plan.unusable) == (2, 2, 1)
    assert "1 new answer added" in plan.summary()
    assert simplify_import.apply_import(ctx.answers, plan) == 1
    again = type(ctx.answers)(ctx.paths.answers)                                  # saved to answers.yaml
    a = next(x for x in again.items if x.original == "Why do you want to work here?")
    assert (a.source, a.kind, a.answer) == ("simplify", "long_text", "Mission.")
    assert again.lookup("Preferred first name", "short_text") == "Mine"


def _visa(ctx, status, future):
    ctx.profile.visa.status = status
    ctx.profile.visa.needs_sponsorship_future = future
    return ctx.profile


@pytest.mark.parametrize("status, future, cand, n", [
    ("opt_stem_opt", True, {"work_auth_us": True, "sponsorship": True}, 0),
    ("opt_stem_opt", True, {"work_auth_us": True, "sponsorship": False}, 1),
    ("citizen_gc", False, {"work_auth_us": False, "sponsorship": True}, 2),
    ("needs_sponsorship_now", True, {"work_auth_us": False, "sponsorship": True}, 0),
    ("citizen_gc", False, {"first_name": "No visa fields"}, 0),
    ("citizen_gc", False, None, 0),
])
def test_visa_notes(make_ctx, status, future, cand, n):
    notes = visa_notes(cand, _visa(make_ctx(), status, future))
    assert len(notes) == n
    if n:
        assert "Simplify's profile says" in notes[0]


def test_import_end_to_end_with_a_fake_simplify(make_ctx, monkeypatch):
    ctx = make_ctx()
    _visa(ctx, "opt_stem_opt", True)

    async def fake_saved(context):
        return {"answers": [item("Preferred pronouns?", "she/her"), item("Portfolio password", "n/a")],
                "candidate": {"first_name": "Jane", "last_name": "Doe", "email": "jane@example.com",
                              "work_auth_us": True, "sponsorship": False}, "error": None}
    monkeypatch.setattr("autoapply.browser.simplify.saved_data", fake_saved)
    res = asyncio.run(import_from_simplify(ctx, object()))
    assert res.added == 1                                    # pronouns are self-ID: left to the profile
    assert res.account == "Jane Doe <jane@example.com>"
    msg = res.message()
    assert "1 new answer added" in msg and "1 legal/self-ID" in msg
    assert "do not need visa sponsorship" in msg and "simplify.jobs > Profile" in msg
    assert ctx.answers.lookup("Portfolio password", "short_text") == "n/a"


def test_import_reports_a_signed_out_simplify(make_ctx, monkeypatch):
    ctx = make_ctx()

    async def fake_saved(context):
        return {"answers": [], "candidate": None, "error": "Sign in to Simplify to see your saved answers."}
    monkeypatch.setattr("autoapply.browser.simplify.saved_data", fake_saved)
    res = asyncio.run(import_from_simplify(ctx, object()))
    assert res.added == 0 and res.plan is None
    assert "could not be read: Sign in to Simplify" in res.message()


def test_message_without_anything():
    assert ImportResult().message() == "Simplify returned nothing to import."


def test_answers_page_import_button(make_ctx, monkeypatch):
    from fastapi.testclient import TestClient

    from autoapply.review.server import create_app
    ctx = make_ctx(secrets={"GITHUB_TOKEN": "t"})
    app = create_app(ctx, port=8765)
    sess = app.state.session

    class FakeBS:
        context = object()

    async def fake_browser():
        return FakeBS()
    monkeypatch.setattr(sess, "browser", fake_browser)

    async def fake_saved(context):
        assert context is FakeBS.context
        return {"answers": [item("Earliest start date?", "Two weeks")], "candidate": None, "error": None}
    monkeypatch.setattr("autoapply.browser.simplify.saved_data", fake_saved)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert "Import from Simplify" in c.get("/answers").text
        assert c.post("/answers/import-simplify", data={"csrf": "wrong"}).status_code == 403
        r = c.post("/answers/import-simplify", data={"csrf": sess.csrf})
        assert r.status_code == 200 and "1 new answer added" in r.text
        assert "Two weeks" in r.text and "from Simplify" in r.text          # listed on the page
        sess.filling = True
        r = c.post("/answers/import-simplify", data={"csrf": sess.csrf})
        assert "A batch is filling" in r.text
