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
    "limits": ("Run & company limits", "How far a batch looks for jobs that pass, and how much of a run, "
                                       "and of a month, one company may take."),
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
    "review": ("Review & daily goal", "Your daily goal, when the next batch starts, and when to tell you."),
}
# shown, not edited here: (title, the command that changes it)
READ_ONLY: dict[str, tuple[str, str]] = {
    "visa": ("Work authorization", "autoapply setup preferences"),
    "sources": ("Job sources", "autoapply setup sources"),
    "resumes": ("Resumes", "autoapply setup resumes"),
}
HIDDEN = {"browser.headless", "fit.order"}
# shown folded under "Advanced": rarely changed
ADVANCED = {"browser.executable_path", "browser.autofill_timeout_s", "browser.workday_form_timeout_s",
            "browser.form_timeout_s", "browser.tab_max_age_min", "browser.page_timeout_s", "llm.server_fallback",
            "llm.pricing", "review.port", "mail.imap_host", "mail.wait_s", "workday.after_create_wait_s",
            "notifications.ping_group_threshold"}
# a field shown only while another one has a value: path -> (other path, value)
SHOWN_WHEN = {"filters.metros": ("filters.location", "metros")}


def _options() -> dict[str, dict]:
    """Values to pick from, by setting, each with how it is shown. Lists become checkboxes,
    single values a dropdown; a value already in your profile is always kept as an option."""
    from ..ats.sites import NEW_SITES, SITES
    from ..llm.client import KNOWN_PRICES
    from ..llm.score import ROLES
    from ..setup_wizard import TIERS
    role_names = {"ml-ai": "ML / AI", "devops-sre": "DevOps / SRE", "qa-test": "QA / test",
                  "fullstack": "Full stack"}
    n = lambda vals: {v: str(v) for v in vals}  # noqa: E731
    return {
        "filters.tiers": {t: {"intern": "Intern", "newgrad": "New grad", "experienced": "Experienced"}.get(t, t)
                          for t in TIERS},
        "filters.roles": {r: role_names.get(r, r[:1].upper() + r[1:]) for r in ROLES},
        "filters.location": {"us_or_remote": "Anywhere in the US, or remote", "metros": "Only some metro areas",
                             "remote_only": "Remote only"},
        "filters.ats_allowed": {"greenhouse": "Greenhouse", "ashby": "Ashby", "lever": "Lever",
                                "workday": "Workday", **{n: SITES[n].label for n in NEW_SITES}},
        "filters.per_company_cap": {None: "No cap", **n([1, 2, 3, 5, 10])},
        "fit.cutoff": n(range(40, 95, 5)),
        "fit.low_fit": {"hold": "Hold (fill later if the cutoff drops)", "skip": "Skip for good"},
        "limits.per_company_per_run": {None: "No limit", **n([1, 2, 3, 5])},
        "limits.company_max": {None: "Off", **n([1, 2, 3, 4, 5, 10])},
        "limits.company_days": {d: f"{d} days" for d in (7, 14, 30, 60, 90)},
        "limits.look_further": {1: "No: only the number asked", 2: "Up to 2× as many", 3: "Up to 3× as many",
                                5: "Up to 5× as many"},
        "browser.simplify_consent": {"essentials": "Essentials only", "accept": "Accept"},
        "browser.keep_tabs_max": n([0, 5, 10, 15, 20, 30, 45, 60]),
        "browser.wait_while_you_type_s": {0: "Off", **{v: f"{v} seconds" for v in (5, 10, 15, 30, 60)}},
        "llm.score_model": n(KNOWN_PRICES),
        "llm.write_model": n(KNOWN_PRICES),
        "llm.monthly_budget_usd": {v: f"${v}" for v in (5, 10, 20, 30, 50, 75, 100)},
        "schedule.mode": {"manual": "Off (I run it myself)", "daily": "Once a day", "twice_daily": "Twice a day"},
        "schedule.time_limit_hours": {h: f"{h} h" for h in (1, 2, 3, 4)},
        "schedule.limit": {None: "No limit", **n([10, 20, 30, 50, 75, 100])},
        "notifications.needs_input_ping": {"immediate": "A message for each", "summary_only": "Only in the run summary"},
        "review.daily_goal": {None: "No goal", **{v: f"{v} a day" for v in (5, 10, 15, 20, 25, 30, 40, 50, 75, 100)}},
        "review.prefill_at": {0: "When Ready and Needs input are empty",
                              **{v: f"When {v} or fewer are left" for v in (2, 3, 5, 8, 10)}},
        "review.notify_ready_at": {None: "Off", **{v: f"When {v} are Ready" for v in (1, 3, 5, 10, 15, 20)}},
    }
NEEDS_RESTART = {"review.port", "notifications.discord", "notifications.needs_input_ping",
                 "notifications.ping_group_threshold", "mail.enabled", "mail.imap_host"}

HELP: dict[str, str] = {
    "filters.tiers": "Job levels to apply to.",
    "filters.roles": "Kinds of roles to apply to.",
    "filters.location": "Where the job may be.",
    "fit.low_fit": "What happens to postings below the cutoff.",
    "notifications.needs_input_ping": "When an application needs your answers.",
    "filters.metros": "The metro areas, one per line (e.g. Seattle, Austin).",
    "filters.ats_allowed": ("Job sites to apply on. Workday also needs a Workday login. iCIMS, SuccessFactors, Taleo, "
                            "Avature, UKG, ADP and Dayforce often want an account: you sign in in the open tab, "
                            "then click Keep filling."),
    "filters.per_company_cap": "Most applications ever to one company.",
    "fit.cutoff": "Postings scoring below this are not filled (default 65).",
    "limits.per_company_per_run": "Postings filled per company in one run.",
    "limits.company_max": "Pause a company after this many applications sent within the days below.",
    "limits.company_days": "The window for the limit above, in days.",
    "limits.look_further": ("When fewer than the number you asked for pass (below the cutoff, removed, "
                            "blockers), score more jobs until that many can be filled. More Claude calls."),
    "work.relocate": "“Are you willing to relocate?”",
    "work.anywhere_in_us": "“Are you open to any of our US locations?”",
    "work.onsite": "“Are you able to work on-site / in office 5 days a week?”",
    "work.hybrid": "“Are you able to work hybrid?”",
    "work.remote": "“Are you looking for remote work?”",
    "work.relocation_assistance": "“Will you need relocation assistance?”",
    "work.only_resume_employers": "Every employer you have had is on your resume, so “Have you worked for "
                                  "<company>?” is No when the resume does not name it.",
    "browser.parallel_tabs": "Forms open at once. With Fill all at once, Simplify fills them all together.",
    "browser.parallel_fill": "Simplify fills every open form at once, not one at a time in front. The tool's copy of "
                             "Simplify is changed so it keeps filling in background tabs; off restores it.",
    "browser.executable_path": "Use another Chromium instead of Playwright's. Usually empty.",
    "browser.simplify_consent": "How Simplify's “Before you autofill” card is answered on each browser start.",
    "browser.autofill_timeout_s": "Seconds Simplify gets to fill a form.",
    "browser.workday_form_timeout_s": "Seconds a whole Workday application may take.",
    "browser.form_timeout_s": "Seconds one application may take before it goes to Stuck.",
    "browser.keep_tabs_max": "Filled forms kept open for review; past this, approving refills the form.",
    "browser.tab_max_age_min": "Minutes a kept form stays usable; older ones are refilled on approval.",
    "browser.wait_while_you_type_s": "While you work in a filled form, a batch opens no new tab until you pause this long.",
    "browser.page_timeout_s": "Seconds a page may take to load.",
    "llm.score_model": "Model that scores fit.",
    "llm.write_model": "Model that writes answers and cover letters.",
    "llm.monthly_budget_usd": "Runs stop before any Claude call once this month's spend reaches this.",
    "llm.server_fallback": "Let the API fall back to another model when the write model refuses.",
    "llm.parallel_calls": "Scoring calls at once (1-8).",
    "llm.pricing": "Prices per model; empty uses the built-in table.",
    "schedule.times": "When it runs (the second time is for twice a day).",
    "schedule.time_limit_hours": "Longest a scheduled run may take.",
    "schedule.limit": "Applications per scheduled run.",
    "notifications.discord": "Send run summaries and alerts to your Discord webhook.",
    "notifications.ping_group_threshold": "More Needs-input applications than this in a run go in one message.",
    "testing.never_submit": "Never click Submit, in every run and review (like --test).",
    "review.port": "Port of this page on your PC.",
    "review.daily_goal": "Applications to send each day. The header shows how far you are, and your streak "
                         "of days that reached it.",
    "review.prefill_at": "When the next automatic batch starts. Starting before the queue is empty keeps "
                         "something to review, but Approve waits while a batch fills.",
    "review.notify_ready_at": "A desktop notification (and chime) once this many applications are Ready.",
    "workday.create_accounts": "Create the Workday account with your login when a company refuses it.",
    "workday.after_create_wait_s": "Seconds to wait after creating an account before signing in.",
    "mail.enabled": "Read security codes and Workday links from your mailbox.",
    "mail.imap_host": "Your mail server (Gmail: imap.gmail.com).",
    "mail.show_codes": "Show a popup with the company, the code and how long ago when a job site emails you one.",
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


def _small_range(info) -> tuple[int, int] | None:
    """(ge, le) of an int field whose range is short enough for a dropdown."""
    lo = next((m.ge for m in info.metadata if getattr(m, "ge", None) is not None), None)
    hi = next((m.le for m in info.metadata if getattr(m, "le", None) is not None), None)
    return (lo, hi) if lo is not None and hi is not None and hi - lo <= 12 else None


LABELS = {"ats_allowed": "Job sites", "per_company_cap": "Most ever per company",
          "per_company_per_run": "Per company, per run", "company_max": "Pause a company after",
          "company_days": "Within", "look_further": "Look further when few pass", "keep_tabs_max": "Filled forms kept open", "wait_while_you_type_s": "Wait while I fill a form", "parallel_tabs": "Forms open at once", "parallel_fill": "Fill all at once",
          "parallel_calls": "Scoring calls at once", "only_resume_employers": "Only resume employers",
          "anywhere_in_us": "Anywhere in the US", "low_fit": "Below the cutoff",
          "daily_goal": "Daily goal", "prefill_at": "Start the next batch", "notify_ready_at": "Tell me"}


def _label(name: str) -> str:
    if name in LABELS:
        return LABELS[name]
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
    options = _options()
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
            base, opts = ("text" if kind in ("choice", "multi", "lines") else kind), options.get(path)
            if opts is None and kind == "int" and _small_range(info):
                lo, hi = _small_range(info)
                opts = {v: str(v) for v in range(lo, hi + 1)}
            if opts is None and kind in ("choice", "multi"):
                opts = {c: str(c) for c in choices}
            if path == "schedule.times":
                kind = "times"
            elif opts is not None and kind == "lines":
                kind, base = "multi", "text"
            elif opts is not None and kind != "multi":
                kind = "select"
            pairs = []
            if opts is not None:
                opts = dict(opts)
                for v in (value if isinstance(value, list) else [value]):   # yours is always an option
                    if v not in opts and not (v is None and not nullable):
                        opts[v] = "Not set" if v is None else str(v)
                if nullable and None not in opts and kind == "select":
                    opts = {None: "Not set", **opts}
                pairs = [("" if v is None else _text(v, base), label) for v, label in opts.items()]
            rows.append({"path": path, "label": _label(field), "kind": kind, "base": base, "choices": pairs,
                         "nullable": nullable, "value": value, "text": _text(value, "lines" if kind in ("lines", "times") else base),
                         "yaml": _yaml(value) if kind == "readonly" else "", "advanced": path in ADVANCED,
                         "when": SHOWN_WHEN.get(path), "default": field not in mine, "help": HELP.get(path, "")})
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
        return [_typed(v, row["base"]) for v, _ in row["choices"] if v in raw]
    if kind == "times":
        times = raw if isinstance(raw, list) else [raw]
        return [t.strip() for t in times if t and t.strip()]
    raw = raw.strip() if isinstance(raw, str) else raw
    if kind == "select":
        if raw not in [v for v, _ in row["choices"]]:
            raise SettingsError(f"{label}: choose one of the options.")
        if raw == "":
            return None
        return _parse({**row, "kind": row["base"], "nullable": False}, raw)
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


def _typed(v: str, base: str):
    try:
        return int(v) if base == "int" else float(v) if base == "float" else v
    except ValueError:
        return v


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
            raw = form.getlist(name) if row["kind"] in ("multi", "times") else (form.get(name) or "")
            new = _parse(row, raw)
            if row["kind"] == "multi" and sorted(map(str, new)) == sorted(map(str, row["value"])):
                continue                          # the same picks (the page lists them in its own order)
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
