"""Updating the installed Windows app from its GitHub releases, without a new installer.

The install folder holds small versioned parts and a pointer to the ones in use:

    start/                 the launcher (packaging/start.py): starts what current.txt names
    current.txt            line 1: the runtime folder, line 2: the app folder
    runtime-<id>/          Python and its libraries (changes rarely)
    app-<version>/         Cygnus itself (about 1 MB)

An update downloads the parts that are not here yet, checks their SHA-256, unpacks them next
to the old ones and moves the pointer. previous.txt remembers the old pointer until the new
version has started; the launcher goes back to it if it does not.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Callable

import requests

from . import __version__

log = logging.getLogger(__name__)
RELEASES = "https://github.com/piyush-v-patil/Cygnus/releases"
MANIFEST = "cygnus-update.json"
_PART = re.compile(r"(app|runtime)-[A-Za-z0-9.]+")


class UpdateError(Exception):
    """The update could not be found, downloaded or unpacked. Message is user-facing."""


def install_root() -> Path | None:
    """The app's install folder, or None when Cygnus runs from a git checkout."""
    root = Path(sys.prefix).parent
    return root if (root / "current.txt").is_file() and Path(sys.prefix).name.startswith("runtime-") else None


def launcher(root: Path) -> list[str]:
    """The command that starts the version in use, also after an update. Installs from before
    0.4.1 have a Cygnus.exe instead, which updates leave where it is."""
    script = root / "start" / "cygnus.py"
    return [str(root / "start" / "pythonw.exe"), str(script)] if script.is_file() else [str(root / "Cygnus.exe")]


def _key(version: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", version))


def _urls(version: str | None) -> str:
    """Where a release's files are; the build's own test serves them from this PC."""
    base = os.environ.get("CYGNUS_UPDATE_TEST_URL")
    if base and base.startswith("http://127.0.0.1:"):
        return base
    return f"{RELEASES}/download/v{version}" if version else f"{RELEASES}/latest/download"


def find_update() -> dict | None:
    """The newest release's manifest, or None when this is the newest version."""
    try:
        r = requests.get(f"{_urls(None)}/{MANIFEST}", timeout=20)
        if r.status_code == 404:
            return None                              # nothing released yet
        r.raise_for_status()
        m = r.json()
        for part in ("app", "runtime"):
            if not _PART.fullmatch(m[part]["folder"]) or not re.fullmatch(r"[0-9a-f]{64}", m[part]["sha256"]):
                raise ValueError("bad manifest")
        return m if _key(m["version"]) > _key(__version__) else None
    except (requests.RequestException, ValueError, KeyError, TypeError) as e:
        raise UpdateError(f"Could not look for updates ({type(e).__name__}). Check your internet connection.") from e


def parts_to_get(root: Path, m: dict) -> list[dict]:
    return [m[p] for p in ("runtime", "app") if not (root / m[p]["folder"]).is_dir()]


def _get(root: Path, version: str, part: dict, got: Callable[[int], None]) -> None:
    """Download, check and unpack one part. Its folder appears only when it is complete."""
    work = root / "updates"
    work.mkdir(exist_ok=True)
    zpath, tmp = work / (part["folder"] + ".zip"), work / part["folder"]
    digest = hashlib.sha256()
    with requests.get(f"{_urls(version)}/{part['folder']}.zip", stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(zpath, "wb") as f:
            for chunk in r.iter_content(1 << 18):
                f.write(chunk)
                digest.update(chunk)
                got(len(chunk))
    if digest.hexdigest() != part["sha256"]:
        raise UpdateError("The download was damaged (its checksum is wrong). Nothing was changed; try again.")
    shutil.rmtree(tmp, ignore_errors=True)
    with zipfile.ZipFile(zpath) as z:
        z.extractall(tmp)
    os.replace(tmp, root / part["folder"])


def install_update(root: Path, m: dict, progress: Callable[[int], None] = lambda pct: None) -> None:
    """Get the missing parts and make them the ones that start next. The running version
    is not touched, so a failure at any point leaves it as it was."""
    parts = parts_to_get(root, m)
    total, done = sum(p.get("size", 0) for p in parts) or 1, 0

    def got(n: int) -> None:
        nonlocal done
        done += n
        progress(min(99, 100 * done // total))
    try:
        for part in parts:
            _get(root, m["version"], part, got)
        current = root / "current.txt"
        shutil.copyfile(current, root / "previous.txt")
        new = root / "current.new"
        new.write_text(f"{m['runtime']['folder']}\n{m['app']['folder']}\n", encoding="ascii")
        os.replace(new, current)
    except (requests.RequestException, OSError, zipfile.BadZipFile) as e:
        raise UpdateError(f"The update did not download ({type(e).__name__}: {str(e)[:150]}). "
                          "Nothing was changed; try again.") from e
    finally:
        shutil.rmtree(root / "updates", ignore_errors=True)
    progress(100)


def started_fine(root: Path) -> None:
    """This version works: forget the one before it, and delete parts no longer used."""
    (root / "previous.txt").unlink(missing_ok=True)
    keep = set((root / "current.txt").read_text(encoding="ascii").split())
    if Path(sys.prefix).name not in keep:            # not started through the pointer: leave everything
        return
    for d in root.iterdir():
        if d.is_dir() and _PART.fullmatch(d.name) and d.name not in keep:
            shutil.rmtree(d, ignore_errors=True)
