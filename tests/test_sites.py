"""The site table (ats/sites.py): links, one job by two links, descriptions, button words."""
import json

import pytest

from autoapply.ats import FetchError, application_url, detect, form_hints, parse_key, posting_key, twin_id
from autoapply.ats import pages
from autoapply.ats.pages import PageClient, read_page
from autoapply.browser import anysite as A
from autoapply.config import Profile
from autoapply.ledger import DISCOVERED, FILTERED_OUT
from autoapply.pipeline import RunStats, enrich, sync
from autoapply.sources.base import Posting

U = "3f1b2c4d-1111-2222-3333-444455556666"
LINKS = [
    ("https://acme.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/4237/?utm_medium=jobshare", "oracle"),
    ("https://jobs.smartrecruiters.com/Acme/744000158313717-backend-engineer", "smartrecruiters"),
    ("https://apply.workable.com/acme/j/0123456789/", "workable"),
    ("https://acme.applytojob.com/apply/AbCdEf1234/Backend-Engineer", "jazzhr"),
    (f"https://ats.rippling.com/acme/jobs/{U}", "rippling"),
    ("https://jobs.jobvite.com/acme/job/oABCdfwX", "jobvite"),
    (f"https://acme.pinpointhq.com/en/postings/{U}", "pinpoint"),
    ("https://acme.bamboohr.com/careers/123", "bamboohr"),
    ("https://explore.jobs.netflix.net/careers/job/790301234567", "eightfold"),
    ("https://recruiting.paylocity.com/Recruiting/Jobs/Details/2345678", "paylocity"),
    ("https://acme.breezy.hr/p/0123456789ab-backend-engineer", "breezy"),
    ("https://acme.teamtailor.com/jobs/1234567-backend-engineer", "teamtailor"),
    ("https://acme.recruitee.com/o/backend-engineer", "recruitee"),
    ("https://www.comeet.com/jobs/acme/12.345/backend-engineer/67.89A", "comeet"),
    ("https://jobs.gem.com/acme/am9icG9zdDo123", "gem"),
    ("https://careers-acme.icims.com/jobs/1234/backend-engineer/job", "icims"),
    ("https://career4.successfactors.com/career?company=acme&career_ns=job_listing&career_job_req_id=1234", "successfactors"),
    ("https://acme.taleo.net/careersection/ex/jobdetail.ftl?job=1234", "taleo"),
    ("https://acme.avature.net/careers/JobDetail/Backend-Engineer/1234", "avature"),
    (f"https://recruiting2.ultipro.com/ACM1000ACME/JobBoard/{U}/OpportunityDetail?opportunityId={U}", "ukg"),
    (f"https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid={U}&ccId=19000101_000001&jobId=512345", "adp"),
    ("https://jobs.dayforcehcm.com/en-US/acme/CANDIDATEPORTAL/jobs/1234", "dayforce"),
    ("https://acme.example/careers/engineer?gh_jid=7826337", "ghpage"),
]


@pytest.mark.parametrize("url,ats", LINKS)
def test_links_and_back(url, ats):
    ref = detect(url)
    assert ref.ats == ats and ref.supported
    assert parse_key(posting_key(ref, url)) == ref and detect(application_url(ref)) == ref
    assert form_hints(ats)["walk"]


def test_one_job_by_two_links():
    own, board = detect("https://acme.example/jobs?gh_jid=12345"), detect("https://boards.greenhouse.io/acme/jobs/12345")
    assert twin_id(own, "Acme") == twin_id(board, "Acme")
    assert twin_id(detect("https://careers-acme.icims.com/jobs/1234/x/job"), "Acme") != \
        twin_id(detect("https://careers-other.icims.com/jobs/1234/x/job"), "Other")


def test_sync_keeps_one_posting_per_job_and_says_which_sites_are_off(make_ctx):
    ctx = make_ctx()
    src = ctx.sources[0]
    mk = lambda url: Posting(company="Acme", title="Backend Engineer", apply_url=url, source_name=src.name, source_ref=url,  # noqa: E731
                             location="Austin, TX", tier="newgrad", role="backend", monitor_status="new")
    src.postings = lambda: [mk("https://acme.example/jobs?gh_jid=12345"), mk("https://boards.greenhouse.io/acme/jobs/12345"),
                            mk(LINKS[0][0])]
    src.h1b = lambda: None
    src.gh_tokens = lambda: {}
    sync(ctx, RunStats())
    keys = {r.posting_key: (r.state, r.reason) for r in ctx.ledger.postings_in([DISCOVERED, FILTERED_OUT, "skipped"])}
    assert set(keys) == {"greenhouse:acme:12345", "oracle:acme.fa.us2.oraclecloud.com:CX_1/4237"}
    assert keys["oracle:acme.fa.us2.oraclecloud.com:CX_1/4237"] == (FILTERED_OUT, "ats_not_allowed")


def test_settings_take_the_new_sites(make_ctx):
    data = make_ctx().profile.model_dump()
    data["filters"]["ats_allowed"] = ["greenhouse", "oracle", "icims"]
    assert Profile.model_validate(data).filters.ats_allowed == ["greenhouse", "oracle", "icims"]
    data["filters"]["ats_allowed"] = ["linkedin"]
    with pytest.raises(ValueError):
        Profile.model_validate(data)


def test_job_pages():
    text = "Build Python services with us. " * 20
    ld = {"@graph": [{"@type": "JobPosting", "title": "Engineer", "description": f"<p>{text}</p>",
                      "hiringOrganization": {"name": "Acme"}}]}
    det = read_page(f'<script type="application/ld+json">{json.dumps(ld)}</script>')
    assert (det.title, det.company) == ("Engineer", "Acme") and det.description_text.startswith("Build Python")
    assert read_page("<h1>This job is no longer available</h1>").closed
    with pytest.raises(FetchError):
        read_page("<div id=root></div>")


@pytest.mark.parametrize("text", ["Submit", "Submit application", "Send application", "Apply", "Save and submit", "Finish",
                                  "Review and submit", "Submit and continue", "Complete application"])
def test_a_button_that_may_send_is_never_next(text):
    assert not A.NEXT.match(text) or A.SENDS.search(text)


@pytest.mark.parametrize("text", ["Next", "Continue", "Save and continue", "Save & Next", "Next: Questions", "Review", "Proceed"])
def test_next_buttons(text):
    assert A.NEXT.match(text) and not A.SENDS.search(text)


@pytest.mark.parametrize("text,ok", [("Apply now", 1), ("Apply manually", 1), ("I'm interested", 1), ("Start application", 1),
                                     ("Apply with LinkedIn", 0), ("Apply with Indeed", 0), ("Apply later", 0), ("Share", 0)])
def test_apply_buttons(text, ok):
    assert bool(A.APPLY.match(text) and not A.OTHER_WAY.search(text)) is bool(ok)


@pytest.mark.parametrize("label,ac,name", [
    ("E-mail address *", "", "email"), ("Name", "", "full name"), ("Zip/Postal Code", "", "zip"), ("Your number", "tel", "phone"),
    ("Emergency contact name", "", None), ("Reference email", "", None), ("Company name", "", None),
    ("Country of citizenship", "", None), ("Preferred name", "", None)])
def test_contact_questions(label, ac, name):
    assert A.contact_name(label, ac) == name


def test_options_are_never_guessed():
    assert A.best_option("Yes", ["Yes, I am authorized", "No, I am not"]) == 0
    assert A.best_option("Yes", ["Yes, always", "Yes, sometimes", "No"]) is None
    assert A.best_option("No", ["Not sure", "None"]) is None


def test_a_site_that_asks_to_slow_down_does_not_cost_the_job(make_ctx, monkeypatch):
    """Workable answers 429 for hours; three of those must not skip the posting."""
    monkeypatch.setattr(pages, "SLOW_DOWN", {})
    asked = []

    class Http:
        def get(self, url, **kw):
            asked.append(url)
            return type("R", (), {"status_code": 429, "text": "Too many requests", "json": lambda s: {}})()
    ctx = make_ctx()
    for n in (1, 2):
        ctx.ledger.upsert_discovered(f"workable:acme:012345678{n}", {"company": f"C{n}", "title": "E", "ats": "workable"})
    for _ in range(4):
        enrich(ctx, RunStats(), None, clients={"workable": PageClient(Http())})
    row = ctx.ledger.get("workable:acme:0123456781")
    assert row.state == DISCOVERED and not row.get("error_count")
    assert len(asked) <= 2                                   # and the site is left alone meanwhile
