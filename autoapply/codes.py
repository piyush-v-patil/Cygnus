"""Codes that job sites email you, for the popup in the review app: which company, the code,
and how long ago.

While the app is open (and mail access is on), the mailbox is looked at every few seconds
over one read-only connection. Only the From / Subject / Date lines of new mail are read;
a message is opened only when those say it may carry a code, and shown only when it is about
a job application, so a bank's or a shop's code never appears. Codes stay in memory: they
are not logged and not saved.
"""
from __future__ import annotations

import asyncio
import contextlib
import email
import email.policy
import hashlib
import imaplib
import logging
import re
from datetime import timedelta, timezone
from email.message import EmailMessage
from email.utils import parseaddr

from .ledger import LANES, STUCK
from .mailbox import MAX_FETCH, MailError, _when, code_token, now_utc, sender, subject, text_of

log = logging.getLogger(__name__)
SHOW_FOR = timedelta(minutes=30)      # codes expire after 10-15 minutes; older mail is not looked at
POLL_S = 8.0
RETRY_S = 60.0                        # after the mailbox could not be reached

JOB_SITES = re.compile(r"(^|[.@])(greenhouse\.io|greenhouse-mail\.io|ashbyhq\.com|lever\.co|myworkday(jobs|site)?\.com"
                       r"|icims\.com|smartrecruiters\.com|jobvite\.com|workable(mail)?\.com|rippling\.com|bamboohr\.com"
                       r"|taleo\.net|successfactors\.(com|eu)|eightfold\.ai|avature\.net|simplify\.jobs|oracle(cloud)?\.com"
                       r"|applytojob\.com|jazz(hr)?\.com|pinpointhq\.com|breezy\.hr|teamtailor(-mail)?\.com|recruitee\.com"
                       r"|comeet\.(co|com)|gem\.com|ultipro\.com|ukg\.com|paylocity\.com|dayforce(hcm)?\.com)$", re.I)
SITE_NAMES = re.compile(r"^(greenhouse|ashby|lever|workday|icims|smartrecruiters|jobvite|workable|rippling|bamboohr"
                        r"|taleo|successfactors|eightfold|avature|oracle|jazzhr|pinpoint|breezy|teamtailor|recruitee|comeet"
                        r"|gem|ukg|paylocity|dayforce)\b", re.I)
JOB_WORDS = re.compile(r"\b(jobs?|careers?|candidate|applicant|recruiting|your application|applying)\b", re.I)
CODE_WORDS = re.compile(r"(security|verification|confirmation|one[- ]time|access|log-?in|sign-?in|authentication)\s+"
                        r"(pass)?code|passcode|\bOTP\b|(verify|confirm) your (email|identity|account)", re.I)
ANY_CODE = re.compile(r"\b(pass)?code\b|\bOTP\b", re.I)
CODE_FIRST = re.compile(r"\b([A-Z0-9]{4,10})\s+is\s+your\b[^\n.]{0,60}\bcode\b")          # "482913 is your ... code"
APPLIED_TO = re.compile(r"\bapplication\s+(?:to|at|with)\s+([A-Z0-9][^\n.,:;!|()<>]{0,50})")
NO_REPLY = re.compile(r"\b(no[-_. ]?reply|do[-_. ]?not[-_. ]?reply|notifications?|careers?|recruiting|talent|jobs?|team"
                      r"|hiring|workday)\b", re.I)


def from_job_site(msg: EmailMessage) -> bool:
    return bool(JOB_SITES.search(parseaddr(sender(msg))[1].rpartition("@")[2]))


def may_have_code(msg: EmailMessage) -> bool:
    """From its headers alone: worth opening?"""
    return from_job_site(msg) or bool(CODE_WORDS.search(subject(msg)) or ANY_CODE.search(subject(msg)))


def job_code(msg: EmailMessage) -> str | None:
    """The code in an email about a job application, or None."""
    if not job_code_words(msg):
        return None
    text = subject(msg) + "\n" + text_of(msg)
    first = next((t for t in CODE_FIRST.findall(text) if re.search(r"\d", t)), None)
    return first or code_token(text_of(msg))


def code_for(msg: EmailMessage, company: str, site: str, host: str, length: int | None, others: list[str]) -> str | None:
    """The code in `msg` when it is for `company`'s form at `host` (`site`: "oracle"), which just
    made its site send one; None when it names somebody else. Nothing is guessed: five wrong codes
    lock you out of Oracle for half an hour."""
    if not job_code_words(msg):
        return None
    body = re.sub(r"https?://\S+", " ", text_of(msg))
    code = next((t for t in CODE_FIRST.findall(subject(msg) + "\n" + body) if re.search(r"\d", t)), None) \
        or code_token(body, length)
    if length and (code is None or len(code) != length):
        alone = set(re.findall(rf"(?<![\w.+-])\d{{{length}}}(?![\w-])", subject(msg) + "\n" + body))
        code = alone.pop() if len(alone) == 1 else None
    if not code:
        return None
    name, addr = parseaddr(sender(msg))
    pod = re.match(r"([a-z0-9-]+)\.fa\b", addr, re.I)          # eeho.fa.sender@... for eeho.fa.us2.oraclecloud.com
    if pod and ".fa." in host:
        return code if pod.group(1).lower() in (first := host.split(".")[0].lower(), *first.split("-")) else None
    text = "\n".join((name, subject(msg), body))
    if _named(text, [company]):
        return code
    m = JOB_SITES.search(addr.rpartition("@")[2])
    if m and m.group(2).split(".")[0].split("(")[0].lower() not in f"{site} {host}".lower():
        return None                                              # another job site's, and it does not say whose
    return None if _named(text, [c for c in others if c != company]) else code


def job_code_words(msg: EmailMessage) -> bool:
    """An email with a code about a job application?"""
    text = subject(msg) + "\n" + text_of(msg)
    return bool(CODE_WORDS.search(text) and (from_job_site(msg) or JOB_WORDS.search(text)))


def _named(text: str, companies: list[str]) -> str | None:
    """The company of yours that `text` names (whole words, as written; the longest one)."""
    hits = [c for c in companies if len(c) > 1 and re.search(rf"(?<!\w){re.escape(c)}(?!\w)", text)]
    return max(hits, key=len, default=None)


def company_in(msg: EmailMessage, companies: list[str], waiting: list[str]) -> str:
    """Who the code is for: `companies` are the ones you have applications with, `waiting`
    those whose form is asking for a code right now."""
    body = text_of(msg)
    hit = _named(subject(msg), companies)
    if hit:
        return hit
    m = APPLIED_TO.search(subject(msg)) or APPLIED_TO.search(body)
    if m:
        return " ".join(m.group(1).split())
    hit = _named(body, waiting) or _named(body, companies)
    if hit:
        return hit
    name, addr = parseaddr(sender(msg))
    who = " ".join(NO_REPLY.sub(" ", name).split()).strip(" -|@,")
    if who and "@" not in name and not SITE_NAMES.match(who):
        return who
    if re.search(r"@myworkday", addr, re.I) and not NO_REPLY.search(addr.partition("@")[0]):
        return addr.partition("@")[0].replace("-", " ").title()      # acme@myworkday.com
    if len(set(waiting)) == 1:             # the email names nobody, and one form is waiting
        return waiting[0]
    site = SITE_NAMES.match(who)
    if site:
        return f"A company on {site.group(0)}"
    return addr.rpartition("@")[2] or "Unknown sender"


class CodeWatch:
    """The codes that arrived while the app is open. `version` changes with `codes`."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.codes: list[dict] = []        # newest first: {id, company, code, at}
        self.version = 0
        self._seen: set[str] = set()
        self._conn = None
        self._last_uid = 0
        from .popup import ScreenPopup
        self.popup = ScreenPopup(self.dismiss)

    def current(self) -> list[dict]:
        oldest = (now_utc() - SHOW_FOR).strftime("%Y-%m-%dT%H:%M:%SZ")
        return [c for c in self.codes if c["at"] >= oldest]

    def dismiss(self, code_id: str) -> None:
        """Closed in the app or on the screen: gone from both."""
        self.codes = [c for c in self.codes if c["id"] != code_id]
        self.version += 1
        if self.popup._proc is not None:
            self.popup.show(self.current())

    # ---- the mailbox (blocking: runs in a worker thread) ----
    def _new_mail(self, box) -> list[EmailMessage]:
        """Messages not looked at before that may carry a code."""
        since = now_utc() - SHOW_FOR
        if box._fetch is not None:
            return [m for m in box._fetch(since) if may_have_code(m)]
        try:
            if self._conn is None:
                self._conn, self._last_uid = box._connect(), 0
            m = self._conn
            m.noop()                                       # the server tells of new mail here
            if self._last_uid:
                _, data = m.uid("search", None, "UID", f"{self._last_uid + 1}:*")
            else:
                _, data = m.uid("search", None, "SINCE", (since - timedelta(days=1)).strftime("%d-%b-%Y"))
            # "n:*" always names the newest message, also when it is older than n
            uids = [u for u in (data[0] or b"").split() if int(u) > self._last_uid]
            out = []
            for uid in uids[-MAX_FETCH:]:
                head = self._get(m, uid, "BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)]")
                if head is not None and (_when(head) or since) >= since and may_have_code(head):
                    full = self._get(m, uid, "BODY.PEEK[]")
                    if full is not None:
                        out.append(full)
            if uids:
                self._last_uid = int(uids[-1])
            return out
        except (imaplib.IMAP4.error, OSError) as e:
            self._drop()
            raise MailError(f"reading the mailbox failed: {e}") from e

    @staticmethod
    def _get(m, uid: bytes, what: str) -> EmailMessage | None:
        typ, d = m.uid("fetch", uid, f"({what})")
        if typ != "OK" or not d or not isinstance(d[0], tuple):
            return None
        return email.message_from_bytes(d[0][1], policy=email.policy.default)

    def _drop(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.shutdown()

    # ---- the app's loop ----
    def _companies(self) -> tuple[list[str], list[str]]:
        led = self.ctx.ledger
        rows = led.db.execute(
            f"SELECT p.company, p.state, p.reason FROM postings p JOIN applications a USING(posting_key) "
            f"WHERE p.state IN ({','.join('?' * (len(LANES) + 2))})",
            (*LANES, "submitted", "submitted_manual")).fetchall()
        known = list(dict.fromkeys(r[0] for r in rows if r[0]))
        waiting = [r[0] for r in rows if r[0] and r[1] == STUCK and str(r[2] or "").startswith("email_code")]
        return known, waiting

    def take(self, msgs: list[EmailMessage]) -> list[dict]:
        """Add the codes in `msgs`; returns the new ones."""
        new = []
        for msg in msgs:
            when = _when(msg)
            mid = str(msg.get("Message-ID") or f"{sender(msg)} {subject(msg)} {msg.get('Date')}")
            cid = hashlib.sha256(mid.encode("utf-8", "replace")).hexdigest()[:16]
            if cid in self._seen or when is None or when < now_utc() - SHOW_FOR:
                continue
            self._seen.add(cid)
            code = job_code(msg)
            if not code:
                continue
            company = company_in(msg, *self._companies())
            at = min(when, now_utc()).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            new.append({"id": cid, "company": company, "code": code, "at": at})
            log.info("%s sent you a code: it is shown in the app", company)        # never the code itself
        if new:
            self.codes = sorted(self.current() + new, key=lambda c: c["at"], reverse=True)
            self.version += 1
        return new

    async def poll(self, box) -> list[dict]:
        return self.take(await asyncio.to_thread(self._new_mail, box))

    async def run(self) -> None:
        """Look for codes for as long as the app is open. Ends at once when mail access is off."""
        box = self.ctx.mailbox
        if box is None:
            return
        failing = False
        try:
            while True:
                pause = POLL_S
                if self.ctx.profile.mail.show_codes:
                    try:
                        await self.poll(box)
                        failing = False
                    except Exception as e:  # noqa: BLE001 - codes are a convenience: the app goes on
                        if not failing:
                            log.warning("cannot look for emailed codes: %s (trying again every minute)", e)
                        failing, pause = True, RETRY_S
                await asyncio.to_thread(self.popup.show, self.current() if self.ctx.profile.mail.show_codes else [])
                await asyncio.sleep(pause)
        finally:
            self._drop()
            self.popup.close()
