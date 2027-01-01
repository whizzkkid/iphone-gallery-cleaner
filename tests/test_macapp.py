"""맥 앱(갤러리 정리.app) 실행기.

여기서는 macOS 없이 확인할 수 있는 것만 본다: 프로그램이 상태 파일을 쓰고 종료 신호에 깔끔히 끝나는지,
실행기(launcher.sh)가 켜고·다시 열고·끄는지, 앱을 만드는 스크립트(install.sh)가 가짜 macOS 도구로
올바른 모양의 앱 꾸러미를 만드는지. 진짜 osacompile·codesign 과 접근 허용 창은 맥에서만 확인할 수 있다.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MACAPP = ROOT / "tools" / "macapp"
LAUNCHER = MACAPP / "launcher.sh"
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None or os.name == "nt", reason="bash 가 필요합니다")


def read_state(path: Path) -> dict:
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line)


def wait_for(check, seconds: float = 30.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if check():
            return True
        time.sleep(0.1)
    return False


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return True
    try:  # 끝났지만 아직 거두지 않은 프로세스(좀비)도 끝난 것으로 본다
        return Path("/proc/%d/stat" % pid).read_text().split(") ")[1].startswith("Z")
    except (OSError, IndexError):
        return False


def fetch(url: str) -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=10) as response:
        return response.status


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "gc-home"
    home.mkdir()
    opened = tmp_path / "opened.txt"
    opener = tmp_path / "fake-open"
    opener.write_text('#!/bin/sh\necho "$@" >> "%s"\n' % opened, encoding="utf-8")
    opener.chmod(0o755)
    monkeypatch.setenv("GALLERY_CLEANER_HOME", str(home))
    monkeypatch.setenv("GC_PYTHON", sys.executable)
    monkeypatch.setenv("GC_OPEN", str(opener))
    yield home, opened
    subprocess.run([BASH, str(LAUNCHER), "stop"], capture_output=True, timeout=30)


def launcher(*args: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run([BASH, str(LAUNCHER), *args], capture_output=True, text=True, timeout=90, env={**os.environ, **env})


# ---------- 프로그램 쪽 ----------
def test_state_file_is_written_and_removed_on_terminate(tmp_path, monkeypatch):
    monkeypatch.setenv("GALLERY_CLEANER_HOME", str(tmp_path / "home"))
    state = tmp_path / "run" / "app.state"
    process = subprocess.Popen([sys.executable, "-m", "gallery_cleaner", "--no-browser", "--state-file", str(state)],
                               cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        assert wait_for(state.exists, 120), "상태 파일이 생기지 않았습니다"    # 처음 켤 때는 오래 걸릴 수 있다(맥에서 30초 넘게)
        info = read_state(state)
        assert int(info["pid"]) == process.pid and info["url"].startswith("http://127.0.0.1:") and info["version"]
        assert stat.S_IMODE(state.stat().st_mode) == 0o600          # 나만 읽을 수 있게
        assert fetch(info["url"]) == 200
        process.send_signal(signal.SIGTERM)                          # 앱을 끝낼 때 오는 신호
        assert process.wait(timeout=20) == 0
        assert not state.exists()
        assert "종료합니다" in process.stdout.read().decode("utf-8")
    finally:
        if process.poll() is None:
            process.kill()


def test_state_file_of_a_newer_run_is_left_alone(tmp_path):
    from gallery_cleaner.__main__ import _remove_state, _write_state

    state = tmp_path / "app.state"
    _write_state(str(state), "http://127.0.0.1:1/")
    state.write_text("pid=1\nurl=http://127.0.0.1:2/\n", encoding="utf-8")   # 그사이 다른 실행이 덮어씀
    _remove_state(str(state))
    assert state.exists()
    _write_state(str(state), "http://127.0.0.1:1/")
    _remove_state(str(state))
    assert not state.exists()


# ---------- 실행기 ----------
def test_launcher_starts_reopens_and_stops(home):
    folder, opened = home
    assert launcher("alive").returncode == 1
    done = launcher("start")
    assert done.returncode == 0, done.stderr
    info = read_state(folder / "app.state")
    pid, url = int(info["pid"]), info["url"]
    assert fetch(url) == 200 and opened.read_text().split() == [url]
    assert launcher("alive").returncode == 0

    assert launcher("start").returncode == 0                       # 이미 켜져 있으면 새로 켜지 않고 화면만 연다
    assert launcher("open").returncode == 0
    assert int(read_state(folder / "app.state")["pid"]) == pid
    assert opened.read_text().split() == [url] * 3

    assert launcher("stop").returncode == 0
    assert gone(pid) and not (folder / "app.state").exists()       # 돌아왔을 때는 이미 꺼져 있다
    assert launcher("alive").returncode == 1
    assert "종료합니다" in (folder / "app.log").read_text(encoding="utf-8")

    assert launcher("open").returncode == 0                        # 꺼져 있을 때 ‘열기’는 다시 켠다
    assert int(read_state(folder / "app.state")["pid"]) != pid


def test_launcher_serve_reports_the_address_without_opening_a_browser(home):
    folder, opened = home
    first = launcher("serve")
    assert first.returncode == 0, first.stderr
    url, how = first.stdout.splitlines()
    assert how == "started" and url == read_state(folder / "app.state")["url"] and fetch(url) == 200
    assert launcher("serve").stdout.splitlines() == [url, "running"]     # 켜져 있으면 그대로
    assert not opened.exists()                                           # 앱이 자기 창에 띄우므로 브라우저는 열지 않는다

    assert launcher("note", "window: could not make the window").returncode == 0
    assert "앱: window: could not make the window" in (folder / "app.log").read_text(encoding="utf-8")
    assert launcher("open").returncode == 0 and opened.read_text().split() == [url]   # 창을 못 만들었을 때의 대안

    broken = launcher("serve", GC_PYTHON="/bin/false", GC_START_WAIT="15")
    assert broken.returncode == 0 and broken.stdout.splitlines() == [url, "running"]
    assert launcher("stop").returncode == 0
    broken = launcher("serve", GC_PYTHON="/bin/false", GC_START_WAIT="15")
    assert broken.returncode == 1 and broken.stdout == "" and "시작하지 못했습니다" in broken.stderr


def test_launcher_ignores_a_stale_or_foreign_pid(home):
    folder, _ = home
    (folder / "app.state").write_text("pid=%d\nurl=http://127.0.0.1:9/\n" % os.getpid(), encoding="utf-8")  # 살아 있지만 다른 프로그램
    assert launcher("alive").returncode == 1
    assert launcher("stop").returncode == 0                        # 남의 프로세스는 건드리지 않는다
    os.kill(os.getpid(), 0)
    (folder / "app.state").write_text("pid=abc\n", encoding="utf-8")
    assert launcher("alive").returncode == 1


def test_launcher_tells_a_crash_from_a_normal_exit(home):
    folder, _ = home
    assert launcher("why").stdout == ""                               # 켠 적이 없음
    assert launcher("start").returncode == 0
    pid = int(read_state(folder / "app.state")["pid"])
    assert launcher("why").stdout == ""                               # 켜져 있음
    os.kill(pid, signal.SIGKILL)                                      # 정리할 틈 없이 죽음
    assert wait_for(lambda: gone(pid), 10)
    assert launcher("alive").returncode == 1
    crashed = launcher("why")
    assert crashed.returncode == 0 and crashed.stdout.startswith("갤러리 정리가 예기치 않게 꺼졌습니다.") and "app.log" in crashed.stdout
    assert not (folder / "app.state").exists() and launcher("why").stdout == ""      # 한 번만 알린다

    assert launcher("start").returncode == 0                          # 제대로 끈 뒤에는 아무 말도 하지 않는다
    assert launcher("stop").returncode == 0
    assert launcher("why").stdout == ""


def test_launcher_explains_failures(home, tmp_path):
    folder, _ = home
    broken = launcher("start", GC_PYTHON="/bin/false", GC_START_WAIT="15")
    assert broken.returncode == 1 and "시작하지 못했습니다" in broken.stderr and "app.log" in broken.stderr
    assert not (folder / "app.state").exists()

    env = {k: v for k, v in os.environ.items() if k != "GC_PYTHON"}   # 전용 환경(.venv)이 없는 폴더
    copy = tmp_path / "repo"
    (copy / "tools").mkdir(parents=True)
    shutil.copytree(MACAPP, copy / "tools" / "macapp")
    missing = subprocess.run([BASH, str(copy / "tools" / "macapp" / "launcher.sh"), "start"], capture_output=True, text=True, env=env)
    assert missing.returncode == 1 and "./run.sh app" in missing.stderr and str(copy) in missing.stderr

    (copy / ".venv" / "bin").mkdir(parents=True)                      # 환경은 있지만 구성 요소 목록이 바뀐 경우
    (copy / ".venv" / "bin" / "python").symlink_to(sys.executable)
    (copy / "requirements.txt").write_text("numpy\n", encoding="utf-8")
    (copy / ".venv" / ".requirements.sha").write_text("0\n", encoding="utf-8")
    changed = subprocess.run([BASH, str(copy / "tools" / "macapp" / "launcher.sh"), "start"], capture_output=True, text=True, env=env)
    assert changed.returncode == 1 and "다시 설치" in changed.stderr

    assert launcher("nonsense").returncode == 1


# ---------- 앱 스크립트 (애플스크립트) ----------
# ---------- 내려받아 쓰는 독립 실행형 앱: 실행기가 앱 안의 파이썬을 쓴다 ----------
def make_bundle(tmp_path: Path) -> Path:
    """앱의 Contents/Resources 폴더를 흉내 낸다: python/bin/python3 가 지금의 파이썬을 부른다."""
    bundle = tmp_path / "갤러리 정리.app" / "Contents" / "Resources"
    (bundle / "python" / "bin").mkdir(parents=True)
    python = bundle / "python" / "bin" / "python3"
    python.write_text('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable, encoding="utf-8")
    python.chmod(0o755)
    return bundle


def page_status(url: str) -> dict:
    import json

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    page = opener.open(url, timeout=10).read().decode("utf-8")
    token = re.search(r'window\.GC_TOKEN = "([^"]+)"', page).group(1)
    request = urllib.request.Request(url.split("?")[0].rstrip("/") + "/api/status", headers={"X-Token": token})
    return json.loads(opener.open(request, timeout=10).read().decode("utf-8"))


def test_standalone_launcher_runs_the_python_inside_the_app(home, tmp_path, monkeypatch):
    folder, _ = home
    bundle = make_bundle(tmp_path)
    monkeypatch.delenv("GC_PYTHON")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "somewhere-else"))      # 이 맥의 파이썬 설정은 앱에 영향을 주지 않아야 한다
    served = launcher("serve", GC_BUNDLE=str(bundle))
    assert served.returncode == 0, served.stderr
    url, how = served.stdout.split()
    assert how == "started" and launcher("alive", GC_BUNDLE=str(bundle)).returncode == 0
    assert launcher("alive", GC_BUNDLE=str(bundle), COLUMNS="20").returncode == 0      # 좁은 터미널에서도 찾는다
    pid = int(read_state(folder / "app.state")["pid"])
    command = subprocess.run(["ps", "-ww", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
    assert "gallery_cleaner" in command
    environ = Path("/proc/%d/environ" % pid)
    if environ.exists():                                                   # 리눅스에서만 볼 수 있다
        seen = dict(item.split("=", 1) for item in environ.read_text(encoding="utf-8", errors="replace").split("\0") if "=" in item)
        assert "PYTHONPATH" not in seen and seen["PYTHONDONTWRITEBYTECODE"] == "1" and seen["PYTHONNOUSERSITE"] == "1"
        assert seen["GALLERY_CLEANER_BUNDLE"] == str(bundle)
    # 화면의 안내 글은 ./run.sh 가 아니라 앱 안의 실행기를 가리킨다
    doctor = page_status(url)["doctor"]
    assert doctor.endswith(" doctor") and str(bundle / "launch") in doctor and "run.sh" not in doctor
    assert launcher("stop", GC_BUNDLE=str(bundle)).returncode == 0
    assert wait_for(lambda: gone(pid), 10)


def test_standalone_launcher_explains_what_is_wrong(home, tmp_path, monkeypatch):
    folder, _ = home
    monkeypatch.delenv("GC_PYTHON")
    empty = tmp_path / "empty.app" / "Contents" / "Resources"
    empty.mkdir(parents=True)
    broken = launcher("serve", GC_BUNDLE=str(empty))
    assert broken.returncode == 1 and "온전하지" in broken.stderr and "다시 내려받아" in broken.stderr
    assert "run.sh" not in broken.stderr

    # 인텔 맥: 앱 안의 파이썬은 Apple Silicon 용이라 실행할 수 없다고 알린다
    tools = tmp_path / "fakebin"
    tools.mkdir()
    for name, body in (("uname", 'echo Darwin'), ("sysctl", 'echo 0')):
        (tools / name).write_text("#!/bin/sh\n%s\n" % body, encoding="utf-8")
        (tools / name).chmod(0o755)
    intel = launcher("serve", GC_BUNDLE=str(make_bundle(tmp_path)), PATH="%s:%s" % (tools, os.environ["PATH"]))
    assert intel.returncode == 1 and "Apple Silicon" in intel.stderr and "인텔 맥용 앱은 없습니다" in intel.stderr
    assert not (folder / "app.state").exists()


def test_standalone_launcher_crash_message_does_not_mention_the_terminal(home, tmp_path):
    folder, _ = home
    bundle = make_bundle(tmp_path)
    assert launcher("serve", GC_BUNDLE=str(bundle)).returncode == 0
    pid = int(read_state(folder / "app.state")["pid"])
    os.kill(pid, signal.SIGKILL)
    assert wait_for(lambda: gone(pid), 10)
    crashed = launcher("why", GC_BUNDLE=str(bundle))
    assert crashed.stdout.startswith("갤러리 정리가 예기치 않게 꺼졌습니다.") and "app.log" in crashed.stdout
    assert "run.sh" not in crashed.stdout


def test_doctor_command_depends_on_how_the_program_was_started(monkeypatch):
    from gallery_cleaner import paths

    monkeypatch.delenv("GALLERY_CLEANER_BUNDLE", raising=False)
    assert paths.bundle_dir() == "" and paths.doctor_command() == "./run.sh doctor"
    monkeypatch.setenv("GALLERY_CLEANER_BUNDLE", "/Applications/갤러리 정리.app/Contents/Resources")
    assert paths.doctor_command() == "'/Applications/갤러리 정리.app/Contents/Resources/launch' doctor"


def test_notices_list_every_bundled_package_with_its_licence(tmp_path):
    sys.path.insert(0, str(MACAPP))
    try:
        import notices
    finally:
        sys.path.remove(str(MACAPP))
    site = tmp_path / "site-packages"
    one = site / "alpha-1.2.dist-info"
    (one / "licenses").mkdir(parents=True)
    (one / "METADATA").write_text("Metadata-Version: 2.4\nName: alpha\nVersion: 1.2\nLicense-Expression: MIT\n", encoding="utf-8")
    (one / "licenses" / "LICENSE").write_text("MIT", encoding="utf-8")
    two = site / "beta-3.dist-info"
    two.mkdir(parents=True)
    (two / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: beta\nVersion: 3\nClassifier: License :: OSI Approved :: BSD License\n", encoding="utf-8")
    (two / "COPYING.txt").write_text("BSD", encoding="utf-8")
    text = notices.render(site, "3.12.13")
    assert "- alpha 1.2 — MIT\n    python/lib/python3.12/site-packages/alpha-1.2.dist-info/licenses/LICENSE" in text
    assert "- beta 3 — BSD License\n    python/lib/python3.12/site-packages/beta-3.dist-info/COPYING.txt" in text
    assert "CPython 3.12.13" in text and "GPLv2" in text and "THIRD" not in text


def test_shell_scripts_never_put_korean_right_after_a_variable():
    """맥의 bash(3.2)는 $이름 바로 뒤에 오는 한글의 첫 바이트를 이름의 일부로 읽는다(글자가 깨지거나 빈 값이 된다). ${이름} 으로 써야 한다."""
    pattern = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7f]")
    for script in [ROOT / "run.sh", *sorted(MACAPP.glob("*.sh"))]:
        for number, line in enumerate(script.read_text(encoding="utf-8").splitlines(), 1):
            assert not pattern.search(line), "%s:%d  %s" % (script.name, number, line.strip())


def test_applet_script_is_ascii_and_balanced():
    source = (MACAPP / "applet.applescript").read_text(encoding="utf-8")
    source.encode("ascii")                                            # 한글이 섞이면 osacompile 이 글자를 깨뜨릴 수 있다
    code = [line.split("--")[0].strip() for line in source.splitlines()]
    opened = [m.group(1) for line in code for m in [re.match(r"on (\w+)", line)] if m and m.group(1) != "error"]
    closed = [m.group(1) for line in code for m in [re.match(r"end (\w+)$", line)] if m and m.group(1) not in ("try", "if")]
    assert opened == closed == ["launcherCommand", "showError", "windowStore", "appTitle", "loadPage", "makeWindow", "showPage",
                                "startProgram", "run", "reopen", "idle", "quit"]
    assert sum(line == "try" for line in code) == sum(line == "end try" for line in code) > 0
    assert sum(bool(re.match(r"if .* then$", line)) for line in code) == sum(line == "end if" for line in code) > 0
    for action in ("serve", "open", "alive", "stop", "why"):
        assert '" %s"' % action in source
    assert '" note "' in source
    assert "continue quit" in source and "Contents/Resources/launch" in source
    # 창에 필요한 것들을 불러오고, 값을 스크립트에 남기지 않는다(끝날 때 자기 자신을 고쳐 쓰지 않게)
    for needed in ("use scripting additions", 'use framework "AppKit"', 'use framework "WebKit"', "WKWebView", "setReleasedWhenClosed:false"):
        assert needed in source
    assert not any(line.startswith(("property ", "global ")) for line in code)
    # 창을 만들다 실패하면 이유를 적고 브라우저로 연다: showPage 안의 창 관련 호출은 모두 try 안에 있다
    body = source.split("on showPage(pageURL, isFresh)")[1].split("end showPage")[0]
    assert body.index("try") < body.index("makeWindow") < body.index("on error errText") < body.index('" note "') < body.index('" open"')


# ---------- 앱 만들기 (가짜 macOS 도구로) ----------
FAKE_TOOLS = {
    "uname": 'echo Darwin',
    "osacompile": '''
out=""; stay=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift ;; -s) stay=1 ;; *) src="$1" ;; esac
  shift
done
[ -n "$stay" ] || { echo "stay-open flag missing" >&2; exit 1; }
mkdir -p "$out/Contents/MacOS" "$out/Contents/Resources/Scripts"
cp "$src" "$out/Contents/Resources/Scripts/main.scpt"
echo stub > "$out/Contents/MacOS/applet"; echo old > "$out/Contents/Resources/applet.icns"
echo car > "$out/Contents/Resources/Assets.car"; echo plist > "$out/Contents/Info.plist"
''',
    "plutil": 'echo "$@" >> "$FAKE_LOG.plutil"',
    "codesign": 'echo "$@" >> "$FAKE_LOG.codesign"',
    "open": 'echo "$@" >> "$FAKE_LOG.open"',
}


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """가짜 macOS 도구가 있는 PATH 와, 이름이 까다로운 폴더에 복사해 둔 프로그램."""
    tools = tmp_path / "fakebin"
    tools.mkdir()
    for name, body in FAKE_TOOLS.items():
        (tools / name).write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", "%s%s%s" % (tools, os.pathsep, os.environ["PATH"]))
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    repo = tmp_path / "내 폴더 it's" / "gallery"                     # 빈칸, 작은따옴표, 한글
    (repo / "tools").mkdir(parents=True)
    shutil.copytree(MACAPP, repo / "tools" / "macapp")
    (repo / "gallery_cleaner").mkdir()
    shutil.copy(ROOT / "gallery_cleaner" / "__init__.py", repo / "gallery_cleaner" / "__init__.py")
    return repo, tmp_path


def install(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([BASH, str(repo / "tools" / "macapp" / "install.sh"), *args], capture_output=True, text=True, timeout=60)


def test_install_builds_the_app_bundle(mac):
    repo, tmp = mac
    dest = tmp / "Applications dir"
    done = install(repo, str(dest))
    assert done.returncode == 0, done.stdout + done.stderr
    app = dest / "갤러리 정리.app"
    assert str(app) in done.stdout and "더블클릭" in done.stdout and "앱 창" in done.stdout
    resources = app / "Contents" / "Resources"
    assert (resources / "Scripts" / "main.scpt").read_bytes() == (MACAPP / "applet.applescript").read_bytes()
    assert (resources / "applet.icns").read_bytes() == (MACAPP / "icon.icns").read_bytes()      # 우리 아이콘으로 바꿈
    assert not (resources / "Assets.car").exists()

    plutil = (tmp / "log.plutil").read_text(encoding="utf-8")
    from gallery_cleaner import __version__
    for expected in ("-replace CFBundleIdentifier -string io.github.whizzkkid.gallery-cleaner", "-replace CFBundleName -string 갤러리 정리",
                     "-replace CFBundleShortVersionString -string %s" % __version__, "-replace NSPhotoLibraryUsageDescription -string 사진 앱 보관함",
                     "-replace NSPhotoLibraryAddUsageDescription", "-replace NSAppleEventsUsageDescription", "-remove CFBundleIconName",
                     '-replace NSAppTransportSecurity -json {"NSAllowsLocalNetworking":true}'):
        assert expected in plutil, expected
    sign = (tmp / "log.codesign").read_text(encoding="utf-8").strip().splitlines()
    assert len(sign) == 1 and sign[0].startswith("--force --sign - ") and sign[0].endswith("갤러리 정리.app")
    assert (tmp / "log.open").read_text(encoding="utf-8").strip() == "-R %s" % app           # Finder에서 보여 주기

    # 앱 안의 연결 파일은 (이름이 까다로운) 프로그램 폴더의 실행기를 그대로 부른다
    launch = resources / "launch"
    assert os.access(launch, os.X_OK) and "gallery-cleaner-launcher" in launch.read_text(encoding="utf-8")
    probe = repo / "tools" / "macapp" / "launcher.sh"
    probe.write_text('#!/bin/bash\necho "args:$*"; echo "here:$(cd "$(dirname "$0")" && pwd)"\n', encoding="utf-8")
    out = subprocess.run([str(launch), "start", "two words"], capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout.splitlines() == ["args:start two words", "here:%s" % (repo / "tools" / "macapp")]

    # 프로그램 폴더를 옮기면: 무엇을 하면 되는지 알려 준다
    repo.rename(repo.parent / "moved")
    lost = subprocess.run([str(launch), "start"], capture_output=True, text=True)
    assert lost.returncode == 1 and "찾을 수 없습니다" in lost.stderr and "./run.sh app" in lost.stderr and str(repo) in lost.stderr


def test_install_replaces_its_own_app_but_not_someone_elses(mac):
    repo, tmp = mac
    dest = tmp / "apps"
    assert install(repo, str(dest)).returncode == 0
    app = dest / "갤러리 정리.app"
    (app / "Contents" / "leftover").write_text("old", encoding="utf-8")
    again = install(repo, str(dest))
    assert again.returncode == 0, again.stdout + again.stderr
    assert not (app / "Contents" / "leftover").exists()              # 새로 만든 것으로 바뀜

    other = tmp / "other"
    foreign = other / "갤러리 정리.app" / "Contents" / "Resources"
    foreign.mkdir(parents=True)
    (foreign / "launch").write_text("#!/bin/sh\necho someone else\n", encoding="utf-8")
    refused = install(repo, str(other))
    assert refused.returncode == 1 and "덮어쓰지 않았습니다" in refused.stdout
    assert (foreign / "launch").read_text(encoding="utf-8") == "#!/bin/sh\necho someone else\n"


def test_install_asks_to_quit_a_running_app_it_cannot_stop(mac, monkeypatch):
    repo, tmp = mac
    dest = tmp / "apps"
    assert install(repo, str(dest)).returncode == 0
    app = dest / "갤러리 정리.app"
    applet = app / "Contents" / "MacOS" / "applet"
    applet.write_text("#!/bin/sh\nsleep 60\n", encoding="utf-8")
    applet.chmod(0o755)
    running = subprocess.Popen(["/bin/sh", str(applet)])              # 실행 중인 앱인 셈
    try:
        monkeypatch.setenv("GC_QUIT_WAIT", "2")
        monkeypatch.setenv("GALLERY_CLEANER_HOME", str(tmp / "gc-home"))
        monkeypatch.setenv("COLUMNS", "40")                           # 좁은 터미널: ps 가 줄을 잘라도 찾아야 한다
        monkeypatch.setenv("LC_ALL", "C")                             # 한글을 못 쓰는 글자 설정에서도 찾아야 한다
        busy = install(repo, str(dest))
        assert busy.returncode == 1 and "아직 실행 중" in busy.stdout
        assert applet.exists()                                        # 실행 중인 앱은 지우지 않았다
    finally:
        running.kill()
        running.wait()
    assert install(repo, str(dest)).returncode == 0                   # 끝난 뒤에는 바꿀 수 있다


def test_install_defaults_to_the_users_applications_folder(mac, monkeypatch):
    repo, tmp = mac
    if os.access("/Applications", os.W_OK):
        pytest.skip("이 컴퓨터에는 쓸 수 있는 /Applications 가 있습니다")
    monkeypatch.setenv("GC_NO_REVEAL", "1")
    done = install(repo)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp / "userhome" / "Applications" / "갤러리 정리.app" / "Contents" / "Resources" / "launch").exists()
    assert not (tmp / "log.open").exists()


def test_install_refuses_to_run_off_macos(mac):
    repo, tmp = mac
    (tmp / "fakebin" / "uname").write_text("#!/bin/sh\necho Linux\n", encoding="utf-8")
    done = install(repo, str(tmp / "apps"))
    assert done.returncode == 1 and "macOS에서만" in done.stdout and not (tmp / "apps").exists()


def test_install_reports_a_compile_error(mac):
    repo, tmp = mac
    (tmp / "fakebin" / "osacompile").write_text('#!/bin/sh\necho "syntax error: line 3" >&2\nexit 1\n', encoding="utf-8")
    done = install(repo, str(tmp / "apps"))
    assert done.returncode == 1 and "만들지 못했습니다" in done.stdout and "syntax error" in done.stderr
    assert not (tmp / "apps" / "갤러리 정리.app").exists()
