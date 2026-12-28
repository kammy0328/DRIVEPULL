#!/bin/bash
# dist/Drivepull.app → dist/<이름>.dmg (앱, 응용 프로그램 폴더 바로가기, 처음 여는 방법)
set -euo pipefail
name="$1"
stage=$(mktemp -d)
ditto dist/Drivepull.app "$stage/Drivepull.app"
ln -s /Applications "$stage/Applications"
cp installer/mac_readme.txt "$stage/처음 열기.txt"
for i in 1 2 3 4 5; do          # 가끔 "Resource busy" 로 실패함
  rm -f "dist/$name"
  if hdiutil create -volname Drivepull -srcfolder "$stage" -fs HFS+ -format UDZO -imagekey zlib-level=9 -ov "dist/$name"; then
    hdiutil verify -quiet "dist/$name"
    ls -l "dist/$name"
    exit 0
  fi
  sleep $((i * 3))
done
exit 1
