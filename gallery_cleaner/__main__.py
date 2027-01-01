"""실행 진입점:  python -m gallery_cleaner  [--folder 경로 | --photos]"""
from __future__ import annotations

import argparse
import os
import platform
import sys
import threading
import unicodedata
import webbrowser

from . import __version__, paths


def doctor() -> int:
    """환경 점검: 맥에서 문제가 생겼을 때 어디가 막혔는지 보여 준다."""
    print("갤러리 정리 %s 환경 점검" % __version__)
    if paths.bundle_dir():
        print("- 실행 방식: 내려받아 쓰는 맥 앱 (파이썬과 구성 요소가 앱 안에 들어 있습니다)")
        print("  (참고) 이 점검은 터미널에서 돌기 때문에 아래의 ‘사진 앱 권한’은 터미널의 권한입니다.")
        print("         앱의 권한은 시스템 설정 → 개인정보 보호 및 보안 → 사진 에서 ‘갤러리 정리’를 확인하세요.")
    print("- 파이썬:", sys.version.split()[0], "/", platform.platform())
    if sys.platform == "darwin":
        try:
            import objc

            print("- macOS:", platform.mac_ver()[0], "/ pyobjc", getattr(objc, "__version__", "?"))
        except Exception as exc:
            print("- macOS:", platform.mac_ver()[0], "/ pyobjc 를 불러올 수 없습니다:", exc)
    ok = True
    caution = False
    for module, why in (("numpy", "분석"), ("PIL", "이미지 읽기"), ("pillow_heif", "HEIC(아이폰 사진) 읽기"), ("onnxruntime", "AI 분류"), ("send2trash", "휴지통으로 보내기"), ("certifi", "모델 내려받기")):
        try:
            mod = __import__(module)
            print("  [OK] %-12s %s" % (module, getattr(mod, "__version__", "")))
        except Exception as exc:
            ok = False
            print("  [문제] %-12s (%s) → %s" % (module, why, exc))
    from . import clipmodel

    print("- AI 모델:", "준비됨" if clipmodel.is_downloaded() else "아직 없음 (처음 스캔할 때 약 335MB를 내려받습니다)")
    from .sources import icloud

    usable, why = icloud.available()
    saved = icloud.remembered()
    print("- iCloud 계정 로그인:", ("쓸 수 있음" + (" (저장된 로그인: %s)" % icloud.mask(saved) if saved else "")) if usable else "쓸 수 없음 → " + why)
    if clipmodel.is_downloaded():
        try:
            clipmodel.ClipEncoder()
            print("  [OK] 모델 불러오기")
        except Exception as exc:
            ok = False
            print("  [문제] 모델 불러오기 →", exc)
    if sys.platform == "darwin":
        from .sources import photos

        available, note = photos.available()
        if not available:
            print("- 사진 앱 연동: [문제]", note)
            ok = False
        else:
            try:
                status = photos.authorization(request=True)
                print("- 사진 앱 권한:", status)
                if status in ("authorized", "limited"):
                    kit = photos.load_appkit()  # 주 스레드에서 먼저 올려 둔다
                    print("- 이미지 구성요소(AppKit): %s / NSImage: 올리기 전 %s → 후 %s" % (
                        "올림" if kit["loaded"] else "올리지 못함 (%s)" % kit["error"],
                        "있음" if kit["before"] else "없음", "있음" if kit["after"] else "없음"))
                    source = photos.PhotosSource()
                    entries = source.list()
                    print("  [OK] 사진 %d장을 찾았습니다." % len(entries))
                    if entries:
                        loading = _like_the_app(lambda: _check_photo_loading(source, entries))
                        ok = ok and loading != "problem"
                        caution = loading == "caution"
                else:
                    ok = False
                    print("  [문제]", photos.PERMISSION_HELP)
            except Exception as exc:
                ok = False
                print("  [문제] 사진 앱 접근 중 오류 →", repr(exc))
    else:
        print("- 사진 앱 연동: macOS가 아니므로 폴더 모드만 사용할 수 있습니다.")
    if not ok:
        print("결과: 위의 [문제] 항목을 확인해 주세요.")
    elif caution:
        print("결과: 쓸 수 있습니다. 위의 [주의] 항목을 확인해 주세요.")
    else:
        print("결과: 모두 정상입니다.")
    return 0 if ok else 1


def _like_the_app(work):
    """앱과 같은 조건으로 실행한다: 일은 다른 스레드가 하고, 주 스레드는 실행 루프를 돈다."""
    from . import mainloop

    if not mainloop.available():
        return work()
    box = {}

    def run() -> None:
        try:
            box["value"] = work()
        except BaseException as exc:
            box["error"] = exc

    thread = threading.Thread(target=run, name="doctor")
    try:
        mainloop.run_while(thread.is_alive, start=thread.start)
    finally:
        if thread.ident is not None:
            thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _pad(text: str, width: int) -> str:
    """한글은 두 칸을 차지하므로 화면 폭에 맞춰 빈칸을 채운다."""
    used = sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)
    return text + " " * max(0, width - used)


def _check_photo_loading(source, entries) -> str:
    """사진 앱에서 사진 몇 장을 방법별로 불러 보고, 어떤 방법이 통하는지와 다음에 할 일을 알려 준다.

    돌려주는 값: "ok"(그대로 쓰면 됨) / "caution"(쓸 수 있지만 확인할 것이 있음) / "problem"(불러오지 못함)
    """
    from .sources import photos

    count = min(5, len(entries))
    step = (len(entries) - 1) / float(count - 1) if count > 1 else 0.0
    picks = [entries[int(round(i * step))] for i in range(count)]  # 오래된 사진부터 최근 사진까지 고르게
    print("- 사진 불러오기 점검: 사진 %d장을 방법별로 불러 봅니다. (길면 몇 분 걸립니다)" % count)
    print("  (다른 방법이 모두 안 되는 사진은 iCloud에서 원본을 받아 봅니다. 사진은 바뀌지 않습니다.)")
    worked = {way: 0 for way in photos.WAY_LABELS}
    tried = {way: 0 for way in photos.WAY_LABELS}
    full = small = fetched = 0
    for number, entry in enumerate(picks, 1):
        print("  사진 %d (%dx%d)" % (number, entry.width, entry.height))
        ok = set()
        for row in source.diagnose(entry.key):
            label = _pad(row["label"], 30)
            if row["skipped"]:
                print("    [생략] %s %s" % (label, row["note"]))
                continue
            tried[row["way"]] += 1
            if row["ok"]:
                ok.add(row["way"])
                worked[row["way"]] += 1
                print("    [OK]   %s %dx%d, %.2f초" % (label, row["size"][0], row["size"][1], row["seconds"]))
            else:
                print("    [실패] %s %s, %.2f초" % (label, row["note"], row["seconds"]))
        if ok & {"image", "data", "async"}:
            full += 1
        elif "thumb" in ok:
            small += 1
        elif "download" in ok:
            fetched += 1
    print("  요약: " + ", ".join("%s %d/%d" % (photos.WAY_LABELS[way], worked[way], tried[way]) for way in photos.WAY_LABELS))
    failed = count - full - small - fetched
    if failed:
        print("  [문제] %d장 중 %d장은 어떤 방법으로도 불러오지 못했습니다." % (count, failed))
        print("         위의 '이미지 구성요소'와 '사진 불러오기 점검' 출력 전체를 알려 주시면 원인을 찾는 데 도움이 됩니다.")
        return "problem"
    if fetched:
        print("  [주의] %d장 중 %d장은 iCloud에서 원본을 받아 와야만 읽을 수 있습니다." % (count, fetched))
        print("         아래처럼 실행하면 그런 사진의 원본을 받아 가며 분석합니다. 사진마다 원본(몇 MB)을 받으므로 시간과 데이터가 많이 듭니다.")
        print("           ./run.sh --photos --download-originals")
        if paths.bundle_dir():
            print("         내려받아 쓰는 맥 앱에는 이 옵션이 없습니다. 프로그램 폴더를 받아 ./run.sh 로 실행하는 방법에서 쓸 수 있습니다.")
        return "caution"
    if small:
        print("  [주의] %d장 중 %d장은 작은 미리보기만 얻었습니다. 그 사진들은 흐림 판정에서 빠집니다." % (count, small))
    else:
        print("  [OK] 사진 %d장을 모두 불러왔습니다." % count)
    if paths.bundle_dir():
        print("         ‘갤러리 정리’ 앱을 열고 ‘사진 앱 보관함’을 고르면 됩니다.")
    else:
        print("         ./run.sh --photos 로 실행하면 됩니다.")
    return "caution" if small else "ok"


def _write_state(path: str, url: str) -> str:
    """맥 앱 실행기가 읽을 파일: 이 프로그램의 프로세스 번호와 화면 주소."""
    target = os.path.abspath(os.path.expanduser(path))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    temp = "%s.%d.tmp" % (target, os.getpid())
    with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
        handle.write("pid=%d\nurl=%s\nversion=%s\n" % (os.getpid(), url, __version__))
    os.replace(temp, target)
    return target


def _remove_state(path: str) -> None:
    """끝날 때 상태 파일을 지운다. 그사이 다른 실행이 덮어썼으면 건드리지 않는다."""
    try:
        with open(path, encoding="utf-8") as handle:
            mine = ("pid=%d\n" % os.getpid()) in handle.read()
        if mine:
            os.remove(path)
    except OSError:
        pass


def _quit_on_terminate() -> None:
    """종료 신호(SIGTERM)를 Ctrl+C 처럼 다뤄서, 앱을 끝낼 때도 차례대로 정리하고 끝나게 한다."""
    import signal

    def stop(signum, frame):
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, stop)
    except (AttributeError, OSError, ValueError):
        pass


def _serve(server) -> None:
    """서버를 돌린다. macOS에서는 주 스레드가 실행 루프를 돌아야 사진 앱의 응답을 받을 수 있다."""
    from . import mainloop

    thread = None
    try:
        if mainloop.available():
            thread = threading.Thread(target=server.serve_forever, name="http", daemon=True)
            thread.start()
            try:
                mainloop.run()
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # 실행 루프를 못 돌려도 화면은 계속 쓸 수 있게 한다
                print("(참고) 실행 루프를 시작하지 못했습니다:", exc)
            while thread.is_alive():
                thread.join(0.5)
        else:
            server.serve_forever()
    except KeyboardInterrupt:
        print("\n종료합니다.")
    finally:
        if thread is not None:
            server.shutdown()
        server.server_close()


def main() -> int:
    parser = argparse.ArgumentParser(prog="gallery_cleaner", description="사진 분류 · 잘못 찍힌 사진 정리 · 비슷한 사진 고르기")
    parser.add_argument("command", nargs="?", default="serve", choices=["serve", "doctor"], help="serve(기본): 화면 열기 / doctor: 환경 점검")
    parser.add_argument("--folder", help="바로 열 사진 폴더")
    parser.add_argument("--photos", action="store_true", help="macOS 사진 앱 보관함을 바로 열기")
    parser.add_argument("--port", type=int, default=0, help="포트 번호 (기본 8765)")
    parser.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않기")
    parser.add_argument("--no-ai", action="store_true", help="AI 모델 없이 실행 (내용 분류는 생략)")
    parser.add_argument("--years", metavar="연도", help="--folder/--photos 와 함께: 고르는 화면 없이 바로 스캔할 연도. 예: 2025,2024 / 전체는 all")
    parser.add_argument("--download-originals", action="store_true",
                        help="사진 앱 보관함: 이 맥에 원본이 없는 사진은 iCloud에서 원본을 받아 분석 (시간·데이터가 많이 듦)")
    parser.add_argument("--state-file", metavar="파일", help=argparse.SUPPRESS)  # 맥 앱 실행기가 쓴다: 프로세스 번호와 주소를 적어 둘 파일
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()

    if args.command == "doctor":
        return doctor()

    from .server import App, make_server

    if args.download_originals:
        from .sources import photos

        os.environ[photos.DOWNLOAD_ENV] = "1"
    if sys.platform == "darwin":  # 사진 앱이 이미지를 만들 수 있도록, 주 스레드에서 AppKit을 먼저 올려 둔다
        try:
            from .sources import photos

            photos.load_appkit()
        except Exception:
            pass

    years = None  # None = 전체
    if args.years is not None and args.years.strip().lower() not in ("all", "전체"):
        years = [part.strip() for part in args.years.replace(" ", ",").split(",") if part.strip()]
        bad = [y for y in years if not (y.isdigit() and len(y) == 4) and y != "none"]
        if bad or not years:
            parser.error("--years 는 2025,2024 처럼 네 자리 연도를 쉼표로 적어 주세요. (전체: all, 날짜 없는 사진: none)")

    app = App()
    app.use_ai = not args.no_ai
    server = make_server(app, args.port)
    url = "http://127.0.0.1:%d/" % app.port

    def open_now() -> None:
        try:
            app.open_source("photos" if args.photos else "folder", args.folder or "")
            app.prepare(years, auto=args.years is not None)
        except Exception as exc:
            print("소스를 열 수 없습니다:", exc)

    if args.folder or args.photos:
        # 주 스레드가 실행 루프를 돌기 시작한 뒤에 열도록 잠깐 뒤로 미룬다
        threading.Timer(0.3, open_now).start()

    print("갤러리 정리 %s" % __version__)
    print("브라우저에서 열기:", url)
    print("끝내려면 이 창에서 Ctrl+C 를 누르세요.")
    if args.download_originals:
        print("(원본 받아 오기 켬: 사진 앱 보관함에서 이 맥에 원본이 없는 사진은 iCloud에서 원본을 받아 분석합니다.)")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    state = ""
    if args.state_file:
        _quit_on_terminate()
        state = _write_state(args.state_file, url)
    try:
        _serve(server)
    finally:
        if state:
            _remove_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
