"""Jobs and schools that a form keeps as entries: open one, fill it, save it (Oracle).

The site reads your resume into them but leaves holes ("Fields to fix: 3"). Each entry is
opened, matched to the job or school in your resume, completed from it and saved. One that
your resume has and the page lacks is added. What the resume does not say is asked on the
card, by entry ("Acme, Engineer: End Date"), and typed in when the page is filled again.
"""
from __future__ import annotations

import asyncio
import logging
import re

from ..llm.history import MONTHS, history, read_dates
from ..normalize import normalize_question
from .anysite import _stuck, best_option, click, dropdown_options, fill_any, look, _close_list  # first: address uses it
from .address import STATES, _lines, _pick, plain
from .fields import Field

log = logging.getLogger(__name__)
TILE = "[data-profile-item-tile]"
ADD = ".apply-flow-profile-item-tile__new-tile, .work-and-education-timeline-add-button"
SAVE = ".save-btn, [data-qa='addTileItemDialogButton'], [data-qa='addTimelineItemDialogButton']"
MAX_ENTRIES = 12
READ = r"""([tile, add, save]) => {
  const seen = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const text = e => (e.innerText || '').trim();
  const kind = (e, t) => {
    const qa = (e.closest('[data-qa^="profileItem"], [data-qa^="add"]') || e).getAttribute('data-qa') || '';
    const n = (qa.match(/\d+$/) || [''])[0];
    if (n) return {106: 'education', 129: 'jobs', 134: 'skills'}[n] || 'other';
    return !t ? '' : /educat|school|degree/i.test(t) ? 'education' : /experience|employ|job|work/i.test(t) ? 'jobs' : /skill/i.test(t) ? 'skills' : 'other';
  };
  const bad = e => e.getAttribute('data-profile-item-invalid') === 'true';
  const tiles = [], adds = [];
  document.querySelectorAll(tile).forEach((e, i) => { if (seen(e)) tiles.push({i, text: text(e), bad: bad(e), kind: kind(e, '')}); });
  document.querySelectorAll(add).forEach((e, i) => {
    if (seen(e)) adds.push({i, kind: kind(e, text(e)), bad: bad(e)}); });
  const s = [...document.querySelectorAll(save)].find(seen);
  let keys = null, said = [];
  if (s) {
    const box = s.closest('[role=dialog], .standard-apply-flow-timeline-form, .profile-item-container') || s.closest('form') || document.body;
    keys = [...new Set([...box.querySelectorAll('[data-aa-key]')].map(e => e.getAttribute('data-aa-key')))];
    said = [...box.querySelectorAll('.input-row__validation, [role=alert]')].filter(seen).map(text).filter(Boolean);
  }
  return {tiles, adds, keys, said};
}"""

# what an entry's question asks for. The first that fits counts
ASKS = (
    (None, r"supervisor|manager|reason|salary|phone|url|website|e ?mail|type|function|industry|minor|comment|may we|contact|address"),
    ("start", r"start|from\b|begin"), ("end", r"end\b|to\b|graduation date|date (awarded|acquired|completed)|(degree|completion) date"),
    ("current", r"\bcurrent|present\b|still (work|employ)|currently"),
    ("country", r"country"), ("state", r"state|province|region"), ("city", r"city|town|location"),
    ("gpa", r"\bgpa\b|grade point|average grade"), ("finished", r"graduated|(degree|did you) (completed|complete|received|earned|obtained|graduate)|completed"),
    ("description", r"responsibilit|description|duties|achievement|accomplishment|summary"),
    ("field", r"major|field|area of study|discipline|concentration|speciali[sz]ation|subject"),
    ("school", r"school|university|college|institution|establishment"),
    ("degree", r"degree|qualification|education level|level of education"),
    ("title", r"title|position|role"), ("employer", r"employer|company|organi[sz]ation"), ("skill", r"skill"))
ASKS = tuple((n, re.compile(rf"\b({p})", re.I)) for n, p in ASKS)
LEVELS = (("doctor", r"ph\.? ?d|doctor|d\.phil|\bj\.?d\b|\bm\.?d\b"),
          ("master", r"master|\bm\.? ?(s|a|sc|eng|tech|ed|phil|b\.? ?a|c\.? ?a)\b\.?|\bmba\b"),
          ("bachelor", r"bachelor|\bb\.? ?(s|a|sc|eng|tech|e|com|b\.? ?a|c\.? ?a)\b\.?|undergraduate degree"),
          ("associate", r"associate|\ba\.? ?(s|a|a\.? ?s)\b\.?"),
          ("school", r"high school|secondary|\bged\b|diploma"))
LEVELS = tuple((n, re.compile(p, re.I)) for n, p in LEVELS)
FULL = {"ms": "master of science", "msc": "master of science", "ma": "master of arts", "mba": "master of business administration",
        "meng": "master of engineering", "mtech": "master of technology", "bs": "bachelor of science", "bsc": "bachelor of science",
        "ba": "bachelor of arts", "be": "bachelor of engineering", "beng": "bachelor of engineering", "btech": "bachelor of technology",
        "bba": "bachelor of business administration", "phd": "doctor of philosophy"}
SMALL = {"at", "the", "of", "in", "and", "inc", "llc", "ltd", "corp", "corporation", "co", "company", "a"}


def asks(label: str) -> str | None:
    q = normalize_question(re.sub(r"\s(month|year)\s*\*?$", "", label, flags=re.I))
    return next((n for n, p in ASKS if p.search(q)), None)


def level(text: str) -> str | None:
    return next((n for n, p in LEVELS if p.search(text or "")), None)


def _words(text: str) -> set[str]:
    return {w for w in plain(text).split() if w not in SMALL}


def same_name(a: str | None, b: str | None) -> bool:
    x, y = _words(a or ""), _words(b or "")
    return bool(x and y) and (x == y or min(len(x), len(y)) > 1 and (x <= y or y <= x))


def pick_degree(mine: str, options: list[str]) -> list[str]:
    """The options that say this degree: one when it is clear, several when only you can tell."""
    full = FULL.get(re.sub(r"[^a-z]", "", mine.lower()), plain(mine))
    norm = {o: re.sub(r"\bs\b", "", FULL.get(re.sub(r"[^a-z]", "", o.lower()), plain(o))) for o in options}
    norm = {o: " ".join(n.split()) for o, n in norm.items()}
    exact = [o for o, n in norm.items() if n == full]
    if exact:
        return exact[:1]
    lv = level(mine) or level(full)
    near = [o for o in options if lv and (level(o) or level(norm[o])) == lv]
    plain_level = [o for o in near if re.fullmatch(rf"{lv}s?( ?s)?( degree| or equivalent)?( or equivalent)?", norm[o])]
    return plain_level[:1] or near


def school_spellings(name: str) -> list[str]:
    """What to type into a list of schools: "X University at Y" may stand there as "X University - Y"."""
    m = re.match(r"(.+?)(?:\s+at\s+|\s*,\s*|\s+[-\u2013]\s+)(.+)$", name)
    out = [name, *([f"{m[1]} - {m[2]}", f"{m[1]}, {m[2]}", f"{m[1]} at {m[2]}", f"{m[1]} {m[2]}", m[1]] if m else []), " ".join(name.split()[:3])]
    return list(dict.fromkeys(out))


def matching(text: str, items: list[dict], taken: set[int]) -> int | None:
    """Which job or school of your resume an entry on the page is."""
    flat, best = f" {plain(text)} ", (0, None)
    here = _words(text)
    lines = [x for x in (re.sub(r"[\d/ .\u2013-]+(present)?$", "", y.strip(), flags=re.I) for y in text.splitlines())
             if x and not re.match(r"fields? to fix", x, re.I)]
    for i, e in enumerate(items):
        if i in taken:
            continue
        name = e.get("school") or e.get("employer") or ""
        n = _words(name)
        score = 3 if n and n <= here else 0
        title = e.get("title") or e.get("field") or ""
        titled = bool(title) and f" {plain(title)} " in flat
        score += 2 if titled else 0
        rest = [x for x in lines if plain(x) != plain(title)]
        if not score > 2 and titled and (not rest or e.get("school") and all(plain(x) == "other" for x in rest)):
            score += 1                                      # its school is "Other" there, or the name is what lacks
        if e.get("start") and any(tuple(d) == tuple(e["start"]) for d in read_dates(text)[0]):
            score += 2
        if score >= 3 and score > best[0]:
            best = (score, i)
    return best[1]


def name_of(e: dict | None, text: str) -> str:
    if e:
        return ", ".join(x for x in (e.get("employer") or e.get("school"), e.get("title") or e.get("degree")) if x)[:80]
    lines = [x.strip() for x in text.splitlines() if x.strip() and not re.match(r"fields? to fix", x.strip(), re.I)]
    return ", ".join(lines[:2])[:80] or "New entry"


class _Entry:
    """The entry whose form is open now."""

    def __init__(self, ctx, page, run, root, name: str, facts: dict):
        self.ctx, self.page, self.run, self.root, self.name, self.facts = ctx, page, run, root, name, facts
        self.plan: dict[str, object] = {}
        self.choices: dict[str, list[str]] = {}

    def label(self, base: str, when: bool = False) -> str:
        return f"{self.name}: {base}" + (" (month and year)" if when else "")

    def given(self, base: str, kind: str, when: bool = False):
        """Your own answer for this entry, from the card or from the time before."""
        e = self.run.known.get((normalize_question(self.label(base, when)), kind))
        return e if e and e.get("value") else None

    def note(self, base: str, kind: str, value: str, source: str, f: Field, when: bool = False) -> None:
        from .fill import PlanEntry
        lab = self.label(base, when)
        key = "entry:" + normalize_question(lab)
        self.plan[key] = PlanEntry(key, lab, kind, value, source, f.required, evidence=self.facts.get("dates") if when else None)

    async def fields(self) -> tuple[list[Field], list[str]]:
        lk = await look(self.page, self.run.hints, applied=True)
        now = await read(self.root)
        keys = set(now["keys"] or [])
        return [f for f in lk.fields if f.key in keys and f.visible and f.kind != "file" and f.label.strip()], now["said"]

    async def _list(self, f: Field, typed: list[str], good, choose=None) -> str | None:
        """Pick from a list: the first line that `good` accepts (or the one `choose` takes of them)."""
        if f.kind in ("select", "radio", "buttons"):
            fit = [o for o in f.options if good(o)]
            fit = choose(fit) if choose else fit
            if len(fit) == 1 or fit and not choose:
                await fill_any(self.page, f, fit[0])
                return fit[0]
            self.choices[f.key] = fit
            return None
        for n, text in enumerate(typed):
            fit = list(dict.fromkeys(await _lines(f, text, good, 1.5 if n else 3, all_of_them=choose is not None)))
            fit = choose(fit) if choose else fit[:1]
            if len(fit) == 1 and await _pick(f, fit[0]):
                return fit[0]
            if len(fit) > 1:
                self.choices[f.key] = fit
            await _close_list(self.page, self.root)
        if f.input_type != "button":
            await self.root.locator(f'[data-aa-key="{f.key}"]').first.fill("")
        return None

    async def _when(self, group: list[Field], base: str, which: str) -> bool:
        """A date in two lists (month, year) or one box. False: it did not go in."""
        mine = self.given(base, "text", True)
        value = (read_dates(mine["value"])[0] or [None])[0] if mine else self.facts.get(which)
        if not value or which == "end" and self.facts.get("current") and not mine:
            return True
        year, month = value
        ok = True
        for f in group:
            part = (re.search(r"(month|year)\s*\*?$", f.label, re.I) or [""])[0].lower().strip(" *")
            if part == "year":
                ok &= bool(await self._list(f, [str(year)], lambda x: x.strip() == str(year)))
            elif part == "month" and month:
                full = MONTHS[month - 1]
                ok &= bool(await self._list(f, [full.title(), full[:3].title(), f"{month:02d}"],
                                            lambda x: plain(x) in (full, full[:3], str(month), f"{month:02d}")))
            elif not part and month:
                await fill_any(self.page, f, f"{month:02d}/01/{year}" if f.input_type in ("date", "month") else f"{month:02d}/{year}")
        said = f"{MONTHS[month - 1].title()} {year}" if month else str(year)
        self.note(base, "text", said, mine["source"] if mine else "claude", group[0], True)
        return ok

    async def _one(self, f: Field, what: str | None) -> bool:
        """False: there is an answer, but it did not go in."""
        base = f.label.strip(" *")
        mine = self.given(base, f.kind)
        value = mine["value"] if mine else self.facts.get(what) if what else None
        if f.kind == "checkbox":
            yes = normalize_question(str(value)) in ("yes", "true", "checked") if mine else value is True
            if yes and f.empty:
                await fill_any(self.page, f, "yes")
                self.note(base, f.kind, "Yes", mine["source"] if mine else "claude", f)
            return True
        if isinstance(value, bool):
            value = "Yes" if value else "No"
        if not value:
            return True
        value = str(value)
        listed = f.kind in ("combobox", "select", "radio", "buttons")
        if not f.empty and not (mine and mine["source"] == "user" and normalize_question(f.value) != normalize_question(value)):
            return True
        if not listed:
            if f.max_length and len(value) > f.max_length:       # whole lines only
                cut = value[: f.max_length + 1]
                value = cut.rsplit("\n", 1)[0] if "\n" in cut else cut.rsplit(" ", 1)[0]
            await fill_any(self.page, f, value)
            await asyncio.sleep(0.1)
            if not (await self.root.locator(f'[data-aa-key="{f.key}"]').first.input_value()).strip():
                return False                               # drawn again just then
        elif mine:
            await fill_any(self.page, f, value)
        elif what == "degree":
            value = await self._list(f, ["", (level(value) or value).title()], lambda x: bool(pick_degree(value, [x])),
                                     lambda xs: pick_degree(str(self.facts["degree"]), xs))
        elif what in ("school", "employer"):
            mine_is, asked = _words(value), school_spellings(value) if what == "school" else [value]
            initials = re.search(r"\b[A-Z]{2,5}\b", value)       # "UNC": listed under its full name, so not "Other"
            value = await self._list(f, asked, lambda x: _words(x) == mine_is)
            if not value and not initials and what == "school":
                value = await self._list(f, ["Other"], lambda x: plain(x) in ("other", "other not listed", "not listed"))
        elif what == "state":
            full = STATES.get(value.lower(), value.lower())
            value = await self._list(f, [full.title(), value], lambda x: plain(x.split(",")[0], "state") == full)
        elif what == "country":
            names = {"united states", "united states of america", "usa", "us"}
            names = names if plain(value) in names else {plain(value)}
            value = await self._list(f, ["United States" if len(names) > 1 else value], lambda x: plain(x) in names)
        else:
            value = await self._list(f, [value], lambda x: best_option(value, [x]) is not None)
        if value:
            self.note(base, f.kind, value, mine["source"] if mine else "claude", f)
        return bool(value)

    async def fill(self) -> None:
        tried: dict[str, int] = {}
        for _ in range(4):                                 # an answer can bring up another question or draw a list again
            now = (await self.fields())[0]
            for f in now:                                  # it went in, and the page dropped it again
                if f.empty and tried.get(f.key) == 2 and "entry:" + normalize_question(self.label(f.label.strip(" *"))) in self.plan:
                    tried[f.key] = 1
            new = [f for f in now if tried.get(f.key, 0) < 2]
            if not new:
                return
            dates: dict[str, list[Field]] = {}

            async def attempt(group: list[Field], what) -> None:
                try:
                    ok = await what
                except Exception as e:  # noqa: BLE001 - tried once more, then asked when it is required
                    log.debug("%s: %s", self.label(group[0].label), str(e).splitlines()[0][:150])
                    ok = False
                for f in group:
                    tried[f.key] = tried.get(f.key, 0) + (2 if ok else 1)
            # whether you still work there first: it decides about the end date. A state's list follows its country
            for f in sorted(new, key=lambda f: {"current": 0, "country": 1}.get(asks(f.label) or "", 2)):
                what = asks(f.label)
                if what in ("start", "end") and f.kind != "checkbox":
                    if f.empty:
                        dates.setdefault(re.sub(r"\s(month|year)\s*\*?$", "", f.label, flags=re.I).strip(" *"), []).append(f)
                    else:
                        tried[f.key] = 2
                    continue
                await attempt([f], self._one(f, what))
            for base, group in dates.items():
                await attempt(group, self._when(group, base, asks(base)))

    async def save(self, leave_open: bool = False) -> bool:
        """Save it. False: the site wants something that you must say (run.missing). An entry that
        you had open stays open then (`leave_open`): what you typed is in it."""
        from .fill import _missing
        before = (await read(self.root))["said"]
        await self.root.locator(SAVE).locator("visible=true").first.click(timeout=8000)
        for i in range(80):
            await asyncio.sleep(0.12)
            now = await read(self.root)
            if now["keys"] is None:
                self.run.plan.extend(self.plan.values())
                return True
            if now["said"] and i > (8 if now["said"] != before else 25):
                break
        fields, said = await self.fields()
        told = " ".join(normalize_question(s) for s in said)
        asked: dict[str, dict] = {}
        for f in fields:
            base = re.sub(r"\s(month|year)\s*\*?$", "", f.label, flags=re.I).strip(" *")
            when = asks(base) in ("start", "end") and f.kind != "checkbox"
            q = normalize_question(base)
            named = bool(q) and f"the {q} field" in told or bool(q) and re.search(rf"\b{re.escape(q)}\b.*\b(required|valid|before|after|enter)", told)
            if base in asked or f.kind == "checkbox" and not f.required or not (named or f.required and f.empty):
                continue
            why = "your resume does not say" if f.empty else next((s for s in said if q in normalize_question(s)), "the site does not take this")
            if when:
                m = {**_missing(f, why), "kind": "text", "answer_kind": "short_text", "options": []}
            else:
                if f.kind == "combobox" and not f.options:
                    f.options = self.choices.get(f.key) or await dropdown_options(self.page, f)
                m = _missing(f, why)
            lab = self.label(base, when)
            if not f.empty and not when:
                m["suggested"] = f.value
            asked[base] = {**m, "key": "entry:" + normalize_question(lab), "label": lab, "question": normalize_question(lab),
                           "required": True, "no_bank": True}
        if not asked:
            raise _stuck("finish_by_hand", f"{self.name}: {('; '.join(said) or 'the entry could not be saved')[:200]}. Correct it in the "
                         "open tab and save it there, then click Keep filling")
        self.run.missing.extend(asked.values())
        if not leave_open:
            await self.close()                              # nothing of it is kept, so nothing is recorded
        return False

    async def close(self) -> None:
        b = self.root.locator(".cancel-btn").locator("visible=true").first
        try:
            if await b.count():
                await b.click(timeout=4000)
            else:
                await self.page.keyboard.press("Escape")
            await asyncio.sleep(0.3)
        except Exception as e:  # noqa: BLE001
            log.debug("the entry did not close: %s", type(e).__name__)


async def is_open(root) -> bool:
    try:
        return (await read(root))["keys"] is not None
    except Exception:  # noqa: BLE001
        return False


async def read(root) -> dict:
    return await root.evaluate(READ, [TILE, ADD, SAVE])


async def _open(page, run, root, button) -> bool:
    """Click it, close the note some employers show first, and wait for the entry's form."""
    await button.click(timeout=8000)
    was = None
    for _ in range(30):
        await asyncio.sleep(0.25)
        lk = await look(page, run.hints, applied=True)      # marks the fields that read() then names
        if lk.notice is not None:
            await click(page, lk.notice)
            continue
        keys = (await read(root))["keys"]
        if keys and keys == was:                            # all there: nothing was drawn since the last look
            return True
        was = keys
    return False


def _saved(run, name: str) -> bool:
    """It was put on this page before, going on now: when it is gone, you removed it."""
    return any(e["key"].startswith(f"entry:{normalize_question(name)} ") and e.get("source") != "user" for e in run.old)


async def _complete(e: _Entry, button, edit: bool = False) -> bool:
    """Open, fill and save one entry. False: it did not work, and the entry is as it was."""
    from .fill import Stuck
    try:
        if edit:                                            # its pencil shows while the pointer is on it
            await button.scroll_into_view_if_needed(timeout=5000)
            await button.hover(timeout=5000)
            await asyncio.sleep(0.2)
            pencil = button.locator("[class*='__edit-']").locator("visible=true").first
            button = pencil if await pencil.count() else button
        if not await _open(e.page, e.run, e.root, button):
            log.info("    %s did not open", e.name)
            return False
        await e.fill()
        if not edit and not e.plan:                         # nothing went in: no empty entry
            await e.close()
            return False
        await e.save()
        return True
    except Stuck:
        raise
    except Exception as x:  # noqa: BLE001 - one entry; the others go on, and the site says what lacks
        log.info("    %s could not be filled: %s", e.name, str(x).splitlines()[0][:150])
        await e.close()
        return False


async def fill_entries(ctx, page, lk, run) -> bool:
    """Complete the jobs, schools and skills of the page that is showing. True: it had some."""
    root = lk.root
    if root is None or not run.hints.get("entries"):
        return False
    try:
        now = await read(root)
    except Exception:  # noqa: BLE001 - a page in between
        return False
    if not now["tiles"] and not now["adds"] and now["keys"] is None:
        return False
    run.step("filling your jobs and education")
    try:
        mine = await asyncio.to_thread(history, ctx, run.resume_text, run.key)
    except Exception as e:  # noqa: BLE001 - no budget, no network: what is required is asked
        log.warning("    could not read the jobs and education from your resume: %s", str(e).splitlines()[0][:150])
        mine = {"education": [], "jobs": [], "skills": []}
    people = {k: [dict(e) for e in mine[k]] for k in ("education", "jobs")}
    for e in (*people["education"], *people["jobs"]):
        if not e.get("country") and plain(e.get("state") or "", "state") in STATES.values():
            e["country"] = "United States"                  # "Aurora, IL" says so
    if now["keys"] is not None:                             # one was left open: by you, or by a stop
        e = _Entry(ctx, page, run, root, "The open entry", {})
        fields, _ = await e.fields()
        text = "\n".join(f.value for f in fields if f.value)
        for k in people:
            if (i := matching(text, people[k], set())) is not None:
                e.name, e.facts = name_of(people[k][i], text), people[k][i]
        await e.fill()
        if not await e.save(leave_open=True):
            return True
        now = await read(root)

    taken: dict[str, set[int]] = {"education": set(), "jobs": set()}
    strange = {"education": 0, "jobs": 0}
    count = len(now["tiles"])
    for n in range(min(count, MAX_ENTRIES * 2)):
        now = await read(root)
        if n >= len(now["tiles"]):
            break
        t = now["tiles"][n]
        kinds = [t["kind"]] if t["kind"] in people else [] if t["kind"] else ["education", "jobs"]
        hit = next(((k, i) for k in kinds if (i := matching(t["text"], people[k], taken[k])) is not None), None)
        if hit:
            taken[hit[0]].add(hit[1])
        else:
            for k in kinds:
                strange[k] += 1
        if not t["bad"] and (hit is None or run.old):       # complete, and nothing to add to it
            continue
        facts = people[hit[0]][hit[1]] if hit else {}
        e = _Entry(ctx, page, run, root, name_of(facts, t["text"]), facts)
        run.step(f"filling {e.name}")
        await _complete(e, root.locator(TILE).nth(t["i"]), edit=True)

    now = await read(root)
    for k in ("education", "jobs", "skills"):
        add = next((a for a in now["adds"] if a["kind"] == k), None)
        if add is None:
            continue
        if k == "skills":
            todo = [{"skill": s} for s in mine["skills"][:5]] if add["bad"] else []
        elif strange[k]:                                    # an entry that may be the one that seems to lack
            todo = []
        else:
            todo = [e for i, e in enumerate(people[k]) if i not in taken[k] and not _saved(run, name_of(e, ""))][:MAX_ENTRIES]
        for facts in todo:
            now = await read(root)
            add = next((a for a in now["adds"] if a["kind"] == k), None)
            if add is None:
                break
            e = _Entry(ctx, page, run, root, facts.get("skill") or name_of(facts, ""), facts)
            run.step(f"adding {e.name}")
            if not await _complete(e, root.locator(ADD).nth(add["i"])):
                break
    return True
