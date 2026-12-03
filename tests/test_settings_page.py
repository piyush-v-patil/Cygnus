"""Review app Settings page: every setting shown, simple ones edited, validated and backed up."""
import re

import pytest
import yaml
from fastapi.testclient import TestClient

from autoapply.config import Profile, read_yaml
from autoapply.review.server import create_app
from autoapply.review.settings_page import SettingsError, _kind, _parse, sections


@pytest.fixture
def sclient(make_ctx):
    ctx = make_ctx()
    app = create_app(ctx, port=8765)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        c.ctx, c.csrf, c.sess = ctx, app.state.session.csrf, app.state.session
        yield c


def form_of(page: str) -> list[tuple[str, str]]:
    """What the browser would send for the page as shown (no changes)."""
    out = [("csrf", re.search(r'name="csrf" value="([^"]+)"', page).group(1))]
    out += [("seen", v) for v in re.findall(r'name="seen" value="([^"]+)"', page)]
    for name, body in re.findall(r'<select id="[^"]+" name="([^"]+)">(.*?)</select>', page, re.S):
        sel = re.search(r'<option value="([^"]*)" selected>', body)
        out.append((name, sel.group(1) if sel else re.search(r'<option value="([^"]*)"', body).group(1)))
    for name, value in re.findall(r'<input id="[^"]+" type="(?:text|number)"[^>]* name="([^"]+)" value="([^"]*)"', page):
        out.append((name, value))
    out += re.findall(r'<input type="radio" name="([^"]+)" value="([^"]*)" checked>', page)
    out += re.findall(r'<input type="time" name="([^"]+)" value="([^"]*)"', page)
    for name, body in re.findall(r'<textarea id="[^"]+" name="([^"]+)"[^>]*>(.*?)</textarea>', page, re.S):
        out.append((name, body))
    out += re.findall(r'<input type="checkbox" name="([^"]+)" value="([^"]+)" checked>', page)
    return out


def as_data(form) -> dict:
    out: dict = {}
    for k, v in form:
        out.setdefault(k, []).append(v)
    return out


def with_value(form, name, value):
    return [(k, v) for k, v in form if k != name] + ([(name, x) for x in value] if isinstance(value, list)
                                                     else [(name, value)])


def test_page_shows_every_section_and_read_only_ones(sclient):
    page = sclient.get("/settings").text
    for title in ("What to apply to", "Fit score", "Browser", "Claude", "Work authorization", "Job sources", "Resumes"):
        assert title in page
    assert "autoapply setup preferences" in page and "opt_stem_opt" in page   # visa: shown, not a field
    assert 'name="f:visa.' not in page and 'name="f:browser.headless"' not in page
    assert '<option value="65" selected>65</option>' in page
    assert 'value="security" ><span>Security</span>' in page           # roles to pick, not to type
    assert '<details class="adv"><summary>Advanced' in page
    assert 'data-when="f:filters.location" data-is="metros"' in page
    assert re.search(r'Cutoff</label> <span class="def">default</span>', page)


def test_saving_the_page_unchanged_writes_nothing(sclient):
    before = sclient.ctx.paths.profile.read_text()
    r = sclient.post("/settings", data=as_data(form_of(sclient.get("/settings").text)))
    assert "Nothing changed." in r.text, re.search(r'class="flash">([^<]*)', r.text)
    assert sclient.ctx.paths.profile.read_text() == before
    assert not list(sclient.ctx.paths.root.glob("profile.yaml.*.bak"))


def test_changes_are_saved_backed_up_and_used_at_once(sclient):
    form = form_of(sclient.get("/settings").text)
    form = with_value(form, "f:fit.cutoff", "70")
    form = with_value(form, "f:work.relocate", "true")
    form = with_value(form, "f:filters.ats_allowed", ["greenhouse", "workday"])
    form = with_value(form, "f:filters.roles", ["ml-ai", "backend"])
    form = with_value(form, "f:limits.company_max", "3")
    r = sclient.post("/settings", data=as_data(form))
    assert "Saved 5 setting(s); the next batch uses them." in r.text
    saved = read_yaml(sclient.ctx.paths.profile)
    assert saved["fit"]["cutoff"] == 70 and saved["work"]["relocate"] is True
    assert saved["filters"]["ats_allowed"] == ["greenhouse", "workday"]
    assert saved["filters"]["roles"] == ["ml-ai", "backend"]          # in the page's order
    assert saved["limits"] == {"per_company_per_run": None, "company_max": 3}   # what was there is kept
    assert "browser" in saved and "windows" not in saved["browser"]
    assert len(list(sclient.ctx.paths.root.glob("profile.yaml.*.bak"))) == 1
    assert sclient.ctx.profile.fit.cutoff == 70                                 # reloaded
    page = sclient.get("/settings").text
    assert '<option value="70" selected>70</option>' in page
    assert not re.search(r'Cutoff</label> <span class="def">default</span>', page)


def test_bad_values_are_not_saved(sclient):
    before = sclient.ctx.paths.profile.read_text()
    form = form_of(sclient.get("/settings").text)
    r = sclient.post("/settings", data=as_data(with_value(form, "f:fit.cutoff", "150")))
    assert "Cutoff: choose one of the options." in r.text
    r = sclient.post("/settings", data=as_data(with_value(form, "f:browser.page_timeout_s", "abc")))
    assert "Page timeout (seconds): a number, please." in r.text
    r = sclient.post("/settings", data=as_data(with_value(form, "f:mail.wait_s", "5")))
    assert "Not saved: mail.wait_s:" in r.text
    r = sclient.post("/settings", data=as_data(with_value(form, "f:schedule.times", "8am")))
    assert "Not saved: schedule" in r.text
    assert sclient.ctx.paths.profile.read_text() == before


def test_settings_wait_for_a_filling_batch_and_need_csrf(sclient):
    form = with_value(form_of(sclient.get("/settings").text), "f:fit.cutoff", "70")
    sclient.sess.filling = True
    assert "a batch is filling" in sclient.post("/settings", data=as_data(form)).text
    sclient.sess.filling = False
    assert sclient.post("/settings", data=as_data(with_value(form, "csrf", "nope"))).status_code == 403
    assert read_yaml(sclient.ctx.paths.profile).get("fit") is None


def test_restart_note_for_settings_read_at_start(sclient):
    form = with_value(form_of(sclient.get("/settings").text), "f:review.port", "8800")
    assert "review.port take effect the next time you start Cygnus" in sclient.post("/settings", data=as_data(form)).text


def test_every_editable_field_round_trips(profile_dir):
    """Each field's shown text parses back to its value: a new setting in config.py works here."""
    prof = Profile.model_validate(yaml.safe_load(profile_dir.profile.read_text()))
    for sec in sections(prof, {}):
        for row in sec["rows"]:
            if row["kind"] == "readonly":
                continue
            raw = row["value"] if row["kind"] in ("multi", "times") else row["text"]
            if row["kind"] == "multi":
                raw = [v if isinstance(v, str) else str(v) for v in raw]
            got = _parse(row, raw)
            if row["kind"] == "multi":
                got, want = sorted(map(str, got)), sorted(map(str, row["value"]))
            else:
                want = row["value"]
            assert got == want, row["path"]


def test_field_kinds():
    from typing import Literal
    assert _kind(bool | None) == ("bool", [], True)
    assert _kind(Literal["a", "b"]) == ("choice", ["a", "b"], False)
    assert _kind(list[Literal["x"]]) == ("multi", ["x"], False)
    assert _kind(list[str]) == ("lines", [], False)
    assert _kind(int | None) == ("int", [], True)
    assert _kind(dict[str, str])[0] == "readonly"
    with pytest.raises(SettingsError):
        _parse({"kind": "int", "label": "X", "nullable": False, "choices": []}, "")
