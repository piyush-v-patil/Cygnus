"""The Settings page of the review app: every setting, with the value in use, editable.

Each field is built from the profile model itself (config.py), so a new setting shows
up here without a change to this file. Simple values (yes/no, choices, numbers, text,
lists) are edited in place. Only what you change is written to profile.yaml, through
the same validated, backed-up merge as `autoapply setup <part>`.

Your work-authorization answers, job sources and resumes are shown but not edited
here: setup confirms visa answers before saving them, checks sources and reads resume
files, so those stay with `autoapply setup preferences|sources|resumes`.
"""
from __future__ import annotations

import types
import typing
from typing import Any, Literal, Union

import yaml
from pydantic import BaseModel, ValidationError

from ..config import Profile, read_yaml

# section -> (title, what it is for)
SECTIONS: dict[str, tuple[str, str]] = {
    "filters": ("What to apply to", "Which postings are looked at, before any Claude call."),
    "fit": ("Fit score", "Claude scores each posting 0-100 against your resume."),
    "limits": ("Company limits", "How much of a run, and of a month, one company may take."),
    "work": ("Work-preference answers", "Standing answers to work-preference questions on forms. "
                                        "“Ask me” sends the question to Needs input."),
    "browser": ("Browser", "The tool's browser and how long a form may take."),
    "llm": ("Claude", "Models, budget and how many scoring calls run at once."),
    "schedule": ("Schedule", "Automatic runs (Windows Task Scheduler). After a change, run "
                             "`autoapply schedule install` once so the task picks it up."),
    "notifications": ("Notifications", "Discord messages."),
    "mail": ("Mailbox", "Read-only mailbox for security codes and Workday emails "
                        "(`autoapply mail login` saves the app password)."),
    "workday": ("Workday", "Applying on Workday (`autoapply workday login` saves the login)."),
    "testing": ("Testing", ""),
    "review": ("Review page", ""),
}
# shown, not edited here: (title, the command that changes it)
READ_ONLY: dict[str, tuple[str, str]] = {
    "visa": ("Work authorization", "autoapply setup preferences"),
    "sources": ("Job sources", "autoapply setup sources"),
    "resumes": ("Resumes", "autoapply setup resumes"),
}
HIDDEN = {"browser.headless", "fit.order"}
NEEDS_RESTART = {"review.port", "notifications.discord", "notifications.needs_input_ping",
                 "notifications.ping_group_threshold", "mail.enabled", "mail.imap_host"}

HELP: dict[str, str] = {
    "filters.tiers": "Job tiers to apply to, one per line (newgrad, experienced, ...).",
    "filters.roles": "Role families to apply to, one per line.",
    "filters.location": "us_or_remote: anywhere in the US or remote · metros: only the metros below · "
                        "remote_only: remote postings only.",
    "filters.metros": "With location = metros: the metro areas, one per line.",
    "filters.ats_allowed": "Job sites to apply on. Workday also needs a Workday login.",
    "filters.per_company_cap": "Most applications ever to one company. Empty = no cap.",
    "fit.cutoff": "Postings scoring below this are not filled (default 65).",
    "fit.low_fit": "Below the cutoff: hold = park it (filled later if the cutoff drops) · skip = drop it for good.",
    "limits.per_company_per_run": "Postings filled per company in one run. Empty = no limit.",
    "limits.company_max": "Pause a company after this many applications sent within the days below. Empty = off.",
    "limits.company_days": "The window for the limit above, in days.",
    "work.relocate": "“Are you willing to relocate?”",
    "work.anywhere_in_us": "“Are you open to any of our US locations?”",
    "work.onsite": "“Are you able to work on-site / in office 5 days a week?”",
    "work.hybrid": "“Are you able to work hybrid?”",
    "work.remote": "“Are you looking for remote work?”",
    "work.relocation_assistance": "“Will you need relocation assistance?”",
    "work.only_resume_employers": "Every employer you have had is on your resume, so “Have you worked for "
                                  "<company>?” is No when the resume does not name it.",
    "browser.parallel_tabs": "Forms open at once. Simplify fills the front one; Claude works on the others.",
    "browser.executable_path": "Use another Chromium instead of Playwright's. Usually empty.",
    "browser.simplify_consent": "How Simplify's “Before you autofill” card is answered on each browser start.",
    "browser.autofill_timeout_s": "Seconds Simplify gets to fill a form.",
    "browser.workday_form_timeout_s": "Seconds a whole Workday application may take.",
    "browser.form_timeout_s": "Seconds one application may take before it goes to Stuck.",
    "browser.keep_tabs_max": "Filled forms kept open for review; past this, approving refills the form.",
    "browser.tab_max_age_min": "Minutes a kept form stays usable; older ones are refilled on approval.",
    "browser.page_timeout_s": "Seconds a page may take to load.",
    "llm.score_model": "Model that scores fit.",
    "llm.write_model": "Model that writes answers and cover letters.",
    "llm.monthly_budget_usd": "Runs stop before any Claude call once this month's spend reaches this.",
    "llm.server_fallback": "Let the API fall back to another model when the write model refuses.",
    "llm.parallel_calls": "Scoring calls at once (1-8).",
    "llm.pricing": "Prices per model; empty uses the built-in table.",
    "schedule.mode": "manual = no automatic runs.",
    "schedule.times": "Run times, HH:MM, one per line (two for twice_daily).",
    "schedule.time_limit_hours": "Longest a scheduled run may take.",
    "schedule.limit": "Applications per scheduled run. Empty = no limit.",
    "notifications.discord": "Send run summaries and alerts to your Discord webhook.",
    "notifications.needs_input_ping": "immediate = a message per Needs-input application · "
                                      "summary_only = only in the run summary.",
    "notifications.ping_group_threshold": "More Needs-input applications than this in a run go in one message.",
    "testing.never_submit": "Never click Submit, in every run and review (like --test).",
    "review.port": "Port of this page on your PC.",
    "workday.create_accounts": "Create the Workday account with your login when a company refuses it.",
    "workday.after_create_wait_s": "Seconds to wait after creating an account before signing in.",
    "mail.enabled": "Read security codes and Workday links from your mailbox.",
    "mail.imap_host": "Your mail server (Gmail: imap.gmail.com).",
    "mail.wait_s": "Seconds to wait for an email to arrive.",
}


class SettingsError(ValueError):
    """What was typed is not a valid setting. Message is user-facing."""


# ------------------------------------------------------------------ field kinds --
def _kind(ann) -> tuple[str, list, bool]:
    """(kind, choices, nullable) for a model field's type."""
    args = typing.get_args(ann)
    nullable = False
    if typing.get_origin(ann) in (Union, types.UnionType):
        nullable = type(None) in args
        rest = [a for a in args if a is not type(None)]
        if len(rest) != 1:
            return "readonly", [], nullable
        ann, args = rest[0], typing.get_args(rest[0])
    origin = typing.get_origin(ann)
    if origin is Literal:
        return "choice", list(args), nullable
    if origin is list:
        inner = args[0] if args else Any
        if typing.get_origin(inner) is Literal:
            return "multi", list(typing.get_args(inner)), nullable
        return ("lines", [], nullable) if inner is str else ("readonly", [], nullable)
    if ann is bool:
        return "bool", [], nullable
    if ann is int:
        return "int", [], nullable
    if ann is float:
        return "float", [], nullable
    if ann is str:
        return "text", [], nullable
    return "readonly", [], nullable


def _label(name: str) -> str:
    for end, unit in (("_s", " (seconds)"), ("_min", " (minutes)"), ("_usd", " (USD)")):
        if name.endswith(end):
            name = name[: -len(end)] + unit
            break
    words = name.replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def _text(value, kind: str) -> str:
    """How a value is shown in its input."""
    if value is None:
        return ""
    if kind == "lines":
        return "\n".join(str(v) for v in value)
    if kind == "bool":
        return "true" if value else "false"
    if kind == "float" and float(value).is_integer():
        return str(int(value))
    return str(value)


def _yaml(value) -> str:
    return yaml.safe_dump(value, sort_keys=False, allow_unicode=True, width=10_000).strip()


def sections(profile: Profile, given: dict) -> list[dict]:
    """Everything the page shows: editable sections first, then the read-only ones."""
    out = []
    for name, (title, about) in SECTIONS.items():
        model: BaseModel = getattr(profile, name)
        mine = given.get(name) if isinstance(given.get(name), dict) else {}
        rows = []
        for field, info in type(model).model_fields.items():
            path = f"{name}.{field}"
            if path in HIDDEN:
                continue
            kind, choices, nullable = _kind(info.annotation)
            value = getattr(model, field)
            if isinstance(value, BaseModel):
                value = value.model_dump(mode="json")
            elif isinstance(value, dict):
                value = {k: v.model_dump(mode="json") if isinstance(v, BaseModel) else v for k, v in value.items()}
            rows.append({"path": path, "label": _label(field), "kind": kind, "choices": choices,
                         "nullable": nullable, "value": value, "text": _text(value, kind),
                         "yaml": _yaml(value) if kind == "readonly" else "",
                         "default": field not in mine, "help": HELP.get(path, "")})
        out.append({"name": name, "title": title, "about": about, "rows": rows, "editable": True})
    for name, (title, command) in READ_ONLY.items():
        value = getattr(profile, name)
        dumped = ([v.model_dump(mode="json", exclude_defaults=True) for v in value] if isinstance(value, list)
                  else value.model_dump(mode="json"))
        out.append({"name": name, "title": title, "about": f"Change with `{command}` in PowerShell.",
                    "rows": [], "editable": False, "yaml": _yaml(dumped)})
    return out


# ------------------------------------------------------------------ saving --
def _parse(row: dict, raw: str | list[str]):
    """The value typed into a field, as the setting's type. SettingsError if it is not one."""
    kind, label = row["kind"], row["label"]
    if kind == "multi":
        picked = [c for c in row["choices"] if c in raw]
        return picked
    raw = raw.strip() if isinstance(raw, str) else raw
    if kind == "lines":
        return [line.strip() for line in raw.splitlines() if line.strip()]
    if raw == "":
        if row["nullable"]:
            return None
        if kind == "text":
            return ""
        raise SettingsError(f"{label}: needs a value.")
    if kind == "bool":
        if raw not in ("true", "false"):
            raise SettingsError(f"{label}: choose Yes or No.")
        return raw == "true"
    if kind == "choice":
        if raw not in [str(c) for c in row["choices"]]:
            raise SettingsError(f"{label}: choose one of {', '.join(map(str, row['choices']))}.")
        return raw
    if kind == "int":
        try:
            return int(raw)
        except ValueError:
            raise SettingsError(f"{label}: a whole number, please.") from None
    if kind == "float":
        try:
            return float(raw)
        except ValueError:
            raise SettingsError(f"{label}: a number, please.") from None
    return raw


def changes(profile: Profile, given: dict, form) -> dict:
    """The settings the form changed, as a partial profile.yaml. `form` has getlist()."""
    seen = set(form.getlist("seen"))
    partial: dict = {}
    for sec in sections(profile, given):
        if not sec["editable"]:
            continue
        for row in sec["rows"]:
            if row["kind"] == "readonly" or row["path"] not in seen:
                continue
            name = "f:" + row["path"]
            raw = form.getlist(name) if row["kind"] == "multi" else (form.get(name) or "")
            new = _parse(row, raw)
            if new != row["value"]:
                section, field = row["path"].split(".", 1)
                partial.setdefault(section, {})[field] = new
    return partial


def check(paths, partial: dict) -> None:
    """SettingsError naming the setting, if the changed profile would not load."""
    from ..setup_wizard import _merge
    merged = _merge(read_yaml(paths.profile) or {}, partial)
    try:
        Profile.model_validate(merged)
    except ValidationError as e:
        err = e.errors()[0]
        where = ".".join(str(p) for p in err.get("loc", ()))
        raise SettingsError(f"Not saved: {where}: {err.get('msg', 'not valid')}.") from None


def restart_note(partial: dict) -> str:
    hit = [f"{s}.{f}" for s, fields in partial.items() for f in fields if f"{s}.{f}" in NEEDS_RESTART]
    return (" " + ", ".join(hit) + " take effect the next time you start Cygnus.") if hit else ""
