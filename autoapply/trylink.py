""""Try this link": one application you picked yourself, by its link.

It goes past the filters and the fit score (you chose it) and is filled like any other; it
still waits for your Approve. Sites Cygnus has no entry for are tried with the general form
filler (browser/anysite.py), which fills what it can and leaves the rest to you.
"""
from __future__ import annotations

import logging
import re
from urllib.parse import urlsplit

from . import ats
from .ats.base import FetchError, JobDetails
from .ledger import FILLING, LANES, SUBMITTED, SUBMITTED_MANUAL

log = logging.getLogger(__name__)
SOURCE = "link"
UNTITLED = "Job application"
NOT_HERE = re.compile(r"(^|\.)(linkedin|indeed|glassdoor|ziprecruiter)\.", re.I)


class LinkError(Exception):
    """Why this link is not filled, in words for the page."""


def read_link(ctx, url: str, company: str = "") -> tuple[str, str]:
    """(posting key, link) of a pasted link. LinkError when it cannot be tried."""
    url = (url or "").strip().strip("<>\"'")
    if len(url) > 2000 or re.search(r"\s", url):
        raise LinkError("That is not one link. Paste just the address of the job or its application form.")
    tokens = {}
    for src in ctx.sources:
        try:
            tokens.update(src.gh_tokens())
        except Exception as e:  # noqa: BLE001 - only helps to name a Greenhouse board
            log.debug("no Greenhouse names from %s: %s", getattr(src, "name", "?"), e)
    ref = ats.detect(url, company, tokens, any_site=True)
    if not re.match(r"https?://", url, re.I):
        url = "https://" + url
    host = urlsplit(url).hostname or ""
    if ref.ats == "linkedin" or NOT_HERE.search(host):
        raise LinkError("Cygnus does not apply on LinkedIn, Indeed, Glassdoor or ZipRecruiter (they ban accounts for it). "
                        "Click through to the company's own application page and paste that link.")
    if not ref.supported:
        raise LinkError("That does not look like a link to a job or an application form.")
    twin = ats.twin_id(ref, company)
    if twin:
        from .pipeline import known_twins
        known = known_twins(ctx.ledger, [], []).get(twin)
        if known:
            return known, url
    return ats.posting_key(ref, url), url


def fetch(key: str) -> JobDetails:
    """The posting's title, company and text; empty when its page does not give them to a plain
    request (they are read from the open tab then)."""
    ref = ats.parse_key(key)
    client = ats.clients().get(ref.ats)
    try:
        return client.fetch(ref) if client is not None else JobDetails()
    except (FetchError, ValueError, KeyError, TypeError) as e:
        log.info("the posting could not be read ahead (%s)", e)
        return JobDetails()


def company_from(url: str) -> str:
    """A name to go by until the page gives one: careers.acme-corp.com -> Acme Corp."""
    labels = [x for x in (urlsplit(url).hostname or "").split(".")
              if x.lower() not in ("www", "jobs", "careers", "career", "apply", "com", "org", "net", "io", "co", "ai", "uk")]
    return (labels[-1] if labels else "Company").replace("-", " ").title()


def take(ctx, key: str, url: str, det: JobDetails, role: str | None = None) -> None:
    """Record the posting as chosen by you, ready to fill. LinkError when it was dealt with already."""
    led = ctx.ledger
    row = led.get(key)
    if row is not None:
        name = f"{row.get('company')} — {row.get('title')}"
        if row.state in (SUBMITTED, SUBMITTED_MANUAL):
            raise LinkError(f"You already applied: {name} (see History).")
        if led.submit_clicked(key):
            raise LinkError(f"Submit was already clicked for {name}. Look at its card before sending it again.")
        if row.state in LANES:
            raise LinkError(f"{name} is already in your queue.")
        if row.state == FILLING:
            raise LinkError(f"{name} is being filled right now.")
    if det.closed:
        raise LinkError("The site says this job is closed.")
    ref = ats.parse_key(key)
    fields = {"source_name": SOURCE, "source_ref": key, "company": det.company or company_from(url),
              "title": det.title or UNTITLED, "location": det.location, "ats": ref.ats, "board_token": ref.board_token,
              "ats_job_id": ref.job_id, "apply_url": url}
    if role:
        fields["role"] = role
    led.upsert_discovered(key, {k: v for k, v in fields.items() if v})
    if role:
        led.update_fields(key, role=role)
    if det.description_text:
        led.save_details(key, det.description_text, det.questions)
    led.take_by_hand(key)


def name_from_page(ctx, key: str, html: str, heads: list[str]) -> None:
    """The open page tells the title and company a plain request did not get."""
    from .ats.pages import read_page
    row = ctx.ledger.get(key)
    if row is None or row.get("title") != UNTITLED:
        return
    try:
        det = read_page(html)
    except FetchError:
        det = JobDetails()
    title = det.title or (heads[0] if heads else "")
    fields = {"title": title[:150] if title else None, "location": det.location}
    if det.company:
        fields["company"] = det.company[:80]
    ctx.ledger.update_fields(key, **{k: v for k, v in fields.items() if v})
