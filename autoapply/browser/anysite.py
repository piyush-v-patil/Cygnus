"""One form filler for every site in ats/sites.py: read a page, fill it, go on to the next.

    look()  what the page is (a job page, a form, a sign-in, a code step, ...), its
            questions and its buttons, over all its frames and open shadow roots (anyscan.js)
    walk()  from any of those pages to the one with the Submit button, filling as it goes:
            Simplify first where it knows the site, then your earlier answers, your contact
            details from earlier forms, your visa answers, and Claude for what is left

It stops, with the tab open for you, at a sign-in, a CAPTCHA, a question only you can
answer, and always before Submit: a button that may send the application is never clicked
here (submit.py does that, after Approve). What the buttons mean comes from their words;
the selectors in sites.py only help to find them.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from importlib import resources

from ..ats import detect, form_hints, parse_key
from ..ledger import NEEDS_INPUT, READY
from ..normalize import key_slug, normalize_question
from .ahead import Ahead
from .fields import CHOICE_KINDS, NAVIGATED, Field, FillError, _set_checked, fill_field, safe_screenshot
from .workday import NeedsInputError, ReviewFirst, in_front, known_answers  # noqa: F401 - part of this interface

log = logging.getLogger(__name__)
SCAN_JS = resources.files(__package__).joinpath("anyscan.js").read_text(encoding="utf-8")
MAX_PAGES = 15
SKIP_FRAMES = re.compile(r"recaptcha|hcaptcha|turnstile|captcha|google(tagmanager|syndication|-analytics)|doubleclick"
                         r"|facebook\.|linkedin\.|youtube|vimeo|intercom|drift\.|hotjar|zendesk|chrome-extension", re.I)

# ------------------------------------------------------- what buttons say --
OTHER_WAY = re.compile(r"linked ?in|indeed|google|facebook|apple\b|microsoft|\bseek\b|xing|whatsapp|wechat|dropbox"
                       r"|^apply with$|one ?drive|\bsso\b|refer|share|save (this )?job|later|alert|talent (community|network)", re.I)
APPLY = re.compile(r"^(easy |quick |start (to )?)?apply\b.{0,30}$|^i.?m interested$|^start (your |my |the |an )?application$"
                   r"|^(fill (out|in)|complete) (the |an )?application( form)?$|^continue (your |my )?application$", re.I)
MANUALLY = re.compile(r"manual|without (a |an )?(resume|cv|account|sign)|from scratch|fill (out|in)", re.I)
NEXT = re.compile(r"^(save (and|&) )?(next|continue|proceed)\b.{0,30}$|^go to next\b.{0,20}$"
                  r"|^(save (and|&) )?review( (my|your|and|&) .{0,24}| application)?$", re.I)
SENDS = re.compile(r"\bsubmit\b|\bsend\b|\bfinish\b|\bcomplete\b|\bapply\b", re.I)
SUBMIT = re.compile(r"\bsubmit\b|^send( (my|your|the))?( application)?$|^(finish|complete)( (my|your|the))?( application)?$", re.I)
SUBMIT_APPLY = re.compile(r"^apply( now| for this (job|position|role))?$", re.I)
GUEST = re.compile(r"\bguest\b|(continue|apply|proceed) without (an? )?(account|sign|log|regist)|skip (sign|log|regist)", re.I)
UPLOAD = re.compile(r"^(upload|attach|add|choose|select|browse)\b.{0,24}\b(resume|cv|file|from (my )?(computer|device))\b"
                    r"|^(upload|attach) ?(resume|cv)?$", re.I)
NO_COOKIES = re.compile(r"^(reject|decline|refuse|deny)( all)?( (optional|non-?essential|additional))?( cookies)?$"
                        r"|^(accept |allow |use )?(only )?(strictly )?(necessary|essential|required)( cookies)?( only)?$", re.I)
NOTICE_OK = re.compile(r"^(ok|okay|got it|i understand|understood|continue|close|dismiss)$", re.I)
ALREADY = re.compile(r"(you(’|'| ha)ve )?already (applied|submitted (an|your) application)|you have applied (to|for) this", re.I)
# a page that checks for a person before it shows the site (Cloudflare and the like)
CHECKING = re.compile(r"(performing|completing) (a )?security (verification|check)|verify(ing)? (that )?you are (a )?human"
                      r"|checking your browser|just a moment|press (&|and) hold|are you a robot", re.I)
DOWN = re.compile(r"(temporarily|currently) (unavailable|down)|unplanned outage|(scheduled|under|down for) maintenance"
                  r"|service unavailable|bad gateway|gateway time-?out", re.I)
CAPTCHA = ("iframe[src*='hcaptcha.com'][src*='challenge'], iframe[title*='challenge' i], "
           "iframe[src*='recaptcha/api2/bframe'], iframe[src*='captcha-delivery.com']")


@dataclass
class Button:
    root: object
    selector: str
    text: str
    off: bool = False

    def locator(self):
        return self.root.locator(self.selector).first


@dataclass
class Look:
    """One reading of a page."""
    state: str = "loading"       # form | job | login | code | captcha | applied | submitted | loading
    fields: list[Field] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    page_errors: list[str] = field(default_factory=list)
    heads: list[str] = field(default_factory=list)
    step: str = ""
    url: str = ""
    root: object = None          # the frame the form is in
    apply: Button | None = None
    next: Button | None = None
    submit: Button | None = None
    guest: Button | None = None
    upload: Button | None = None
    cookies: Button | None = None
    notice: Button | None = None  # the OK of a message that lies over the page

    @property
    def final(self) -> bool:
        """The page whose button sends the application."""
        return self.state == "form" and self.submit is not None and self.next is None

    @property
    def questions(self) -> list[Field]:
        return [f for f in self.fields if f.visible and f.kind != "file"]

    @property
    def mark(self) -> tuple:
        """What tells one page of a form from the next."""
        return (self.url.split("#")[0], self.step, tuple(self.heads[:3]), tuple(f.key for f in self.fields if f.visible))

    def name(self, n: int) -> str:
        return self.step or (self.heads[0][:60] if self.heads else f"page {n}")


SENT = re.compile(r"thank(s| you) for (your|submitting|completing)\b.{0,40}\bapplication|(we|have) (have )?received your application"
                  r"|application (was |has been |is )?(successfully )?(received|submitted|sent)\b", re.I)


def _stuck(reason: str, detail: str):
    from .fill import Stuck
    return Stuck(reason, detail)


# -------------------------------------------------------------------- look --
async def _frames(page) -> list:
    """The page and the frames in it that are big enough to hold a form."""
    out = [page.main_frame]
    for fr in page.frames[1:]:
        if fr.is_detached() or not fr.url or fr.url == "about:blank" and not fr.parent_frame or SKIP_FRAMES.search(fr.url):
            continue
        try:
            box = await (await fr.frame_element()).bounding_box()
        except Exception:  # noqa: BLE001 - it went away meanwhile
            continue
        if box and box["width"] >= 200 and box["height"] >= 100:
            out.append(fr)
    return out


async def _scan(root, arg: dict) -> dict | None:
    for i in range(3):
        try:
            return await asyncio.wait_for(root.evaluate(SCAN_JS, arg), 15)
        except asyncio.TimeoutError:
            return None
        except Exception as e:  # noqa: BLE001 - Playwright's Error type
            if not any(n in str(e) for n in NAVIGATED) or i == 2:
                if any(n in str(e) for n in (*NAVIGATED, "closed", "detached")):
                    return None
                raise
            await asyncio.sleep(0.5)
    return None


def _field(r: dict, root) -> Field:
    return Field(key=r["key"], label=r["label"], kind=r["kind"], required=bool(r.get("required")),
                 options=r.get("options") or [], value=r.get("value") or "", visible=bool(r.get("visible", True)),
                 input_type=r.get("input_type") or "", max_length=r.get("max_length"), accept=r.get("accept") or "",
                 autocomplete=r.get("autocomplete") or "",
                 signature=bool(r.get("signature")), root=root)


# a button's words, also when it is a web component that draws them in its shadow root
TEXT_JS = """el => el.innerText || el.value || el.getAttribute('aria-label')
  || (el.shadowRoot ? [...el.shadowRoot.children].filter(c => c.tagName !== 'STYLE').map(c => c.innerText || '').join(' ') : '')"""


async def _first_visible(root, selector: str) -> Button | None:
    if not selector:
        return None
    try:
        loc = root.locator(selector)
        for i in range(min(await loc.count(), 6)):
            el = loc.nth(i)
            if await el.is_visible():
                text = " ".join((await el.evaluate(TEXT_JS) or "").split())
                return Button(root, f"{selector} >> nth={i}", text, not await el.is_enabled())
    except Exception:  # noqa: BLE001 - the page re-renders, or the selector does not fit it
        pass
    return None


async def look(page, hints: dict, applied: bool = False) -> Look:
    """Read the page. `applied`: its Apply button was clicked already."""
    from .submit import OTP_JS, SUCCESS_TEXT, SUCCESS_URL
    lk = Look(url=page.url)
    scans, taken = [], []
    for fr in await _frames(page):
        s = await _scan(fr, {"container": hints.get("container") or "", "error": hints.get("error") or "", "taken": taken})
        if s is None:
            continue
        taken += [f["key"] for f in s["fields"]]
        scans.append((fr, s))
    if not scans:
        return lk
    # the form's frame is the one with the most questions (the page itself on a tie)
    lk.root, main = max(scans, key=lambda x: sum(f["visible"] for f in x[1]["fields"]))
    if not main["fields"]:
        lk.root, main = next(((r, s) for r, s in scans[1:] if any(APPLY.match(b["text"]) for b in s["buttons"])), scans[0])
    for fr, s in scans:
        lk.fields += [_field(f, fr) for f in s["fields"]]
        lk.errors.update(s["errors"])
        lk.heads += s["heads"]
    lk.page_errors, lk.step = main["page_errors"], main["step"]

    def said(rx, *also, among=None, skip=None):
        """The first button whose words match."""
        for fr, s in (among or ([(lk.root, main)] + [x for x in scans if x[0] is not lk.root])):
            for b in s["buttons"]:
                if rx.search(b["text"]) and not OTHER_WAY.search(b["text"]) and not (skip and skip.search(b["text"])) \
                        and all(t(b) for t in also):
                    return Button(fr, f'[data-aa-btn="{b["n"]}"]', b["text"], b["off"])
        return None

    content = lambda b: not b["furniture"]  # noqa: E731
    here = [(lk.root, main)]
    questions = [f for f in lk.fields if f.visible and f.kind != "file"]
    files = [f for f in lk.fields if f.kind == "file" and f.visible]
    lk.cookies = said(NO_COOKIES, lambda b: b["furniture"])
    lk.notice = said(NOTICE_OK, lambda b: b["notice"])
    lk.guest = said(GUEST)
    lk.upload = said(UPLOAD, content, among=here)
    lk.next = await _first_visible(lk.root, hints.get("next", "")) or said(
        NEXT, content, lambda b: not b["link"], among=here, skip=SENDS)
    if lk.next and SUBMIT.search(lk.next.text):                 # one button, named by its step
        lk.next = None
    lk.submit = await _first_visible(lk.root, hints.get("submit", "")) or said(
        SUBMIT, content, lambda b: not b["link"], among=here)
    if lk.submit and NEXT.match(lk.submit.text) and not SENDS.search(lk.submit.text):
        lk.next, lk.submit = lk.next or lk.submit, None
    apply = await _first_visible(lk.root, hints.get("apply", ""))
    by_words = [b for b in (said(APPLY, content, lambda b: bool(MANUALLY.search(b["text"]))), apply, said(APPLY, content),
                            said(APPLY)) if b]
    lk.apply = by_words[0] if by_words else None

    # ---- which kind of page
    if not lk.fields and not lk.apply and CHECKING.search("\n".join(lk.heads)):
        return lk                                               # often passes by itself: "loading"
    for fr, _ in scans:
        cap = fr.locator(CAPTCHA)
        try:
            if any([await cap.nth(i).is_visible() for i in range(min(await cap.count(), 4))]):
                lk.state = "captcha"
                return lk
        except Exception:  # noqa: BLE001
            pass
    form = bool(files) or len(questions) >= 3 or bool(questions and (lk.next or lk.submit))
    if form and lk.apply and not files and len(questions) < 3 and not applied:
        form = False                                            # a job page with a "job alerts" box
    in_form = said(APPLY, content, lambda b: b["form"] and not b["link"], among=here) if questions and not form else None
    if in_form:                                                 # a short form whose Apply button sends it
        form, lk.submit, lk.apply = True, in_form, None
    success = hints.get("success")
    if success and not files:
        for fr, _ in scans:
            if await _first_visible(fr, success):
                lk.state = "submitted"
                return lk
    heads = "\n".join(lk.heads)
    sent = SUCCESS_TEXT.search(heads) or SENT.search(heads) or SUCCESS_URL.search(page.url or "")
    if not form and sent and not lk.apply and not lk.submit:
        lk.state = "submitted"
        return lk
    if not form and ALREADY.search(heads):
        lk.state = "applied"
        return lk
    if len(questions) <= 10:
        for fr, _ in scans:
            try:
                if await fr.evaluate(OTP_JS):
                    lk.state, lk.root = "code", fr
                    return lk
            except Exception:  # noqa: BLE001
                pass
    if any(s["passwords"] for _, s in scans):
        lk.state = "login"
        return lk
    # a review page has no questions, only what you answered and the button
    if form or not lk.apply and (lk.submit or lk.next):
        if lk.submit is None and lk.next is None:
            lk.submit = said(SUBMIT_APPLY, lambda b: not b["link"], among=here)
        lk.state = "form"
    elif lk.apply:
        lk.state = "job"
    return lk


async def wait_look(page, hints: dict, timeout_s: float, applied: bool = False) -> Look:
    """look() once the page has settled: the same thing seen twice in a row."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    last = None
    while True:
        lk = await look(page, hints, applied)
        if lk.cookies is not None:
            with contextlib.suppress(Exception):          # only in the way; it may be gone by itself
                await click(page, lk.cookies)
            await asyncio.sleep(0.4)
            lk.cookies = None
        if lk.state != "loading" and not asleep(lk, hints) and last is not None and (last.state, last.mark) == (lk.state, lk.mark):
            return lk
        if loop.time() >= deadline:
            return lk
        last = lk
        await asyncio.sleep(0.6)


def asleep(lk: Look, hints: dict) -> bool:
    """The site is still loading a part of this page (it shows that by a grey Next)."""
    return bool(hints.get("sleeps") and lk.next is not None and lk.next.off)


async def _awake(page, lk: Look, hints: dict) -> Look:
    """Wait for a grey Next: it wakes up once the page is complete, or has loaded. (A grey Submit
    there may only mean that an answer of yours is missing: no long wait for that.)"""
    slow = hints.get("sleeps")
    deadline = asyncio.get_running_loop().time() + (60 if slow and lk.next is not None else 4)

    def grey() -> bool:
        b = lk.next or (lk.submit if slow else None)
        return b is not None and b.off
    while grey() and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.5)
        lk = await look(page, hints, applied=True)
    return lk


async def read_fields(page, hints: dict) -> list[Field]:
    return (await look(page, hints)).fields


# ------------------------------------------------------------------- hands --
SAME_TAB_JS = """el => { const a = el.closest('a'); if (a) a.removeAttribute('target');
  const f = el.closest('form'); if (f && f.target === '_blank') f.removeAttribute('target');
  const w = el.ownerDocument.defaultView;
  w.open = (u) => { if (u) w.location.href = u; return w; }; }"""


async def click(page, b: Button) -> None:
    """Click it, staying in this tab (many Apply buttons open a new one)."""
    loc = b.locator()
    try:
        there = await loc.is_visible()
    except Exception:  # noqa: BLE001 - the page went away
        there = False
    if not there:
        raise _stuck("site_stuck_on_page", f"the button {b.text!r} went away before it could be clicked")
    try:
        await loc.evaluate(SAME_TAB_JS)
        await loc.click(timeout=6000)
    except Exception:  # noqa: BLE001 - something lies over it (a banner): click the element itself
        try:
            await loc.evaluate("el => el.click()")
        except Exception as e:  # noqa: BLE001
            if not any(n in str(e) for n in NAVIGATED):
                raise _stuck("site_stuck_on_page", f"could not click {b.text!r}") from e


OPTIONS = ("[role=option]:visible, [role=listbox] li:visible, [role=gridcell]:visible, [role=menuitemradio]:visible, "
           "[role=treeitem]:visible, .select2-results__option:visible")


def _sel(key: str) -> str:
    return f'[data-aa-key="{key.replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34))}"]'


async def _option_texts(root, limit: int = 300) -> list[str]:
    try:
        texts = await root.locator(OPTIONS).evaluate_all(
            "(els, n) => els.slice(0, n).map(e => (e.innerText || e.textContent || '').replace(/\\s+/g, ' ').trim())", limit)
    except Exception:  # noqa: BLE001
        return []
    return [t for t in texts if t]


async def _close_list(page, root) -> None:
    if await _option_texts(root, 1):
        await page.keyboard.press("Escape")


async def dropdown_options(page, f: Field, limit: int = 200) -> list[str]:
    """Open a custom dropdown and read what it offers, then close it."""
    root = f.root
    try:
        await root.locator(_sel(f.key)).first.click(timeout=5000)
        for _ in range(6):
            await asyncio.sleep(0.2)
            got = await _option_texts(root, limit)
            if got:
                break
    except Exception as e:  # noqa: BLE001
        log.debug("could not read the options of %s: %s", f.key, type(e).__name__)
        got = []
    await _close_list(page, root)
    return [t for t in dict.fromkeys(got) if not re.match(r"^(no (results|options|matches)|select\b|loading)", t, re.I)]


def best_option(value: str, options: list[str]) -> int | None:
    """The option that says `value`: the same words, else the only one that starts with them."""
    want = normalize_question(value)
    if not want:
        return None
    norm = [normalize_question(o) for o in options]
    if want in norm:
        return norm.index(want)
    bare = [normalize_question(re.sub(r"\+\d[\d -]*", " ", o).strip(" ()")) for o in options]
    if bare.count(want) == 1:                            # "+1 (United States)"
        return bare.index(want)
    starts = [i for i, o in enumerate(norm) if re.match(re.escape(want) + r"\b", o)]
    return starts[0] if len(starts) == 1 else None


async def _choose(page, root, loc, value: str, typed: bool) -> None:
    await loc.click(timeout=8000)
    if typed:
        await loc.fill("")
        await loc.press_sequentially(value[:60], delay=15)
    pick = None
    for _ in range(20):                                  # a list that is looked up as you type
        await asyncio.sleep(0.2)
        options = await _option_texts(root)
        pick = best_option(value, options)
        if pick is not None:
            break
    if pick is None:
        await _close_list(page, root)
        raise FillError(f"the list has no option {value!r}")
    text = options[pick]
    opts = root.locator(OPTIONS)
    for _ in range(3):                                   # the list may be drawn again just now
        for i in range(min(await opts.count(), 300)):
            if " ".join((await opts.nth(i).inner_text()).split()) == text:
                await opts.nth(i).click(timeout=5000)
                return
        await asyncio.sleep(0.4)
    raise FillError(f"could not pick {value!r}")


DATE = re.compile(r"^\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\s*$")


async def fill_any(page, f: Field, value) -> None:
    """Set one field found by look(). Raises FillError when the page did not take it."""
    root = f.root
    sel = _sel(f.key)
    try:
        if not await root.locator(sel).count():          # drawn again since it was read
            await _scan(root, {"container": "", "error": "", "taken": []})
            if not await root.locator(sel).count():
                raise FillError(f"field {f.label!r} not found on the page")
        loc = root.locator(sel)
        if f.kind in ("text", "textarea"):
            text = str(value)
            m = DATE.match(text) if f.input_type in ("date", "month") else None
            if m:
                text = f"{m[3]}-{int(m[1]):02d}" + (f"-{int(m[2]):02d}" if f.input_type == "date" else "")
            await loc.first.fill(text, timeout=8000)
            if f.input_type != "" and not await loc.first.input_value():       # a masked input takes keys only
                await loc.first.click(timeout=4000)
                await loc.first.press_sequentially(text, delay=20)
            await loc.first.dispatch_event("blur")
        elif f.kind == "select":
            i = best_option(str(value), f.options)
            if i is None:
                raise FillError(f"{f.label!r}: option {value!r} not offered")
            await loc.first.select_option(label=f.options[i], timeout=8000)
        elif f.kind == "combobox":
            await _choose(page, root, loc.first, str(value), typed=f.input_type != "button")
        elif f.kind in ("radio", "buttons"):
            i = best_option(str(value), f.options)
            if i is None:
                raise FillError(f"{f.label!r}: option {value!r} not offered ({f.options})")
            one = root.locator(f'{sel}[data-aa-opt="{i}"]').first
            if f.kind == "radio":
                await _set_checked(root, one, True)
            elif normalize_question(f.value) != normalize_question(f.options[i]):
                await one.click(timeout=8000)
        elif f.kind == "checkbox_group":
            wanted = value if isinstance(value, list) else [v.strip() for v in str(value).split(";") if v.strip()]
            keep = [best_option(w, f.options) for w in wanted]
            if None in keep:
                raise FillError(f"{f.label!r}: {value!r} not offered ({f.options})")
            for i in range(len(f.options)):
                await _set_checked(root, root.locator(f'{sel}[data-aa-opt="{i}"]').first, i in keep)
        elif f.kind == "checkbox":
            want = normalize_question(str(value)) in ("yes", "true", "1", "checked", "agree", "i agree")
            await _set_checked(root, loc.first, want)
        elif f.kind == "file":
            await loc.first.set_input_files([str(p) for p in (value if isinstance(value, list) else [value])], timeout=15000)
        else:
            raise FillError(f"unknown field kind {f.kind}")
    except FillError:
        raise
    except Exception as e:  # noqa: BLE001 - Playwright raises many types; all mean "did not take"
        raise FillError(f"{f.label!r}: {type(e).__name__}: {str(e).splitlines()[0][:200]}") from e


# --------------------------------------------- what you told other forms --
LINK_TO = r"((please )?(provide|enter|share|leave|add|include|insert) )?((a |the )?(link|url) (to|for) )?(your |the )?"
CONTACT = {                       # canonical detail -> the whole label of a question that asks for it
    "first name": r"(legal |given )?first name|given name|forename", "last name": r"(legal )?last name|surname|family name",
    "full name": r"(full |your |legal |full legal )?name|first and last name",
    "email": r"((confirm|verify|re ?enter|repeat|re ?type)( your)? )?e ?mail( address)?",
    "phone": r"(mobile |cell |primary |home |contact )?(phone|telephone|mobile|cell)( number)?( mobile| cell)?",
    "address": r"(street |home |mailing )?address( line)?( 1)?|street", "city": r"city|town|city town",
    "state": r"state|state province|province|state region|region", "zip": r"zip|zip code|postal code|zip postal code|postcode", "county": r"county|county parish",
    "phone country": r"(phone )?country (phone |calling |dialing )?code", "country": r"country|country region|country of residence", "location": r"(current )?location|location city",
    "linkedin": LINK_TO + r"linked ?in( profile| page)?( url| link)?( if you have one)?",
    "github": LINK_TO + r"git ?hub( profile| page| account)?( url| link)?( if you have one)?",
    "website": r"(personal )?(website|portfolio)( url| link)?|other website"}
CONTACT = {k: re.compile(rf"^(your |candidate |applicant )?({v})$") for k, v in CONTACT.items()}
AUTOFILL = {"given-name": "first name", "family-name": "last name", "name": "full name", "email": "email", "tel": "phone",
            "tel-national": "phone", "street-address": "address", "address-line1": "address", "address-level2": "city",
            "address-level1": "state", "postal-code": "zip", "country": "country", "country-name": "country"}
FROM_FORMS = ("simplify", "user", "answer_bank", "contact")


def contact_name(label: str, autocomplete: str = "") -> str | None:
    """Which contact detail a question asks for (None: something else)."""
    lab = re.sub(r"[^a-z0-9 ]+", " ", normalize_question(label).lower())
    lab = " ".join(re.sub(r"\b(required|optional)\b", " ", lab).split())
    for name, rx in CONTACT.items():
        if rx.match(lab):
            return name
    return AUTOFILL.get((autocomplete or "").split(" ")[-1].lower()) if len(lab.split()) <= 5 else None


def contact_facts(ctx) -> dict[str, str]:
    """Your name, email, phone, ... as they stand in the forms filled so far (most often
    Simplify's), for sites Simplify does not fill. Nothing is made up: a detail no form ever
    had is asked for."""
    seen: dict[str, Counter] = {}
    for (raw,) in ctx.ledger.db.execute("SELECT fill_plan_json FROM applications WHERE fill_plan_json IS NOT NULL "
                                        "ORDER BY updated_at DESC LIMIT 60"):
        import json
        for e in json.loads(raw or "[]"):
            v = e.get("value")
            name = contact_name(e.get("label") or "") if e.get("source") in FROM_FORMS and isinstance(v, str) else None
            if name and 1 < len(v) < 120:
                seen.setdefault(name, Counter())[v.strip()] += 1
    facts = {k: c.most_common(1)[0][0] for k, c in seen.items()}
    if "full name" not in facts and "first name" in facts and "last name" in facts:
        facts["full name"] = f"{facts['first name']} {facts['last name']}"
    return facts


async def fill_address(ctx, page, fields: list[Field], run: "Run") -> set[str]:
    """An address made of linked lists. Returns the fields that wait for your answer on another."""
    from . import address
    from .fill import PlanEntry, _missing
    before = address.linked(fields)
    if not before or not any(f.empty for f in before.values()):
        return set()
    if run.facts is None:
        run.facts = contact_facts(ctx)
    yours = {n: e.get("value") for (q, _), e in run.known.items() if (n := contact_name(q)) and isinstance(e.get("value"), str)}
    saved = {n: a.answer for a in ctx.answers.items if (n := contact_name(a.question)) == "county" and isinstance(a.answer, str)}
    facts = {**run.facts, **saved, **yours}
    if before.get("county") is not None and not before["county"].empty:
        facts["county"] = before["county"].value
    run.step("filling the address")

    async def read():
        return (await look(page, run.hints, applied=True)).fields
    now, ask = await address.fill_linked(page, fields, facts, read)
    for name, f in now.items():
        old = next((x for x in fields if x.key == f.key), None)
        if old is None or f.empty:
            continue
        if old.empty:
            run.plan[:] = [p for p in run.plan if p.key != f.key]
            mine = facts.get(name) and (name == "address" or address.same(name, f.value.split(",")[0], facts[name]))
            run.plan.append(PlanEntry(f.key, f.label, f.kind, f.value, "contact" if mine else "site", f.required, f.options))
        old.value = f.value
    if not ask:
        return set()
    run.missing.append({**_missing(now["county"], "your ZIP code lies in more than one county"), "options": ask, "required": True})
    return {f.key for n, f in now.items() if f.empty and n != "county" and facts.get(n)}


async def fill_known_facts(ctx, page, fields: list[Field], run: "Run") -> None:
    """Contact details, and clear work-authorization questions from your confirmed visa answers."""
    from .fill import AUTHORIZED, SPONSOR, PlanEntry, _yes_no, legal_answer
    if run.facts is None:
        run.facts = contact_facts(ctx)
    for f in fields:
        name = contact_name(f.label, f.autocomplete) if f.kind in ("text", "select", "combobox") else None
        # a site may guess where you are from your connection (Workable does): yours goes over it
        guessed = f.key in run.guessed and name in ("address", "location", "city") and run.facts.get(name)
        if not (f.empty or guessed) or not f.visible or f.kind == "file" \
                or (normalize_question(f.label), f.kind) in run.known:
            continue
        value, source = run.facts.get(name) if name else None, "contact"
        if name == "phone country" and value is None and f.kind != "text":
            value = run.facts.get("country")
        legal = value is None and ctx.profile.visa.confirmed and f.kind in CHOICE_KINDS | {"combobox", "select"} \
            and (SPONSOR.search(f.label) or AUTHORIZED.search(f.label))
        if legal:
            ans, clear = legal_answer(f.label, ctx.profile)
            if ans and clear:
                if f.kind == "combobox" and not f.options:
                    f.options = await dropdown_options(page, f)
                says = [o for o in f.options if _yes_no(o) == ans]
                value, source = (says[0] if len(says) == 1 else None), "profile"
        if value is None:
            continue
        try:
            await fill_field(page, f, value)
        except FillError as e:
            log.debug("%s", e)
            continue
        f.value = value
        run.plan[:] = [p for p in run.plan if p.key != f.key]
        run.plan.append(PlanEntry(f.key, f.label, f.kind, value, source, f.required, f.options))


# ----------------------------------------------------------------- filling --
@dataclass
class Run:
    """One application's walk: what was filled so far, and what to fill with."""
    key: str
    hints: dict
    posting: dict
    desc: str = ""
    resume_name: str | None = None
    resume_path: object = None
    resume_text: str = ""
    known: dict = field(default_factory=dict)
    check_consistency: bool = True
    track: dict = field(default_factory=dict)
    done: list = field(default_factory=list)          # PlanEntry of the pages behind
    plan: list = field(default_factory=list)          # ... of this page
    missing: list = field(default_factory=list)
    generated: list = field(default_factory=list)
    old: list = field(default_factory=list)           # the plan saved before (going on, not starting over)
    guessed: set = field(default_factory=set)         # fields that had a value when the page opened
    facts: dict | None = None
    no_simplify: bool = False                         # its panel does not come on this site
    seen: set = field(default_factory=set)            # questions of this page that were looked at
    turn: asyncio.Lock | None = None                  # held from asking for an emailed code until it is in
    since: datetime | None = None                     # when the last button was clicked: a code came after it

    @property
    def everything(self) -> list:
        return [*self.done, *self.plan]

    def step(self, name: str) -> None:
        self.track["step"] = name
        log.info("    %s", name)


def new_run(ctx, key: str, resume_name, track: dict | None = None, old: list[dict] | None = None, **kw) -> Run:
    row, det = ctx.ledger.get(key), ctx.ledger.details(key) or {}
    return Run(key, form_hints(parse_key(key).ats), dict(row.data), det.get("description_text") or "", resume_name,
               ctx.resumes.path(resume_name) if resume_name else None, ctx.resumes.text(resume_name) if resume_name else "",
               known={k: e for k, e in known_answers(old or []).items() if e.get("source") != "site"},
               track=track if track is not None else {}, **kw)


async def _simplify(ctx, page, run: Run) -> None:
    from . import simplify, workday
    from .fill import Stuck
    if run.no_simplify:
        return
    if getattr(ctx, "simplify_mock", None) is None and not run.hints.get("simplify"):
        # Simplify shows its panel on some sites it does not list: a short look for it
        if await simplify.panel_state(page, timeout_s=4) != "ready":
            run.no_simplify = True
            return
    try:
        await workday.simplify_page(ctx, page, run.hints)
    except Stuck as e:
        if e.reason in ("simplify_logged_out", "simplify_consent", "simplify_onboarding"):
            raise
        log.info("    Simplify does not fill this page (%s); going on without it", e.reason)
        run.no_simplify = e.reason == "simplify_missing"


# reads your details from the resume (Oracle: and attaches it); the upload vanishes once it is done
IMPORT = re.compile(r"\bimport (your |my )?(profile|details|information)\b", re.I)


async def _attach_resume(ctx, page, lk: Look, run: Run) -> str | None:
    """Your resume into this page's upload, if it has one. Returns that field's key."""
    from .fill import PlanEntry, _missing
    if run.resume_path is None:
        return None
    files = [f for f in lk.fields if f.kind == "file" and f.visible and not f.is_cover_letter]
    # named for it, or the only upload and nothing says it is for something else
    f = next((f for f in files if f.is_resume), None)
    has_it = any(p.source == "resume" for p in run.everything)
    if f is None and len(files) == 1 and not has_it and not re.search(r"transcript|photo|picture|certificat|portfolio|sample", files[0].label, re.I):
        f = files[0]
    if f is None and files:
        return None
    if f is not None and run.resume_name.lower() in f.value.lower():
        run.plan.append(PlanEntry(f.key, f.label, "file", run.resume_name, "resume", f.required))
        return f.key
    if f is None and (lk.upload is None or has_it):
        return None
    run.step(f"attaching {run.resume_name}")
    try:
        if f is not None:
            await fill_field(page, f, str(run.resume_path))
        else:                                             # the upload is made when the button is clicked
            async with page.expect_file_chooser(timeout=5000) as fc:
                await lk.upload.locator().click(timeout=5000)
            await (await fc.value).set_files(str(run.resume_path))
    except Exception as e:  # noqa: BLE001 - FillError, or no file chooser came
        log.info("    the resume did not go in: %s", str(e).splitlines()[0][:150])
        if f is None:
            return None
        if IMPORT.search(f.label):
            return f.key
        run.missing.append({**_missing(f, "the upload did not take your resume; attach it in the open form"), "required": True})
        return f.key
    imports = f is not None and bool(IMPORT.search(f.label))
    if not await _shows(page, run.resume_name, 40 if imports else 12) and f is not None:
        if imports:                                       # a help, not the application's own upload
            log.info("    the site did not import your resume; going on without that")
            return f.key
        run.missing.append({**_missing(f, "your resume did not show up in the form; attach it there"), "required": True})
        return f.key
    run.plan.append(PlanEntry(f.key if f else "upload:resume", f.label if f else "Resume", "file", run.resume_name,
                              "resume", True if f is None else f.required))
    return f.key if f else None


async def _shows(page, name: str, timeout_s: float = 12) -> bool:
    """The uploaded file's name is on the page, or in an upload field."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while loop.time() < deadline:
        for fr in await _frames(page):
            try:
                if await fr.get_by_text(name, exact=False).count() or await fr.locator("input[type=file]").evaluate_all(
                        "(els, n) => els.some(e => [...(e.files || [])].some(f => f.name === n))", name):
                    return True
            except Exception:  # noqa: BLE001
                pass
        await asyncio.sleep(0.5)
    return False


async def _settled(page, hints: dict, quiet_s: float = 1.5) -> Look:
    """Many sites read the resume and fill fields from it: wait until nothing changes."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + (60 if hints.get("sleeps") else 25)
    lk = await look(page, hints)
    since = loop.time()
    while loop.time() < deadline and loop.time() - since < quiet_s:
        await asyncio.sleep(0.4)
        now = await look(page, hints)
        if asleep(now, hints) or [(f.key, f.value) for f in now.fields] != [(f.key, f.value) for f in lk.fields]:
            since = loop.time()
        lk = now
    return lk


async def fill_page(ctx, page, lk: Look, run: Run, simplify: bool = True, late: bool = False) -> Look:
    """Fill the page that is showing. What only you can answer goes to run.missing.
    `late`: only questions that came up after the page was filled (an address, once the country is in)."""
    from .fill import _missing, PlanEntry, correct_legal_answers, fill_blanks, final_check, legal_note, stop_if_applied
    from .entries import fill_entries, is_open
    before = {f.key: f.value for f in lk.fields}
    run.guessed = {f.key for f in lk.fields if f.kind == "text" and not f.empty}
    ahead = None
    if simplify:
        run.step(f"{lk.name(1)}: Simplify autofill")
        if not run.no_simplify:
            await stop_if_applied(page)
            ahead = await Ahead.start(ctx, page, lk.fields, run.posting, run.desc, run.resume_text, known=run.known)
        await _simplify(ctx, page, run)
        lk = await look(page, run.hints)
    by_simplify = {f.key for f in lk.fields if not f.empty and not (before.get(f.key) or "").strip()}
    for f in lk.fields:
        f.filled_by_simplify = f.key in by_simplify
    if run.check_consistency:
        await correct_legal_answers(page, lk.fields, ctx.profile, run.plan, run.missing)
    skip = {k} if not late and (k := await _attach_resume(ctx, page, lk, run)) else set()
    if not late and any(p.source == "resume" for p in run.plan):
        lk = await _settled(page, run.hints)
    if not late and await fill_entries(ctx, page, lk, run):
        lk = await look(page, run.hints)
        if run.missing and await is_open(lk.root):          # the entry you had open waits for your answer
            run.seen = {f.key for f in lk.fields}
            return lk
    done = {p.key for p in run.plan} | {m["key"] for m in run.missing}
    for f in lk.fields:
        if not f.empty and f.visible and f.kind != "file" and f.key not in done:
            run.plan.append(PlanEntry(f.key, f.label, f.kind, f.value, "simplify" if f.key in by_simplify else "site",
                                      f.required, f.options, note=legal_note(f, ctx.profile)))
    seen = run.seen = set(run.seen) if late else set()
    waiting: set[str] = set()                 # filled once you have answered another question
    for _ in range(3):                        # an answer can bring up another question
        new = [f for f in lk.fields if f.key not in seen and f.visible]
        if not new:
            break
        seen |= {f.key for f in new}
        for f in new:
            if f.signature and f.empty and (normalize_question(f.label), f.kind) not in run.known:
                run.missing.append({**_missing(f, "your signature: only you can sign the application"), "no_bank": True,
                                    "suggested": contact_facts(ctx).get("full name"), "from": "your name on earlier forms"})
        new = [f for f in new if f.key not in {m["key"] for m in run.missing}]
        waiting |= await fill_address(ctx, page, new, run)
        new = [f for f in new if f.key not in waiting | {m["key"] for m in run.missing}]
        await fill_known_facts(ctx, page, new, run)
        await fill_blanks(ctx, page, new, skip | {p.key for p in run.plan} | {m["key"] for m in run.missing}, run.plan,
                          run.missing, run.generated, run.posting, run.desc, run.resume_text, run.step, known=run.known,
                          ahead=ahead)
        await asyncio.sleep(0.4)
        lk = await look(page, run.hints)
    await final_check(page, run.hints, run.plan, run.missing)
    run.missing[:] = [m for m in run.missing if m["key"] not in waiting]
    return await look(page, run.hints)


# -------------------------------------------------------------------- walk --
async def _advance(page, lk: Look, run: Run, timeout_s: float = 30) -> tuple[str, Look]:
    """Click Next: ("next" | "errors" | "same", the page then)."""
    run.since = datetime.now(timezone.utc) - timedelta(seconds=5)
    old_errors, mark = set(lk.errors.items()), lk.mark
    await click(page, lk.next)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    now, last = lk, None
    while loop.time() < deadline:
        await asyncio.sleep(0.6)
        now = await look(page, run.hints, applied=True)
        if now.state in ("loading", "job"):
            continue
        if now.state != "form" or now.mark != mark and last == now.mark:
            if set(now.errors.items()) - old_errors and [f.key for f in now.fields if f.visible] == list(mark[3]):
                return "errors", now                     # the same questions with messages under them
            return "next", now
        if now.mark == mark and set(now.errors.items()) - old_errors:
            return "errors", now
        last = now.mark
    return "same", now


async def _code_turn(ctx, lk: Look, run: Run) -> None:
    """Before a button that makes the site email a code: one form of this site at a time, so
    that the code that comes is this form's. Released once the code is in, or did not come."""
    if ctx.mailbox is None or run.turn or not run.hints.get("emails_code") or len(lk.questions) > 3 \
            or not any(contact_name(f.label) == "email" for f in lk.questions):
        return
    from .fill import _booked_as_waiting
    lock = ctx.code_turns.setdefault(run.hints["site"], asyncio.Lock())
    if lock.locked():
        run.step(f"waiting for another {run.hints['label']} form to get its code")
    with _booked_as_waiting():
        await lock.acquire()
    run.turn = lock


def _end_turn(run: Run) -> None:
    if run.turn is not None:
        run.turn.release()
        run.turn = None


async def _await_code(ctx, page, lk: Look, run: Run) -> tuple[str | None, bool]:
    """(the code from your mailbox, False), or (None, True) when you typed it in the page first."""
    from .fill import _booked_as_waiting
    from .submit import find_code
    stop = threading.Event()
    since = run.since or datetime.now(timezone.utc) - timedelta(minutes=2)
    task = asyncio.create_task(find_code(ctx, run.key, lk.root, since, stop=stop))
    try:
        with _booked_as_waiting():
            while not (await asyncio.wait({task}, timeout=1.5))[0]:
                if (await look(page, run.hints, applied=True)).state not in ("code", "loading"):
                    return None, True
        return task.result(), False
    finally:
        stop.set()


async def _enter_mail_code(ctx, page, lk: Look, run: Run) -> None:
    """A code step on the way (Oracle confirms your email address like this)."""
    from .submit import type_code
    if ctx.mailbox is None:
        raise _stuck("email_code", f"{run.hints['label']} emailed you a code. Type the code from that email on this card")
    run.step("waiting for the code from your email")
    code, done = await _await_code(ctx, page, lk, run)
    if done:
        return
    if not code:
        raise _stuck("email_code", f"{run.hints['label']} emailed you a code, but no such email arrived in "
                                   f"{int(ctx.profile.mail.wait_s)}s. Type the code on this card")
    why = await type_code(lk.root, code)
    if why and (await look(page, run.hints, applied=True)).state in ("code", "loading"):
        raise _stuck("email_code", f"{why}. Type the code from the email on this card")
    for _ in range(20):
        await asyncio.sleep(1)
        if (await look(page, run.hints)).state != "code":
            return
    raise _stuck("email_code", f"{run.hints['label']} did not take the emailed code. Type the newest one on this card")


async def _remember_job(ctx, page, lk: Look, run: Run) -> None:
    """A pasted link may have no title or description yet: the open page has them."""
    from ..trylink import UNTITLED, name_from_page
    if run.posting.get("title") == UNTITLED:
        try:
            name_from_page(ctx, run.key, await lk.root.content(), lk.heads)
        except Exception as e:  # noqa: BLE001 - only a name for the card
            log.debug("no title from the page: %s", e)
        run.posting = dict(ctx.ledger.get(run.key).data)
    if run.desc or lk.state != "job":
        return
    text = ""
    for fr in await _frames(page):
        try:
            text = max(text, await fr.evaluate("() => document.body ? document.body.innerText : ''") or "", key=len)
        except Exception:  # noqa: BLE001
            pass
    if len(text) >= 400:
        run.desc = text[:30000]
        ctx.ledger.save_details(run.key, run.desc, [])


async def walk(ctx, page, run: Run, skip_simplify_first: bool = False) -> bool:
    """Go on from the page that is showing. True: everything is filled and Submit is on screen.
    False: this page has questions for you (run.missing)."""
    try:
        return await _walk(ctx, page, run, skip_simplify_first)
    finally:
        _end_turn(run)


async def _walk(ctx, page, run: Run, skip_simplify_first: bool) -> bool:
    from .fill import AlreadyApplied, _missing, stop_if_applied
    label = run.hints["label"]
    timeout = ctx.profile.browser.page_timeout_s
    pages = clicks = guests = notices = 0
    job_page: set[str] = set()                    # questions beside the job itself ("get job alerts")
    while pages < MAX_PAGES:
        lk = await wait_look(page, run.hints, timeout, applied=clicks > 0 or bool(run.old))
        if lk.state != "code":
            _end_turn(run)
        if lk.notice is not None and notices < 4:               # before Submit only: walk() never follows one
            notices += 1
            log.info("    closing the message on the page (%s)", lk.notice.text)
            await click(page, lk.notice)
            await asyncio.sleep(1)
            continue
        if lk.state == "loading":
            from .fill import GONE_TEXT
            text = await _text(page)
            if CHECKING.search(text[:1500]):
                raise _stuck("captcha", f"{label} wants to see that you are a person. Do its check in the open tab, "
                                        "then click Keep filling")
            if DOWN.search(text[:1500]):
                raise _stuck("page_load_failed", f"{label} says it is down right now")
            if GONE_TEXT.search(text[:3000]):
                raise _stuck("posting_gone", f"{label} says the posting is no longer there")
            raise _stuck("form_not_found", f"no form and no Apply button on {page.url[:150]}")
        if lk.state == "captcha":
            raise _stuck("captcha", "the site asks you to solve a CAPTCHA. Solve it in the open tab, then click Keep filling")
        if lk.state == "applied":
            raise AlreadyApplied(by=label)
        if lk.state == "submitted":
            if pages:
                raise _stuck("submit_unconfirmed", f"{label} showed a confirmation after {run.track.get('clicked', 'Next')!r}. "
                             "Check the open tab: if it was sent, click I submitted it")
            raise AlreadyApplied(by=label)
        shown = {f.key for f in lk.questions}
        if lk.state == "job" and (pages or run.old or clicks and shown - job_page):   # this Apply may send it
            raise _stuck("finish_by_hand", f"the last button here says {lk.apply.text!r}, which may send the application. "
                         "Check the open tab and click it yourself")
        if lk.state == "job":
            await _remember_job(ctx, page, lk, run)
            clicks += 1
            job_page |= shown
            if clicks > 4:
                raise _stuck("form_not_found", f"clicking {lk.apply.text!r} did not open a form; start it by hand in the "
                                               "open tab, then click Keep filling")
            run.step(f"clicking {lk.apply.text!r}")
            run.since = datetime.now(timezone.utc) - timedelta(seconds=5)
            was = (lk.mark, lk.state)
            await click(page, lk.apply)
            for _ in range(20):                         # the form, a choice of ways to apply, or a sign-in
                await asyncio.sleep(0.5)
                now = await look(page, run.hints, applied=True)
                if now.notice is not None or (now.mark, now.state) != was and now.state != "loading":
                    break
            _other_site(page)
            continue
        if lk.state == "login":
            if lk.guest is not None and not lk.guest.off and guests < 2:
                guests += 1
                run.step(f"clicking {lk.guest.text!r}")
                await click(page, lk.guest)
                await asyncio.sleep(1.5)
                continue
            raise _stuck("login_required", f"{label} wants you to sign in or create an account. Do that in the open tab, "
                                           "then click Keep filling: Cygnus goes on from there")
        if lk.state == "code":
            await _enter_mail_code(ctx, page, lk, run)
            _end_turn(run)
            continue

        await stop_if_applied(page)
        if pages == 0:
            await _remember_job(ctx, page, lk, run)
        name = lk.name(pages + 1)
        run.step(f"{name}: filling")
        lk = await fill_page(ctx, page, lk, run, simplify=not (skip_simplify_first and pages == 0))
        for _ in range(3):                                 # a part that loads after an answer
            if run.missing and not run.hints.get("sleeps"):
                break
            lk = await _awake(page, lk, run.hints)
            if lk.notice is not None and notices < 4:      # Oracle's "Before submitting" comes a moment later
                notices += 1
                await click(page, lk.notice)
                await asyncio.sleep(1)
                lk = await look(page, run.hints, applied=True)
            if not any(f.empty and f.key not in run.seen for f in lk.questions):
                break
            lk = await fill_page(ctx, page, lk, run, simplify=False, late=True)
        if run.missing:
            log.info("    %s: %d question(s) need your answer", name, len(run.missing))
            return False
        if lk.final:
            return True
        if lk.next is None or lk.next.off:
            if lk.final:
                return True
            raise _stuck("finish_by_hand", f"{name}: filled {len(run.plan)} field(s), but there is no Next or Submit button "
                         "to go on with. Finish it in the open tab (Keep filling goes on from the page you reach)")
        run.track["clicked"] = lk.next.text
        run.step(f"{name}: {lk.next.text}")
        await _code_turn(ctx, lk, run)
        res, now = await _advance(page, lk, run)
        if res == "errors":
            by_key = {f.key: f for f in now.fields}
            for k, text in now.errors.items():
                if k in by_key and lk.errors.get(k) != text:
                    m = _missing(by_key[k], f"{label} says: {text}"[:200])
                    m["suggested"] = by_key[k].value or None
                    run.missing.append(m)
            if run.missing:
                return False
        if res != "next":
            said = "; ".join(now.page_errors)
            raise _stuck("site_page_error" if said else "site_stuck_on_page",
                         f"{name}: {(said or f'{lk.next.text!r} did not go on')[:300]}")
        run.done += run.plan
        run.plan = []
        pages += 1
    raise _stuck("site_too_many_pages", f"more than {MAX_PAGES} pages without reaching Submit")


def _other_site(page) -> None:
    ref = detect(page.url)
    if ref.ats == "workday":
        raise _stuck("other_site", f"this job is applied to on Workday. Paste this link into Try this link: {page.url[:300]}")


async def _text(page) -> str:
    try:
        return await page.evaluate("() => document.body ? document.body.innerText.slice(0, 6000) : ''") or ""
    except Exception:  # noqa: BLE001
        return ""


# ------------------------------------------------- the four ways to start --
async def _open(ctx, page, run: Run) -> None:
    from .fill import form_url
    try:
        resp = await page.goto(form_url(ctx, run.key), wait_until="domcontentloaded",
                               timeout=ctx.profile.browser.page_timeout_s * 1000)
    except Exception as e:  # noqa: BLE001
        raise _stuck("page_load_failed", str(e).splitlines()[0][:200]) from e
    if resp is not None and resp.status in (404, 410):
        raise _stuck("posting_gone", f"the job page answered {resp.status}")


def _save(ctx, run: Run) -> None:
    """What is filled so far, on the application's card, also when the walk stops early."""
    plan = merged(run.old, [p.to_dict() for p in run.everything])
    ctx.ledger.upsert_application(run.key, fill_plan=plan, missing=run.missing,
                                  resume_file=run.resume_name if any(e["source"] == "resume" for e in plan) else None)


def attached(run: Run) -> str | None:
    """The resume's name, only when it really went in."""
    return run.resume_name if any(p.source == "resume" for p in run.everything) else None


def merged(old: list[dict], new: list[dict]) -> list[dict]:
    """Later answers to the same question replace earlier ones; the order is kept. Two pages may
    use one field name for different questions, so the question counts too."""
    out: dict[tuple, dict] = {}
    for e in [*old, *new]:
        out[(e["key"], normalize_question(e.get("label", "")))] = e
    return list(out.values())


async def fill_application(ctx, page, posting_key, resume_name, resume_path, resume_text, desc, posting,
                           check_consistency, track):
    """fill.fill_one for these sites: open the job, walk to Submit (or to what needs you)."""
    from .fill import FillOutcome, Stuck
    run = new_run(ctx, posting_key, resume_name, track, check_consistency=check_consistency)
    async with in_front(page, ctx):
        run.step(f"opening the job on {run.hints['label']}")
        await _open(ctx, page, run)
        try:
            await walk(ctx, page, run)
        except Stuck as e:
            if e.reason not in ("posting_gone", "already_applied"):
                _save(ctx, run)
            raise
    if attached(run) is None:
        log.warning("    no resume upload found on this form; %s was not attached", resume_name)
    shot = await safe_screenshot(page, ctx.paths.screenshots / f"{key_slug(posting_key)}.png")
    return FillOutcome(lane=NEEDS_INPUT if run.missing else READY, plan=merged([], [p.to_dict() for p in run.everything]),
                       missing=run.missing, stuck_reason=None, screenshot=shot, resume_file=attached(run),
                       generated=run.generated, page=page,
                       corrected=[p.label for p in run.everything if p.source == "profile" and p.note])


async def resume(ctx, page, posting_key: str) -> bool:
    """Go on from the page the tab is on (after your answers, a sign-in, a CAPTCHA), and save
    the outcome. True when Submit is on screen with nothing missing."""
    led = ctx.ledger
    app = led.application(posting_key) or {}
    old = app.get("fill_plan") or []
    from ..pipeline import role_for
    run = new_run(ctx, posting_key, app.get("resume_file") or ctx.resumes.file_for(role_for(ctx, posting_key)), old=old)
    run.old = old
    async with in_front(page, ctx):
        try:
            await walk(ctx, page, run, skip_simplify_first=bool(old))
        finally:
            _save(ctx, run)
    lane = NEEDS_INPUT if run.missing else READY
    led.upsert_application(posting_key, stuck_reason=None, lane=lane)
    if led.get(posting_key).state != lane:
        led.set_state(posting_key, lane, None, "went on filling")
    return lane == READY


async def replay(ctx, bs, app: dict):
    """Open the job again and walk to Submit with the recorded answers. Raises Stuck, or
    NeedsInputError when the site asks something new."""
    key = app["posting_key"]
    old = app.get("fill_plan") or []
    page = await bs.new_page()
    try:
        from ..pipeline import role_for
        run = new_run(ctx, key, app.get("resume_file") or ctx.resumes.file_for(role_for(ctx, key)), old=old)
        async with in_front(page, ctx):
            await _open(ctx, page, run)
            on_submit = await walk(ctx, page, run)
        plan = merged([], [p.to_dict() for p in run.everything])
        if not on_submit:
            raise NeedsInputError(run.missing, merged(old, plan))
        ctx.ledger.upsert_application(key, fill_plan=plan, resume_file=attached(run))
        return page
    except BaseException as e:
        e.page = page
        raise


async def ready_page(ctx, bs, app: dict, page):
    """The tab to click Submit in: the kept one when Submit is on screen and nothing required
    is empty. Otherwise it is walked there first and you look at it before approving again."""
    from .submit import NeedsYou
    key = app["posting_key"]
    hints = form_hints(parse_key(key).ats)
    if page is not None and not page.is_closed():
        try:
            lk = await wait_look(page, hints, 5, applied=True)
            if lk.final:
                empty = [f for f in lk.questions if f.required and f.empty]
                if not empty:
                    return page
                raise NeedsYou(page, [f"required field {f.label!r} is empty" for f in empty])
            if lk.state in ("form", "job", "code"):
                if await resume(ctx, page, key):
                    raise ReviewFirst(page)
                a = ctx.ledger.application(key) or {}
                raise NeedsInputError(a.get("missing") or [], a.get("fill_plan") or [])
        except (NeedsInputError, ReviewFirst, NeedsYou) as e:
            if isinstance(e, NeedsYou):
                ctx.remember_tab(key, page, fresh=False)
            e.page = page
            raise
        except Exception as e:  # noqa: BLE001 - a dead tab just means reopening
            log.info("kept tab for %s not usable (%s); reopening", key, type(e).__name__)
        if not page.is_closed():
            await page.close()
    raise ReviewFirst(await replay(ctx, bs, app))


# ------------------------------------------------------------ after Submit --
async def shows_sent(page, hints: dict) -> bool:
    return (await look(page, hints)).state == "submitted"


async def submit_button(page, hints: dict) -> Button | None:
    lk = await look(page, hints, applied=True)
    return lk.submit if lk.final else None


async def after_submit(page, hints: dict, before: Look, timeout_s: float = 45) -> tuple[str, str]:
    """What the Submit click led to: ("confirmed" | "code" | "error" | "more" | "unconfirmed", detail).
    "more": the site took this page and shows another one to fill (iCIMS and Taleo do)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    last = None
    while loop.time() < deadline:
        await asyncio.sleep(1.0)
        if page.is_closed():
            return "unconfirmed", "the tab closed"
        lk = await look(page, hints, applied=True)
        if lk.state == "submitted":
            return "confirmed", "confirmation shown"
        if lk.state == "code":
            return "code", "the site emailed you a code"
        if lk.state == "captcha":
            return "error", "captcha: solve it in the open tab, then submit it there"
        new = {k: v for k, v in lk.errors.items() if before.errors.get(k) != v}
        said = [t for t in lk.page_errors if t not in before.page_errors]
        if lk.state == "form" and (new or said) and lk.mark[3] == before.mark[3]:
            names = {f.key: f.label for f in lk.fields}
            return "error", ("; ".join([f"{names.get(k, k)}: {v}" for k, v in new.items()] or said))[:300]
        if lk.state in ("form", "login") and lk.mark[3] != before.mark[3] and lk.fields and last == lk.mark:
            return "more", lk.name(1)
        last = lk.mark
    return "unconfirmed", ""
