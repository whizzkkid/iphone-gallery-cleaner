#!/bin/bash
# 갤러리 정리 맥 앱(갤러리 정리.app)이 부르는 실행기.
#   launcher.sh serve   프로그램이 꺼져 있으면 켠다. 첫 줄에 화면 주소, 둘째 줄에 started(방금 켬) 또는 running(켜져 있었음)을 출력한다
#   launcher.sh start   프로그램이 꺼져 있으면 켜고, 화면을 브라우저로 연다
#   launcher.sh open    화면을 브라우저로 연다 (꺼져 있으면 start 와 같다)
#   launcher.sh note 글  기록 파일에 한 줄 남긴다 (앱이 창을 만들지 못했을 때 이유를 적는다)
#   launcher.sh alive   프로그램이 켜져 있으면 0, 아니면 1
#   launcher.sh stop    프로그램을 끈다
#   launcher.sh why     프로그램이 저절로 꺼졌을 때: 예기치 않게 꺼진 것이면 안내 글을 출력한다 (아니면 아무것도 출력하지 않음)
#   launcher.sh doctor  환경 점검을 터미널에 출력한다
# 문제가 생기면 표준 오류로 한글 안내를 내보내고 1로 끝난다. 앱이 그 글을 알림창으로 보여 준다.
#
# 앱은 두 가지다. 어느 쪽이든 이 파일을 쓴다.
#   ./run.sh app 이 만든 앱      프로그램 폴더의 전용 환경(.venv)으로 실행한다.
#   내려받아 쓰는 독립 실행형 앱   파이썬과 구성 요소와 프로그램이 앱 안에 들어 있다.
#                               앱 안의 launch 가 GC_BUNDLE(앱의 Contents/Resources 폴더)을 정해 준다.
# 시험용 환경 변수: GC_PYTHON(쓸 파이썬), GC_OPEN(주소를 여는 명령)

REPO="$(cd "$(dirname "$0")/../.." 2>/dev/null && pwd)"
BUNDLE="${GC_BUNDLE:-}"
DATA="${GALLERY_CLEANER_HOME:-$HOME/.gallery-cleaner}"
STATE="$DATA/app.state"
LOG="$DATA/app.log"
OPEN="${GC_OPEN:-open}"
WAIT_STEPS="${GC_START_WAIT:-300}"   # 0.2초씩, 기본 60초

# 앱에서 부르면 언어 설정이 비어 있다. 한글 출력이 깨지지 않게 맞춰 둔다.
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8
export LANG="${LANG:-en_US.UTF-8}"

fail() {
  for line in "$@"; do echo "$line" >&2; done
  exit 1
}

field() {
  [ -f "$STATE" ] || return 0
  sed -n "s/^$1=//p" "$STATE" | head -n 1
}

alive() {
  local pid
  pid="$(field pid)"
  case "$pid" in
    ''|*[!0-9]*) return 1 ;;
  esac
  kill -0 "$pid" 2>/dev/null || return 1
  # 같은 번호를 다른 프로그램이 이어받았을 수도 있으니 이름도 본다
  # -ww: 줄을 자르지 않는다. 없으면 맥의 ps 는 79자에서 잘라서, 경로가 긴 곳(앱 안의 파이썬 등)에서는 못 찾는다.
  ps -ww -p "$pid" -o command= 2>/dev/null | grep -q "gallery_cleaner" || return 1
  return 0
}

open_page() {
  local url
  url="$(field url)"
  [ -n "$url" ] || fail "갤러리 정리의 주소를 알 수 없습니다." "앱을 끝냈다가 다시 열어 주세요."
  "$OPEN" "$url" >/dev/null 2>&1 || fail "브라우저를 열지 못했습니다." "브라우저 주소창에 직접 입력해 주세요: $url"
}

# 프로그램을 실행할 파이썬을 PY 에 넣는다. 쓸 수 없으면 이유를 알리고 끝난다.
pick_python() {
  PY="${GC_PYTHON:-}"
  if [ -n "$BUNDLE" ]; then
    # 독립 실행형 앱: 앱 안에 든 파이썬을 쓴다. 이 맥에 깔린 파이썬이나 그 설정에 영향받지 않게 한다.
    if [ "$(uname -s)" = "Darwin" ] && [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" != "1" ]; then
      fail "이 앱은 Apple Silicon(M1 이후) 맥에서만 실행됩니다." "인텔 맥에서는 프로그램 폴더를 받아 ./run.sh 로 실행하는 방법을 써 주세요. 안내: https://github.com/whizzkkid/iphone-gallery-cleaner"
    fi
    [ -n "$PY" ] || PY="$BUNDLE/python/bin/python3"
    [ -x "$PY" ] || fail "앱이 온전하지 않아 실행할 수 없습니다." "앱을 휴지통에 넣고 다시 내려받아 주세요."
    unset PYTHONPATH PYTHONHOME PYTHONSTARTUP
    export PYTHONNOUSERSITE=1
    export PYTHONDONTWRITEBYTECODE=1     # 앱 안에는 아무것도 쓰지 않는다
    export GALLERY_CLEANER_BUNDLE="$BUNDLE"
    return 0
  fi
  if [ -z "$PY" ]; then
    PY="$REPO/.venv/bin/python"
    local again="터미널에서 프로그램 폴더로 가서  ./run.sh app  을 한 번 실행한 뒤 다시 열어 주세요. (프로그램 폴더: $REPO)"
    [ -x "$PY" ] || fail "갤러리 정리를 실행할 준비가 되어 있지 않습니다." "$again"
    local want have
    want="$(cksum "$REPO/requirements.txt" 2>/dev/null | cut -d' ' -f1)"
    have="$(cat "$REPO/.venv/.requirements.sha" 2>/dev/null)"
    [ -n "$want" ] && [ "$want" = "$have" ] || fail "프로그램이 바뀌어서 구성 요소를 다시 설치해야 합니다." "$again"
  fi
  return 0
}

# 프로그램을 켜고 준비될 때까지 기다린다. 표준 출력에는 아무것도 쓰지 않는다.
boot() {
  pick_python
  local py="$PY"
  mkdir -p "$DATA" || fail "작업 폴더를 만들 수 없습니다: $DATA"
  if [ -f "$LOG" ]; then   # 기록은 마지막 300줄만 남긴다
    tail -n 300 "$LOG" > "$LOG.tmp" 2>/dev/null && mv "$LOG.tmp" "$LOG"
  fi
  rm -f "$STATE"
  cd "$REPO" || fail "프로그램 폴더로 갈 수 없습니다: $REPO"
  echo "--- $(date '+%Y-%m-%d %H:%M:%S') 시작" >> "$LOG"
  nohup "$py" -m gallery_cleaner --no-browser --state-file "$STATE" >> "$LOG" 2>&1 < /dev/null &
  local child=$!
  local step=0
  while [ "$step" -lt "$WAIT_STEPS" ]; do
    if alive; then
      return 0
    fi
    kill -0 "$child" 2>/dev/null || break
    sleep 0.2
    step=$((step + 1))
  done
  kill "$child" 2>/dev/null
  fail "갤러리 정리를 시작하지 못했습니다." "마지막 기록 ($LOG):" "$(tail -n 6 "$LOG" 2>/dev/null)"
}

start() {
  alive || boot
  open_page
}

serve() {
  local how="running"
  if ! alive; then
    boot
    how="started"
  fi
  local url
  url="$(field url)"
  [ -n "$url" ] || fail "갤러리 정리의 주소를 알 수 없습니다." "앱을 끝냈다가 다시 열어 주세요."
  echo "$url"
  echo "$how"
}

note() {
  mkdir -p "$DATA" 2>/dev/null
  echo "--- $(date '+%Y-%m-%d %H:%M:%S') 앱: $*" >> "$LOG" 2>/dev/null
  return 0
}

stop() {
  local pid
  pid="$(field pid)"
  if alive; then
    # 프로그램은 끝나면서 상태 파일을 먼저 지우므로, 파일이 아니라 프로세스가 사라질 때까지 기다린다
    kill "$pid" 2>/dev/null
    local step=0
    while [ "$step" -lt 40 ] && kill -0 "$pid" 2>/dev/null; do
      sleep 0.2
      step=$((step + 1))
    done
    if kill -0 "$pid" 2>/dev/null; then
      kill -9 "$pid" 2>/dev/null
    fi
  fi
  rm -f "$STATE"
  return 0
}

why() {
  # 프로그램은 제대로 끝날 때 상태 파일을 지운다. 파일이 남아 있는데 꺼져 있으면 예기치 않게 꺼진 것이다.
  [ -f "$STATE" ] || return 0
  alive && return 0
  rm -f "$STATE"
  echo "갤러리 정리가 예기치 않게 꺼졌습니다."
  echo "앱을 다시 열어 보세요. 사진 앱 보관함을 열 때마다 꺼진다면 이 앱에 사진 접근이 허용되지 않은 것일 수 있습니다: 시스템 설정 → 개인정보 보호 및 보안 → 사진 에서 ‘갤러리 정리’를 확인해 주세요."
  if [ -n "$BUNDLE" ]; then
    echo "기록 파일: $LOG"
  else
    echo "터미널에서 ./run.sh 로 실행하면 전처럼 쓸 수 있습니다. 기록 파일: $LOG"
  fi
  local last
  last="$(tail -n 4 "$LOG" 2>/dev/null)"
  if [ -n "$last" ]; then
    echo "마지막 기록:"
    echo "$last"
  fi
  return 0
}

doctor() {
  pick_python
  cd "$REPO" || fail "프로그램 폴더로 갈 수 없습니다: $REPO"
  exec "$PY" -m gallery_cleaner doctor
}

case "${1:-}" in
  why) why ;;
  doctor) doctor ;;
  serve) serve ;;
  note) shift; note "$@" ;;
  start) start ;;
  open) if alive; then open_page; else start; fi ;;
  alive) alive ;;
  stop) stop ;;
  *) fail "쓰는 법: launcher.sh serve | start | open | alive | stop | why | doctor | note 글" ;;
esac
