"""The Windows app's parts that run anywhere: updates, setup screens, the whole start."""
import functools
import hashlib
import json
import re
import sys
import threading
import time
import zipfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests
from fastapi.testclient import TestClient
from reportlab.pdfgen import canvas

import autoapply.desktop as desktop
import autoapply.setup_app as setup_app
from autoapply import updates
from autoapply.config import Paths, load_profile, load_secrets
from autoapply.desktop import Desktop, Running
from autoapply.setup_app import Setup, create_setup_app


# ---------------------------------------------------------------- updates --
@pytest.fixture
def release(tmp_path, monkeypatch):
    """An install folder at 0.2.0 and a local release of 9.0.0 that changes only the app part."""
    root, pub = tmp_path / "Cygnus", tmp_path / "pub"
    (root / "runtime-aaa").mkdir(parents=True)
    (root / "app-0.2.0").mkdir()
    (root / "current.txt").write_text("runtime-aaa\napp-0.2.0\n")
    pub.mkdir()
    with zipfile.ZipFile(pub / "app-9.0.0.zip", "w") as z:
        z.writestr("autoapply/__init__.py", '__version__ = "9.0.0"\n')
    raw = (pub / "app-9.0.0.zip").read_bytes()
    m = {"version": "9.0.0", "app": {"folder": "app-9.0.0", "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)},
         "runtime": {"folder": "runtime-aaa", "sha256": "0" * 64, "size": 10 ** 8}}
    (pub / "cygnus-update.json").write_text(json.dumps(m))

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(pub)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("CYGNUS_UPDATE_TEST_URL", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setattr(sys, "prefix", str(root / "runtime-aaa"))
    yield root, pub, m
    srv.shutdown()


def test_an_update_gets_only_what_is_missing(release):
    root, _, _ = release
    assert updates.install_root() == root
    m = updates.find_update()
    assert [p["folder"] for p in updates.parts_to_get(root, m)] == ["app-9.0.0"]     # not the runtime again
    seen = []
    updates.install_update(root, m, seen.append)
    assert (root / "current.txt").read_text().split() == ["runtime-aaa", "app-9.0.0"] and seen[-1] == 100
    assert (root / "previous.txt").read_text().split()[1] == "app-0.2.0" and (root / "app-0.2.0").exists()
    updates.started_fine(root)
    assert not (root / "app-0.2.0").exists() and not (root / "previous.txt").exists() and not (root / "updates").exists()


def test_a_damaged_download_changes_nothing(release):
    root, pub, m = release
    (pub / "app-9.0.0.zip").write_bytes(b"not it")
    with pytest.raises(updates.UpdateError, match="damaged"):
        updates.install_update(root, m)
    assert (root / "current.txt").read_text().split()[1] == "app-0.2.0" and not (root / "app-9.0.0").exists()


def test_no_update_for_the_same_version_or_a_strange_manifest(release, monkeypatch):
    _, pub, m = release
    monkeypatch.setattr(updates, "__version__", "9.0.0")
    assert updates.find_update() is None
    m["app"]["folder"] = "../evil"
    (pub / "cygnus-update.json").write_text(json.dumps(m))
    with pytest.raises(updates.UpdateError):
        updates.find_update()
    (pub / "cygnus-update.json").unlink()
    assert updates.find_update() is None                                             # nothing released yet


def test_the_update_waits_for_a_batch(release, tmp_path, monkeypatch):
    d = Desktop(Paths(tmp_path / "p"), window=False)
    busy = [True]
    d.busy = lambda: busy[0]
    stopped = []
    monkeypatch.setattr(d, "stop", stopped.append)
    assert "9.0.0 is available" in d.check()
    d.start_update()
    end = time.monotonic() + 10
    while d.phase != "waiting" and time.monotonic() < end:
        time.sleep(0.05)
    assert d.phase == "waiting" and not stopped
    busy[0] = False
    while not stopped and time.monotonic() < end:
        time.sleep(0.05)
    assert stopped == ["restart"]


# ---------------------------------------------------------- setup screens --
def _pdf(path, text="Jane Doe software engineer Python"):
    c = canvas.Canvas(str(path))
    c.drawString(72, 720, text)
    c.save()
    return path


@pytest.fixture
def ui(tmp_path, monkeypatch):
    from autoapply.config import SECRET_KEYS
    for k in SECRET_KEYS:
        monkeypatch.delenv(k, raising=False)
    paths = Paths(tmp_path / "home")
    paths.ensure()
    d = Desktop(paths, window=False)
    st = Setup(d)
    st.mode = "setup"
    c = TestClient(create_setup_app(st), base_url=f"http://127.0.0.1:{d.port}")
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/setup").text)[1]

    def post(path, data=None, **kw):
        return c.post(path, data={"csrf": csrf, **(data or {})}, **kw).text
    return c, post, st


PREFS = {"tiers": ["newgrad"], "roles": ["backend"], "location": "us_or_remote", "status": "opt_stem_opt", "future": "yes",
         "sponsor_filter": "skip_no_record", "skip_us": "yes"}


def test_setup_from_nothing(ui, tmp_path, monkeypatch):
    c, post, st = ui
    assert "Add your resume first" in post("/setup/profile", {**PREFS, "confirmed": "yes"})
    fake = {"file": ("cv.pdf", b"hello", "application/pdf")}
    assert "Choose a PDF file" in post("/setup/resume", files=fake)
    with open(_pdf(tmp_path / "x.pdf"), "rb") as f:
        assert "Added cv.pdf" in post("/setup/resume", files={"file": ("..\\..\\cv.pdf", f, "application/pdf")})
    assert st.resumes() == ["cv.pdf"]
    assert "Nothing was saved" in post("/setup/profile", PREFS) and not st.paths.profile.exists()   # visa not confirmed
    assert "Saved." in post("/setup/profile", {**PREFS, "confirmed": "yes", "use_jm": "yes", "repo": "me/job-monitor",
                                               "writeback": "yes"})
    p = load_profile(st.paths)
    assert p.visa.confirmed and p.visa.needs_sponsorship_future and p.resumes.default == "cv.pdf"
    assert p.sources[0].repo == "me/job-monitor" and not p.sources[0].writeback                      # no token yet
    monkeypatch.setattr("autoapply.llm.AnthropicTransport.ping", lambda self, model: None)
    assert "The key works" in post("/setup/key", {"value": " sk-ant-test-123 "})
    assert load_secrets(st.paths)["ANTHROPIC_API_KEY"] == "sk-ant-test-123" and "sk-ant-test-123" not in c.get("/setup").text
    assert "Finish the steps" in post("/setup/start") and not st.go.is_set()                         # no browser, no Simplify


def test_a_bad_resume_does_not_replace_a_good_one(ui, tmp_path):
    _, post, st = ui
    _pdf(st.paths.resumes / "cv.pdf")
    good = (st.paths.resumes / "cv.pdf").read_bytes()
    assert "could not be read" in post("/setup/resume", files={"file": ("cv.pdf", b"%PDF-1.4 broken", "application/pdf")})
    assert (st.paths.resumes / "cv.pdf").read_bytes() == good and st.resumes() == ["cv.pdf"]


def test_setup_again_keeps_other_settings(ui, make_ctx):
    _, post, st = ui
    _pdf(st.paths.resumes / "cv.pdf")
    post("/setup/profile", {**PREFS, "confirmed": "yes"})
    text = st.paths.profile.read_text().replace("cutoff: 65", "cutoff: 71") + "review:\n  port: 9001\n"
    st.paths.profile.write_text(text)
    post("/setup/profile", {**PREFS, "roles": ["data"], "confirmed": "yes"})
    p = load_profile(st.paths)
    assert p.fit.cutoff == 71 and p.review.port == 9001 and p.filters.roles == ["data"]


def test_setup_refuses_other_sites(ui):
    c, _, st = ui
    assert c.post("/setup/key", data={"value": "x", "csrf": "wrong"}).status_code == 403
    assert c.get("/setup", headers={"host": "evil.example"}).status_code == 403
    assert c.post("/setup/key", data={}, headers={"origin": "http://evil.example"}).status_code == 403
    assert c.post("/app/tell", data={"what": "quit", "token": "wrong"}).status_code == 403


# ------------------------------------------------------------ all of it --
def test_start_setup_review_and_quit(make_ctx, monkeypatch, tmp_path):
    """The window's address first serves the setup page, then the review app, then setup again."""
    from autoapply.health import Report
    ctx = make_ctx()
    problem = ["Simplify is logged out"]

    def health(c, probe_browser=True, review=False):
        rep = Report()
        rep.add("simplify", not problem, problem.pop() if problem else "fine")
        return rep
    monkeypatch.setattr("autoapply.health.run_health", health)
    monkeypatch.setattr("autoapply.context.Context", lambda paths: ctx)
    monkeypatch.setattr(setup_app, "chromium_ready", lambda paths: True)
    monkeypatch.setattr("autoapply.browser.simplify.extension_version", lambda d: "9.9")
    monkeypatch.setattr(Setup, "steps", lambda self: {"browser": True, "resume": True, "key": True, "profile": True, "simplify": True})
    d = Desktop(ctx.paths, window=False)
    Running(ctx.paths).write(d.port, d.token)
    out = []
    # uvicorn takes over signals only on the main thread
    t = threading.Thread(target=lambda: out.append(d.run()), daemon=True)
    t.start()
    base = f"http://127.0.0.1:{d.port}"

    def until(path, want, status=200):
        end = time.monotonic() + 15
        while time.monotonic() < end:
            try:
                r = requests.get(base + path, timeout=5)
                if r.status_code == status and want in r.text:
                    return r.text
            except requests.RequestException:
                pass
            time.sleep(0.1)
        raise AssertionError(f"{path} never showed {want!r}: {r.status_code} {r.url} {r.text[-3000:]}")

    def token(html):
        return re.search(r'name="csrf" value="([^"]+)"', html)[1]
    page = until("/setup", "Simplify is logged out")                    # the reason, on the page
    requests.post(base + "/setup/start", data={"csrf": token(page)}, timeout=10)
    page = until("/settings", "Accounts and setup")                     # the review app took over
    assert requests.get(base + "/setup/state", timeout=5).status_code == 404     # what sends the open page there
    assert f"Cygnus {updates.__version__}" in until("/status", "Check for updates")
    d.update = {"version": "9.0.0"}
    assert "Update to 9.0.0" in until("/queue", "/app/update")          # on every page
    assert "Updating Cygnus to 9.0.0" in until("/app/update", "Updating Cygnus")
    ctx.__dict__.pop("ledger", None)
    requests.post(base + "/app/setup", data={"csrf": token(page)}, timeout=10)
    until("/setup", "Set up Cygnus")
    monkeypatch.setattr(desktop, "wait_gone", lambda pid, s: None)     # it is this very process
    assert Running(ctx.paths).ask("quit")
    t.join(20)
    assert out == [0] and d.reason == "quit"
    d.lock.__exit__()


def test_the_schedule_starts_the_launcher(release, monkeypatch):
    from autoapply.scheduler_windows import install_script
    s = install_script(["08:00"], None, None, 3, 50)
    assert "Cygnus.exe'" in s and "-Argument 'run --limit 50'" in s            # an install from before 0.4.1
    root = release[0]
    (root / "start").mkdir()
    (root / "start" / "cygnus.py").write_text("")
    s = install_script(["08:00"], None, None, 3, 50)
    assert f"-Execute '{root / 'start' / 'pythonw.exe'}'" in s
    assert f"""-Argument '"{root / 'start' / 'cygnus.py'}" run --limit 50'""" in s


@pytest.fixture
def installed(tmp_path):
    """packaging/start.py in an install folder; the versions there write down how they were started."""
    import shutil
    from pathlib import Path
    root = tmp_path / "Cygnus app"
    (root / "start").mkdir(parents=True)
    shutil.copy(Path(__file__).parent.parent / "packaging" / "start.py", root / "start" / "cygnus.py")
    for name, rc in (("runtime-good", 0), ("runtime-bad", 3)):
        (root / name).mkdir()
        for exe in ("python.exe", "pythonw.exe"):
            p = root / name / exe
            p.write_text(f"""#!{sys.executable}
import sys
open({str(root / 'started')!r}, 'a').write(repr([{name!r}, {exe!r}, *sys.argv[1:]]) + chr(10))
sys.exit({rc})
""")
            p.chmod(0o755)
    (root / "current.txt").write_text("runtime-good\napp-2\n")

    def go(*args):
        import subprocess
        import time
        (root / "started").unlink(missing_ok=True)
        rc = subprocess.run([sys.executable, str(root / "start" / "cygnus.py"), *args], timeout=30).returncode
        time.sleep(0.5)                                    # the app is not waited for
        return rc, [eval(x) for x in (root / "started").read_text().splitlines()]
    return root, go


@pytest.mark.skipif(sys.platform == "win32", reason="stand-in programs; packaging/smoke.py tests the real ones")
def test_the_launcher_starts_the_app_or_a_command(installed):
    root, go = installed
    assert go() == (0, [["runtime-good", "pythonw.exe", "-m", "autoapply.desktop"]])
    assert go("run", "--limit", "5", "--profile-dir", "C:\\my files") == (
        0, [["runtime-good", "python.exe", "-m", "autoapply", "run", "--limit", "5", "--profile-dir", "C:\\my files"]])
    (root / "current.txt").write_text("runtime-bad\napp-3\n")
    assert go("status")[0] == 3                             # a command's result is passed on


@pytest.mark.skipif(sys.platform == "win32", reason="stand-in programs; packaging/smoke.py tests the real ones")
def test_the_launcher_goes_back_when_an_update_does_not_start(installed):
    root, go = installed
    (root / "previous.txt").write_text("runtime-good\napp-2\n")
    (root / "current.txt").write_text("runtime-bad\napp-3\n")
    rc, started = go("--no-window")
    assert rc == 0 and [s[0] for s in started] == ["runtime-bad", "runtime-good"]
    assert (root / "current.txt").read_text().split()[1] == "app-2" and not (root / "previous.txt").exists()


def test_no_program_of_our_own_is_built():
    """An unsigned program is what antivirus programs block (0.4.0's Cygnus.exe was)."""
    from pathlib import Path
    repo = Path(__file__).parent.parent
    assert not [*repo.glob("packaging/*.cs"), *repo.glob("autoapply/**/*.cs")]
    assert "csc" not in (repo / "packaging" / "build.py").read_text(encoding="utf-8").lower()
