"""An Oracle address of linked lists, and its jobs and schools as entries to complete: the
real page fills one level from another, and the resume import leaves "Fields to fix"."""
import json
from datetime import date
from pathlib import Path

import pytest

from autoapply.browser import address, anysite, entries
from autoapply.ledger import NEEDS_INPUT, STUCK
from autoapply.llm.history import checked, read_dates
from autoapply.review.actions import save_answers

from .conftest import CHROMIUM, default_responder
from .test_anysite import ORACLE, actx, go, values  # noqa: F401 - actx is a fixture

pytestmark = pytest.mark.skipif(not Path(CHROMIUM).exists(), reason="needs Playwright Chromium")
HOME = {"Address": "120B Example City Blvd Apt 4", "City": "Aurora", "State": "Illinois", "ZIP": "60504"}
RESUME = """Jane Doe
State University, Aurora, IL   Aug 2021 - May 2023
M.S. in Computer Science, GPA 3.8
Example Institute, Pune, India   Jul 2017 - Jun 2021
Bachelor of Technology in Information Technology
Software Engineer, Acme Corp, Aurora, IL   Jun 2023 - Present
- Built Python services for 2 million users
- Cut the build time by 40%
Software Engineer Intern, Globex   May - Aug 2022
- Built APIs
"""
SAID = {"education": [
    {"school": "State University", "degree": "M.S.", "field": "Computer Science", "dates": "Aug 2021 - May 2023", "gpa": "3.8",
     "city": "Aurora", "state": "IL", "country": None},
    {"school": "Example Institute", "degree": "Bachelor of Technology", "field": "Information Technology",
     "dates": "Jul 2017 - Jun 2021", "gpa": "3.9", "city": "Pune", "state": None, "country": "India"}],
    "jobs": [
    {"employer": "Acme Corp", "title": "Software Engineer", "dates": "Jun 2023 - Present", "city": "Aurora", "state": "IL",
     "country": None, "description": "Built Python services for 2 million users\nLed a team of 30\nCut the build time by 40%"},
    {"employer": "Globex", "title": "Software Engineer Intern", "dates": "May - Aug 2022", "city": None, "state": None,
     "country": None, "description": "Built APIs"}],
    "skills": ["Python", "Haskell"]}


@pytest.fixture
def ectx(actx, transport, profile_dir):  # noqa: F811
    def _make(page, *swap):
        resume, said = RESUME, json.dumps(SAID)
        for a, b in swap:
            resume, said = resume.replace(a, b), said.replace(a, b)
        for f in profile_dir.resumes.iterdir():
            f.write_text(resume, encoding="utf-8")
        transport.responder = lambda p: json.loads(said) if "copy the education" in p["system"][0]["text"] else default_responder(p)
        ctx = actx(page)
        ctx.ledger.upsert_application("greenhouse:old:1", fill_plan=[
            {"key": k, "label": k, "kind": "text", "value": v, "source": "simplify"} for k, v in HOME.items()])
        return ctx
    return _make


async def state(ctx, bs, tab):
    return await tab.evaluate("window.state()")


# ------------------------------------------------------------------- facts --
def test_dates_are_read_from_the_resumes_own_words():
    assert read_dates("Jun 2023 – Present") == ([(2023, 6)], True)
    assert read_dates("May - Aug 2022") == ([(2022, 5), (2022, 8)], False)
    assert read_dates("08/2021 - 05/2023") == ([(2021, 8), (2023, 5)], False)
    assert read_dates("Sept. 2019 to July '21") == ([(2019, 9), (2021, 7)], False)
    assert read_dates("2018 – 2022") == ([(2018, None), (2022, None)], False)


def test_what_the_resume_does_not_say_is_dropped():
    got = checked(SAID, RESUME, date(2026, 1, 1))
    acme, globex = got["jobs"]
    assert "30" not in acme["description"] and acme["description"].count("\n") == 1
    assert acme["current"] and acme["start"] == (2023, 6) and acme["end"] is None
    assert globex["start"] == (2022, 5) and globex["end"] == (2022, 8) and globex["country"] is None
    assert got["education"][1]["gpa"] is None and got["skills"] == ["Python"]
    assert got["education"][0]["finished"] is True
    later = checked({"education": [{**SAID["education"][0], "dates": "Expected May 2027"}]}, RESUME + "Expected May 2027")
    assert later["education"][0]["finished"] is False and later["education"][0]["start"] is None


def test_degrees_and_questions():
    opts = ["Associate's Degree", "Bachelor's Degree", "Master's Degree", "MBA", "Doctorate", "High School Diploma"]
    assert entries.pick_degree("M.S.", opts) == ["Master's Degree"]
    assert entries.pick_degree("Bachelor of Technology", opts) == ["Bachelor's Degree"]
    assert entries.pick_degree("Ph.D.", opts) == ["Doctorate"]
    assert entries.pick_degree("MS", ["Master of Arts", "Master of Science"]) == ["Master of Science"]
    assert len(entries.pick_degree("M.Des", ["Master of Arts", "Master of Science"])) != 1        # not decided for you
    asks = {"Employer Name": "employer", "Job Title": "title", "Start Date Month": "start", "End Date": "end", "Major": "field",
            "Current Job": "current", "Supervisor Name": None, "Reason for Leaving": None, "Employer City": "city",
            "Responsibilities": "description", "School": "school", "Employer Phone": None}
    assert {k: entries.asks(k) for k in asks} == asks


def test_two_jobs_at_one_company_are_told_apart():
    jobs = [{"employer": "Acme Corp", "title": "Senior Engineer", "start": (2023, 6)},
            {"employer": "Acme Corp", "title": "Engineer", "start": (2021, 1)}]
    assert entries.matching("Engineer\nAcme Corp 01/2021 - 05/2023", jobs, set()) == 1
    assert entries.matching("Senior Engineer\nAcme Corporation", jobs, set()) == 0
    assert entries.matching("Engineer\nGlobex", jobs, set()) is None


def test_schools_as_the_list_writes_them():
    assert "State University - Aurora" in entries.school_spellings("State University at Aurora")
    assert entries._words("State University - Aurora") == entries._words("State University at Aurora")
    mine = [{"school": "State University at Aurora", "field": "Computer Science"},
            {"school": "Example Institute", "field": "Information Technology"}]
    assert entries.matching("Computer Science\nState University - Aurora", mine, set()) == 0
    assert entries.matching("Information Technology\nOther", mine, set()) == 1
    assert entries.matching("Information Technology\nNorthwind College", mine, set()) is None
    jobs = [{"employer": "Globex", "title": "Software Engineer Intern", "start": (2022, 5)}]
    assert entries.matching("Software Engineer Intern\nMay\n2022\nAugust\n2022", jobs, set()) == 0


def test_address_lines_that_are_yours():
    me = {"zip": "60504", "city": "Aurora", "state": "Illinois", "address": "120B Example City Blvd Apt 4"}
    lines = ["60504, Aurora, DuPage, IL", "60504, Eola, DuPage, IL", "60504, Aurora, Kane, IL", "60504, Aurora, X, VA"]
    assert address.fitting("zip", lines, me) == [lines[0], lines[2]]
    assert address.counties([lines[0], lines[2]], me) == ["DuPage", "Kane"]
    assert address.fitting("zip", lines, {**me, "county": "Kane County"}) == [lines[2]]
    assert address.fitting("zip", ["60504, Elsewhere, X, VA"], me) == []
    assert address.this_street("120 Example City Blvd, Aurora, IL 60504", me)
    assert not address.this_street("120 Example City Blvd, Boston, MA 02110", me)
    assert not address.this_street("12 Example City Blvd, Aurora, IL 60504", me)


# ----------------------------------------------------------------- the page --
@pytest.mark.browser
@pytest.mark.parametrize("layout", ["", "?timeline"])
def test_address_and_entries_are_completed(ectx, layout):
    ctx = ectx("oracle_entries.html" + layout)

    async def answer(ctx, bs, tab):
        a = ctx.ledger.application(ORACLE)
        assert ctx.ledger.get(ORACLE).state == NEEDS_INPUT, a
        # Globex: no place in the resume. It is asked for that job only, with the list's options
        assert [m["label"] for m in a["missing"]] == ["Globex, Software Engineer Intern: Country"], a["missing"]
        assert a["missing"][0]["options"] == ["India", "United Kingdom", "United States"] and a["missing"][0]["no_bank"]
        save_answers(ctx.ledger, ctx.answers, ORACLE, {a["missing"][0]["key"]: "United States"})
        return await anysite.resume(ctx, tab, ORACLE)
    ready, s = go(ctx, ORACLE, answer, state)
    assert ready is True, ctx.ledger.application(ORACLE)["missing"]
    assert (s["street"], s["postalCode"], s["city"], s["region1"], s["region2"]) == (
        "120B Example City Blvd Apt 4", "60504", "Aurora", "DuPage", "IL")
    edu, exp = s["items"]["edu"], s["items"]["exp"]
    assert [e["educationalEstablishment"] for e in edu] == ["State University", "Example Institute"]
    assert (edu[0]["contentItemId"], edu[0]["startDate"], edu[0]["endDate"], edu[0]["gpa"]) == ("Master's Degree", "August 2021", "May 2023", "3.8")
    assert edu[1]["contentItemId"] == "Bachelor's Degree" and not edu[1].get("gpa")
    acme, globex = exp
    assert acme["currentJobFlag"] is True and not acme.get("endDate") and acme["countryCode"] == "United States"
    assert acme["responsibilities"] == "Built Python services for 2 million users"                # whole lines within the limit
    assert (globex["startDate"], globex["endDate"], globex["countryCode"]) == ("May 2022", "August 2022", "United States")
    v = values(ctx, ORACLE)
    assert v["State University, M.S.: Degree"] == ("Master's Degree", "claude")
    assert not any("reason" in k.lower() for k in v)


@pytest.mark.browser
def test_a_zip_in_two_counties_is_asked(ectx):
    ctx = ectx("oracle_entries.html?two")

    async def mine(ctx, bs, tab):
        a = ctx.ledger.application(ORACLE)
        assert [(m["label"].rstrip(" *"), m["options"]) for m in a["missing"]] == [("County", ["DuPage", "Kane"])], a["missing"]
        save_answers(ctx.ledger, ctx.answers, ORACLE, {a["missing"][0]["key"]: "Kane"})
        await anysite.resume(ctx, tab, ORACLE)
        return await state(ctx, bs, tab)
    s, = go(ctx, ORACLE, mine)
    assert (s["postalCode"], s["city"], s["region1"], s["region2"]) == ("60504", "Aurora", "Kane", "IL")


@pytest.mark.browser
def test_a_county_you_saved_is_not_asked_again(ectx):
    ctx = ectx("oracle_entries.html?two")
    ctx.answers.add("County", "choice", "Kane County")        # the list says "Kane"
    s, = go(ctx, ORACLE, state)
    assert (s["postalCode"], s["city"], s["region1"], s["region2"]) == ("60504", "Aurora", "Kane", "IL")
    assert not any("county" in m["label"].lower() for m in ctx.ledger.application(ORACLE)["missing"])


@pytest.mark.browser
def test_school_list_and_a_job_left_open(ectx):
    ctx = ectx("oracle_entries.html?left", ("State University", "State University at Aurora"))

    async def answer(ctx, bs, tab):
        a = ctx.ledger.application(ORACLE)
        assert [m["label"] for m in a["missing"]] == ["Globex, Software Engineer Intern: Country"], a["missing"]
        typed = await tab.evaluate("[...document.querySelectorAll('#exp input')].map(e => e.value)")
        assert "Globex" in typed and "Software Engineer Intern" in typed      # it is still open, with the employer in
        save_answers(ctx.ledger, ctx.answers, ORACLE, {a["missing"][0]["key"]: "India"})
        return await anysite.resume(ctx, tab, ORACLE)
    ready, s = go(ctx, ORACLE, answer, state)
    assert ready is True, ctx.ledger.application(ORACLE)["missing"]
    edu, exp = s["items"]["edu"], s["items"]["exp"]
    assert [(e["educationalEstablishment"], e["contentItemId"]) for e in edu] == [
        ("State University - Aurora", "Master's Degree"), ("Other", "Bachelor's Degree")]
    assert [(e["employerName"], e["startDate"]) for e in exp] == [("Globex", "May 2022"), ("Acme Corp", "June 2023")]


@pytest.mark.browser
def test_an_entry_you_removed_stays_away(ectx):
    ctx = ectx("oracle_entries.html")

    async def removed(ctx, bs, tab):
        a = ctx.ledger.application(ORACLE)
        await tab.evaluate("items.edu.pop(); draw()")
        save_answers(ctx.ledger, ctx.answers, ORACLE, {a["missing"][0]["key"]: "India"})
        await anysite.resume(ctx, tab, ORACLE)
        return (await state(ctx, bs, tab))["items"]
    items, = go(ctx, ORACLE, removed)
    assert [e["educationalEstablishment"] for e in items["edu"]] == ["State University"]
    assert [e["employerName"] for e in items["exp"]] == ["Acme Corp", "Globex"]


@pytest.mark.browser
def test_an_entry_the_site_will_not_save_is_yours_to_finish(ectx):
    ctx = ectx("oracle_entries.html?nosave")
    go(ctx, ORACLE)
    a = ctx.ledger.application(ORACLE)
    assert ctx.ledger.get(ORACLE).state == STUCK and "Something went wrong" in str(a["stuck_reason"]) + str(a), a


def test_the_resume_is_read_once(ectx, transport):
    ctx = ectx("oracle_entries.html")
    from autoapply.llm.history import history
    assert history(ctx, RESUME) == history(ctx, RESUME)
    assert sum("copy the education" in c["system"][0]["text"] for c in transport.calls) == 1
