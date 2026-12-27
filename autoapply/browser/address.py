"""An address whose parts are lists that depend on each other (Oracle and sites like it).

The ZIP list offers "60504, Aurora, DuPage, IL": picking that line fills the city,
county and state too, while picking a state empties everything below it. So the ZIP comes
first, and a line is picked only when your own details leave exactly one. When they do not
(a ZIP can lie in two counties), you are asked for the county.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

from .anysite import _close_list, _option_texts, _sel, OPTIONS
from .fields import Field

log = logging.getLogger(__name__)
AREA = ("zip", "city", "county", "state")
STATES = dict(p.split(":") for p in (
    "al:alabama|ak:alaska|az:arizona|ar:arkansas|ca:california|co:colorado|ct:connecticut|de:delaware|dc:district of columbia"
    "|fl:florida|ga:georgia|hi:hawaii|id:idaho|il:illinois|in:indiana|ia:iowa|ks:kansas|ky:kentucky|la:louisiana|me:maine"
    "|md:maryland|ma:massachusetts|mi:michigan|mn:minnesota|ms:mississippi|mo:missouri|mt:montana|ne:nebraska|nv:nevada"
    "|nh:new hampshire|nj:new jersey|nm:new mexico|ny:new york|nc:north carolina|nd:north dakota|oh:ohio|ok:oklahoma"
    "|or:oregon|pa:pennsylvania|ri:rhode island|sc:south carolina|sd:south dakota|tn:tennessee|tx:texas|ut:utah|vt:vermont"
    "|va:virginia|wa:washington|wv:west virginia|wi:wisconsin|wy:wyoming").split("|"))


def plain(text: str, name: str = "") -> str:
    t = " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split())
    if name == "state":
        return STATES.get(t, t)
    if name == "county":
        return re.sub(r" (county|parish)$", "", t)
    if name == "zip":
        return re.sub(r"^(\d{5}) \d{4}$", r"\1", t)
    return t


def same(name: str, a: str, b: str) -> bool:
    return bool(plain(a, name)) and plain(a, name) == plain(b, name)


def parts(line: str) -> list[str]:
    return [p.strip() for p in line.split(",") if p.strip()]


def fitting(name: str, lines: list[str], facts: dict) -> list[str]:
    """The lines of `name`'s list that your details allow."""
    out = [x for x in lines if parts(x) and same(name, parts(x)[0], facts[name])]
    for other in ("state", "city", "county"):
        if other == name or not facts.get(other):
            continue
        keep = [x for x in out if any(same(other, p, facts[other]) for p in parts(x)[1:])]
        if keep or other == "state" and any(len(parts(x)) > 1 for x in out):      # another state: never yours
            out = keep
    return out


def counties(lines: list[str], facts: dict) -> list[str]:
    """What the lines differ in, when that is one name each (the county)."""
    left = [[p for p in parts(x)[1:] if not any(facts.get(n) and same(n, p, facts[n]) for n in ("state", "city"))]
            for x in lines]
    names = [r[0] for r in left if len(r) == 1]
    return sorted(set(names)) if len(names) == len(lines) and len(set(names)) == len(lines) else []


def this_street(line: str, facts: dict) -> bool:
    """A suggested address that is yours: house number, street and ZIP (or city and state)."""
    mine = re.match(r"\s*(\d+)\w*\s+(\S+(?:\s+\S+)?)", facts.get("address") or "")
    if not mine:
        return False
    ps = parts(line)
    street = any((m := re.match(r"(\d+)\w*\s+(.+)", p)) and m[1] == mine[1] and plain(m[2]).startswith(plain(mine[2])) for p in ps)
    ps += [re.sub(r"\s*\d{5}(-\d{4})?$", "", p) for p in ps] + re.findall(r"\b\d{5}(?:-\d{4})?$|\b\d{5}(?=,)", line)   # "IL 60504"
    has = {n: any(same(n, p, facts[n]) for p in ps) for n in ("zip", "city", "state") if facts.get(n)}
    return street and (has["zip"] if "zip" in has else bool(has.get("city") and has.get("state")))


async def _lines(f: Field, text: str, good, wait_s: float, all_of_them: bool = True) -> list[str]:
    """Type into a list that is looked up as you type; what it offers once `good` says it is there."""
    loc = f.root.locator(_sel(f.key)).first
    await loc.click(timeout=8000)
    if f.input_type != "button":
        await loc.fill("")
        await loc.press_sequentially(text[:80], delay=15)
    got: list[str] = []
    end = time.monotonic() + wait_s                        # by the clock: a list of 500 is slow to read
    while time.monotonic() < end:
        await asyncio.sleep(0.1)
        got = await _option_texts(f.root)
        if any(good(x) for x in got):
            if all_of_them:
                await asyncio.sleep(0.4)                   # the rest of the list
                got = await _option_texts(f.root)
            return [x for x in got if good(x)]
    return []


async def _pick(f: Field, line: str) -> bool:
    opts = f.root.locator(OPTIONS)
    i = await opts.evaluate_all(
        "(els, line) => els.findIndex(e => (e.innerText || e.textContent || '').replace(/\\s+/g, ' ').trim() === line)", line)
    if i < 0:
        return False
    try:
        # by its words too: the list may have been drawn again since
        await opts.nth(i).filter(has_text=line).click(timeout=5000)
    except Exception:  # noqa: BLE001
        return False
    return True


async def _street(page, f: Field, facts: dict) -> bool:
    """Your street, in a box that suggests addresses. True: the site took its own entry of
    your address, which fills the rest."""
    loc = f.root.locator(_sel(f.key)).first
    # the building's number without a letter: "120B" is in no list of addresses
    ask = re.sub(r"^\s*(\d+)[a-z]\b", r"\1", facts["address"], flags=re.I)
    ask = re.split(r",|\b(?:apt|unit|suite|ste|apartment)\b|#", ask, maxsplit=1, flags=re.I)[0].strip()
    mine = await _lines(f, ask, lambda x: this_street(x, facts), 5)
    took = bool(mine) and await _pick(f, mine[0])
    if took:
        await asyncio.sleep(1)
    for _ in range(3):                                     # your own words stay (with the apartment)
        if (await loc.input_value()).strip() == facts["address"]:
            break
        await loc.fill(facts["address"], timeout=5000)
        await asyncio.sleep(0.8)
        await _close_list(page, f.root)
        await loc.dispatch_event("blur")
        await asyncio.sleep(0.3)
    return took


def _names(fields: list[Field]) -> dict[str, Field]:
    from .anysite import contact_name
    out: dict[str, Field] = {}
    for f in fields:
        n = contact_name(f.label, f.autocomplete) if f.visible and f.kind in ("combobox", "text") else None
        if n in (*AREA, "address"):
            out.setdefault(n, f)
    return out


def linked(fields: list[Field]) -> dict[str, Field]:
    """The address fields by name, when its ZIP and city are lists you type into."""
    by = _names(fields)
    ok = all(n in by and by[n].kind == "combobox" and by[n].input_type != "button" for n in ("zip", "city"))
    return by if ok else {}


async def fill_linked(page, fields: list[Field], facts: dict, read) -> tuple[dict[str, Field], list[str]]:
    """Fill them. `read()` reads the page's fields again. Returns (the fields as they are now,
    the counties to choose from when only you can tell)."""
    by = linked(fields)
    ask: list[str] = []

    async def settle(want: tuple[str, ...], wait_s: float) -> None:
        nonlocal by
        for _ in range(int(wait_s / 0.5)):
            await asyncio.sleep(0.5)
            by = linked(await read()) or by
            if all(n not in by or not by[n].empty for n in want):
                return

    street = by.get("address")
    if street is not None and facts.get("address") and street.empty:
        try:
            if street.kind != "combobox":
                await street.root.locator(_sel(street.key)).first.fill(facts["address"], timeout=8000)
            elif await _street(page, street, facts):
                await settle(AREA, 8)
        except Exception as e:  # noqa: BLE001 - a list that closed or was drawn again: the ZIP says as much
            log.debug("the address suggestions did not work: %s", type(e).__name__)
        by = linked(await read()) or by
    if facts.get("zip") and not by["zip"].empty and not same("zip", by["zip"].value.split(",")[0], facts["zip"]):
        by["zip"].value = ""                               # the site's guess is another place
    for name in AREA:
        f = by.get(name)
        if f is None or not f.empty or not facts.get(name) or f.kind != "combobox":
            continue
        try:
            typed = facts[name].split(",")[0].strip()
            lines = await _lines(f, typed, lambda x, n=name: bool(parts(x)) and same(n, parts(x)[0], facts[n]), 5)
            if not lines and name == "state":              # its list may say IL, or Illinois
                full = plain(typed, "state")
                other = next((k.upper() for k, v in STATES.items() if v == full), "") if len(typed) > 2 else full.title()
                lines = await _lines(f, other, lambda x: bool(parts(x)) and same("state", parts(x)[0], full), 5) if other else []
            fit = list(dict.fromkeys(fitting(name, lines, facts)))
            if len(fit) == 1 and await _pick(f, fit[0]):
                await settle(tuple(n for n in AREA[AREA.index(name):]), 6)
                continue
            await _close_list(page, f.root)
            await f.root.locator(_sel(f.key)).first.fill("")
            if len(fit) > 1 and "county" in by and (ask := counties(fit, facts)):
                break
            log.info("    %s: %s", f.label, f"{len(fit)} entries fit" if fit else "your entry is not in its list")
        except Exception as e:  # noqa: BLE001
            log.debug("%s: %s", f.label, type(e).__name__)
    by = linked(await read()) or by
    return by, ask
