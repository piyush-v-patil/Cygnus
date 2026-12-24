"""Open the review page as its own app window: no tabs, no address bar, its own taskbar entry.

Chromium browsers (Chrome, Edge, Brave, Vivaldi, Opera) open a page as an app with
`--app=<url>`. The Windows default browser is used when it is one of them; otherwise
(Firefox, say) Edge, which every Windows PC has. If none can be started, the page opens
in a normal tab as before.
"""
from __future__ import annotations

import logging
import os
import shlex
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path, PureWindowsPath

log = logging.getLogger(__name__)

# ProgId of the default http handler -> a Chromium browser that can open --app windows
CHROMIUM_PROGIDS = ("chromehtml", "msedgehtm", "bravehtml", "vivaldihtm", "operastable", "chromiumhtm",
                    "operagxstable", "bravebhtml", "bravessehtml")
CHROMIUM_EXES = ("chrome.exe", "msedge.exe", "brave.exe", "vivaldi.exe", "opera.exe", "launcher.exe", "chromium.exe")
LINUX_MAC = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "brave-browser")


def _exe_from_command(cmd: str) -> str | None:
    """The program path at the start of a registry `shell\\open\\command` value."""
    cmd = (cmd or "").strip()
    if not cmd:
        return None
    if cmd.startswith('"'):
        return cmd[1:].split('"', 1)[0]
    try:
        return shlex.split(cmd, posix=False)[0]
    except ValueError:
        return cmd.split(" ", 1)[0]


def is_chromium(prog_id: str | None, exe: str | None) -> bool:
    if prog_id and prog_id.lower().startswith(CHROMIUM_PROGIDS):
        return True
    return bool(exe) and PureWindowsPath(exe).name.lower() in CHROMIUM_EXES


def _windows_default() -> tuple[str | None, str | None]:
    """(ProgId, exe) of the Windows default browser, or (None, None)."""
    try:
        import winreg
    except ImportError:
        return None, None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations"
                                                      r"\UrlAssociations\http\UserChoice") as k:
            prog_id = winreg.QueryValueEx(k, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog_id + r"\shell\open\command") as k:
            exe = _exe_from_command(winreg.QueryValueEx(k, "")[0])
        return prog_id, exe
    except OSError:
        return None, None


def _edge() -> str | None:
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.exists():
                return str(p)
    return shutil.which("msedge")


def app_browser() -> str | None:
    """The browser to open the app window with: the default one if it is Chromium, else Edge."""
    if sys.platform == "win32":
        prog_id, exe = _windows_default()
        if exe and is_chromium(prog_id, exe) and Path(exe).exists():
            return exe
        return _edge()
    if sys.platform == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium"):
            p = Path("/Applications") / f"{app}.app" / "Contents" / "MacOS" / app
            if p.exists():
                return str(p)
        return None
    return next((p for p in map(shutil.which, LINUX_MAC) if p), None)


def app_command(exe: str, url: str) -> list[str]:
    return [exe, f"--app={url}", "--window-size=1180,900"]


def open_app_window(url: str) -> str:
    """Open `url` as an app window; returns how it was opened ("app" or "tab")."""
    exe = app_browser()
    if exe:
        try:
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(app_command(exe, url), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True, creationflags=flags)
            return "app"
        except OSError as e:
            log.info("could not open the app window with %s (%s): opening a tab instead", exe, e)
    webbrowser.open(url)
    return "tab"
