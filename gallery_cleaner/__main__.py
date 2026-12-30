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
                    if entries:
                        image, info = source.open_image(entries[-1].key, 512)
                        print("  [OK] 사진 불러오기: %s %s" % (info.get("name", ""), image.size))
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

    if args.folder or args.photos:
        try:
            app.open_source("photos" if args.photos else "folder", args.folder or "")
            app.scanner.start(app.library, app.source, app.use_ai)
        except Exception as exc:
            print("소스를 열 수 없습니다:", exc)

    print("갤러리 정리 %s" % __version__)
    print("브라우저에서 열기:", url)
    print("끝내려면 이 창에서 Ctrl+C 를 누르세요.")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n종료합니다.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
