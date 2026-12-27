"""Your schools and jobs as separate facts, read from the resume once and kept.

Claude only says which words of the resume are which; every value is dropped unless those
words are in the resume, and months and years are read from them here.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date

from . import prompts
from .answer import _squash
from .client import cached_system

log = logging.getLogger(__name__)
VERSION = "history-v1"
EDUCATION = ("school", "degree", "field", "dates", "gpa", "city", "state", "country")
JOB = ("employer", "title", "dates", "city", "state", "country", "description")


def _item(names) -> dict:
    return {"type": "array", "items": {
        "type": "object", "properties": {n: {"anyOf": [{"type": "string"}, {"type": "null"}]} for n in names},
        "required": list(names), "additionalProperties": False}}


SCHEMA = {"type": "object", "properties": {"education": _item(EDUCATION), "jobs": _item(JOB),
                                           "skills": {"type": "array", "items": {"type": "string"}}},
          "required": ["education", "jobs", "skills"], "additionalProperties": False}
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
WHEN = re.compile(r"\b(?P<name>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?\s*(?:'(?P<yy>\d\d)\b|(?P<y1>(?:19|20)\d\d)\b)?"
                  r"|\b(?P<num>0?[1-9]|1[0-2])\s*[/.-]\s*(?P<y2>(?:19|20)\d\d)\b|\b(?P<y4>(?:19|20)\d\d)\s*-\s*(?P<iso>0[1-9]|1[0-2])\b(?!\d)"
                  r"|\b(?P<y3>(?:19|20)\d\d)\b", re.I)
NOW = re.compile(r"\b(present|current(ly)?|now|today|ongoing|to date)\b", re.I)
EXPECTED = re.compile(r"\b(expected|anticipated|expecting|pursuing|in progress)\b", re.I)


def read_dates(text: str) -> tuple[list[tuple[int, int | None]], bool]:
    """("Jun 2023 - Present") -> ([(2023, 6)], True): the (year, month)s in it, and "until now"."""
    got: list[list] = []
    for m in WHEN.finditer(text or ""):
        year = m["y1"] or m["y2"] or m["y3"] or m["y4"] or (f"20{m['yy']}" if m["yy"] else None)
        month = next(i for i, n in enumerate(MONTHS, 1) if n.startswith(m["name"].lower())) if m["name"] else \
            int(m["num"] or m["iso"]) if m["num"] or m["iso"] else None
        got.append([int(year) if year else None, month])
    for i in range(len(got) - 2, -1, -1):                  # "May - Aug 2022"
        if got[i][0] is None:
            got[i][0] = got[i + 1][0]
    return [(y, m) for y, m in got if y], bool(NOW.search(text or ""))


def checked(data: dict, resume: str, today: date | None = None) -> dict:
    """Only what the resume says, with start, end and "current" worked out from its own words."""
    today = today or date.today()
    have = _squash(resume)
    words = set(re.findall(r"[a-z0-9.]+", resume.lower()))

    def said(v) -> str | None:
        v = " ".join((v or "").split())
        q = _squash(v)
        if not q:
            return None
        return v if (q in have if len(q) > 3 else v.lower().strip(".") in words or v.lower() in words) else None
    out: dict = {"education": [], "jobs": [], "skills": [s for s in (said(x) for x in data.get("skills") or []) if s]}
    for part, names in (("education", EDUCATION), ("jobs", JOB)):
        for raw in data.get(part) or []:
            e = {n: said(raw.get(n)) for n in names if n != "description"}
            if not (e["school"] if part == "education" else e["employer"] or e["title"]):
                continue
            if part == "jobs":
                e["description"] = "\n".join(x.strip() for x in (raw.get("description") or "").splitlines() if said(x)) or None
            when, now = read_dates(e["dates"] or "")
            e["current"] = now
            e["start"] = when[0] if len(when) > 1 or when and (now or part == "jobs") else None
            e["end"] = None if now else when[1] if len(when) > 1 else when[0] if when and part == "education" else None
            if part == "education":
                e["finished"] = None if e["end"] is None else \
                    not EXPECTED.search(e["dates"]) and (e["end"][0], e["end"][1] or 12) <= (today.year, today.month)
            out[part].append(e)
    return out


def history(ctx, resume: str, posting_key: str | None = None) -> dict:
    """{"education": [...], "jobs": [...], "skills": [...]}. Asked once for each resume."""
    if not (resume or "").strip():
        return checked({}, "")
    k = f"{VERSION}:{hashlib.sha256(resume.encode()).hexdigest()[:32]}"
    kept = ctx.ledger.note(k)
    if kept is None:
        res = ctx.llm.call("history", ctx.profile.llm.write_model, cached_system(prompts.load("history", resume=resume)),
                           "Copy out the education, jobs and skills.", schema=SCHEMA, posting_key=posting_key,
                           max_tokens=8000, effort="low")
        kept = json.dumps(res.data)
        ctx.ledger.keep_note(k, kept)
    return checked(json.loads(kept), resume)
