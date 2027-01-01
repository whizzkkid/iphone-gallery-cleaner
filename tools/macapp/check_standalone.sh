#!/bin/bash
# 만든 독립 실행형 맥 앱이 온전한지, 실제로 켜지는지 확인한다. (macOS 에서, 보통은 GitHub Actions 가 실행)
#   bash tools/macapp/check_standalone.sh <갤러리 정리.app> [디스크 이미지.dmg]
#
#   1) 서명과 Info.plist
#   2) 앱 안의 모든 실행 파일이 arm64 이고, 요구하는 macOS 버전이 앱이 밝힌 최소 버전 이하인지
#   3) 앱 안의 파이썬으로 구성 요소 불러오기, HEIC 읽기, 작은 폴더 스캔 (tools/macapp/smoke.py)
#   4) 앱 안의 실행기로 프로그램 켜기 → 화면 응답 → 끄기
#   5) 디스크 이미지를 (읽기 전용으로) 열어 그 안의 앱으로 4)를 한 번 더
# GC_CHECK_GUI=1 이면 앱을 실제로 열어 창이 뜨는지도 본다(화면 캡처를 GC_CHECK_SHOT 에 남긴다). 이 부분은 실패해도 알리기만 한다.
# 주의: 변수 바로 뒤에 한글이 오면 꼭 ${이름} 으로 쓴다. 맥의 bash(3.2)는 한글의 첫 바이트를 이름의 일부로 읽는다.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
APP="${1:?쓰는 법: check_standalone.sh <갤러리 정리.app> [디스크 이미지.dmg]}"
DMG="${2:-}"
APP="$(cd "$APP" && pwd)"
RES="$APP/Contents/Resources"
PLIST="$APP/Contents/Info.plist"
PY="$RES/python/bin/python3"
WORK="$(mktemp -d)"
MOUNT=""
FINISHED=""
cleanup() {
  local status=$?
  GALLERY_CLEANER_HOME="$WORK/home" "$RES/launch" stop >/dev/null 2>&1 || true
  if [ -n "$MOUNT" ]; then
    GALLERY_CLEANER_HOME="$WORK/home-dmg" "$MOUNT/$(basename "$APP")/Contents/Resources/launch" stop >/dev/null 2>&1 || true
    hdiutil detach "$MOUNT" -quiet >/dev/null 2>&1 || true
  fi
  rm -rf "$WORK"
  # 끝까지 가지 못했으면 성공으로 끝나지 않게 한다 (맥의 bash 는 오류로 멈출 때 0으로 끝나는 경우가 있다)
  if [ -z "$FINISHED" ] && [ "$status" -eq 0 ]; then status=1; fi
  exit "$status"
}
trap cleanup EXIT

step() { echo ""; echo "== $*"; }
die() { echo "확인 실패: $*"; exit 1; }
key() { plutil -extract "$1" raw -o - "$PLIST" 2>/dev/null || true; }
# 12.3 → 1203 처럼 비교할 수 있는 수로 바꾼다
number() { echo "$1" | awk -F. '{ printf "%d", $1 * 100 + $2 }'; }

step "1) 서명과 Info.plist"
codesign --verify --strict --verbose=2 "$APP" 2>&1 | tail -n 2
codesign -dv "$APP" 2>&1 | grep -E "^(Identifier|Signature|CodeDirectory)" || true
[ "$(key CFBundleIdentifier)" = "io.github.whizzkkid.gallery-cleaner" ] || die "앱 식별자가 다릅니다: $(key CFBundleIdentifier)"
[ -n "$(key NSPhotoLibraryUsageDescription)" ] || die "사진 접근 설명이 없습니다"
MIN="$(key LSMinimumSystemVersion)"
[ -n "$MIN" ] || die "최소 macOS 버전이 적혀 있지 않습니다"
echo "버전 $(key CFBundleShortVersionString), 최소 macOS $MIN"
grep -q "gallery-cleaner-launcher" "$RES/launch" || die "실행기에 표시가 없습니다"
[ -s "$RES/THIRD-PARTY-NOTICES.txt" ] || die "함께 들어 있는 소프트웨어 목록이 없습니다"
cat "$RES/app/BUILD.txt"
echo "크기: $(du -sh "$APP" | cut -f1)"

step "2) 실행 파일의 종류와 요구하는 macOS 버전"
command -v vtool >/dev/null 2>&1 || die "vtool 이 없습니다 (Xcode 명령줄 도구가 필요합니다)"
count=0
highest=0
highest_file=""
while IFS= read -r -d '' file; do
  kind="$(file -b "$file")"
  case "$kind" in *Mach-O*) ;; *) continue ;; esac
  count=$((count + 1))
  case "$kind" in *arm64*) ;; *) die "arm64 가 아닌 실행 파일: ${file#$APP/} ($kind)" ;; esac
  # 여러 종류가 든 파일(앱 스크립트 실행기)은 arm64 쪽만 본다
  need="$(vtool -arch arm64 -show-build "$file" 2>/dev/null | awk '$1 == "minos" || $1 == "version" { print $2; exit }')"
  [ -n "$need" ] || continue
  if [ "${file#$APP/}" = "Contents/MacOS/applet" ]; then
    # 창을 띄우는 앱 스크립트 실행기: macOS 가 자기 버전에 맞춰 만들어 준 것이라 큰 버전만 비교한다
    echo "앱 스크립트 실행기: macOS $need 용"
    [ "${need%%.*}" -le "${MIN%%.*}" ] || die "앱 스크립트 실행기가 최소 macOS $MIN 보다 높은 버전(macOS $need)용입니다"
    continue
  fi
  if [ "$(number "$need")" -gt "$highest" ]; then
    highest="$(number "$need")"
    highest_file="${file#$APP/} (macOS $need)"
  fi
done < <(find "$APP" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -100 \) -print0)
echo "실행 파일 ${count}개. 구성 요소 가운데 가장 높은 요구: ${highest_file}"
[ "$count" -gt 20 ] || die "실행 파일이 너무 적습니다 (${count}개)"
[ "$highest" -le "$(number "$MIN")" ] || die "최소 macOS $MIN 보다 높은 버전을 요구하는 파일이 있습니다: $highest_file"

step "3) 앱 안의 파이썬으로 구성 요소와 스캔 확인"
began="$(date +%s)"
inside="$(env -i HOME="$HOME" PATH=/usr/bin:/bin "$PY" -I -c 'import sys; print(sys.prefix)')"
echo "앱 안의 파이썬 첫 실행: $(( $(date +%s) - began ))초"
case "$inside" in "$RES/python"*) ;; *) die "앱 밖의 파이썬을 쓰고 있습니다: $inside" ;; esac
env -i HOME="$HOME" PATH=/usr/bin:/bin TMPDIR="${TMPDIR:-/tmp}" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
  "$PY" "$REPO/tools/macapp/smoke.py" --app-dir "$RES/app" --work "$WORK/smoke"

# 앱 안의 실행기로 켜고, 화면을 받아 보고, 끈다.   launch_roundtrip <launch 경로> <작업 폴더>
launch_roundtrip() {
  local launch="$1" home="$2" out url how page began
  began="$(date +%s)"
  out="$(GALLERY_CLEANER_HOME="$home" "$launch" serve)"
  url="$(echo "$out" | sed -n 1p)"
  how="$(echo "$out" | sed -n 2p)"
  echo "serve → $url ($how, $(( $(date +%s) - began ))초 걸림)"
  [ "$how" = "started" ] || die "방금 켠 것으로 나와야 합니다: $how"
  page="$(curl -fsS --max-time 20 "$url")" || die "화면을 받지 못했습니다: $url"
  echo "$page" | grep -q "갤러리 정리" || die "화면 내용이 예상과 다릅니다"
  GALLERY_CLEANER_HOME="$home" "$launch" alive || die "켜져 있다고 나와야 합니다"
  ps axww -o command= | grep -F "gallery_cleaner" | grep -v grep | cut -c1-200 || true
  GALLERY_CLEANER_HOME="$home" "$launch" stop
  if GALLERY_CLEANER_HOME="$home" "$launch" alive; then die "껐는데 아직 켜져 있습니다"; fi
  echo "stop → 꺼짐. 기록 마지막 줄: $(tail -n 1 "$home/app.log")"
}

step "4) 앱 안의 실행기로 켜고 끄기"
touch "$WORK/before-run"
sleep 1
launch_roundtrip "$RES/launch" "$WORK/home"
find "$APP" -newer "$WORK/before-run" | head -n 5 > "$WORK/written.txt"
[ ! -s "$WORK/written.txt" ] || { cat "$WORK/written.txt"; die "실행 중에 앱 안에 파일이 쓰였습니다"; }
codesign --verify --strict "$APP" && echo "실행한 뒤에도 서명이 유효합니다"

if [ -n "$DMG" ]; then
  step "5) 디스크 이미지"
  (cd "$(dirname "$DMG")" && shasum -a 256 -c "$(basename "$DMG").sha256")
  echo "크기: $(du -sh "$DMG" | cut -f1)"
  MOUNT="$WORK/mnt"
  mkdir -p "$MOUNT"
  hdiutil attach "$DMG" -nobrowse -readonly -mountpoint "$MOUNT" -quiet
  ls -la "$MOUNT" | sed 's/^/  /'
  [ -d "$MOUNT/$(basename "$APP")" ] || die "디스크 이미지에 앱이 없습니다"
  [ "$(readlink "$MOUNT/Applications")" = "/Applications" ] || die "디스크 이미지에 응용 프로그램 폴더 바로가기가 없습니다"
  codesign --verify --strict "$MOUNT/$(basename "$APP")"
  launch_roundtrip "$MOUNT/$(basename "$APP")/Contents/Resources/launch" "$WORK/home-dmg"
  hdiutil detach "$MOUNT" -quiet
  MOUNT=""
fi

if [ -n "${GC_CHECK_GUI:-}" ]; then
  step "6) 앱을 실제로 열어 보기 (실패해도 알리기만 합니다)"
  bash "$REPO/tools/macapp/check_gui.sh" "$APP" || echo "::warning::앱을 실제로 열어 보는 확인이 끝까지 가지 못했습니다 (위 출력 참고)"
fi

FINISHED="yes"
echo ""
echo "모두 통과"
