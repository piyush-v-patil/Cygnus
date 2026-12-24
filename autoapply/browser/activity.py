"""Stay out of the user's way: notice when they work in a form kept open for them.

While a batch fills, every new form opens a tab in front (and, when forms take turns, comes
to the front again for Simplify). That must not happen under someone's hands, so the fill waits until the user
has left the finished forms alone for `browser.wait_while_you_type_s`.

Only finished (kept) tabs are listened to, so the typing of a fill never counts. The listener runs in an isolated world: the site's scripts can see neither it nor its binding.
"""
from __future__ import annotations

import asyncio
import logging
import time
import weakref

log = logging.getLogger(__name__)
WORLD = "cygnus"
BINDING = "cygnusActive"
LISTEN_JS = """(() => {
  if (globalThis.__cygnusListening) return;
  globalThis.__cygnusListening = true;
  let last = 0;
  const seen = (e) => {
    const now = Date.now();
    if (!e.isTrusted || now - last < 500) return;
    last = now;
    cygnusActive('');
  };
  for (const t of ['keydown', 'input', 'pointerdown', 'pointermove', 'wheel', 'touchstart'])
    addEventListener(t, seen, {capture: true, passive: true});
})()"""


class UserActivity:
    def __init__(self, idle_s: float):
        self.idle_s = idle_s
        self.last: float | None = None        # time.monotonic() of the user's last action
        self._told = False
        self._watched: weakref.WeakSet = weakref.WeakSet()

    async def watch(self, page) -> None:
        """Listen in `page` (and in whatever it navigates to) from now on."""
        if self.idle_s <= 0 or page in self._watched or page.is_closed():
            return
        self._watched.add(page)
        try:
            cdp = await page.context.new_cdp_session(page)
            cdp.on("Runtime.bindingCalled", self._on_binding)
            await cdp.send("Page.enable")
            await cdp.send("Runtime.enable")
            await cdp.send("Runtime.addBinding", {"name": BINDING, "executionContextName": WORLD})
            await cdp.send("Page.addScriptToEvaluateOnNewDocument",
                           {"source": LISTEN_JS, "worldName": WORLD, "runImmediately": True})
        except Exception as e:  # noqa: BLE001 - without it the fill just does not wait
            log.debug("cannot tell when you use this tab: %s", e)

    def _on_binding(self, event: dict) -> None:
        if event.get("name") == BINDING:
            self.last = time.monotonic()

    def busy(self) -> bool:
        return self.last is not None and time.monotonic() - self.last < self.idle_s

    async def wait_until_idle(self) -> None:
        if not self.busy():
            return
        if not self._told:                    # several forms wait at once: said once
            self._told = True
            log.info("    you are working in a form: no new tabs until you pause for %g s", self.idle_s)
        while self.busy():
            await asyncio.sleep(0.25)
        self._told = False
