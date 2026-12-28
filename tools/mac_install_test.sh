#!/bin/bash
# 맥: dmg 에서 설치 → 실행 → 중복 실행 → 종료(⌘Q 와 같은 신호) → 앱 안에서 업데이트 → 업데이트 실패 때 되돌리기
# 사용법: tools/mac_install_test.sh dist/DRIVEPULL_Mac_AppleSilicon.dmg
set -uo pipefail
dmg="$1"
app="/Applications/Drivepull.app"
bin="$app/Contents/MacOS/Drivepull"
data="$HOME/Library/Application Support/DRIVEPULL"
log="$data/drivepull.log"
need() { if [ "$1" = "0" ]; then echo "MAC_OK $2"; else echo "MAC_FAIL $2"; [ -f "$log" ] && tail -30 "$log"; exit 1; fi; }
running() { pgrep -f "^$bin" | wc -l | tr -d ' '; }
wait_running() { for _ in $(seq 40); do [ "$(running)" = "$1" ] && return 0; sleep 0.5; done; return 1; }
started() { [ -f "$log" ] && grep -c "시작: Drivepull" "$log" || echo 0; }

rm -rf "$app" "$data"
mnt=$(mktemp -d)
hdiutil attach "$dmg" -nobrowse -readonly -mountpoint "$mnt" >/dev/null
need $? "dmg opens"
[ -L "$mnt/Applications" ] && [ -f "$mnt/처음 열기.txt" ]; need $? "dmg has Applications link and first-run note"
ditto "$mnt/Drivepull.app" "$app"; need $? "copied to Applications"
hdiutil detach "$mnt" -quiet
codesign --verify --deep --strict "$app"; need $? "signature valid (ad-hoc)"
file "$bin"
plutil -p "$app/Contents/Info.plist" | grep -E "ShortVersion|MinimumSystem|BundleIdentifier"

"$bin" --selftest-player tests/data/prores4444_moov_end.mov; r=$?
cat tests/data/prores4444_moov_end.mov.selftest.txt; need $r "installed app plays ProRes"
"$bin" --selftest-unzip /tmp/unzip_selftest; r=$?
cat /tmp/unzip_selftest/selftest.txt; need $r "installed app unpacks zip"
"$bin" --selftest-ui /tmp/ui_selftest; r=$?
cat /tmp/ui_selftest/selftest.txt; need $r "installed app has its font and draws the window"
"$bin" --selftest-mac; need $? "mac system functions work"

open "$app"; wait_running 1; need $? "app starts"
sleep 6
[ "$(running)" = "1" ] && grep -q "맥 앱" "$log"; need $? "keeps running, log written"
screencapture -x /tmp/mac_screen.png 2>/dev/null
open -n "$app"; sleep 6
[ "$(running)" = "1" ]; need $? "second copy exits"
ls -l "$data"
began=$(date +%s)
osascript -e 'with timeout of 15 seconds' -e 'tell application "Drivepull" to quit' -e 'end timeout' 2>&1 || echo "(osascript 가 막힘)"
wait_running 0; need $? "quits when asked by the system"
grep -q "종료" "$log"; need $? "quit saved its state ($(( $(date +%s) - began ))s)"

# 앱 안에서 업데이트
echo old > "$app/Contents/Resources/old_marker"
n=$(started)
"$bin" --selftest-update "$dmg"; need $? "update applied"
wait_running 1; need $? "app restarted after update"
[ ! -e "$app/Contents/Resources/old_marker" ]; need $? "app replaced"
sleep 5
[ "$(running)" = "1" ] && [ "$(started)" -gt "$n" ]; need $? "updated app keeps running"
[ ! -e "$app.old" ] && [ ! -e "$app.new" ]; need $? "old copy cleaned"
[ -z "$(xattr -p com.apple.quarantine "$app" 2>/dev/null)" ]; need $? "no quarantine flag after update"
pkill -f "^$bin"; wait_running 0

# 상한 업데이트 파일: 지금 앱을 그대로 두고 다시 켜야 함
head -c 3000000 "$dmg" > /tmp/broken.dmg
echo keep > "$app/Contents/Resources/keep_marker"
"$bin" --selftest-update /tmp/broken.dmg; [ $? -ne 0 ]; need $? "broken update refused"
wait_running 1; need $? "current app restarted after a failed update"
[ -e "$app/Contents/Resources/keep_marker" ] && [ ! -e "$app.new" ]; need $? "current app untouched"
pkill -f "^$bin"; wait_running 0
hdiutil info | grep -c "$HOME.*drivepull_" ; hdiutil info | grep image-path || true
du -sh "$app"
exit 0
