#!/bin/bash
# 독립 실행형 맥 앱을 실제로 열어 본다: 더블클릭한 것처럼 열고, 창이 뜨는지 보고, 종료하면 프로그램도 꺼지는지 본다.
#   bash tools/macapp/check_gui.sh <갤러리 정리.app>
# 화면이 있는 로그인 세션에서만 된다(GitHub Actions 의 macOS 실행기에는 있다).
# GC_CHECK_SHOT 에 경로를 주면 화면 캡처를 남긴다. 이 맥의 ~/.gallery-cleaner 를 그대로 쓴다.
set -uo pipefail

APP="${1:?쓰는 법: check_gui.sh <갤러리 정리.app>}"
APP="$(cd "$APP" && pwd)"
LAUNCH="$APP/Contents/Resources/launch"
LOG="$HOME/.gallery-cleaner/app.log"
BUNDLE_ID="io.github.whizzkkid.gallery-cleaner"
result=0

echo "앱 열기: $APP"
open -n "$APP" || { echo "open 이 실패했습니다"; exit 1; }

step=0
until "$LAUNCH" alive 2>/dev/null; do
  step=$((step + 1))
  if [ "$step" -gt 90 ]; then
    echo "90초 안에 프로그램이 켜지지 않았습니다."
    tail -n 20 "$LOG" 2>/dev/null
    exit 1
  fi
  sleep 1
done
echo "프로그램이 켜졌습니다 (${step}초)."
sleep 6   # 창이 그려질 시간

echo "--- 이 앱의 창 (이름, 위치와 크기)"
cat > "${TMPDIR:-/tmp}/gc-windows.swift" <<'SWIFT'
import CoreGraphics
import Foundation
let target = CommandLine.arguments[1]
let all = (CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]]) ?? []
var found = 0
for window in all {
    guard let pid = window[kCGWindowOwnerPID as String] as? Int32 else { continue }
    let app = NSRunningApplication(processIdentifier: pid)
    guard app?.bundleIdentifier == target else { continue }
    let layer = window[kCGWindowLayer as String] as? Int ?? -1
    let bounds = window[kCGWindowBounds as String] as? [String: Any] ?? [:]
    print("owner=\(window[kCGWindowOwnerName as String] ?? "?") layer=\(layer) bounds=\(bounds["Width"] ?? "?")x\(bounds["Height"] ?? "?")")
    if layer == 0 { found += 1 }
}
print("windows=\(found)")
exit(found > 0 ? 0 : 1)
SWIFT
if swift "${TMPDIR:-/tmp}/gc-windows.swift" "$BUNDLE_ID" 2>&1 | tail -n 6; then
  echo "앱 창이 떠 있습니다."
else
  echo "앱 창을 찾지 못했습니다."
  result=1
fi

if [ -n "${GC_CHECK_SHOT:-}" ]; then
  if screencapture -x "$GC_CHECK_SHOT" 2>/dev/null; then
    echo "화면 캡처: $GC_CHECK_SHOT"
  else
    echo "(화면을 캡처하지 못했습니다)"
  fi
fi

echo "--- 기록 파일 마지막 부분"
tail -n 8 "$LOG" 2>/dev/null | cut -c1-200
if grep -q "앱: window:" "$LOG" 2>/dev/null; then
  echo "앱이 창을 만들지 못해 브라우저로 열었습니다 (위의 ‘앱: window:’ 줄)."
  result=1
fi

echo "--- 종료하면 프로그램도 꺼지는지"
if osascript -e "tell application id \"$BUNDLE_ID\" to quit" 2>&1; then
  step=0
  while "$LAUNCH" alive 2>/dev/null && [ "$step" -lt 30 ]; do
    sleep 1
    step=$((step + 1))
  done
  if "$LAUNCH" alive 2>/dev/null; then
    echo "앱을 종료했는데 프로그램이 아직 켜져 있습니다."
    result=1
  else
    echo "앱을 종료하자 프로그램도 꺼졌습니다 (${step}초)."
  fi
else
  echo "앱에 종료를 요청하지 못했습니다(이 환경에서 다른 앱을 조종하는 것이 막혀 있을 수 있습니다)."
  result=1
fi
"$LAUNCH" stop >/dev/null 2>&1 || true
pkill -f "$APP/Contents/MacOS/" >/dev/null 2>&1 || true
exit "$result"
