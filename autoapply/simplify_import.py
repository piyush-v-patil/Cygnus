"""Bring what you already told Simplify into Cygnus.

- Saved answers: Simplify keeps the answers you gave on past forms (simplify.jobs > Copilot >
  Saved answers). New ones go into the answer bank, so Cygnus fills those questions itself
  instead of asking you. Answers you already have in Cygnus are kept as they are, and
  work-authorization, visa and self-identification questions are left out: your profile
  answers those.
- Profile: Simplify fills "authorized to work in the US" and "need sponsorship" from its own
  profile. Cygnus corrects a wrong one on each form; here the two are compared once, so the
  source can be fixed at simplify.jobs.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from .config import Answer, AnswerBank, Profile
from .normalize import normalize_question
from .questions import protected

log = logging.getLogger(__name__)

YES_NO = {"yes", "no"}
LONG_AT = 200          # a "text" answer longer than this is stored as long text


@dataclass
class ImportPlan:
    new: list[tuple[str, str, str]] = field(default_factory=list)       # (question, kind, answer)
    have: int = 0            # you already have an answer to it in Cygnus
    protected: int = 0       # work authorization, visa, self-identification: your profile answers it
    unusable: int = 0        # archived, empty, or several choices at once

    def summary(self) -> str:
        parts = [f"{len(self.new)} new answer{'s' if len(self.new) != 1 else ''} added"]
        if self.have:
            parts.append(f"{self.have} you already had (kept yours)")
        if self.protected:
            parts.append(f"{self.protected} legal/self-ID left to your profile")
        if self.unusable:
            parts.append(f"{self.unusable} archived, empty or multi-choice skipped")
        return "; ".join(parts)


def _text(v) -> str | None:
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return " ".join(v.split()) if "\n" not in v else v.strip()
    return None


def entry(item: dict) -> tuple[str, str, str] | None:
    """(question, kind, answer) for one Simplify saved answer, or None when it cannot be used."""
    if item.get("archived"):
        return None
    title = _text(item.get("question_title"))
    raw = item.get("answer")
    if isinstance(raw, list):
        raw = [x for x in raw if _text(x)]
        if len(raw) != 1:
            return None
        raw = raw[0]
    ans = _text(raw)
    if not title or not ans:
        return None
    qtype = str(item.get("question_type") or "text").lower()
    choices = [c for c in (_text(c) for c in item.get("answer_choices") or []) if c]
    if qtype == "textarea":
        kind = "long_text"
    elif qtype in ("radio", "select", "checkbox", "dropdown", "combobox"):
        yn = ans.lower() in YES_NO and (not choices or {c.lower() for c in choices} <= YES_NO)
        kind = "yes_no" if yn else "choice"
    else:
        kind = "long_text" if len(ans) > LONG_AT or "\n" in ans else "short_text"
    return title, kind, ans


def plan_import(bank: AnswerBank, items: list[dict]) -> ImportPlan:
    plan = ImportPlan()
    known = {a.question for a in bank.items}
    for item in items:
        e = entry(item)
        if e is None:
            plan.unusable += 1
            continue
        title, kind, ans = e
        q = normalize_question(title)
        if protected(title):
            plan.protected += 1
        elif q in known:
            plan.have += 1
        else:
            known.add(q)
            plan.new.append(e)
    return plan


def apply_import(bank: AnswerBank, plan: ImportPlan) -> int:
    """Add the plan's new answers to the bank (one save). Returns how many were added."""
    for title, kind, ans in plan.new:
        bank.items.append(Answer(question=normalize_question(title), original=title, kind=kind, answer=ans,
                                 source="simplify"))
    if plan.new:
        bank.save()
    return len(plan.new)


def visa_notes(candidate: dict | None, profile: Profile) -> list[str]:
    """Where Simplify's profile disagrees with your Cygnus visa answers (empty when they agree
    or Simplify's profile does not say)."""
    if not candidate:
        return []
    v = profile.visa
    authorized = v.status != "needs_sponsorship_now"
    needs = v.status == "needs_sponsorship_now" or (v.status != "citizen_gc" and v.needs_sponsorship_future)
    out = []
    auth = candidate.get("work_auth_us")
    if isinstance(auth, bool) and auth != authorized:
        out.append(f"Simplify's profile says you are {'' if auth else 'not '}authorized to work in the US; "
                   f"your Cygnus answers say you are{'' if authorized else ' not'}.")
    spon = candidate.get("sponsorship")
    if isinstance(spon, bool) and spon != needs:
        out.append(f"Simplify's profile says you {'need' if spon else 'do not need'} visa sponsorship; "
                   f"your Cygnus answers say you {'need' if needs else 'do not need'} it (now or later).")
    return out


def who(candidate: dict | None) -> str:
    if not candidate:
        return ""
    name = " ".join(x for x in (candidate.get("first_name"), candidate.get("last_name")) if isinstance(x, str) and x)
    email = candidate.get("email") if isinstance(candidate.get("email"), str) else ""
    return re.sub(r"\s+", " ", f"{name} <{email}>" if name and email else name or email).strip()


@dataclass
class ImportResult:
    added: int = 0
    plan: ImportPlan | None = None
    visa: list[str] = field(default_factory=list)
    account: str = ""
    error: str | None = None

    def message(self) -> str:
        bits = []
        if self.plan is not None:
            bits.append("From Simplify" + (f" ({self.account})" if self.account else "") + ": "
                        + self.plan.summary() + ".")
        if self.error:
            bits.append(f"Saved answers could not be read: {self.error}")
        if self.visa:
            bits.append("Check your Simplify profile (simplify.jobs > Profile): " + " ".join(self.visa)
                        + " Cygnus corrects these answers on each form, but fixing Simplify stops the mismatch.")
        elif self.account:
            bits.append("Simplify's work authorization and sponsorship answers match yours.")
        return " ".join(bits) or "Simplify returned nothing to import."


async def import_from_simplify(ctx, context) -> ImportResult:
    """Read Simplify's saved answers and profile in the tool's browser and import them."""
    from .browser.simplify import saved_data
    data = await saved_data(context)
    res = ImportResult(error=data.get("error"), visa=visa_notes(data.get("candidate"), ctx.profile),
                       account=who(data.get("candidate")))
    if data.get("answers") or not res.error:
        res.plan = plan_import(ctx.answers, data.get("answers") or [])
        if res.plan.new:
            p = ctx.paths.answers
            if p.exists():                       # the previous file, as Answers page edits keep it
                p.with_name("answers.yaml.bak").write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
        res.added = apply_import(ctx.answers, res.plan)
    log.info("Simplify import: %s", res.message())
    return res
