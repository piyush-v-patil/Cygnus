"""The job sites that one general form filler (browser/anysite.py) handles.

Each site is one entry in SITES: how its links look, where its form is, and the few
buttons that need naming. Everything else (reading the questions, filling them, going
from page to page) is the same code for all of them, so a new site is a new entry here.

A posting's identity is (site, host or company, job id), and the form's address is made
from those three alone, so two links to one job are one posting.

The link shapes are those of real postings in job-monitor's list (2026-12); the button
selectors were compared with Simplify 3.1.10's site list. The pages themselves were not
visited, so anysite.py treats every selector here as a hint and falls back to what the
buttons say.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import parse_qsl, unquote, urlencode

Parsed = "tuple[str, str] | None"
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
LOCALE_SEG = r"(?:[a-z]{2}(?:[-_][A-Za-z]{2,4})?/)?"


@dataclass(frozen=True)
class Site:
    name: str
    label: str                                    # how the app names it
    parse: Callable[[str, str, dict], Parsed]     # (host, path, query) -> (token, job id)
    url: Callable[[str, str], str]                # (token, job id) -> the job or form page
    apply: str = ""                               # CSS of its own buttons; "" = by their words
    next: str = ""
    submit: str = ""
    success: str = ""
    error: str = ""
    container: str = ""                           # CSS of one question block
    account: bool = False                         # usually asks you to sign in first
    simplify: bool = True                         # Simplify knows this site
    hints: dict = field(default_factory=dict, compare=False)

    def form_hints(self) -> dict:
        return {"walk": True, "site": self.name, "label": self.label, "apply": self.apply, "next": self.next,
                "submit": self.submit, "success": self.success, "error": self.error, "container": self.container,
                "account": self.account, "simplify": self.simplify, **self.hints}


def _path(pattern: str, host: str = "", build=None):
    """A parser for links whose host matches `host` and path matches `pattern`. The token is
    the group `co` (or the host), the job id the group `id`."""
    hp, pp = re.compile(host or r".", re.I), re.compile(pattern, re.I)

    def parse(h: str, path: str, q: dict):
        hm = hp.search(h)
        m = pp.search(path) if hm else None
        if not m:
            return None
        if build:
            return build(h, m, q)
        g = m.groupdict()
        hg = hm.groupdict()
        co = g.get("co") or hg.get("co") or h
        return co, g["id"]
    return parse


def _query(host: str, keys: tuple[str, ...], need: tuple[str, ...], path: str = ""):
    """A parser for links whose identity is in the query: job id = "<path>?<those keys>"."""
    hp, pp = re.compile(host, re.I), re.compile(path or r".", re.I)

    def parse(h: str, p: str, q: dict):
        if not hp.search(h) or not pp.search(p) or not all(q.get(k) for k in need):
            return None
        return h, f"{p.strip('/')}?{urlencode([(k, q[k]) for k in keys if q.get(k)])}"
    return parse


def _first(*parsers):
    def parse(h, p, q):
        return next((r for f in parsers if (r := f(h, p, q))), None)
    return parse


def _host_path(token: str, job: str) -> str:
    return f"https://{token}/{job}"


# ------------------------------------------------------------- the odd ones --
def _oracle(host: str, path: str, q: dict):
    """.../hcmUI/CandidateExperience/en/sites/CX_1/job/4237, .../sites/CX_1/jobs/preview/4237,
    and the same without /hcmUI/CandidateExperience on a company's own address."""
    m = re.search(r"/sites/([\w-]+)/(?:job|jobs/preview|requisitions/(?:preview|job))/(\w+)", path, re.I)
    if not m or not (host.endswith("oraclecloud.com") or "candidateexperience" in path.lower()
                     or re.match(r"^/?" + LOCALE_SEG + r"sites/", path.lstrip("/"), re.I)):
        return None
    # a company's own address keeps the short path; Oracle's own hosts always have the long one
    short = "" if host.endswith("oraclecloud.com") or "candidateexperience" in path.lower() else "~"
    return host, f"{short}{m.group(1)}/{m.group(2)}"


def _oracle_url(token: str, job: str) -> str:
    base = "" if job.startswith("~") else "/hcmUI/CandidateExperience"
    site, _, num = job.lstrip("~").partition("/")
    return f"https://{token}{base}/en/sites/{site}/job/{num}"


def _icims(host: str, path: str, q: dict):
    m = re.search(r"^/jobs/(\d+)", path)
    if m and (host.endswith(".icims.com") or q.get("icims") == "1"):
        return host, m.group(1)
    return None


def _icims_url(token: str, job: str) -> str:
    if token.endswith(".icims.com"):
        return f"https://{token}/jobs/{job}/job?mobile=false&needsRedirect=false"
    return f"https://{token}/jobs/{job}?icims=1"


NETFLIX = r"(^|\.)eightfold\.ai$|^explore\.jobs\.netflix\.net$|^apply\.(eyelinestudios|netflixhouse)\.com$"


def _eightfold(host: str, path: str, q: dict):
    if not re.search(NETFLIX, host):
        return None
    m = re.search(r"/careers(?:/v2)?/job/(\d+)", path)
    pid = m.group(1) if m else q.get("pid", "")
    return (host, pid) if pid.isdigit() else None


def _ukg(host: str, path: str, q: dict):
    m = re.search(rf"^/([^/]+)/JobBoard/({UUID})/Opportunity(?:Detail|Apply)", path, re.I)
    if not m or not re.search(r"(^|\.)(ultipro\.(com|ca)|rec\.pro\.ukg\.net)$", host) or not q.get("opportunityId"):
        return None
    return host, f"{m.group(1)}/{m.group(2).lower()}/{q['opportunityId'].lower()}"


def _ukg_url(token: str, job: str) -> str:
    tenant, board, opp = job.split("/", 2)
    return f"https://{token}/{tenant}/JobBoard/{board}/OpportunityDetail?opportunityId={opp}"


def _adp(host: str, path: str, q: dict):
    if host == "workforcenow.adp.com" and q.get("cid") and q.get("jobId"):
        return host, f"{q['cid']}/{q['jobId']}"
    if host == "myjobs.adp.com":
        m = re.search(r"^/([^/]+)/(?:cx/)?job/(\w+)", path) or re.search(r"^/([^/]+)/cx/job-details", path)
        job = (m.group(2) if m and m.lastindex == 2 else q.get("reqId")) if m else None
        return (host, f"{m.group(1)}/{job}") if job else None
    return None


def _adp_url(token: str, job: str) -> str:
    a, _, b = job.partition("/")
    if token == "workforcenow.adp.com":
        return ("https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?"
                + urlencode({"cid": a, "jobId": b}))
    return f"https://{token}/{a}/cx/job-details?reqId={b}"


def _successfactors_url(token: str, job: str) -> str:
    return f"https://{token}/{job}" if job.startswith(("career?", "portalcareer?")) else f"https://{token}/job/{job}/"


def _gh_page(host: str, path: str, q: dict):
    """A company's own careers page with Greenhouse's form in it (?gh_jid=123)."""
    jid = q.get("gh_jid", "")
    return (host, f"{path.strip('/')}?gh_jid={jid}") if jid.isdigit() and "greenhouse.io" not in host else None


TRACKING = re.compile(r"^(utm_\w+|gh_src|src|source|ref|referrer|fbclid|gclid|mc_\w+|trk|trackingId|iis|iisn|lever-\w+"
                      r"|codes|jobPipeline|jr_id|bid)$", re.I)


def any_page(host: str, path: str, query: str, fragment: str = "") -> tuple[str, str]:
    """(token, job id) of a page on a site that is not in the list: everything but tracking."""
    q = urlencode([(k, v) for k, v in parse_qsl(query) if not TRACKING.match(k)])
    frag = f"#{fragment}" if "/" in fragment else ""          # "#/job/12": the page itself, not an anchor
    return host, path.strip("/") + (f"?{q}" if q else "") + frag


# ---------------------------------------------------------------- the list --
SITES: dict[str, Site] = {s.name: s for s in (
    Site("oracle", "Oracle", _oracle, _oracle_url,
         apply="button.apply-now-button, a.apply-now-button",
         next="[class*='apply-flow-pagination'] button[aria-label='Next'], [class*='apply-flow-pagination'] button[aria-label='Continue'], "
              "[class*='apply-flow-pagination'] button:has-text('Next')",
         submit="[class*='apply-flow-pagination'] button[aria-label^='Submit'], [class*='apply-flow-pagination'] button:has-text('Submit')",
         error=".input-row__validation, .input-row--invalid [role=alert]", container=".input-row",
         # sleeps: Next is grey only while the page loads something (after the resume import, a country, ...)
         # entries: jobs and schools are entries you open, fill and save one by one
         hints={"sleeps": True, "emails_code": True, "entries": True}),
    # ---- one page, no account
    Site("smartrecruiters", "SmartRecruiters",
         _first(_path(r"^/(?P<co>[^/]+)/(?P<id>\d{6,})", r"^jobs\.smartrecruiters\.com$"),
                _path(rf"^/oneclick-ui/company/(?P<co>[^/]+)/publication/(?P<id>{UUID})", r"^jobs\.smartrecruiters\.com$")),
         lambda t, j: (f"https://jobs.smartrecruiters.com/{t}/{j}" if j.isdigit() else
                       f"https://jobs.smartrecruiters.com/oneclick-ui/company/{t}/publication/{j}"),
         apply="a.js-oneclick[href*='/oneclick-ui/']", next="[data-test='footer-next']",
         submit="[data-test='footer-submit']", success="[data-test='success-page-confirmation']"),
    Site("workable", "Workable", _path(r"^/(?P<co>[^/]+)/j/(?P<id>[0-9A-F]{8,12})", r"^apply\.workable\.com$"),
         lambda t, j: f"https://apply.workable.com/{t}/j/{j}/apply/",
         submit="button[data-ui='apply-button']", success="[data-ui='successful-submit']"),
    Site("jazzhr", "JazzHR", _path(r"^/apply/(?:jobs/details/)?(?P<id>[A-Za-z0-9]{6,14})(?:/|$)",
                                   r"^(?P<co>[\w-]+)\.applytojob\.com$"),
         lambda t, j: f"https://{t}.applytojob.com/apply/{j}",
         submit="#resumator-submit-resume", success="div.page-body.success"),
    Site("rippling", "Rippling", _path(rf"^/{LOCALE_SEG}(?P<co>[^/]+)/jobs/(?P<id>{UUID})", r"^ats\.rippling\.com$"),
         lambda t, j: f"https://ats.rippling.com/{t}/jobs/{j}",
         next="form button[type=submit][data-testid='Continue']", submit="form button[type=submit][data-testid='Apply']"),
    Site("jobvite", "Jobvite", _path(r"^/(?:careers/)?(?P<co>[^/]+)/job/(?P<id>\w+)", r"^jobs\.jobvite\.com$"),
         lambda t, j: f"https://jobs.jobvite.com/{t}/job/{j}/apply",
         apply="a.jv-button-apply:not(.apply-later)", next="button[aria-label='Next']",
         submit="button[aria-label='Send Application']", success="h2.jv-page-message-header:has-text('Application Sent')"),
    Site("pinpoint", "Pinpoint", _path(rf"^/{LOCALE_SEG}(?:postings|jobs)/(?P<id>{UUID})",
                                       r"^(?P<co>[\w-]+)\.pinpointhq\.com$"),
         lambda t, j: f"https://{t}.pinpointhq.com/en/postings/{j}/applications/new"),
    Site("bamboohr", "BambooHR", _path(r"^/(?:careers|jobs)/(?:view\.php/)?(?P<id>\d+)", r"^(?P<co>[\w-]+)\.bamboohr\.com$"),
         lambda t, j: f"https://{t}.bamboohr.com/careers/{j}",
         submit="button[type=submit][form='job-application-form']",
         success="[data-bi-id='careers-site-view-all-openings-button']"),
    Site("eightfold", "Eightfold (Netflix and others)", _eightfold, lambda t, j: f"https://{t}/careers/job/{j}",
         apply="button[data-test-id='apply-button'], a[href*='/careers/apply']",
         submit="button[data-test-id='submitApplicationButton']", success="p[class*='formSubmissionText']"),
    Site("paylocity", "Paylocity", _path(r"^/Recruiting/Jobs/(?:Details|Apply)/(?P<id>\d+)", r"^recruiting\.paylocity\.com$",
                                         lambda h, m, q: ("jobs", m["id"])),
         lambda t, j: f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/{j}",
         apply="a.apply-link-marker", next="button[data-automation-id='btnNext']",
         submit="button#btn-submit:has-text('Submit')", success="span.success-text"),
    Site("breezy", "Breezy", _path(r"^/p/(?P<id>[0-9a-f]{12})", r"^(?P<co>[\w-]+)\.breezy\.hr$"),
         lambda t, j: f"https://{t}.breezy.hr/p/{j}/apply", success=".application-confirmed"),
    Site("teamtailor", "Teamtailor", _path(r"^/(?:[a-z]{2}(?:-[a-z]{2})?/)?jobs/(?P<id>\d+)", r"\.teamtailor\.com$"),
         lambda t, j: f"https://{t}/jobs/{j}/applications/new", success="[data-test='applied-thanks']"),
    Site("recruitee", "Recruitee", _path(rf"^/{LOCALE_SEG}o/(?P<id>[^/]+)", r"^(?P<co>[\w-]+)\.recruitee\.com$"),
         lambda t, j: f"https://{t}.recruitee.com/o/{j}/c/new"),
    Site("comeet", "Comeet", _path(r"^/jobs/(?P<id>[^/]+/[\w.]+/[^/]+/[\w.]+)", r"^www\.comeet\.(com|co)$"),
         lambda t, j: f"https://{t}/jobs/{j}"),
    Site("gem", "Gem", _path(r"^/(?P<co>[^/]+)/(?P<id>[\w-]{12,})", r"^jobs\.gem\.com$"),
         lambda t, j: f"https://jobs.gem.com/{t}/{j}", simplify=False),
    # ---- several pages, usually with an account per company
    Site("icims", "iCIMS", _icims, _icims_url, apply="a.iCIMS_ApplyOnlineButton",
         success=".iCIMS_SuccessMessage", error=".iCIMS_ErrorMessage, .iCIMS_FieldError", account=True),
    Site("successfactors", "SuccessFactors",
         _first(_query(r"\.(successfactors\.(com|eu)|sapsf\.(com|eu)|ns2cloud\.com)$",
                       ("company", "career_ns", "career_job_req_id", "jobId"), ("company",), r"^/(portal)?career$"),
                _path(r"^/job/(?P<id>[^/]+-[^/]+/\d{6,12})/?$", r"^(?!.*icims)")),
         _successfactors_url, apply="#applyButton_top, #applyButton_bottom",
         next="[role=button][id*='nextBtn']", submit="[role=button][id*='submitBtn'], button[name='fbja_apply'], "
                                                     "button[name='fbqa_apply']",
         success="#applyConfirmMsg, #success_message", account=True),
    Site("taleo", "Taleo",
         _first(_query(r"\.taleo\.net$", ("job", "lang"), ("job",), r"^/careersection/.+/job(detail|apply)\.ftl"),
                _query(r"\.taleo\.net$", ("org", "cws", "rid"), ("org", "rid"), r"/ats/careers/")),
         _host_path, submit="input[type=button][id*='submitCmd']", account=True),
    Site("avature", "Avature",
         _path(rf"^/{LOCALE_SEG}(?P<id>(?:\w+/)?JobDetail/(?:[^/]+/)?\d+)", r"."), _host_path,
         apply="a[href*='ApplicationMethods'], a[href*='ApplyRegister']", account=True),
    Site("ukg", "UKG", _ukg, _ukg_url, next="[data-automation='btn-next']",
         submit="[data-automation='btn-submit'], input[type=submit][value='Submit Application']", account=True),
    Site("adp", "ADP", _adp, _adp_url, success="#done, div.success-message", account=True),
    Site("dayforce", "Dayforce",
         _path(rf"^/{LOCALE_SEG}(?P<id>[^/]+/[^/]+/jobs/\d+)", r"^jobs\.dayforcehcm\.com$"),
         lambda t, j: f"https://{t}/en-US/{j}",
         next="button[test-id='application-next-step']", submit="button[test-id='application-submit']",
         success="[test-id='success-dayforce-jobs'], [test-id='application-successfullsubmission-message-with-"
                 "confirmation-number']", account=True),
    # ---- not boxes in Settings of their own
    Site("ghpage", "Greenhouse on a company's site", _gh_page, _host_path,
         submit="button[type=submit]:has-text('Submit')", success=".confirmation__content, div.confirmation",
         container=".field-wrapper, .field"),
    Site("web", "Another site", lambda h, p, q: None, _host_path, simplify=False),
)}

UNLISTED = ("ghpage", "web")
NEW_SITES = tuple(n for n in SITES if n not in UNLISTED)           # each is a box in Settings
ONE_PAGE = tuple(n for n in NEW_SITES if not SITES[n].account)


def allowed(ats: str, ats_allowed) -> bool:
    """Whether `filters.ats_allowed` covers this site. A pasted link (web) is always yours
    to try; Greenhouse on a company's own page goes with Greenhouse."""
    return ats == "web" or ("greenhouse" if ats == "ghpage" else ats) in ats_allowed


def find(host: str, path: str, query: str) -> tuple[str, str, str] | None:
    """(site, token, job id) for a link, or None."""
    q = dict(parse_qsl(query))
    path = unquote(path)
    for s in SITES.values():
        got = s.parse(host, path, q)
        if got and got[0] and got[1] and ":" not in got[0]:
            return s.name, got[0].lower() if "." in got[0] else got[0], got[1]
    return None
