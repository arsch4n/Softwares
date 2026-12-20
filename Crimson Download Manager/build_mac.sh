#!/bin/bash
# Builds "Crimson Download Manager.app" (universal when the toolchain can build Intel too) and the installer disk image.
#   bash build_mac.sh        -> dist/Crimson Download Manager.app and dist/Crimson-Download-Manager-<version>.dmg
#   bash build_mac.sh app    -> only the .app
# Needs the Xcode command line tools (xcode-select --install). The version comes from Info.plist.
set -euo pipefail
cd "$(dirname "$0")"

NAME="Crimson Download Manager"
VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' Info.plist)"
APP="dist/$NAME.app"
DMG="dist/Crimson-Download-Manager-$VERSION.dmg"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

rm -rf dist && mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

echo "==> Compiling Swift"
swiftc -O -target arm64-apple-macos11.0 mac_app.swift -o "$WORK/cdm_arm64"
# Newer toolchains no longer ship the x86_64 Swift support libraries, so Intel is built only when it links.
if swiftc -O -target x86_64-apple-macos10.15 mac_app.swift -o "$WORK/cdm_x86_64" >/dev/null 2>&1; then
  lipo -create "$WORK/cdm_arm64" "$WORK/cdm_x86_64" -output "$APP/Contents/MacOS/$NAME"
else
  echo "!! x86_64 slice could not be built with this toolchain; the app will be Apple silicon only."
  cp "$WORK/cdm_arm64" "$APP/Contents/MacOS/$NAME"
fi

echo "==> Assembling the app bundle"
cp Info.plist "$APP/Contents/Info.plist"
cp server.py "$APP/Contents/Resources/server.py"
cp -R web "$APP/Contents/Resources/web"
cp -R extension "$APP/Contents/Resources/extension"
if [ -f cacert.pem ]; then
  cp cacert.pem "$APP/Contents/Resources/cacert.pem"
elif curl -fsSL https://curl.se/ca/cacert.pem -o "$APP/Contents/Resources/cacert.pem"; then
  :
else
  cp /etc/ssl/cert.pem "$APP/Contents/Resources/cacert.pem"
fi

echo "==> Making AppIcon.icns"
ICONSET="$WORK/AppIcon.iconset"; mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s web/app_icon.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) web/app_icon.png --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"

echo "==> Signing (ad-hoc)"
codesign --force --deep --sign - "$APP"
echo "Built: $APP"

[ "${1:-}" = "app" ] && exit 0

echo "==> Building the installer disk image"
hdiutil detach "/Volumes/$NAME" >/dev/null 2>&1 || true     # a leftover mounted copy would block the build

# One multi-resolution TIFF so the background is sharp on Retina and standard displays.
sips -s format tiff installer/background.png    --out "$WORK/bg.tiff"    >/dev/null
sips -s format tiff installer/background@2x.png --out "$WORK/bg@2x.tiff" >/dev/null
tiffutil -cathidpicheck "$WORK/bg.tiff" "$WORK/bg@2x.tiff" -out "$WORK/background.tiff" >/dev/null

STAGE="$WORK/stage"; mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"

if bash tools/create-dmg/create-dmg \
    --volname "$NAME" \
    --volicon "$APP/Contents/Resources/AppIcon.icns" \
    --background "$WORK/background.tiff" \
    --window-pos 200 120 --window-size 600 400 \
    --icon-size 128 --text-size 13 \
    --icon "$NAME.app" 170 185 \
    --hide-extension "$NAME.app" \
    --app-drop-link 430 185 \
    "$DMG" "$STAGE"; then
  echo "Built: $DMG"
else
  echo "!! The styled installer could not be made (macOS may have asked for permission to control Finder)."
  echo "!! Making a plain disk image instead; allow Terminal to control Finder and run the build again for the styled one."
  ln -s /Applications "$STAGE/Applications"
  rm -f "$DMG"
  hdiutil create -volname "$NAME" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
  echo "Built (plain): $DMG"
fi
echo
echo "Done. Open $DMG and drag the app onto Applications."
