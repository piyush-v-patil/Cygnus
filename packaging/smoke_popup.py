"""The on-screen code popup on a real Windows: in front, without taking the focus, Copy code
and dismiss work. Prints a small screenshot into the log."""
import base64
import ctypes
import io
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PIL import ImageGrab  # noqa: E402

from autoapply.mailbox import now_utc  # noqa: E402
from autoapply.popup import ScreenPopup  # noqa: E402

u = ctypes.windll.user32
u.SetProcessDPIAware()
for f in (u.FindWindowW, u.FindWindowExW, u.GetForegroundWindow):
    f.restype = wintypes.HWND
u.GetForegroundWindow.argtypes = []
u.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
u.IsWindowVisible.argtypes = [wintypes.HWND]


def until(what, check, timeout_s=15):
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        got = check()
        if got:
            print("ok:", what, flush=True)
            return got
        time.sleep(0.2)
    raise SystemExit(f"FAILED: {what}")


def click(button):
    """A real click of the mouse in the middle of it."""
    r = wintypes.RECT()
    u.GetWindowRect(wintypes.HWND(button), ctypes.byref(r))
    u.SetCursorPos((r.left + r.right) // 2, (r.top + r.bottom) // 2)
    time.sleep(0.2)
    u.mouse_event(0x2, 0, 0, 0, 0)
    time.sleep(0.1)
    u.mouse_event(0x4, 0, 0, 0, 0)
    time.sleep(0.5)


def shot(name):
    r = wintypes.RECT()
    u.GetWindowRect(wintypes.HWND(win), ctypes.byref(r))
    b = io.BytesIO()
    ImageGrab.grab((r.left - 120, 0, r.right + 16, r.bottom + 30)).quantize(32).save(b, "PNG", optimize=True)
    print(name, base64.b64encode(b.getvalue()).decode(), flush=True)


note = subprocess.Popen(["notepad.exe"])                   # stands in for the form you are typing in
time.sleep(3)
before = u.GetForegroundWindow()
gone = []
at = now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")
pop = ScreenPopup(gone.append)
pop.show([{"id": "a1", "company": "Beta Labs", "code": "QWER5678", "at": at},
          {"id": "b2", "company": "Müller & Söhne", "code": "482913", "at": at[:11] + "00:00:00Z"}])
assert not pop.off
win = until("the popup is on the screen", lambda: (h := u.FindWindowW(None, "Cygnus codes")) and u.IsWindowVisible(h) and h)
time.sleep(1)
assert u.GetWindowLongW(win, -20) & 0x8, "not topmost"
assert u.GetForegroundWindow() == before, "it took the focus"
print("ok: in front of every window, focus stays where it was", flush=True)
shot("SHOT1")
click(u.FindWindowExW(win, None, None, "Copy the code from Beta Labs"))
until("Copy code copies it", lambda: subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard"],
                                                    capture_output=True, text=True).stdout.strip() == "QWER5678")
shot("SHOT2")
click(u.FindWindowExW(win, None, None, "Dismiss the code from Beta Labs"))
until("dismissing is reported", lambda: gone == ["a1"])
assert u.GetForegroundWindow() == before, "a click took the focus"
print("ok: clicking leaves the focus where it was", flush=True)
pop.show([])
until("no codes, no popup", lambda: not u.IsWindowVisible(win))
proc = pop._proc
pop.close()
assert proc.poll() is not None
note.kill()
