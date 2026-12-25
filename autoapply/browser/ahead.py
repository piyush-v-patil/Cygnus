"""Claude's answers, asked for while Simplify is still filling.

Once a form is open its questions can be read. Those that are not in the answer bank, not
covered by your work preferences, and that Simplify did not fill on earlier forms go to Claude
at once instead of after Simplify. It is the same request with the same checks (llm/answer.py),
only earlier. An answer Simplify turns out to have is dropped; that costs one line in the
request, while a question left out here would cost a second request for the form. What could
not be foreseen (a question that appears later) is asked afterwards, as before.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace

from ..llm.answer import answer_fields
from ..normalize import normalize_question
from ..questions import standing_value
from .fields import combobox_options

log = logging.getLogger(__name__)
CHOICES = ("select", "combobox", "radio", "buttons")


def field_listing(f) -> dict:
    """A field as Claude is told about it."""
    return {"id": f.key, "label": f.label, "type": f.kind if f.kind != "text" else (f.input_type or "text"),
            "options": f.options, "required": f.required, "max_length": f.max_length}


def simplify_fills(ctx) -> set[str]:
    """The questions Simplify filled on recent forms: left to it."""
    out: set[str] = set()
    for (raw,) in ctx.ledger.db.execute("SELECT fill_plan_json FROM applications WHERE fill_plan_json IS NOT NULL "
                                        "ORDER BY updated_at DESC LIMIT 60"):
        out.update(normalize_question(e.get("label") or "") for e in json.loads(raw or "[]")
                   if e.get("source") == "simplify")
    return out


async def foreseen(ctx, page, fields: list, posting: dict, resume_text: str, known=()) -> list[dict]:
    """The questions on a form just opened that will most likely be Claude's to answer. A dropdown
    shows its options only once it is opened, so the required ones are opened for a look: held
    back for later, a single one would mean a second request for the same form."""
    from .fill import OPTION_CAP
    theirs = simplify_fills(ctx)
    out = []
    for f in fields:
        label = normalize_question(f.label)
        if not label or not f.empty or not f.visible or f.section or f.is_cover_letter or f.is_eeo \
                or f.kind not in ("text", "textarea", *CHOICES) or label in theirs or (label, f.kind) in known \
                or not (f.required or f.kind in ("text", "textarea")):
            continue
        if f.kind == "combobox" and not f.options:
            f = replace(f, options=await combobox_options(page, f))
        options = f.options if 0 < len(f.options) < OPTION_CAP else None      # a cut list is not all there is
        if ctx.answers.lookup(f.label, f.answer_kind, options) is not None or standing_value(
                f.label, f.answer_kind, options, ctx.profile.work, posting.get("company", ""), resume_text) is not None:
            continue
        out.append(field_listing(f))
    return out


class Ahead:
    """One page's early request. `take` gives the answers that still fit the form."""

    def __init__(self):
        self.asked: dict[str, dict] = {}
        self.task = None

    @classmethod
    async def start(cls, ctx, page, fields: list, posting: dict, desc: str, resume_text: str, known=()) -> "Ahead":
        self = cls()
        self.asked = {i["id"]: i for i in await foreseen(ctx, page, fields, posting, resume_text, known)}
        if self.asked:
            log.info("    asking Claude about %d question(s) while Simplify fills", len(self.asked))
            self.task = asyncio.ensure_future(asyncio.to_thread(
                answer_fields, ctx.llm, ctx.profile, resume_text, posting, desc, list(self.asked.values())))
            self.task.add_done_callback(lambda t: t.cancelled() or t.exception())       # a form given up on
        return self

    async def take(self, fields: list) -> dict[str, dict]:
        """Answers for these blanks: only for a question that is still the same, with the same
        options. Nothing when the request failed; the usual one then says why."""
        same = [f for f in fields if (a := self.asked.get(f.key)) is not None and a == field_listing(f)]
        if self.task is None or not same:
            return {}
        try:
            answers = await asyncio.shield(self.task)
        except Exception as e:  # noqa: BLE001 - asked again in the usual way
            log.info("    the early answers did not come (%s); asking again", type(e).__name__)
            return {}
        return {f.key: answers[f.key] for f in same if f.key in answers}
