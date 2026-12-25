import re

from .ashby import AshbyClient
from .base import AtsClient, FetchError, JobDetails, TryLater
from .detect import CORE, GH_NO_BOARD, AtsRef, application_url, detect, normalize_url, parse_key, posting_key
from .greenhouse import GreenhouseClient
from .lever import LeverClient
from .pages import PageClient
from .sites import NEW_SITES, SITES, allowed
from .workday import WorkdayClient

CLIENTS = {"greenhouse": GreenhouseClient, "lever": LeverClient, "ashby": AshbyClient, "workday": WorkdayClient}


def clients(http=None) -> dict[str, AtsClient]:
    page = PageClient(http)
    return {**{k: v(http) for k, v in CLIENTS.items()}, **{k: page for k in SITES}}


def form_hints(ats: str) -> dict:
    if ats in SITES:
        return SITES[ats].form_hints()
    return CLIENTS[ats].form_hints if ats in CLIENTS else {}


def site_label(ats: str) -> str:
    """How the app names a site: "Oracle", "Workday"."""
    return SITES[ats].label if ats in SITES else ats.capitalize()


def is_walk(posting_key: str) -> bool:
    """Forms gone through page by page (Workday, and every site in sites.py)."""
    ats = posting_key.partition(":")[0]
    return ats == "workday" or ats in SITES


def twin_id(ref: AtsRef, company: str) -> tuple | None:
    """What two links to one job have in common although their addresses differ: Greenhouse's
    job number (unique over all of Greenhouse), or a company's own job number."""
    if ref.ats in ("greenhouse", "ghpage"):
        return "greenhouse", (ref.job_id or "").rpartition("gh_jid=")[2]
    if ref.ats in ("icims", "avature", "successfactors") and company.strip():
        num = re.findall(r"\d{3,}", ref.job_id or "")
        return (ref.ats, company.strip().lower(), num[-1]) if num else None
    return None


__all__ = ["CORE", "GH_NO_BOARD", "NEW_SITES", "twin_id", "SITES", "allowed", "is_walk", "site_label", "AtsRef", "AtsClient", "FetchError", "TryLater", "JobDetails", "application_url", "clients",
           "detect", "form_hints", "normalize_url", "parse_key", "posting_key"]
