#!/bin/bash
# 갤러리 정리 실행 스크립트 (macOS / Linux)
#   ./run.sh                 화면 열기
#   ./run.sh --folder 경로    폴더를 바로 열기
#   ./run.sh --photos        사진 앱 보관함을 바로 열기 (macOS)
#   ./run.sh doctor          환경 점검
#   ./run.sh app             더블클릭으로 실행하는 맥 앱(갤러리 정리.app) 만들기 (macOS)
set -e
cd "$(dirname "$0")"

PY=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3 ; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
      PY="$candidate"
      break
    fi
  fi
done
if [ -z "$PY" ]; then
  echo "파이썬 3.9 이상이 필요합니다."
  echo "  macOS: 터미널에서  xcode-select --install  을 실행하거나 https://www.python.org/downloads/ 에서 설치하세요."
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "처음 실행: 전용 환경(.venv)을 만드는 중입니다…"
  "$PY" -m venv .venv
fi

STAMP=".venv/.requirements.sha"
CURRENT="$(cksum requirements.txt | cut -d' ' -f1)"
if [ ! -f "$STAMP" ] || [ "$(cat "$STAMP")" != "$CURRENT" ]; then
  echo "필요한 구성 요소를 설치하는 중입니다… (처음 한 번, 1~3분)"
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -r requirements.txt
  echo "$CURRENT" > "$STAMP"
fi

if [ "$1" = "app" ]; then
  shift
  exec /bin/bash tools/macapp/install.sh "$@"
fi

exec .venv/bin/python -m gallery_cleaner "$@"
