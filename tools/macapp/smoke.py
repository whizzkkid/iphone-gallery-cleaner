"""독립 실행형 맥 앱 안의 파이썬으로 돌려 보는 동작 확인. (check_standalone.sh 가 부른다)

  1) 구성 요소를 모두 불러오고 버전을 출력한다. macOS 에서는 사진 앱 연동 모듈도 불러온다.
  2) HEIC(아이폰 기본 형식) 사진을 만들고 다시 읽어 본다.
  3) 작은 사진 폴더를 만들어 프로그램을 켜고(AI 분류는 끔), 스캔이 끝나면 결과를 확인하고 끈다.

쓰는 법:  <앱 안의 python3> tools/macapp/smoke.py --app-dir <gallery_cleaner 가 있는 폴더> --work <빈 작업 폴더>
하나라도 어긋나면 이유를 출력하고 1로 끝난다.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


def check_modules() -> None:
    import certifi
    import numpy
    import onnxruntime
    import PIL
    import pillow_heif
    import send2trash  # noqa: F401  (휴지통으로 보내기)
    import ssl

    print("python      %s  (%s)" % (sys.version.split()[0], sys.executable))
    print("numpy       %s" % numpy.__version__)
    print("Pillow      %s" % PIL.__version__)
    print("pillow_heif %s" % pillow_heif.__version__)
    print("onnxruntime %s  providers=%s" % (onnxruntime.__version__, ",".join(onnxruntime.get_available_providers())))
    ssl.create_default_context(cafile=certifi.where())
    print("certifi     %s" % certifi.__version__)
    import pyicloud  # noqa: F401  (iCloud 계정 로그인)

    print("pyicloud    ok")
    if sys.platform == "darwin":
        import AppKit  # noqa: F401
        import Foundation  # noqa: F401
        import objc
        import Photos

        level = getattr(Photos, "PHAccessLevelReadWrite", 2)
        status = Photos.PHPhotoLibrary.authorizationStatusForAccessLevel_(level)  # 묻지 않고 상태만 본다
        print("pyobjc      %s  (Photos 권한 상태 값: %s)" % (objc.__version__, status))


def make_photo(seed: int, size=(960, 720)):
    import numpy as np
    from PIL import Image, ImageDraw

    rng = np.random.default_rng(seed)
    w, h = size
    base = Image.new("RGB", size, tuple(int(v) for v in rng.integers(40, 215, 3)))
    draw = ImageDraw.Draw(base)
    for _ in range(60):
        x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
        rw, rh = int(rng.integers(30, 280)), int(rng.integers(30, 280))
        color = tuple(int(v) for v in rng.integers(0, 255, 3))
        if rng.random() < 0.5:
            draw.rectangle((x, y, x + rw, y + rh), fill=color)
        else:
            draw.ellipse((x, y, x + rw, y + rh), fill=color)
    noise = rng.integers(-6, 6, (h, w, 3))
    return Image.fromarray(np.clip(np.asarray(base, dtype=np.int16) + noise, 0, 255).astype(np.uint8))


def save_jpeg(image, path: Path, when: float) -> None:
    from PIL import Image

    exif = Image.Exif()
    exif[0x010F] = "Apple"
    exif[0x0110] = "iPhone 13"
    exif[0x8769] = {0x9003: time.strftime("%Y:%m:%d %H:%M:%S", time.localtime(when))}
    image.save(str(path), "JPEG", quality=90, exif=exif.tobytes())
    os.utime(str(path), (when, when))


def make_gallery(root: Path) -> int:
    """선명한 사진 3장, 흐린 사진 1장, 까만 사진 1장, 연달아 찍은 3장, HEIC 1장. 만든 장수를 돌려준다."""
    import pillow_heif
    from PIL import Image, ImageFilter

    root.mkdir(parents=True, exist_ok=True)
    start = time.mktime((2024, 5, 5, 12, 0, 0, 0, 0, -1))
    for index in range(3):
        save_jpeg(make_photo(10 + index), root / ("IMG_%04d.JPG" % (index + 1)), start + index * 3600)
    save_jpeg(make_photo(20).filter(ImageFilter.GaussianBlur(9)), root / "IMG_0010.JPG", start + 10 * 3600)
    save_jpeg(Image.new("RGB", (960, 720), (2, 2, 2)), root / "IMG_0011.JPG", start + 11 * 3600)
    burst = make_photo(30)
    for index in range(3):
        save_jpeg(burst.copy(), root / ("IMG_%04d.JPG" % (20 + index)), start + 20 * 3600 + index * 2)

    pillow_heif.register_heif_opener()
    heic = root / "IMG_0030.HEIC"
    make_photo(40).save(str(heic), format="HEIF", quality=80)
    with Image.open(str(heic)) as back:
        back.load()
        if back.size != (960, 720):
            raise SystemExit("HEIC 를 다시 읽었더니 크기가 다릅니다: %s" % (back.size,))
    os.utime(str(heic), (start + 30 * 3600, start + 30 * 3600))
    print("HEIC        쓰고 다시 읽기 ok")
    return 9


def read_state(path: Path) -> dict:
    if not path.exists():
        return {}
    pairs = (line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line)
    return {key: value for key, value in pairs}


def run_scan(app_dir: Path, work: Path, expected: int) -> None:
    state = work / "app.state"
    env = dict(os.environ, GALLERY_CLEANER_HOME=str(work / "home"), PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    log = open(str(work / "server.log"), "w", encoding="utf-8")
    command = [sys.executable, "-m", "gallery_cleaner", "--no-browser", "--no-ai", "--folder", str(work / "사진"),
               "--years", "all", "--state-file", str(state)]
    server = subprocess.Popen(command, cwd=str(app_dir), env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        deadline = time.time() + 60
        while time.time() < deadline and not read_state(state).get("url"):
            if server.poll() is not None:
                raise SystemExit("프로그램이 바로 꺼졌습니다:\n" + (work / "server.log").read_text(encoding="utf-8")[-2000:])
            time.sleep(0.2)
        url = read_state(state).get("url", "")
        if not url:
            raise SystemExit("프로그램이 60초 안에 준비되지 않았습니다.")
        page = urllib.request.urlopen(url, timeout=10).read().decode("utf-8")
        token = re.search(r'window\.GC_TOKEN = "([^"]+)"', page)
        if not token:
            raise SystemExit("화면에서 접속 표시를 찾지 못했습니다.")
        base = url.split("?")[0].rstrip("/")

        def status() -> dict:
            request = urllib.request.Request(base + "/api/status", headers={"X-Token": token.group(1)})
            return json.loads(urllib.request.urlopen(request, timeout=10).read().decode("utf-8"))

        deadline = time.time() + 180
        now = status()
        while time.time() < deadline and now["scan"]["state"] != "done":
            if now["scan"]["state"] == "error":
                raise SystemExit("스캔이 오류로 끝났습니다: %s" % now["scan"])
            time.sleep(0.5)
            now = status()
        counts = now["counts"]
        print("scan        state=%s total=%s errors=%s bad=%s groups=%s (version %s)" % (
            now["scan"]["state"], counts.get("total"), counts.get("errors"), counts.get("bad"), counts.get("groups"), now.get("version")))
        problems = []
        if now["scan"]["state"] != "done":
            problems.append("스캔이 3분 안에 끝나지 않았습니다")
        if counts.get("total") != expected:
            problems.append("사진 %d장을 만들었는데 %s장으로 나왔습니다" % (expected, counts.get("total")))
        if counts.get("errors"):
            problems.append("읽지 못한 사진이 %s장 있습니다 (HEIC 포함 모두 읽혀야 합니다)" % counts.get("errors"))
        if not counts.get("bad"):
            problems.append("흐린 사진과 까만 사진을 하나도 찾지 못했습니다")
        if not counts.get("groups"):
            problems.append("연달아 찍은 사진을 묶지 못했습니다")
        if problems:
            raise SystemExit("확인 실패: " + "; ".join(problems))
    finally:
        if server.poll() is None:
            server.send_signal(signal.SIGTERM)
            try:
                server.wait(20)
            except subprocess.TimeoutExpired:
                server.kill()
        log.close()
    if state.exists():
        raise SystemExit("프로그램을 껐는데 상태 파일이 남아 있습니다: %s" % state)
    print("stop        ok (상태 파일이 지워졌습니다)")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--app-dir", required=True, help="gallery_cleaner 가 들어 있는 폴더")
    parser.add_argument("--work", required=True, help="빈 작업 폴더")
    args = parser.parse_args()
    work = Path(args.work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    check_modules()
    expected = make_gallery(work / "사진")
    run_scan(Path(args.app_dir).resolve(), work, expected)
    print("smoke       모두 통과")
    return 0


if __name__ == "__main__":
    sys.exit(main())
