"""The emailed codes in front of every window on Windows, not only in the app (popup_window.py)."""
from __future__ import annotations

import base64
import logging
import subprocess
import sys
import threading
from datetime import datetime
from typing import Callable

log = logging.getLogger(__name__)
PROGRAM = [sys.executable, "-m", "autoapply.popup_window"]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def encode(codes: list[dict]) -> bytes:
    def clean(s: str) -> str:
        return " ".join(str(s).split())
    rows = [f"{c['id']}\t{clean(c['company'])}\t{clean(c['code'])}\t"
            f"{int(datetime.fromisoformat(c['at'].replace('Z', '+00:00')).timestamp())}" for c in codes]
    return base64.b64encode("\n".join(rows).encode("utf-8")) + b"\n"


class ScreenPopup:
    """Shows a list of codes; starts its small window program with the first one.
    `dismissed` is called (from a thread) with the id of a code you closed there."""

    def __init__(self, dismissed: Callable[[str], None]):
        self.dismissed = dismissed
        self.off = sys.platform != "win32"
        self._proc = None
        self._shown: list[str] = []
        self._lock = threading.Lock()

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
                    self._proc = subprocess.Popen(PROGRAM, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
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
