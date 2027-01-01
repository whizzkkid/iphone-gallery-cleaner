# 맥 앱의 뼈대를 만드는 부분. install.sh(./run.sh app)와 build_standalone.sh 가 함께 쓴다.
# 불러오기 전에 HERE(이 폴더)를 정해 둔다.

NAME="갤러리 정리"
BUNDLE_ID="io.github.whizzkkid.gallery-cleaner"
MARK="gallery-cleaner-launcher"      # 우리가 만든 앱인지 알아보는 표시 (Contents/Resources/launch 안에 적는다)

# 앱 뼈대: 창을 띄우는 앱 스크립트, 아이콘, 이름, 접근 허용을 물을 때 보여 줄 설명.
#   make_applet 만들_앱 버전
# 앱 스크립트를 앱으로 만들지 못하면 1로 끝난다(오류 글은 osacompile 이 표준 오류로 낸다).
make_applet() {
  local new="$1" version="$2"
  osacompile -s -o "$new" "$HERE/applet.applescript" || return 1

  if [ -f "$HERE/icon.icns" ]; then
    cp "$HERE/icon.icns" "$new/Contents/Resources/applet.icns"
    rm -f "$new/Contents/Resources/Assets.car"
    plutil -remove CFBundleIconName "$new/Contents/Info.plist" >/dev/null 2>&1 || true
  fi

  local plist="$new/Contents/Info.plist"
  plutil -replace CFBundleIdentifier -string "$BUNDLE_ID" "$plist"
  plutil -replace CFBundleName -string "$NAME" "$plist"
  plutil -replace CFBundleDisplayName -string "$NAME" "$plist"
  plutil -replace CFBundleShortVersionString -string "${version:-0}" "$plist"
  plutil -replace NSPhotoLibraryUsageDescription -string "사진 앱 보관함의 사진을 살펴보고, 내가 고른 사진을 삭제하거나 앨범에 담기 위해 필요합니다. 사진은 이 맥 밖으로 나가지 않습니다." "$plist"
  plutil -replace NSPhotoLibraryAddUsageDescription -string "분류한 사진을 사진 앱의 앨범에 담기 위해 필요합니다." "$plist"
  plutil -replace NSAppleEventsUsageDescription -string "사진 앱이나 Finder에서 해당 사진을 보여 주기 위해 필요합니다." "$plist"
  # 앱의 창은 이 맥 안에서 도는 프로그램(http://127.0.0.1)의 화면을 보여 준다
  plutil -replace NSAppTransportSecurity -json '{"NSAllowsLocalNetworking":true}' "$plist" >/dev/null 2>&1 || true
  return 0
}

# 내용을 바꾼 앱에 이 맥에서 쓰는 서명(ad-hoc)을 다시 한다. 실패하면 이유를 둘째 인자의 파일에 남기고 1로 끝난다.
#   sign_app 앱 오류_글을_남길_파일
sign_app() {
  codesign --force --sign - "$1" >/dev/null 2>"$2"
}
