"""Playwright Chromium with the Simplify extension (§8.1).

Branded Chrome/Edge no longer allow side-loading extensions, so this always
uses Playwright's bundled Chromium (never channel="chrome"). The persistent
profile in browser-profile/ keeps the Simplify login between runs.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import weakref

log = logging.getLogger(__name__)


# ------------------------------------------------- background tabs at full speed --
# Chromium draws a tab that is not in front about once a second (unless the front tab happens to
# be moving), and hands a mouse move to the page only with its next drawn frame. A click, which
# waits for a few frames, then takes 2 s instead of 0.04 s. MEASURED 2026-12-25 in a visible
# Chromium with three tabs. Almost every form is filled in a background tab. While something
# records a tab, Chromium draws it at full speed: a 32-pixel screencast is enough, and since its
# frames are never acknowledged, only the first few pictures are ever made.
_drawing: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()     # page -> its CDP session


async def keep_drawing(page) -> None:
    """Draw this tab at full speed also while it is in the background, until let_rest."""
    if page in _drawing or page.is_closed():
        return
    try:
        cdp = await page.context.new_cdp_session(page)
        _drawing[page] = cdp
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 1, "maxWidth": 32, "maxHeight": 32})
    except Exception as e:  # noqa: BLE001 - without it the form fills all the same, slower
        _drawing.pop(page, None)
        log.debug("cannot keep a background tab drawing: %s", e)


async def let_rest(page) -> None:
    """Back to Chromium's own pace: a finished tab kept open should cost nothing."""
    cdp = _drawing.pop(page, None)
    if cdp is None or page.is_closed():
        return
    try:
        await cdp.send("Page.stopScreencast")
        await cdp.detach()
    except Exception as e:  # noqa: BLE001
        log.debug("could not let a tab rest: %s", e)


@contextlib.asynccontextmanager
async def drawing(page):
    """Full speed for work in a tab that is resting."""
    was = page in _drawing
    await keep_drawing(page)
    try:
        yield
    finally:
        if not was:
            await let_rest(page)


async def settle_extension(context, consent: str) -> None:
    """Wait for Simplify's service worker, re-apply the consent choice, keep its auto-submit
    off, close its tutorial tabs.

    Simplify treats every launch as a fresh install (see simplify.apply_consent).
    """
    from .simplify import apply_consent, auto_advance_off
    if not context.service_workers:
        try:
            await context.wait_for_event("serviceworker", timeout=10000)
        except Exception:  # noqa: BLE001
            log.warning("no extension service worker after 10s")
    await apply_consent(context, consent)
    await auto_advance_off(context)
    await asyncio.sleep(0.5)
    for p in list(context.pages):
        if p.url.startswith("chrome-extension://"):
            await p.close()


def set_parallel(ctx) -> str:
    """Before the browser starts: patch Simplify's hidden-tab pause in the tool's copy of the
    extension (or restore it when browser.parallel_fill is off) and record whether forms fill
    at once (ctx.simplify_parallel). Returns the patch state."""
    from .simplify import patch_hidden_pause
    want = ctx.profile.browser.parallel_fill
    state = patch_hidden_pause(ctx.paths.extension, on=want)
    ctx.simplify_parallel = want and state == "patched"
    ctx.simplify_patch = state
    if want and state != "patched":
        log.warning("Simplify's background-tab pause could not be switched off (%s): forms take turns in front "
                    "this run, as before. A new Simplify version may need browser/simplify.py HIDDEN_CHECK updated.",
                    state.replace("_", " "))
    elif want:
        log.debug("Simplify fills every open form at once")
    return state


class BrowserSession:
    """`async with BrowserSession(ctx) as bs:` -> bs.context (a BrowserContext).

    Tests set ctx.browser_overrides = {"headless": True, "extension": False} to
    drive local fixture forms without a display or Simplify.
    """

    def __init__(self, ctx):
        self.ctx = ctx
        self.pw = None
        self.context = None
        self.closed = False           # the window was closed (by the user, or a crash)
        ov = getattr(ctx, "browser_overrides", None) or {}
        self.headless = ov.get("headless", False)
        self.use_extension = ov.get("extension", True)
        self.user_data_dir = ov.get("user_data_dir") or ctx.paths.browser_profile

    async def __aenter__(self) -> "BrowserSession":
        from playwright.async_api import async_playwright
        cfg = self.ctx.profile.browser
        args = ["--no-first-run", "--no-default-browser-check", "--disable-features=Translate"]
        if self.use_extension:
            ext = str(self.ctx.paths.extension)
            args += [f"--disable-extensions-except={ext}", f"--load-extension={ext}"]
            set_parallel(self.ctx)
        self.pw = await async_playwright().start()
        kw = dict(headless=self.headless, args=args, no_viewport=True, accept_downloads=True,
                  ignore_default_args=["--disable-extensions"] if self.use_extension else None)
        if cfg.executable_path:
            kw["executable_path"] = cfg.executable_path
        self.user_data_dir.mkdir(parents=True, exist_ok=True)
        self.context = await self.pw.chromium.launch_persistent_context(str(self.user_data_dir), **kw)
        self.context.set_default_timeout(cfg.page_timeout_s * 1000)
        self.context.on("close", lambda _ctx: setattr(self, "closed", True))
        if self.use_extension:
            await self._settle_extension()
        # one window; its blank first tab stays, so closing work tabs never closes the window
        if not self.context.pages:
            await self.context.new_page()
        return self

    async def _settle_extension(self):
        await settle_extension(self.context, self.ctx.profile.browser.simplify_consent)

    def extension_loaded(self) -> bool:
        return any(w.url.startswith("chrome-extension://") for w in self.context.service_workers)

    async def new_page(self):
        """A new tab in the tool's browser window, at full speed also when it is not in front."""
        page = await self.context.new_page()
        await keep_drawing(page)
        return page

    async def __aexit__(self, *exc):
        try:
            if self.context is not None:
                await self.context.close()
        finally:
            if self.pw is not None:
                await self.pw.stop()


# ------------------------------------------------- the window in front of you --
async def show_window(page) -> None:
    """Put this tab, and the tool's browser window, in front of everything else.

    Bringing a tab to the front only changes the tab inside the tool's browser; the
    review page you clicked on is in your own browser, which stays on top. Windows lets a
    program take the foreground only just after keyboard input, so on Windows the window
    is raised the way that allows (win_foreground); elsewhere, or if that does not take,
    the window is minimised and restored, which raises it (and brings it back from the
    taskbar if it was minimised)."""
    try:
        await page.bring_to_front()
    except Exception:  # noqa: BLE001 - a closed tab simply is not shown
        return
    if sys.platform == "win32":
        try:
            title = await page.title()
        except Exception:  # noqa: BLE001
            title = ""
        if title and await asyncio.to_thread(win_foreground, title):
            return
    await _restore_on_top(page)


async def _restore_on_top(page) -> None:
    try:
        cdp = await page.context.new_cdp_session(page)
    except Exception:  # noqa: BLE001
        return
    try:
        tid = (await cdp.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
        wid = (await cdp.send("Browser.getWindowForTarget", {"targetId": tid}))["windowId"]
        was = (await cdp.send("Browser.getWindowBounds", {"windowId": wid}))["bounds"].get("windowState", "normal")
        if was == "fullscreen":
            return
        if was != "minimized":
            await cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": "minimized"}})
        back = "maximized" if was == "maximized" else "normal"
        await cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": back}})
    except Exception as e:  # noqa: BLE001 - a window that will not move is still open
        log.debug("could not raise the browser window: %s", e)
    finally:
        try:
            await cdp.detach()
        except Exception:  # noqa: BLE001
            pass


def win_foreground(title: str) -> bool:
    """Windows: bring the visible browser window whose title starts with `title` to the
    foreground. True when Windows says it is in front."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    found: list = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value.startswith(title):
                found.append(hwnd)
        return True
    user32.EnumWindows(each, 0)
    if not found:
        return False
    hwnd = found[0]
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)                       # SW_RESTORE
    # the foreground lock lifts for the process that last had keyboard input: a lone Alt
    # press and release (no character, no shortcut) is the documented way to qualify
    user32.keybd_event(0x12, 0, 0, 0)                    # VK_MENU down
    user32.keybd_event(0x12, 0, 0x0002, 0)               # VK_MENU up (KEYEVENTF_KEYUP)
    user32.SetForegroundWindow(hwnd)
    return user32.GetForegroundWindow() == hwnd
