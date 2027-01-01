#!/bin/bash
# 더블클릭으로 실행하는 맥 앱 ‘갤러리 정리.app’을 만든다.   쓰는 법:  ./run.sh app  [넣을 폴더]
#
# 만들어지는 앱은 작은 실행기다. 프로그램 본체는 지금 이 폴더에 그대로 있고,
# 앱은 이 폴더의 프로그램을 켜고 자기 창에 화면을 보여 주고, 끝낼 때 함께 끈다.
# 그래서 이 폴더를 옮기거나 지우면 앱을 다시 만들어야 한다.
set -e

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
HERE="$REPO/tools/macapp"
NAME="갤러리 정리"
BUNDLE_ID="io.github.whizzkkid.gallery-cleaner"
MARK="gallery-cleaner-launcher"      # 우리가 만든 앱인지 알아보는 표시

if [ "$(uname -s)" != "Darwin" ]; then
  echo "맥 앱은 macOS에서만 만들 수 있습니다. 이 컴퓨터에서는 ./run.sh 로 실행하세요."
  exit 1
fi
for tool in osacompile plutil codesign; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "macOS에 들어 있어야 할 도구($tool)를 찾을 수 없어 앱을 만들 수 없습니다."
    exit 1
  fi
done

# 넣을 곳: 직접 주지 않으면 ‘응용 프로그램’, 쓸 수 없으면 내 계정의 ‘응용 프로그램’
DEST="${1:-}"
if [ -z "$DEST" ]; then
  if [ -d /Applications ] && [ -w /Applications ]; then
    DEST="/Applications"
  else
    DEST="$HOME/Applications"
  fi
fi
mkdir -p "$DEST"
DEST="$(cd "$DEST" && pwd)"
APP="$DEST/$NAME.app"

if [ -e "$APP" ]; then
  if ! grep -q "$MARK" "$APP/Contents/Resources/launch" 2>/dev/null; then
    echo "같은 이름의 다른 앱이 이미 있어서 덮어쓰지 않았습니다: $APP"
    echo "그 앱의 이름을 바꾸거나, 넣을 폴더를 따로 적어 주세요. 예: ./run.sh app ~/Desktop"
    exit 1
  fi
  running() { ps ax -o command= | grep -F -- "$APP/Contents/MacOS/" | grep -v grep >/dev/null; }
  if running; then
    echo "실행 중인 갤러리 정리를 끝내는 중입니다…"
    /bin/bash "$HERE/launcher.sh" stop || true
    step=0
    while [ "$step" -lt "${GC_QUIT_WAIT:-15}" ] && running; do
      sleep 1
      step=$((step + 1))
    done
    if running; then
      echo "갤러리 정리 앱이 아직 실행 중입니다. Dock의 아이콘을 오른쪽 클릭 → 종료한 뒤 다시 실행해 주세요."
      exit 1
    fi
  fi
fi

VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$REPO/gallery_cleaner/__init__.py")"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
NEW="$WORK/$NAME.app"

echo "앱을 만드는 중입니다…"
if ! osacompile -s -o "$NEW" "$HERE/applet.applescript"; then
  echo "앱을 만들지 못했습니다. 위에 나온 오류 글을 알려 주시면 원인을 찾는 데 도움이 됩니다."
  exit 1
fi

# 앱 → 이 폴더의 실행기. 폴더 이름에 작은따옴표가 있어도 깨지지 않게 적는다.
QUOTED="'$(printf '%s' "$REPO" | sed "s/'/'\\\\''/g")'"
cat > "$NEW/Contents/Resources/launch" <<STUB
#!/bin/sh
# $MARK: 갤러리 정리.app 이 프로그램 폴더의 실행기를 부른다. (./run.sh app 이 만든 파일)
REPO=$QUOTED
if [ ! -f "\$REPO/tools/macapp/launcher.sh" ]; then
  echo "갤러리 정리 프로그램 폴더를 찾을 수 없습니다." >&2
  echo "폴더를 옮겼거나 지웠다면, 터미널에서 새 프로그램 폴더로 가서  ./run.sh app  을 다시 실행해 주세요." >&2
  echo "그대로 있다면 이 앱이 그 폴더를 읽도록 허용되지 않은 것입니다: 시스템 설정 → 개인정보 보호 및 보안 → 파일 및 폴더 에서 ‘갤러리 정리’를 허용해 주세요." >&2
  echo "(프로그램 폴더: \$REPO)" >&2
  exit 1
fi
exec /bin/bash "\$REPO/tools/macapp/launcher.sh" "\$@"
STUB
chmod 755 "$NEW/Contents/Resources/launch"

# 아이콘
if [ -f "$HERE/icon.icns" ]; then
  cp "$HERE/icon.icns" "$NEW/Contents/Resources/applet.icns"
  rm -f "$NEW/Contents/Resources/Assets.car"
  plutil -remove CFBundleIconName "$NEW/Contents/Info.plist" >/dev/null 2>&1 || true
fi

# 이름과, 접근 허용을 물을 때 보여 줄 설명
PLIST="$NEW/Contents/Info.plist"
setkey() { plutil -replace "$1" -string "$2" "$PLIST"; }
setkey CFBundleIdentifier "$BUNDLE_ID"
setkey CFBundleName "$NAME"
setkey CFBundleDisplayName "$NAME"
setkey CFBundleShortVersionString "${VERSION:-0}"
setkey NSPhotoLibraryUsageDescription "사진 앱 보관함의 사진을 살펴보고, 내가 고른 사진을 삭제하거나 앨범에 담기 위해 필요합니다. 사진은 이 맥 밖으로 나가지 않습니다."
setkey NSPhotoLibraryAddUsageDescription "분류한 사진을 사진 앱의 앨범에 담기 위해 필요합니다."
setkey NSAppleEventsUsageDescription "사진 앱이나 Finder에서 해당 사진을 보여 주기 위해 필요합니다."
# 앱의 창은 이 맥 안에서 도는 프로그램(http://127.0.0.1)의 화면을 보여 준다
plutil -replace NSAppTransportSecurity -json '{"NSAllowsLocalNetworking":true}' "$PLIST" >/dev/null 2>&1 || true

# 내용을 바꿨으므로 이 맥에서 쓰는 서명(ad-hoc)을 다시 한다
if ! codesign --force --sign - "$NEW" >/dev/null 2>"$WORK/codesign.err"; then
  echo "(참고) 앱에 서명하지 못했습니다. 그대로 열리는 경우가 많지만, 안 열리면 아래 글을 알려 주세요."
  sed 's/^/    /' "$WORK/codesign.err"
fi

if [ -e "$APP" ]; then
  # 위에서 우리가 만든 앱인 것을 확인했다
  if ! rm -rf "$APP" 2>/dev/null || [ -e "$APP" ]; then
    echo "전에 만든 앱을 바꾸지 못했습니다: $APP"
    echo "Finder에서 그 앱을 휴지통에 넣은 뒤 ./run.sh app 을 다시 실행해 주세요."
    exit 1
  fi
fi
if ! mv "$NEW" "$APP"; then
  echo "앱을 넣지 못했습니다: $DEST"
  echo "넣을 폴더를 따로 적어 다시 실행해 보세요. 예: ./run.sh app ~/Desktop"
  exit 1
fi
touch "$APP"

echo ""
echo "만들었습니다: $APP"
echo "  - Finder에서 ‘$NAME’을 더블클릭하면 몇 초 뒤 앱 창이 열립니다. Dock에 끌어다 두면 편합니다."
echo "  - 처음 열 때 폴더나 사진에 접근해도 되는지 묻는 창이 나오면 ‘허용’을 눌러 주세요. (터미널에 허용했던 것과는 따로 묻습니다.)"
echo "  - 창을 닫아도 앱은 켜져 있습니다. Dock의 아이콘을 누르면 창이 다시 나옵니다. 끝낼 때는 ⌘Q, 또는 Dock의 아이콘을 오른쪽 클릭 → 종료."
echo "  - 앱 창 대신 브라우저가 열린다면 창을 만들지 못한 것입니다. 기록 파일 마지막의 ‘앱: window: …’ 줄을 알려 주세요."
echo "  - 이 프로그램 폴더를 옮기면 새 위치에서 ./run.sh app 을 다시 실행해 주세요."
echo "  - 안 열리면: 기록 파일 ~/.gallery-cleaner/app.log 의 마지막 부분을 알려 주세요. ./run.sh 로는 전처럼 쓸 수 있습니다."
if [ -z "${GC_NO_REVEAL:-}" ]; then
  open -R "$APP" >/dev/null 2>&1 || true
fi
