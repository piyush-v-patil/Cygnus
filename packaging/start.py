"""What the Cygnus icon starts: the version that current.txt names (see autoapply/updates.py).

    start\\pythonw.exe start\\cygnus.py [--option ...]   the app, without a console window
    start\\pythonw.exe start\\cygnus.py run --limit 50   an autoapply command, hidden (the overnight fill)

It has a small Python of its own beside it, so its place never changes, whatever an update
replaces. That Python is signed by its makers; a launcher program of our own was not, and
antivirus programs blocked it.
"""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CURRENT, PREVIOUS = ROOT / "current.txt", ROOT / "previous.txt"


def start(args, app, wait):
    runtime = ROOT / CURRENT.read_text(encoding="ascii").split()[0]
    p = subprocess.Popen([str(runtime / ("pythonw.exe" if app else "python.exe")), "-m",
                          "autoapply.desktop" if app else "autoapply", *args],
                         cwd=ROOT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return p.wait() if wait else 0


def main(args):
    app = not args or args[0].startswith("--")
    quit_ = "--quit" in args
    # right after an update, stay: if the new version does not start, go back to the one before
    fresh = app and not quit_ and PREVIOUS.exists()
    rc = start(args, app, wait=not app or quit_ or fresh)
    if fresh and rc != 0 and PREVIOUS.exists():
        shutil.copyfile(PREVIOUS, CURRENT)
        PREVIOUS.unlink()
        rc = start(args, app, wait=False)
    return rc


def tell(text):
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "Cygnus", 0x10)
    else:
        print(text, file=sys.stderr)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as e:  # noqa: BLE001 - there is no terminal to show it
        tell(f"Cygnus could not start: {e}\n\nInstalling it again fixes this; your applications and settings are kept.")
        sys.exit(1)
