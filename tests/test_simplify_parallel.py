"""Simplify fills every open form at once: the hidden-tab patch, the turn-taking it switches
off, and starting a fill by Simplify's own triggerFill message (no browser needed here;
tests/test_simplify_live.py runs the real extension)."""
import asyncio

import pytest

from autoapply.browser import simplify
from autoapply.browser.fill import my_turn, parallel
from autoapply.browser.launch import set_parallel
from autoapply.browser.simplify import (PATCH_MARK, hidden_pause_state, patch_hidden_pause)
from autoapply.browser.workday import in_front

ORIGINAL = 'Nt=()=>"undefined"!=typeof document&&"hidden"===document.visibilityState'
SCRIPT = ('var a=1,Tt=e=>Boolean(e),' + ORIGINAL + ',It=0,Pt=()=>{"hidden"!==document.visibilityState&&x()};'
          'async function fill(){for(const f of q){if(Nt())await waitVisible();set(f)}}')


def _ext(tmp_path, text=SCRIPT):
    d = tmp_path / "ext"
    d.mkdir(exist_ok=True)
    (d / "contentScriptMain.js").write_text(text, encoding="utf-8")
    return d


def test_patch_switches_the_pause_off_and_restores_it_exactly(tmp_path):
    d = _ext(tmp_path)
    assert hidden_pause_state(d) == "original"
    assert patch_hidden_pause(d) == "patched"
    s = (d / "contentScriptMain.js").read_text()
    assert ORIGINAL not in s and f"Nt=()=>!1{PATCH_MARK}" in s
    assert 'Pt=()=>{"hidden"!==document.visibilityState' in s          # only the one helper changes
    assert hidden_pause_state(d) == "patched"
    assert patch_hidden_pause(d) == "patched"                           # idempotent
    assert (d / "contentScriptMain.js").read_text() == s
    assert patch_hidden_pause(d, on=False) == "off"
    assert (d / "contentScriptMain.js").read_text() == SCRIPT           # byte for byte
    assert patch_hidden_pause(d, on=False) == "off"
    assert not list(d.glob("*.cygnus-tmp"))


def test_patch_follows_a_renamed_helper(tmp_path):
    d = _ext(tmp_path, SCRIPT.replace("Nt=", "$k9=").replace("Nt()", "$k9()"))
    assert patch_hidden_pause(d) == "patched"
    assert f"$k9=()=>!1{PATCH_MARK}" in (d / "contentScriptMain.js").read_text()


@pytest.mark.parametrize("text", ["var x=1;", SCRIPT + ";" + ORIGINAL.replace("Nt", "Zz")])
def test_unknown_version_is_left_alone(tmp_path, text):
    d = _ext(tmp_path, text)
    assert patch_hidden_pause(d) == "not_found"
    assert (d / "contentScriptMain.js").read_text() == text
    assert hidden_pause_state(d) == "unknown"


def test_missing_script(tmp_path):
    assert patch_hidden_pause(tmp_path / "nope") == "unwritable"
    assert hidden_pause_state(tmp_path / "nope") == "missing"


def _install(ctx, text=SCRIPT):
    ext = ctx.paths.extension
    ext.mkdir(parents=True, exist_ok=True)
    (ext / "contentScriptMain.js").write_text(text, encoding="utf-8")
    return ext


def test_set_parallel_follows_the_setting_and_the_patch(make_ctx):
    ctx = make_ctx()
    ext = _install(ctx)
    assert ctx.profile.browser.parallel_fill is True                    # on by default
    assert set_parallel(ctx) == "patched" and ctx.simplify_parallel and parallel(ctx)
    ctx.profile.browser.parallel_fill = False
    assert set_parallel(ctx) == "off" and not ctx.simplify_parallel
    assert ORIGINAL in (ext / "contentScriptMain.js").read_text()      # the original is back
    ctx.profile.browser.parallel_fill = True
    _install(ctx, "var unknown=1;")
    assert set_parallel(ctx) == "not_found" and not ctx.simplify_parallel   # falls back to turns


def test_parallel_is_off_without_a_browser_session(make_ctx):
    assert not parallel(make_ctx()) and not parallel(None)


def _overlap(enter, ctxobj):
    """How many holders were inside at once, for three concurrent holders."""
    inside, most = 0, 0

    async def one():
        nonlocal inside, most
        async with enter(ctxobj):
            inside += 1
            most = max(most, inside)
            await asyncio.sleep(0.05)
            inside -= 1

    async def go():
        await asyncio.gather(one(), one(), one())
    asyncio.run(go())
    return most


class _Page:
    async def bring_to_front(self):
        _Page.fronts += 1


def test_turns_only_when_not_parallel(make_ctx):
    ctx = make_ctx()
    assert _overlap(lambda c: my_turn("wait", c), ctx) == 1
    ctx.simplify_parallel = True
    assert _overlap(lambda c: my_turn("wait", c), ctx) == 3


def test_workday_keeps_the_front_only_when_not_parallel(make_ctx):
    ctx = make_ctx()
    _Page.fronts = 0
    assert _overlap(lambda c: in_front(_Page(), c), ctx) == 1
    assert _Page.fronts == 3
    ctx.simplify_parallel = True
    _Page.fronts = 0
    assert _overlap(lambda c: in_front(_Page(), c), ctx) == 3
    assert _Page.fronts == 0                    # no tab is pulled to the front


# --------------------------------------------------------------- triggerFill --
class _Btn:
    def __init__(self, enabled):
        self.enabled = enabled
        self.first = self

    async def count(self):
        return 1

    async def is_disabled(self, timeout=None):
        return not self.enabled


class _FakePage:
    def __init__(self, enabled=True):
        self.btn = _Btn(enabled)

    def locator(self, sel):
        return self.btn


def _start(monkeypatch, answers, enabled=True, timeout_s=3.0):
    seq = iter(answers)
    calls = []

    async def fake(page):
        r = next(seq, answers[-1])
        calls.append(r)
        return r
    monkeypatch.setattr(simplify, "trigger_fill", fake)
    ok = asyncio.run(simplify._start_by_message(_FakePage(enabled), timeout_s=timeout_s))
    return ok, calls


def test_message_retried_while_simplify_loads(monkeypatch):
    ok, calls = _start(monkeypatch, ["not_ready", "not_ready", "started"], enabled=False)
    assert ok and calls == ["not_ready", "not_ready", "started"]


def test_button_used_when_the_message_cannot_be_delivered(monkeypatch):
    ok, calls = _start(monkeypatch, ["unavailable"])
    assert not ok and calls == ["unavailable"]


def test_button_used_when_ready_but_the_message_is_not_taken(monkeypatch):
    ok, calls = _start(monkeypatch, ["not_ready"], enabled=True)
    assert not ok and len(calls) == 4           # a few tries, then the button: no 30 s wait


def test_message_gives_up_at_the_deadline(monkeypatch):
    ok, calls = _start(monkeypatch, ["not_ready"], enabled=False, timeout_s=1.2)
    assert not ok and 2 <= len(calls) <= 5


def test_settings_page_has_the_switch(make_ctx):
    from fastapi.testclient import TestClient

    from autoapply.review.server import create_app
    ctx = make_ctx(secrets={"GITHUB_TOKEN": "t"})
    with TestClient(create_app(ctx, port=8765), base_url="http://127.0.0.1:8765") as c:
        html = c.get("/settings").text
    assert "Fill all at once" in html and "browser.parallel_fill" in html


@pytest.mark.parametrize("text, setting, ok, says", [
    (SCRIPT, True, True, "will fill every open form at once"),
    ("var unknown=1;", True, False, "not recognised"),
    (SCRIPT, False, True, "one form at a time"),
])
def test_health_reports_parallel_fill(make_ctx, text, setting, ok, says):
    from autoapply.health import Report
    from autoapply import health
    ctx = make_ctx()
    ext = _install(ctx, text)
    (ext / "manifest.json").write_text('{"version": "3.1.10"}')
    ctx.profile.browser.parallel_fill = setting
    rep = health.run_health(ctx, probe_browser=False, review=True)
    c = next(c for c in rep.checks if c.name == "parallel fill")
    assert c.ok is ok and says in c.message
    assert isinstance(rep, Report)


# ---------------------------------------------- one form without Simplify --
@pytest.mark.parametrize("n, stops", [(2, False), (3, True)])
def test_one_form_without_simplify_does_not_stop_the_run(make_ctx, monkeypatch, n, stops):
    """A board page where Simplify's panel does not come is that form's problem (Stuck);
    three in a row, none filled in between, stops the run."""
    from autoapply.browser import fill as fill_mod
    from autoapply.browser.fill import Stuck, fill_many
    from autoapply.pipeline import RunStats

    from .test_browser import seed
    ctx = make_ctx()
    ctx.profile.browser.parallel_tabs = 1
    keys = [f"greenhouse:c{i}:{i}" for i in range(n)]
    for i, k in enumerate(keys):
        seed(ctx, k, company=f"C{i}")

    async def no_panel(ctx_, bs, key, check_consistency=True, track=None):
        raise Stuck("simplify_missing", "Simplify widget did not appear on the form")
    monkeypatch.setattr(fill_mod, "fill_one", no_panel)
    stats = RunStats()
    asyncio.run(fill_many(ctx, keys, stats, session=object()))
    assert {ctx.ledger.get(k).state for k in keys} == {"stuck"}
    assert ("Simplify is not usable (3 forms in a row)" in str(stats.get("stopped", ""))) is stops
