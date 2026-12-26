"""Build the Windows app (on Windows, with Python 3.13): `python packaging/build.py`.

dist/Cygnus/                 the installed folder
dist/CygnusSetup.exe         the installer
dist/release/                what in-app updates download: app-*.zip, runtime-*.zip, cygnus-update.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO, DIST = HERE.parent, HERE.parent / "dist"
PYTHON = "3.13.9"


def runtime_id() -> str:
    """Changes only when Python or a library does, so most updates do not download them."""
    h = hashlib.sha256(PYTHON.encode())
    for f in ("requirements.txt", "sitecustomize.py"):
        h.update((HERE / f).read_bytes().replace(b"\r\n", b"\n"))
    return "runtime-" + h.hexdigest()[:12]


def unpack_python(dest: Path) -> None:
    z = DIST / "python.zip"
    if not z.exists():
        urllib.request.urlretrieve(f"https://www.python.org/ftp/python/{PYTHON}/python-{PYTHON}-embed-amd64.zip", z)
    with zipfile.ZipFile(z) as f:
        f.extractall(dest)


def make_launcher(dest: Path) -> None:
    """The place the shortcuts and the schedule point at. No program of our own: Python's is
    signed, and an unsigned one is what antivirus programs block."""
    unpack_python(dest)
    shutil.copy(HERE / "start.py", dest / "cygnus.py")


def make_runtime(dest: Path) -> None:
    unpack_python(dest)
    site = dest / "Lib" / "site-packages"
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "--no-compile", "--only-binary", ":all:",
                           "--target", str(site), "-r", str(HERE / "requirements.txt")])
    shutil.rmtree(site / "bin", ignore_errors=True)
    shutil.copy(HERE / "sitecustomize.py", site)
    pth = next(dest.glob("python3*._pth"))            # only these folders, whatever else this PC has installed
    pth.write_text(f"{pth.stem}.zip\n.\nLib\\site-packages\nimport site\n", encoding="ascii")


def make_app(dest: Path, version: str) -> None:
    shutil.copytree(REPO / "autoapply", dest / "autoapply", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(REPO / "CHEATSHEET.md", dest)
    init = dest / "autoapply" / "__init__.py"
    init.write_text(re.sub(r'__version__ = ".*"', f'__version__ = "{version}"', init.read_text(encoding="utf-8")),
                    encoding="utf-8")


def pack(folder: Path, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    z = out / f"{folder.name}.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as f:
        for p in sorted(folder.rglob("*")):
            if p.is_file():
                f.write(p, p.relative_to(folder))
    return {"folder": folder.name, "sha256": hashlib.sha256(z.read_bytes()).hexdigest(), "size": z.stat().st_size}


def main() -> None:
    sys.path.insert(0, str(REPO))
    from autoapply import __version__
    ap = argparse.ArgumentParser()
    ap.add_argument("--test-update", metavar="VERSION",
                    help="only pack this version as an update into dist/test-update (after a full build)")
    args = ap.parse_args()
    if args.test_update:
        work = DIST / "test" / f"app-{args.test_update}"
        shutil.rmtree(work, ignore_errors=True)
        make_app(work, args.test_update)
        out = DIST / "test-update"
        runtime = json.loads((DIST / "release" / "cygnus-update.json").read_text())["runtime"]
        (out / "x").parent.mkdir(parents=True, exist_ok=True)
        (out / "cygnus-update.json").write_text(json.dumps(
            {"version": args.test_update, "app": pack(work, out), "runtime": runtime}))
        return
    from autoapply.desktop import icon_image
    shutil.rmtree(DIST, ignore_errors=True)
    root, release = DIST / "Cygnus", DIST / "release"
    runtime, app = root / runtime_id(), root / f"app-{__version__}"
    root.mkdir(parents=True)
    make_runtime(runtime)
    make_app(app, __version__)
    make_launcher(root / "start")
    (root / "current.txt").write_text(f"{runtime.name}\n{app.name}\n", encoding="ascii")
    shutil.copy(HERE / "autoapply.cmd", root)
    icon_image(256).save(root / "cygnus.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
    (release / "x").parent.mkdir(parents=True)
    (release / "cygnus-update.json").write_text(json.dumps(
        {"version": __version__, "app": pack(app, release), "runtime": pack(runtime, release)}, indent=1))
    iscc = shutil.which("iscc") or r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
    subprocess.check_call([iscc, "/Qp", f"/DVersion={__version__}", str(HERE / "cygnus.iss")])


if __name__ == "__main__":
    main()
