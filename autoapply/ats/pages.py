"""Job descriptions for the sites in sites.py: title, company, location and text.

Where a site publishes a posting as JSON that is read (SITE_API); otherwise the job page:
its schema.org JobPosting (most career sites carry one for Google's job search), then a
description inside the page's own data, then the page's visible text. The JSON addresses
come from the sites' public career pages and are read loosely: whatever does not look as
expected falls back to the page.
"""
from __future__ import annotations

import json
import re
import time
from urllib.parse import urlsplit

from ..normalize import html_to_text
from .base import AtsClient, FetchError, JobDetails, TryLater
from .detect import AtsRef, application_url

ENOUGH = 200            # characters of text that can be a description
GONE = re.compile(r"no longer (available|accepting|open|posted|active)|(position|job|role|posting|requisition) "
                  r"(has been|is|was) (filled|closed|removed|expired)|job (is )?(closed|not found)|page not found"
                  r"|couldn.t find (that|the|this) (job|page)|(doesn.t|does not) exist", re.I)
LD = re.compile(r"(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>")
JSON_SCRIPT = re.compile(r"(?is)<script[^>]*type=[\"']application/json[\"'][^>]*>(.*?)</script>")
DESCRIPTION_KEYS = ("description", "jobDescription", "job_description", "Description", "jobAdDescription",
                    "requisitionDescription", "descriptionHtml", "content")


SLOW_DOWN: dict[str, float] = {}         # host -> when it may be asked again (after its HTTP 429)
SLOW_DOWN_S = 1800


class PageClient(AtsClient):
    name = "page"

    def _get(self, url: str, **kw):
        host = urlsplit(url).hostname or ""
        if SLOW_DOWN.get(host, 0) > time.monotonic():
            raise TryLater(f"{host} asked to slow down")
        r = super()._get(url, **kw)
        if r.status_code == 429:
            SLOW_DOWN[host] = time.monotonic() + SLOW_DOWN_S
            raise TryLater(f"{host} asked to slow down")
        return r

    def _json(self, url: str, **kw):
        """(status, body); body None when it is not JSON."""
        r = self._get(url, **kw)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None

    def fetch(self, ref: AtsRef) -> JobDetails:
        api = SITE_API.get(ref.ats)
        if api:
            url, params, read, gone = api(ref)
            status, body = self._json(url, **({"params": params} if params else {}))
            if status in gone:
                return JobDetails(closed=True)
            if status == 200 and body is not None:
                try:
                    det = read(body)
                except (KeyError, TypeError, AttributeError, IndexError):
                    det = None
                if det is not None and (det.closed or len(det.description_text) >= ENOUGH):
                    return det
        return self._page(application_url(ref))

    def _page(self, url: str) -> JobDetails:
        r = self._get(url)
        if r.status_code in (404, 410):
            return JobDetails(closed=True)
        if r.status_code != 200:
            raise FetchError(f"the job page answered HTTP {r.status_code}")
        return read_page(r.text)


def read_page(html: str) -> JobDetails:
    """A job page's HTML as details. FetchError when there is no description in it."""
    for block in LD.findall(html):
        posting = _job_posting(_loads(block))
        if posting:
            text = "\n\n".join(html_to_text(posting.get(k) or "") if isinstance(posting.get(k), str) else ""
                               for k in ("description", "responsibilities", "qualifications", "skills")).strip()
            if len(text) >= ENOUGH:
                org = posting.get("hiringOrganization")
                return JobDetails(description_text=text, title=_str(posting.get("title")),
                                  company=_str(org.get("name") if isinstance(org, dict) else org),
                                  location=_ld_place(posting.get("jobLocation")))
    text = html_to_text(re.sub(r"(?is)<(nav|header|footer|noscript|svg|head)\b.*?</\1>", " ", html))
    title = re.search(r"(?is)<title[^>]*>(.*?)</title>", html)
    name = html_to_text(title.group(1)) if title else ""
    if len(text) < 3000 and GONE.search(text[:1500] + " " + name):
        return JobDetails(closed=True)
    best = max((d for b in JSON_SCRIPT.findall(html) for d in _descriptions(_loads(b))), key=len, default="")
    if len(best) >= ENOUGH:
        return JobDetails(description_text=best)
    if len(text) >= 3 * ENOUGH:                 # a page drawn by script has next to nothing in its HTML
        return JobDetails(description_text=text[:30000])
    raise FetchError("the job page has no description that can be read without a browser")


def _loads(text: str):
    try:
        return json.loads(text.strip(), strict=False)
    except ValueError:
        return None


def _job_posting(data):
    if isinstance(data, list):
        return next((p for d in data if (p := _job_posting(d))), None)
    if not isinstance(data, dict):
        return None
    kind = data.get("@type")
    if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
        return data
    return _job_posting(data.get("@graph")) if "@graph" in data else None


def _descriptions(data, depth: int = 0):
    """Every long description-like text in a page's data."""
    if depth > 12:
        return
    if isinstance(data, dict):
        for k, v in data.items():
            if k in DESCRIPTION_KEYS and isinstance(v, str) and len(v) >= ENOUGH:
                yield html_to_text(v).strip()
            elif isinstance(v, (dict, list)):
                yield from _descriptions(v, depth + 1)
    elif isinstance(data, list):
        for v in data[:200]:
            yield from _descriptions(v, depth + 1)


def _str(v) -> str | None:
    return " ".join(html_to_text(v).split()) or None if isinstance(v, str) else None


def _ld_place(loc) -> str | None:
    if isinstance(loc, list):
        return "; ".join(dict.fromkeys(p for x in loc if (p := _ld_place(x)))) or None
    a = loc.get("address") if isinstance(loc, dict) else None
    if isinstance(a, str):
        return a
    if not isinstance(a, dict):
        return None
    c = a.get("addressCountry")
    parts = [a.get("addressLocality"), a.get("addressRegion"), c.get("name") if isinstance(c, dict) else c]
    return ", ".join(p for p in parts if isinstance(p, str) and p.strip()) or None


def _join(*html) -> str:
    return "\n\n".join(t for h in html if isinstance(h, str) and (t := html_to_text(h).strip()))


def _place(*parts) -> str | None:
    return ", ".join(p for p in parts if isinstance(p, str) and p.strip()) or None


# ----------------------------------------------- (url, params, reader, "gone" codes) --
def _oracle(ref: AtsRef):
    site, _, num = ref.job_id.lstrip("~").partition("/")

    def read(j):
        rows = j.get("items") or []
        if not rows:
            return JobDetails(closed=True)
        d = rows[0]
        return JobDetails(title=d.get("Title"), location=d.get("PrimaryLocation"), description_text=_join(
            d.get("ExternalDescriptionStr"), d.get("ExternalResponsibilitiesStr"), d.get("ExternalQualificationsStr"),
            d.get("CorporateDescriptionStr"), d.get("OrganizationDescriptionStr")))
    return (f"https://{ref.board_token}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails",
            {"expand": "all", "onlyData": "true", "finder": f'ById;Id="{num}",siteNumber={site}'}, read, (404,))


def _smartrecruiters(ref: AtsRef):
    def read(j):
        if j.get("active") is False:
            return JobDetails(closed=True)
        loc = j.get("location") or {}
        return JobDetails(title=j.get("name"), company=(j.get("company") or {}).get("name"),
                          location=loc.get("fullLocation") or _place(loc.get("city"), loc.get("region"), loc.get("country")),
                          description_text=_join(*((v or {}).get("text") for k, v in
                                                   ((j.get("jobAd") or {}).get("sections") or {}).items()
                                                   if k != "companyDescription"),
                                                 (((j.get("jobAd") or {}).get("sections") or {})
                                                  .get("companyDescription") or {}).get("text")))
    return f"https://api.smartrecruiters.com/v1/companies/{ref.board_token}/postings/{ref.job_id}", None, read, (404,)


def _workable(ref: AtsRef):
    def read(j):
        loc = j.get("location") or {}
        return JobDetails(closed=j.get("state") not in (None, "published"), title=j.get("title"),
                          location=_place(loc.get("city"), loc.get("region"), loc.get("country")),
                          description_text=_join(j.get("description"), j.get("requirements"), j.get("benefits")))
    return f"https://apply.workable.com/api/v1/accounts/{ref.board_token}/jobs/{ref.job_id}", None, read, (404, 410)


def _rippling(ref: AtsRef):
    def read(j):
        d = j.get("description")
        d = list(d.values()) if isinstance(d, dict) else [d]
        locs = [x if isinstance(x, str) else (x or {}).get("name") for x in j.get("workLocations") or []]
        return JobDetails(title=j.get("name"), company=j.get("companyName"), location="; ".join(filter(None, locs)) or None,
                          description_text=_join(*reversed(d)))
    return f"https://ats.rippling.com/api/v2/board/{ref.board_token}/jobs/{ref.job_id}", None, read, (404,)


def _bamboohr(ref: AtsRef):
    def read(j):
        d = (j.get("result") or {}).get("jobOpening") or {}
        loc = d.get("location") or {}
        return JobDetails(title=d.get("jobOpeningName"), location=_place(loc.get("city"), loc.get("state")),
                          description_text=_join(d.get("description")))
    return f"https://{ref.board_token}.bamboohr.com/careers/{ref.job_id}/detail", None, read, (404,)


def _eightfold(ref: AtsRef):
    def read(j):
        return JobDetails(title=j.get("name"), location=j.get("location"), description_text=_join(j.get("job_description")))
    return f"https://{ref.board_token}/api/apply/v2/jobs/{ref.job_id}", None, read, (404,)


def _recruitee(ref: AtsRef):
    def read(j):
        d = j.get("offer") or {}
        return JobDetails(title=d.get("title"), location=d.get("location"), company=d.get("company_name"),
                          description_text=_join(d.get("description"), d.get("requirements")))
    return f"https://{ref.board_token}.recruitee.com/api/offers/{ref.job_id}", None, read, (404,)


SITE_API = {"oracle": _oracle, "smartrecruiters": _smartrecruiters, "workable": _workable, "rippling": _rippling,
            "bamboohr": _bamboohr, "eightfold": _eightfold, "recruitee": _recruitee}
