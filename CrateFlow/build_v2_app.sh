#!/bin/zsh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
APP_VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
if [[ -z "$APP_VERSION" ]]; then
    echo "VERSION is empty" >&2
    exit 1
fi
APP_NAME="CrateFlow V${APP_VERSION}.app"
OUTPUT_ROOT="${CRATEFLOW_OUTPUT_ROOT:-$ROOT/dist}"
APP="$OUTPUT_ROOT/$APP_NAME"
CONTENTS="$APP/Contents"
MACOS="$CONTENTS/MacOS"
RESOURCES="$CONTENTS/Resources"
export CLANG_MODULE_CACHE_PATH="/tmp/ncm-auto-clang-module-cache"
mkdir -p "$CLANG_MODULE_CACHE_PATH"

rm -rf "$APP"
mkdir -p "$MACOS" "$RESOURCES"

clang -arch arm64 -fobjc-arc -fmodules -mmacosx-version-min=13.0 \
    -framework Cocoa \
    -framework ApplicationServices \
    -framework CoreGraphics \
    -framework Vision \
    -framework ImageIO \
    -framework UniformTypeIdentifiers \
    -framework WebKit \
    -framework DiskArbitration \
    -DNCM_APP_VERSION=\"${APP_VERSION}\" \
    -DCRATEFLOW_RELEASE_BUILD=${CRATEFLOW_RELEASE_BUILD:-0} \
    -o "$MACOS/DJ_LilmarAudioV2" \
    "$ROOT/SeratoUIAutomation.m" \
    "$ROOT/DJ_LilmarAudioV2.m"

cp "$ROOT/V2-Info.plist" "$CONTENTS/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName CrateFlow V${APP_VERSION}" "$CONTENTS/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleName CrateFlow V${APP_VERSION}" "$CONTENTS/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString ${APP_VERSION}" "$CONTENTS/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion ${APP_VERSION}" "$CONTENTS/Info.plist"
cp "$ROOT/AppIcon.icns" "$RESOURCES/AppIcon.icns"
cp "$ROOT/AppIcon.png" "$RESOURCES/CrateFlowHead.png"
printf 'APPL????' > "$CONTENTS/PkgInfo"

mkdir -p "$ROOT/bin"
clang -arch arm64 -fobjc-arc -fmodules -mmacosx-version-min=13.0 \
    -framework Cocoa \
    -framework ApplicationServices \
    -framework CoreGraphics \
    -framework Vision \
    -framework ImageIO \
    -framework UniformTypeIdentifiers \
    -lsqlite3 \
    -o "$ROOT/bin/serato_background_analyzer" \
    "$ROOT/SeratoUIAutomation.m" \
    "$ROOT/serato_background_analyzer.m"

codesign --force --deep --sign - \
    --requirements '=designated => identifier "com.a1234.music-auto.v2"' \
    "$APP"
echo "$APP"
