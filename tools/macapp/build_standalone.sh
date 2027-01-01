#!/bin/bash
# 내려받아 바로 쓰는 독립 실행형 맥 앱(갤러리 정리.app)과 설치용 디스크 이미지(.dmg)를 만든다.
#   bash tools/macapp/build_standalone.sh [결과 폴더]        (기본: dist)
#
# ./run.sh app 이 만드는 앱은 프로그램 폴더의 전용 환경(.venv)을 부르는 작은 실행기다.
# 이 스크립트가 만드는 앱은 파이썬, 구성 요소, 프로그램을 모두 앱 안에 담아서
# 터미널이나 파이썬이 없는 다른 맥에서도 열린다. Apple Silicon 맥용.
# 쓸 수 있는 macOS 버전은 구성 요소가 요구하는 14 와, 앱을 만든 맥의 macOS 가운데 높은 쪽부터다
# (창을 띄우는 앱 스크립트 실행기를 macOS 가 자기 버전에 맞춰 만들어 주기 때문이다).
#
# 필요한 것: Apple Silicon 맥, uv (https://docs.astral.sh/uv/).
# 보통은 GitHub Actions 가 실행한다 (.github/workflows/mac-app.yml).
#
# 서명은 이 맥에서 쓰는 서명(ad-hoc)뿐이고 Apple 공증은 받지 않는다. 그래서 받는 사람은
# 처음 열 때 시스템 설정 → 개인정보 보호 및 보안 에서 한 번 허용해야 한다.
#
# 시험용 환경 변수: GC_BUILD_RUN_PYTHON (앱 안의 파이썬 대신 .pyc 만들기와 목록 만들기에 쓸 파이썬)
# 주의: 변수 바로 뒤에 한글이 오면 꼭 ${이름} 으로 쓴다. 맥의 bash(3.2)는 한글의 첫 바이트를 이름의 일부로 읽는다.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
HERE="$REPO/tools/macapp"
. "$HERE/applet.sh"      # NAME, BUNDLE_ID, MARK, make_applet, sign_app

PYTHON_VERSION="3.12"
COMPONENT_MIN="14.0"     # 구성 요소 가운데 가장 높은 요구 사항(onnxruntime)
DMG_NAME="GalleryCleaner-macos-arm64.dmg"

if [ "$(uname -s)" != "Darwin" ] || [ "$(uname -m)" != "arm64" ]; then
  echo "독립 실행형 맥 앱은 Apple Silicon 맥에서만 만들 수 있습니다."
  exit 1
fi
for tool in osacompile plutil codesign hdiutil xattr ditto vtool uv; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "필요한 도구($tool)를 찾을 수 없습니다.  uv 는 https://docs.astral.sh/uv/ 의 안내대로 설치합니다."
    exit 1
  fi
done

OUT="${1:-dist}"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$REPO/gallery_cleaner/__init__.py")"
WORK="$(mktemp -d)"
FINISHED=""
# 끝까지 가지 못했으면 성공으로 끝나지 않게 한다 (맥의 bash 는 오류로 멈출 때 0으로 끝나는 경우가 있다)
trap 'status=$?; rm -rf "$WORK"; if [ -z "$FINISHED" ] && [ "$status" -eq 0 ]; then status=1; fi; exit "$status"' EXIT
APP="$WORK/$NAME.app"
RES="$APP/Contents/Resources"

echo "[1/7] 앱 뼈대 (창을 띄우는 앱 스크립트, 아이콘, 이름)"
make_applet "$APP" "$VERSION"
# 앱 스크립트 실행기는 이 맥의 macOS 에 맞춰 만들어진다. 그 (큰) 버전이 구성 요소의 요구보다 높으면 그것이 최소 버전이다.
STUB_MIN="$(vtool -arch arm64 -show-build "$APP/Contents/MacOS/applet" 2>/dev/null | awk '$1 == "minos" || $1 == "version" { print $2; exit }')"
MIN_MACOS="$COMPONENT_MIN"
if [ -n "$STUB_MIN" ] && [ "${STUB_MIN%%.*}" -gt "${COMPONENT_MIN%%.*}" ]; then
  MIN_MACOS="${STUB_MIN%%.*}.0"
fi
echo "      앱 스크립트 실행기: macOS ${STUB_MIN:-?} 용 → 이 앱은 macOS $MIN_MACOS 이상"
plutil -replace LSMinimumSystemVersion -string "$MIN_MACOS" "$APP/Contents/Info.plist"

echo "[2/7] 파이썬 $PYTHON_VERSION"
uv python install "cpython-$PYTHON_VERSION-macos-aarch64-none" --install-dir "$WORK/pythons" --no-bin --quiet
FOUND="$(find "$WORK/pythons" -mindepth 1 -maxdepth 1 -type d -name 'cpython-*' | head -n 1)"
[ -n "$FOUND" ] || { echo "받은 파이썬을 찾을 수 없습니다."; exit 1; }
ditto "$FOUND" "$RES/python"
PY="$RES/python/bin/python3"
[ -x "$PY" ] || { echo "파이썬 실행 파일이 없습니다: $PY"; exit 1; }
PYLIB="$(find "$RES/python/lib" -mindepth 1 -maxdepth 1 -type d -name 'python3.*' | head -n 1)"
SITE="$PYLIB/site-packages"
[ -n "$PYLIB" ] && [ -d "$SITE" ] || { echo "받은 파이썬의 구조가 예상과 다릅니다: $RES/python"; exit 1; }
RUNPY="${GC_BUILD_RUN_PYTHON:-$PY}"
FULL_VERSION="$("$RUNPY" -c 'import sys; print(".".join(map(str, sys.version_info[:3])))')"

echo "[3/7] 구성 요소 (requirements.txt)"
# 이 맥의 macOS 버전이 아니라 COMPONENT_MIN 에서도 돌아가는 배포본을 고른다
MACOSX_DEPLOYMENT_TARGET="$COMPONENT_MIN" uv pip install --quiet --python "$RUNPY" --target "$SITE" \
  --python-platform aarch64-apple-darwin --python-version "$FULL_VERSION" -r "$REPO/requirements.txt"

echo "[4/7] 쓰지 않는 것 덜어내기"
rm -rf "$SITE/bin" "$SITE"/pip "$SITE"/pip-*.dist-info "$PYLIB/EXTERNALLY-MANAGED"
rm -rf "$PYLIB/test" "$PYLIB/idlelib" "$PYLIB/tkinter" "$PYLIB/turtledemo" "$PYLIB/ensurepip"
rm -f "$PYLIB"/lib-dynload/_tkinter.*
rm -rf "$RES/python/include" "$RES/python/share"
rm -rf "$RES/python/lib"/tcl* "$RES/python/lib"/tk* "$RES/python/lib"/itcl* "$RES/python/lib"/thread*
rm -f "$RES/python/lib"/libtcl* "$RES/python/lib"/libtk*
for extra in 2to3 idle3 pip pip3 pydoc3 python3-config; do
  rm -f "$RES/python/bin/$extra" "$RES/python/bin/$extra".* "$RES/python/bin/$extra"-*
done
rm -f "$RES/python/bin"/pip3.* "$RES/python/bin"/python3.*-config

echo "[5/7] 프로그램"
mkdir -p "$RES/app/tools/macapp"
ditto "$REPO/gallery_cleaner" "$RES/app/gallery_cleaner"
find "$RES/app" -name __pycache__ -type d -prune -exec rm -rf {} +
cp "$HERE/launcher.sh" "$RES/app/tools/macapp/launcher.sh"
cp "$REPO/LICENSE" "$RES/app/LICENSE"
"$RUNPY" "$HERE/notices.py" "$SITE" "$FULL_VERSION" > "$RES/THIRD-PARTY-NOTICES.txt"
{
  echo "갤러리 정리 $VERSION (독립 실행형 맥 앱)"
  echo "만든 날: $(date -u '+%Y-%m-%d %H:%M UTC')"
  echo "소스: https://github.com/whizzkkid/iphone-gallery-cleaner  ${GITHUB_SHA:-$(git -C "$REPO" rev-parse HEAD 2>/dev/null || echo '?')}"
  echo "파이썬 $FULL_VERSION, arm64, macOS $MIN_MACOS 이상 (만든 곳: macOS $(sw_vers -productVersion 2>/dev/null || echo '?'))"
} > "$RES/app/BUILD.txt"

# 앱 → 앱 안의 실행기
cat > "$RES/launch" <<STUB
#!/bin/sh
# $MARK: 갤러리 정리.app 이 앱 안에 든 프로그램을 부른다. (독립 실행형 앱, build_standalone.sh 가 만든 파일)
HERE="\$(cd "\$(dirname "\$0")" && pwd)"
GC_BUNDLE="\$HERE"
export GC_BUNDLE
exec /bin/bash "\$HERE/app/tools/macapp/launcher.sh" "\$@"
STUB
chmod 755 "$RES/launch"

echo "[6/7] 미리 번역해 두기(.pyc)와 서명"
# 앱 안에는 실행 중에 아무것도 쓰지 않으므로 지금 만들어 둔다. 파일 날짜가 달라져도 쓰이도록 unchecked-hash.
"$RUNPY" -m compileall -q -j 0 --invalidation-mode unchecked-hash "$PYLIB" "$RES/app/gallery_cleaner" >/dev/null 2>&1 || true
ls "$RES/app/gallery_cleaner/__pycache__"/*.pyc >/dev/null 2>&1 || { echo "프로그램을 미리 번역하지 못했습니다."; exit 1; }
xattr -cr "$APP"
if ! sign_app "$APP" "$WORK/codesign.err"; then
  echo "앱에 서명하지 못했습니다:"
  sed 's/^/    /' "$WORK/codesign.err"
  exit 1
fi
codesign --verify --strict "$APP"

echo "[7/7] 디스크 이미지"
rm -rf "$OUT/$NAME.app" "$OUT/$DMG_NAME" "$OUT/$DMG_NAME.sha256"
ditto "$APP" "$OUT/$NAME.app"
STAGE="$WORK/dmg"
mkdir -p "$STAGE"
ditto "$APP" "$STAGE/$NAME.app"
ln -s /Applications "$STAGE/Applications"
made=""
for try in 1 2 3; do   # hdiutil 은 가끔 '자원이 사용 중'으로 실패한다
  if hdiutil create -volname "$NAME" -srcfolder "$STAGE" -fs HFS+ -format UDZO -ov -quiet "$OUT/$DMG_NAME"; then
    made="yes"
    break
  fi
  sleep 5
done
[ -n "$made" ] || { echo "디스크 이미지를 만들지 못했습니다."; exit 1; }
(cd "$OUT" && shasum -a 256 "$DMG_NAME" > "$DMG_NAME.sha256")

FINISHED="yes"
echo ""
echo "만들었습니다 (갤러리 정리 $VERSION, 파이썬 $FULL_VERSION, macOS $MIN_MACOS 이상)"
echo "  앱:          $OUT/$NAME.app  ($(du -sh "$OUT/$NAME.app" | cut -f1))"
echo "  디스크 이미지: $OUT/$DMG_NAME  ($(du -sh "$OUT/$DMG_NAME" | cut -f1))"
echo "  확인:        bash tools/macapp/check_standalone.sh \"$OUT/$NAME.app\" \"$OUT/$DMG_NAME\""
