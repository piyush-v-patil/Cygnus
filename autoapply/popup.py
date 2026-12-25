"""The emailed codes in front of every window on Windows, not only in the app (popup.cs)."""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)
SOURCE = Path(__file__).with_name("popup.cs")
BUILT = Path(__file__).with_name("codes-popup.exe")       # in the installed app: made by packaging/build.py
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def compile_popup(out: Path) -> None:
    """With the C# compiler that is part of every Windows 10 and 11."""
    csc = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    r = subprocess.run([str(csc), "/nologo", "/target:winexe", "/optimize", "/r:System.Windows.Forms.dll",
                        "/r:System.Drawing.dll", f"/out:{out}", str(SOURCE)],
                       capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise OSError(f"csc: {(r.stdout or r.stderr).strip()[:300]}")


def encode(codes: list[dict]) -> bytes:
    def clean(s: str) -> str:
        return " ".join(str(s).split())
    rows = [f"{c['id']}\t{clean(c['company'])}\t{clean(c['code'])}\t"
            f"{int(datetime.fromisoformat(c['at'].replace('Z', '+00:00')).timestamp())}" for c in codes]
    return base64.b64encode("\n".join(rows).encode("utf-8")) + b"\n"


class ScreenPopup:
    """Shows a list of codes; starts its small window program with the first one.
    `dismissed` is called (from a thread) with the id of a code you closed there."""

    def __init__(self, folder: Path, dismissed: Callable[[str], None]):
        self.folder, self.dismissed = folder, dismissed
        self.off = sys.platform != "win32"
        self._proc = None
        self._shown: list[str] = []
        self._lock = threading.Lock()

    def _program(self) -> Path:
        if BUILT.exists():
            return BUILT
        own = self.folder / f"codes-popup-{hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:8]}.exe"
        if not own.exists():
            compile_popup(own)
        return own

    def _listen(self, proc) -> None:
        for line in proc.stdout:
            self.dismissed(line.decode("ascii", "ignore").strip())

    def show(self, codes: list[dict]) -> None:
        """Blocking for a moment the first time."""
        with self._lock:
            ids = [c["id"] for c in codes]
            if self.off or ids == self._shown:
                return
            try:
                if self._proc is None or self._proc.poll() is not None:
                    self._proc = subprocess.Popen([str(self._program())], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                  stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
                    threading.Thread(target=self._listen, args=(self._proc,), daemon=True).start()
                self._proc.stdin.write(encode(codes))     # never on the command line, where others can read it
                self._proc.stdin.flush()
                self._shown = ids
            except (OSError, subprocess.SubprocessError) as e:
                self.off = True
                log.warning("codes are shown only in the app: the on-screen popup did not start (%s)", e)

    def close(self) -> None:
        with self._lock:
            proc, self._proc, self._shown = self._proc, None, []
            if proc is not None:
                try:
                    proc.stdin.close()
                    proc.wait(3)
                except (OSError, subprocess.SubprocessError):
                    proc.kill()
