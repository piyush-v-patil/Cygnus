"""Clicks in a background tab of a visible browser: with and without launch.keep_drawing.
Fails when a tab the tool fills in is slowed down by Chromium (see browser/launch.py)."""
import asyncio
import statistics
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autoapply.browser.launch import BrowserSession, let_rest  # noqa: E402

FORM = "<title>form</title>" + "".join(
    f"<input type=checkbox id=c{i}><button type=button id=b{i}>answer {i}</button><br>" for i in range(20))


async def clicks(page) -> list[int]:
    out = []
    for i in range(8):
        start = time.perf_counter()
        await page.locator(f"#b{i}").click(timeout=15000)
        out.append(round((time.perf_counter() - start) * 1000))
    return out


async def main(browser: str | None) -> None:
    cfg = SimpleNamespace(executable_path=browser, page_timeout_s=30)
    ctx = SimpleNamespace(profile=SimpleNamespace(browser=cfg),
                          browser_overrides={"extension": False, "user_data_dir": Path(tempfile.mkdtemp())})
    async with BrowserSession(ctx) as bs:
        pages = [await bs.new_page() for _ in range(3)]
        for p in pages:
            await p.set_content(FORM)
        await let_rest(pages[1])                    # as Chromium treats it by itself
        await asyncio.sleep(5)
        slow, fast = await clicks(pages[1]), await clicks(pages[0])
        print(f"background tab by itself:     {slow} ms per click")
        print(f"background tab kept drawing:  {fast} ms per click", flush=True)
        # the last ones: the slowdown sets in after a few drawn frames
        if statistics.median(fast[3:]) > 400:
            raise SystemExit("FAILED: background tabs are slow in spite of keep_drawing")
        print(f"ok: {statistics.median(slow[3:]) / statistics.median(fast[3:]):.0f}x", flush=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None))
