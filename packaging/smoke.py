"""The built app on a real Windows: install it, open it, use the setup screens, update it,
quit and uninstall. Run by the workflow after build.py; fails loudly."""
from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

DIST = Path(__file__).resolve().parent.parent / "dist"
OUT = DIST / "smoke"
HOME = OUT / "profile"
APP = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Cygnus"


def wait(what: str, check, timeout_s: float):
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        try:
            got = check()
        except (requests.RequestException, OSError, ValueError):
            got = None
        if got:
            print("ok:", what, flush=True)
            return got
        time.sleep(1)
    for f in sorted((HOME / "logs").glob("*.log")):
        print(f"--- {f.name}\n{f.read_text(encoding='utf-8')}")
    raise SystemExit(f"FAILED: {what}")


def running() -> dict:
    return json.loads((HOME / "desktop.json").read_text())


def get(path: str):
    return requests.get(f"http://127.0.0.1:{running()['port']}{path}", timeout=10)


def post(path: str, data: dict, **kw) -> str:
    csrf = re.search(r'name="csrf" value="([^"]+)"', get("/setup").text)[1]
    r = requests.post(f"http://127.0.0.1:{running()['port']}{path}", data={"csrf": csrf, **data}, timeout=60, **kw)
    r.raise_for_status()
    return r.text


START = [str(APP / "start" / "pythonw.exe"), str(APP / "start" / "cygnus.py")]      # what the icons start


def check_programs() -> None:
    """Every program we install is signed by its makers (the uninstaller is Inno Setup's), and
    the shortcuts lead to one of them: an unsigned program is what antivirus programs block."""
    ps = ("$sh = New-Object -ComObject WScript.Shell; "
          "$desk = $sh.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\\Cygnus.lnk'); "
          "$menu = $sh.CreateShortcut([Environment]::GetFolderPath('Programs') + '\\Cygnus.lnk'); "
          "$files = Get-ChildItem -Recurse -File $env:CYG_APP | Where-Object { $_.Extension -in '.exe','.dll','.com','.scr' }; "
          "@{ links = @($desk, $menu | ForEach-Object { $_.TargetPath + '|' + $_.Arguments + '|' + $_.IconLocation }); "
          "programs = @($files | ForEach-Object { $s = Get-AuthenticodeSignature $_.FullName; "
          "$_.Name + '|' + $s.Status + '|' + $s.SignerCertificate.Subject }) } | ConvertTo-Json")
    # the workflow runs in PowerShell 7, whose module folders Windows' own PowerShell cannot use
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=180,
                       env={**env, "CYG_APP": str(APP)})
    assert not r.stderr.strip(), r.stderr
    got = json.loads(r.stdout)
    want = f'{START[0]}|"{START[1]}"|{APP / "cygnus.ico"},0'.lower()
    assert [x.lower() for x in got["links"]] == [want, want], got["links"]
    assert any(p.startswith("pythonw.exe|Valid|") for p in got["programs"]), got["programs"]
    bad = [p for p in got["programs"] if p.split("|")[1] != "Valid" and p.split("|")[0] != "unins000.exe"]
    assert not bad, bad
    print(f"ok: {len(got['programs']) - 1} programs, all signed; the icons start Python's", flush=True)


def quit_app(exe: list[str]) -> None:
    start = time.monotonic()
    subprocess.run([*exe, "--quit"], check=True, timeout=90)
    took = time.monotonic() - start
    print(f"ok: quit in {took:.1f} s", flush=True)
    if took > 20:
        for f in [*sorted((HOME / "logs").glob("*.log"))[-3:], HOME / "logs" / "closing.txt"]:
            print(f"--- {f.name}\n{f.read_text(encoding='utf-8')[-6000:]}")
        raise SystemExit("FAILED: quitting is slow")


def main() -> None:
    HOME.mkdir(parents=True)
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(DIST / "test-update"))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    os.environ["AUTOAPPLY_HOME"] = str(HOME)
    os.environ["CYGNUS_UPDATE_TEST_URL"] = f"http://127.0.0.1:{srv.server_address[1]}"

    APP.mkdir(parents=True)                      # over an install from before 0.4.1
    shutil.copy(r"C:\Windows\System32\where.exe", APP / "Cygnus.exe")
    subprocess.run([str(DIST / "CygnusSetup.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", f"/LOG={OUT / 'install.log'}"],
                   check=True, timeout=300)
    exe = START
    assert not (APP / "Cygnus.exe").exists()
    check_programs()
    out = subprocess.run(["cmd", "/c", str(APP / "autoapply.cmd"), "--help"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "schedule" in out.stdout, out
    print("ok: installed; its autoapply command runs", flush=True)

    subprocess.Popen(exe)
    wait("the app opens its setup page", lambda: "Set up Cygnus" in get("/setup").text, 90)
    log = next((HOME / "logs").glob("*-app.log")).read_text(encoding="utf-8")
    assert "no tray icon" not in log, log
    first = running()["pid"]
    subprocess.run(exe, timeout=60)
    time.sleep(8)
    assert running()["pid"] == first
    print("ok: a second start finds the first", flush=True)

    wait("the form-filling browser downloads", lambda: get("/setup/state").json()["steps"]["browser"], 600)
    from reportlab.pdfgen import canvas
    pdf = OUT / "resume.pdf"
    c = canvas.Canvas(str(pdf))
    c.drawString(72, 720, "Jane Doe, software engineer, Python and Go")
    c.save()
    with open(pdf, "rb") as f:
        assert "Added resume.pdf" in post("/setup/resume", {}, files={"file": f})
    assert "Saved." in post("/setup/profile", {"tiers": "newgrad", "roles": ["backend", "data"], "location": "us_or_remote",
                                               "status": "citizen_gc", "sponsor_filter": "off", "confirmed": "yes"})
    steps = get("/setup/state").json()["steps"]
    assert steps["resume"] and steps["profile"] and not steps["key"], steps
    print("ok: resume and preferences are saved", flush=True)
    code = subprocess.run([*exe, "status"], timeout=60).returncode
    assert code == 0, code
    print("ok: the launcher runs a command (what the schedule uses)", flush=True)

    before = get("/app/state").json()
    wait("the update is found", lambda: get("/app/state").json()["newer"] == "99.0.0", 60)
    post("/app/update", {})
    wait(f"{before['version']} updates itself to 99.0.0", lambda: get("/app/state").json()["version"] == "99.0.0", 180)
    assert running()["pid"] != first
    wait("the old version is cleaned up", lambda: not (APP / f"app-{before['version']}").exists()
         and not (APP / "previous.txt").exists(), 30)
    assert get("/setup/state").json()["steps"]["profile"]                       # settings survive

    # a version that cannot start: the launcher goes back by itself
    quit_app(exe)
    bad = APP / "app-99.0.1" / "autoapply"
    bad.mkdir(parents=True)
    (bad / "__init__.py").write_text("raise RuntimeError('broken')")
    good = (APP / "current.txt").read_text()
    (APP / "previous.txt").write_text(good)
    (APP / "current.txt").write_text(good.replace("app-99.0.0", "app-99.0.1"))
    subprocess.Popen([*exe, "--no-window"])
    wait("a version that does not start is undone", lambda: get("/app/state").json()["version"] == "99.0.0", 90)

    quit_app(exe)
    assert not (HOME / "desktop.json").exists() and not (HOME / "autoapply.lock").exists()
    subprocess.run([str(APP / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES"], check=True, timeout=120)
    wait("uninstalling removes the app and keeps the profile", lambda: not Path(exe[1]).exists() and (HOME / "profile.yaml").exists(), 60)


if __name__ == "__main__":
    main()
