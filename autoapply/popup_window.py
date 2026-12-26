"""The codes job sites email you, in front of every window: company, code, Copy code, time ago.

`python -m autoapply.popup_window`, started by popup.py. Windows only, with Windows' own
window functions: nothing is compiled, so there is no program of our own for an antivirus
to distrust. The window never takes the keyboard focus, so a code can be pasted into the
form you are in.

stdin: one line per change, base64 of "id TAB company TAB code TAB unix-seconds" lines (all
the codes to show). stdout: the id of a code you dismissed. Ends when stdin closes.
"""
from __future__ import annotations

import base64
import ctypes
import queue
import sys
import threading
import time
from ctypes import wintypes as w
from dataclasses import dataclass

TITLE = "Cygnus codes"
WIDTH, CARD = 340, 92                                    # at 100 % display scaling
BLUE, WHITE, INK, GREY, BORDER = 0x1F6FEB, 0xFFFFFF, 0x1B2127, 0x5D6872, 0xC9D0D7
COPY, DISMISS = 1000, 2000                               # button ids: + the card's number
CHANGED = 0x8001                                         # WM_APP + 1: a new list is waiting


@dataclass
class Code:
    id: str
    company: str
    code: str
    at: int
    copy_text: str = "Copy code"


def read_codes(line: str) -> list[Code]:
    rows = [r.split("\t") for r in base64.b64decode(line).decode("utf-8").split("\n") if r]
    return [Code(r[0], r[1], r[2], int(r[3])) for r in rows if len(r) == 4]


def ago(at: float, now: float) -> str:
    s = int(now - at)
    return "just now" if s < 60 else f"{s // 60} min ago"


class DrawItem(ctypes.Structure):
    _fields_ = [("CtlType", w.UINT), ("CtlID", w.UINT), ("itemID", w.UINT), ("itemAction", w.UINT),
                ("itemState", w.UINT), ("hwndItem", w.HWND), ("hDC", w.HDC), ("rcItem", w.RECT),
                ("itemData", ctypes.c_size_t)]


class Paint(ctypes.Structure):
    _fields_ = [("hdc", w.HDC), ("fErase", w.BOOL), ("rcPaint", w.RECT), ("fRestore", w.BOOL),
                ("fIncUpdate", w.BOOL), ("rgbReserved", ctypes.c_byte * 32)]


class Monitor(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]


def windows_functions():
    """(user32, gdi32, kernel32) with their types: handles are 64 bits wide."""
    u, g, k = (ctypes.WinDLL(n, use_last_error=True) for n in ("user32", "gdi32", "kernel32"))
    P, LRESULT = ctypes.c_void_p, ctypes.c_ssize_t
    for lib, name, res, args in (
            (u, "DefWindowProcW", LRESULT, (w.HWND, w.UINT, w.WPARAM, w.LPARAM)),
            (u, "CreateWindowExW", w.HWND, (w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, *[ctypes.c_int] * 4,
                                            w.HWND, P, w.HINSTANCE, P)),
            (u, "DestroyWindow", w.BOOL, (w.HWND,)),
            (u, "ShowWindow", w.BOOL, (w.HWND, ctypes.c_int)),
            (u, "SetWindowPos", w.BOOL, (w.HWND, w.HWND, *[ctypes.c_int] * 4, w.UINT)),
            (u, "InvalidateRect", w.BOOL, (w.HWND, P, w.BOOL)),
            (u, "PostMessageW", w.BOOL, (w.HWND, w.UINT, w.WPARAM, w.LPARAM)),
            (u, "GetMessageW", ctypes.c_int, (P, w.HWND, w.UINT, w.UINT)),
            (u, "TranslateMessage", w.BOOL, (P,)),
            (u, "DispatchMessageW", LRESULT, (P,)),
            (u, "BeginPaint", w.HDC, (w.HWND, P)),
            (u, "EndPaint", w.BOOL, (w.HWND, P)),
            (u, "FillRect", ctypes.c_int, (w.HDC, P, w.HBRUSH)),
            (u, "DrawTextW", ctypes.c_int, (w.HDC, w.LPCWSTR, ctypes.c_int, P, w.UINT)),
            (u, "GetDC", w.HDC, (w.HWND,)),
            (u, "ReleaseDC", ctypes.c_int, (w.HWND, w.HDC)),
            (u, "SetTimer", ctypes.c_size_t, (w.HWND, ctypes.c_size_t, w.UINT, P)),
            (u, "LoadCursorW", w.HANDLE, (w.HINSTANCE, P)),
            (u, "GetCursorPos", w.BOOL, (P,)),
            (u, "MonitorFromPoint", w.HANDLE, (w.POINT, w.DWORD)),
            (u, "GetMonitorInfoW", w.BOOL, (w.HANDLE, P)),
            (u, "OpenClipboard", w.BOOL, (w.HWND,)),
            (u, "SetClipboardData", w.HANDLE, (w.UINT, w.HANDLE)),
            (u, "RegisterClassW", w.ATOM, (P,)),
            (g, "CreateSolidBrush", w.HBRUSH, (w.COLORREF,)),
            (g, "CreateFontW", w.HFONT, (*[ctypes.c_int] * 5, *[w.DWORD] * 8, w.LPCWSTR)),
            (g, "SelectObject", w.HGDIOBJ, (w.HDC, w.HGDIOBJ)),
            (g, "SetTextColor", w.COLORREF, (w.HDC, w.COLORREF)),
            (g, "SetBkMode", ctypes.c_int, (w.HDC, ctypes.c_int)),
            (g, "GetDeviceCaps", ctypes.c_int, (w.HDC, ctypes.c_int)),
            (k, "GetModuleHandleW", w.HMODULE, (w.LPCWSTR,)),
            (k, "GlobalAlloc", w.HGLOBAL, (w.UINT, ctypes.c_size_t)),
            (k, "GlobalLock", P, (w.HGLOBAL,)),
            (k, "GlobalUnlock", w.BOOL, (w.HGLOBAL,)),
            (k, "GlobalFree", w.HGLOBAL, (w.HGLOBAL,))):
        f = getattr(lib, name)
        f.restype, f.argtypes = res, args
    return u, g, k


def colour(rgb: int) -> int:
    """0xRRGGBB as Windows has it, 0xBBGGRR."""
    return (rgb & 0xFF) << 16 | rgb & 0xFF00 | rgb >> 16


class Popup:
    def __init__(self):
        self.u, self.g, self.k = windows_functions()
        self.u.SetProcessDPIAware()
        dc = self.u.GetDC(None)
        self.dpi = self.g.GetDeviceCaps(dc, 88)           # LOGPIXELSX
        self.u.ReleaseDC(None, dc)
        self.codes: list[Code] = []
        self.buttons: list[int] = []
        self.lines: queue.Queue[str] = queue.Queue()
        self.brush = {c: self.g.CreateSolidBrush(colour(c)) for c in (BLUE, WHITE, BORDER)}
        self.font = {n: self.g.CreateFontW(-round(pt * self.dpi / 72), 0, 0, 0, weight, 0, 0, 0, 1, 0, 0, 5, 0, face)
                     for n, pt, weight, face in (("company", 10, 700, "Segoe UI"), ("ago", 8.5, 400, "Segoe UI"),
                                                 ("code", 17, 700, "Consolas"), ("long code", 13, 700, "Consolas"),
                                                 ("button", 9, 700, "Segoe UI"))}
        proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

        class WindowClass(ctypes.Structure):
            _fields_ = [("style", w.UINT), ("lpfnWndProc", proc), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", w.HINSTANCE), ("hIcon", w.HANDLE),
                        ("hCursor", w.HANDLE), ("hbrBackground", w.HBRUSH), ("lpszMenuName", w.LPCWSTR),
                        ("lpszClassName", w.LPCWSTR)]
        self._proc = proc(self.on_message)                # kept: Windows calls it as long as the window lives
        self.module = self.k.GetModuleHandleW(None)
        cls = WindowClass(0x20000, self._proc, 0, 0, self.module, None,                      # CS_DROPSHADOW
                          self.u.LoadCursorW(None, 32512), self.brush[BORDER], None, "CygnusCodes")
        if not self.u.RegisterClassW(ctypes.byref(cls)):
            raise ctypes.WinError(ctypes.get_last_error())
        # TOPMOST, TOOLWINDOW (not in the taskbar), NOACTIVATE; WS_POPUP, WS_CLIPCHILDREN
        self.hwnd = self.u.CreateWindowExW(0x8 | 0x80 | 0x08000000, "CygnusCodes", TITLE, 0x80000000 | 0x02000000,
                                           0, 0, 10, 10, None, None, self.module, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self.u.SetTimer(self.hwnd, 1, 5000, None)         # "2 min ago" moves on; back in front

    def px(self, n: float) -> int:
        return round(n * self.dpi / 96)

    def rect(self, card: int, x: int, y: int, width: int, height: int) -> w.RECT:
        """A place on a card, in the window's pixels."""
        top = 1 + card * (self.px(CARD) + 1)
        return w.RECT(1 + self.px(x), top + self.px(y), 1 + self.px(x + width), top + self.px(y + height))

    # ---- what it shows ----
    def show(self, codes: list[Code]) -> None:
        old = {c.id: c for c in self.codes}
        self.codes = [old[c.id] if c.id in old and old[c.id].code == c.code else c for c in codes]
        for b in self.buttons:
            self.u.DestroyWindow(b)
        self.buttons = []
        if not self.codes:
            self.u.ShowWindow(self.hwnd, 0)
            return
        for i, c in enumerate(self.codes):
            for button, name, place in ((COPY, f"Copy the code from {c.company}", (226, 44, 100, 34)),
                                        (DISMISS, f"Dismiss the code from {c.company}", (304, 8, 28, 26))):
                r = self.rect(i, *place)
                self.buttons.append(self.u.CreateWindowExW(      # WS_CHILD, WS_VISIBLE, BS_OWNERDRAW
                    0, "BUTTON", name, 0x40000000 | 0x10000000 | 0xB, r.left, r.top, r.right - r.left,
                    r.bottom - r.top, self.hwnd, button + i, self.module, None))
        area = self.work_area()
        width, height = self.px(WIDTH) + 2, 1 + len(self.codes) * (self.px(CARD) + 1)
        # topmost (-1); NOACTIVATE, SHOWWINDOW
        self.u.SetWindowPos(self.hwnd, -1, area.right - width - self.px(16), area.top + self.px(16), width, height,
                            0x10 | 0x40)
        self.u.InvalidateRect(self.hwnd, None, True)

    def work_area(self) -> w.RECT:
        """Of the screen you are working on, without the taskbar."""
        at, info = w.POINT(), Monitor()
        info.cbSize = ctypes.sizeof(info)
        self.u.GetCursorPos(ctypes.byref(at))
        self.u.GetMonitorInfoW(self.u.MonitorFromPoint(at, 2), ctypes.byref(info))
        return info.rcWork

    def text(self, dc, font: str, rgb: int, s: str, r: w.RECT, how: int) -> None:
        old = self.g.SelectObject(dc, self.font[font])
        self.g.SetBkMode(dc, 1)
        self.g.SetTextColor(dc, colour(rgb))
        # DT_VCENTER, DT_SINGLELINE, DT_NOPREFIX, DT_END_ELLIPSIS
        self.u.DrawTextW(dc, s, -1, ctypes.byref(r), how | 0x4 | 0x20 | 0x800 | 0x8000)
        self.g.SelectObject(dc, old)

    def paint(self) -> None:
        p = Paint()
        dc = self.u.BeginPaint(self.hwnd, ctypes.byref(p))
        for i, c in enumerate(self.codes):
            self.u.FillRect(dc, ctypes.byref(self.rect(i, 0, 0, WIDTH, CARD)), self.brush[WHITE])
            self.u.FillRect(dc, ctypes.byref(self.rect(i, 0, 0, 4, CARD)), self.brush[BLUE])
            self.text(dc, "company", INK, c.company, self.rect(i, 14, 10, 200, 22), 0)
            self.text(dc, "ago", GREY, ago(c.at, time.time()), self.rect(i, 214, 10, 86, 22), 2)       # DT_RIGHT
            self.text(dc, "long code" if len(c.code) > 8 else "code", INK, c.code, self.rect(i, 14, 42, 206, 38), 0)
        self.u.EndPaint(self.hwnd, ctypes.byref(p))

    def paint_button(self, d: DrawItem) -> None:
        copy = d.CtlID < DISMISS
        i = d.CtlID - (COPY if copy else DISMISS)
        if i >= len(self.codes):
            return
        self.u.FillRect(d.hDC, ctypes.byref(d.rcItem), self.brush[BLUE if copy else WHITE])
        self.text(d.hDC, "button", WHITE if copy else GREY, self.codes[i].copy_text if copy else "\u2715",
                  d.rcItem, 1)                            # DT_CENTER

    # ---- what you click ----
    def copy(self, s: str) -> bool:
        raw = s.encode("utf-16-le") + b"\0\0"
        for _ in range(5):                                # another program may have it open for a moment
            if self.u.OpenClipboard(self.hwnd):
                break
            time.sleep(0.1)
        else:
            return False
        try:
            self.u.EmptyClipboard()
            mem = self.k.GlobalAlloc(0x2, len(raw))       # GMEM_MOVEABLE
            ctypes.memmove(self.k.GlobalLock(mem), raw, len(raw))
            self.k.GlobalUnlock(mem)
            if self.u.SetClipboardData(13, mem):          # CF_UNICODETEXT; the memory is Windows' now
                return True
            self.k.GlobalFree(mem)
            return False
        finally:
            self.u.CloseClipboard()

    def on_click(self, button: int) -> None:
        i = button - (DISMISS if button >= DISMISS else COPY)
        if not 0 <= i < len(self.codes):
            return
        c = self.codes[i]
        if button >= DISMISS:
            print(c.id, flush=True)                       # the app sends the list without it
            return
        c.copy_text = "Copied" if self.copy(c.code) else "Try again"
        self.u.InvalidateRect(self.buttons[i * 2], None, True)

    # ---- Windows ----
    def on_message(self, hwnd, msg, wp, lp):
        if msg == 0x0F:                                   # WM_PAINT
            self.paint()
        elif msg == 0x2B:                                 # WM_DRAWITEM
            self.paint_button(ctypes.cast(ctypes.c_void_p(lp), ctypes.POINTER(DrawItem)).contents)
        elif msg == 0x111:                                # WM_COMMAND: a button
            self.on_click(wp & 0xFFFF)
        elif msg == 0x21:                                 # WM_MOUSEACTIVATE
            return 3                                      # MA_NOACTIVATE: the click counts, the focus stays
        elif msg == 0x113 and self.codes:                 # WM_TIMER
            self.u.SetWindowPos(self.hwnd, -1, 0, 0, 0, 0, 0x1 | 0x2 | 0x10)
            self.u.InvalidateRect(self.hwnd, None, False)
        elif msg == CHANGED:
            while not self.lines.empty():
                self.show(read_codes(self.lines.get()))
        elif msg == 0x02:                                 # WM_DESTROY
            self.u.PostQuitMessage(0)
        else:
            return self.u.DefWindowProcW(hwnd, msg, wp, lp)
        return 0

    def listen(self) -> None:
        for line in sys.stdin:
            self.lines.put(line)
            self.u.PostMessageW(self.hwnd, CHANGED, 0, 0)
        self.u.PostMessageW(self.hwnd, 0x10, 0, 0)        # WM_CLOSE

    def run(self) -> None:
        threading.Thread(target=self.listen, daemon=True).start()
        msg = w.MSG()
        while self.u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            self.u.TranslateMessage(ctypes.byref(msg))
            self.u.DispatchMessageW(ctypes.byref(msg))


if __name__ == "__main__":
    Popup().run()
