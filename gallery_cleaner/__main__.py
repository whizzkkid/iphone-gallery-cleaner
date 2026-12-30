"""실행 진입점:  python -m gallery_cleaner  [--folder 경로 | --photos]"""
from __future__ import annotations

import argparse
import platform
import sys
import threading
import webbrowser

from . import __version__


def doctor() -> int:
    """환경 점검: 맥에서 문제가 생겼을 때 어디가 막혔는지 보여 준다."""
    print("갤러리 정리 %s 환경 점검" % __version__)
    print("- 파이썬:", sys.version.split()[0], "/", platform.platform())
    if sys.platform == "darwin":
        try:
            import objc

            print("- macOS:", platform.mac_ver()[0], "/ pyobjc", getattr(objc, "__version__", "?"))
        except Exception as exc:
            print("- macOS:", platform.mac_ver()[0], "/ pyobjc 를 불러올 수 없습니다:", exc)
    ok = True
    for module, why in (("numpy", "분석"), ("PIL", "이미지 읽기"), ("pillow_heif", "HEIC(아이폰 사진) 읽기"), ("onnxruntime", "AI 분류"), ("send2trash", "휴지통으로 보내기"), ("certifi", "모델 내려받기")):
        try:
            mod = __import__(module)
            print("  [OK] %-12s %s" % (module, getattr(mod, "__version__", "")))
        except Exception as exc:
            ok = False
            print("  [문제] %-12s (%s) → %s" % (module, why, exc))
    from . import clipmodel

    print("- AI 모델:", "준비됨" if clipmodel.is_downloaded() else "아직 없음 (처음 스캔할 때 약 335MB를 내려받습니다)")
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
                    source = photos.PhotosSource()
                    entries = source.list()
                    print("  [OK] 사진 %d장을 찾았습니다." % len(entries))
                    if entries and not _like_the_app(lambda: _check_photo_loading(source, entries)):
                        ok = False
                else:
                    ok = False
                    print("  [문제]", photos.PERMISSION_HELP)
            except Exception as exc:
                ok = False
                print("  [문제] 사진 앱 접근 중 오류 →", repr(exc))
    else:
        print("- 사진 앱 연동: macOS가 아니므로 폴더 모드만 사용할 수 있습니다.")
    print("결과:", "모두 정상입니다." if ok else "위의 [문제] 항목을 확인해 주세요.")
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


def _check_photo_loading(source, entries) -> bool:
    """사진 앱에서 사진 몇 장을 방법별로 불러 보고, 어떤 방법이 통하는지 보여 준다."""
    from .sources import photos

    count = min(5, len(entries))
    step = (len(entries) - 1) / float(count - 1) if count > 1 else 0.0
    picks = [entries[int(round(i * step))] for i in range(count)]  # 오래된 사진부터 최근 사진까지 고르게
    print("- 사진 불러오기 점검: 사진 %d장을 방법 %d가지로 불러 봅니다. (길면 몇 분 걸립니다)" % (count, len(photos.WAY_LABELS)))
    worked = {way: 0 for way in photos.WAY_LABELS}
    for number, entry in enumerate(picks, 1):
        print("  사진 %d (%dx%d)" % (number, entry.width, entry.height))
        for row in source.diagnose(entry.key):
            if row["ok"]:
                worked[row["way"]] += 1
                print("    [OK]   %-18s %dx%d, %.2f초" % (row["label"], row["size"][0], row["size"][1], row["seconds"]))
            else:
                print("    [실패] %-18s %s, %.2f초" % (row["label"], row["note"], row["seconds"]))
    usable = 0
    lowres = 0
    for entry in picks:
        try:
            image, info = source.open_image(entry.key, 1024)
            usable += 1
            lowres += 1 if info.get("lowres") else 0
        except Exception as exc:
            print("  [문제]", exc)
    print("  요약: " + ", ".join("%s %d/%d" % (photos.WAY_LABELS[way], worked[way], count) for way in photos.WAY_LABELS))
    if usable == count and not lowres:
        print("  [OK] 사진 %d장을 모두 불러왔습니다." % count)
        return True
    if usable == count:
        print("  [주의] %d장 중 %d장은 작은 미리보기만 얻었습니다. 그 사진들은 흐림 판정에서 빠집니다." % (count, lowres))
        return True
    print("  [문제] %d장 중 %d장을 불러오지 못했습니다. 위의 '사진 불러오기 점검' 출력 전체를 알려 주시면 원인을 찾는 데 도움이 됩니다." % (count, count - usable))
    return False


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
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()

    if args.command == "doctor":
        return doctor()

    from .server import App, make_server

    app = App()
    app.use_ai = not args.no_ai
    server = make_server(app, args.port)
    url = "http://127.0.0.1:%d/" % app.port

    def open_now() -> None:
        try:
            app.open_source("photos" if args.photos else "folder", args.folder or "")
            app.scanner.start(app.library, app.source, app.use_ai)
        except Exception as exc:
            print("소스를 열 수 없습니다:", exc)

    if args.folder or args.photos:
        # 주 스레드가 실행 루프를 돌기 시작한 뒤에 열도록 잠깐 뒤로 미룬다
        threading.Timer(0.3, open_now).start()

    print("갤러리 정리 %s" % __version__)
    print("브라우저에서 열기:", url)
    print("끝내려면 이 창에서 Ctrl+C 를 누르세요.")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    _serve(server)
    return 0


if __name__ == "__main__":
    sys.exit(main())
