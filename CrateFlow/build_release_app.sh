#!/bin/zsh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
APP_VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
APP_NAME="CrateFlow V${APP_VERSION}.app"
RELEASE_ROOT="$ROOT/dist/release/CrateFlow-${APP_VERSION}-arm64"
APP="$RELEASE_ROOT/$APP_NAME"
RES_APP="$APP/Contents/Resources/app"
PY_DEST="$RES_APP/python"
MODEL_SOURCE="$ROOT/.cache"
VENV_SOURCE="${CRATEFLOW_SITE_PACKAGES_DIR:-$ROOT/.venv-analysis/lib/python3.9/site-packages}"

CRATEFLOW_OUTPUT_ROOT="$RELEASE_ROOT" CRATEFLOW_RELEASE_BUILD=1 "$ROOT/build_v2_app.sh"

rm -rf "$RES_APP"
mkdir -p "$RES_APP/bin" "$RES_APP/models" "$RES_APP/docs"

for file in "$ROOT"/*.py; do
    cp "$file" "$RES_APP/"
done
cp "$ROOT/VERSION" "$RES_APP/VERSION"
cp "$ROOT/bin/serato_background_analyzer" "$RES_APP/bin/"
chmod +x "$RES_APP/bin/serato_background_analyzer"

if [[ -d "$MODEL_SOURCE/models/sota_music_tagging" ]]; then
    ditto "$MODEL_SOURCE/models/sota_music_tagging" \
        "$RES_APP/models/sota_music_tagging"
fi
if [[ -d "$MODEL_SOURCE/models/essentia" ]]; then
    ditto "$MODEL_SOURCE/models/essentia" \
        "$RES_APP/models/essentia"
fi
if [[ -d "$MODEL_SOURCE/torch" ]]; then
    ditto "$MODEL_SOURCE/torch" "$RES_APP/models/torch"
fi

if [[ -n "${CRATEFLOW_PYTHON_RUNTIME_DIR:-}" ]]; then
    ditto "$CRATEFLOW_PYTHON_RUNTIME_DIR" "$PY_DEST"
else
    FRAMEWORK="/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9"
    if [[ ! -d "$FRAMEWORK" ]]; then
        echo "Python 3.9 framework not found. Set CRATEFLOW_PYTHON_RUNTIME_DIR." >&2
        exit 1
    fi
    ditto "$FRAMEWORK" "$PY_DEST"
    ln -sf python3.9 "$PY_DEST/bin/python3"
fi

if [[ ! -d "$VENV_SOURCE" ]]; then
    echo "Missing analysis environment: $VENV_SOURCE" >&2
    exit 1
fi
mkdir -p "$PY_DEST/lib/python3.9/site-packages"
rsync -a --delete \
    --exclude 'transformers' \
    --exclude 'transformers-*' \
    --exclude 'tokenizers' \
    --exclude 'tokenizers-*' \
    --exclude 'pip' \
    --exclude 'pip-*' \
    --exclude 'setuptools' \
    --exclude 'setuptools-*' \
    --exclude 'wheel' \
    --exclude 'wheel-*' \
    --exclude 'pkg_resources' \
    --exclude '/bin' \
    --exclude '__pycache__' \
    --exclude '*.pyc' \
    "$VENV_SOURCE/" "$PY_DEST/lib/python3.9/site-packages/"

for doc in README.md PRIVACY.md THIRD_PARTY_NOTICES.md LICENSE; do
    if [[ -f "$ROOT/$doc" ]]; then
        cp "$ROOT/$doc" "$RES_APP/docs/"
    fi
done

PYTHON_ENV=(
    "CRATEFLOW_APP_ROOT=$RES_APP"
    "CRATEFLOW_DATA_DIR=$ROOT/.release-smoke-data"
    "CRATEFLOW_CONFIG_FILE=$ROOT/.release-smoke-config.json"
    "PYTHONNOUSERSITE=1"
    "PYTHONPATH=$RES_APP"
)
env "${PYTHON_ENV[@]}" "$PY_DEST/bin/python3" -c \
    'import config, energy, numpy, scipy, librosa, soundfile, sqlite3, torch, torchaudio, beat_this; assert energy.essentia_available(); print("CrateFlow runtime OK", config.APP_VERSION, torch.__version__, "essentia+models")'

CODESIGN_IDENTITY="${CRATEFLOW_CODESIGN_IDENTITY:--}"
if [[ "$CODESIGN_IDENTITY" == "-" ]]; then
    codesign --force --deep --sign - \
        --requirements '=designated => identifier "com.a1234.music-auto.v2"' \
        "$APP"
else
    codesign --force --deep --options runtime --timestamp \
        --entitlements "$ROOT/CrateFlow.entitlements" \
        --sign "$CODESIGN_IDENTITY" \
        "$APP"
fi
codesign --verify --deep --strict --verbose=2 "$APP"

if [[ "$CODESIGN_IDENTITY" == "-" ]]; then
    echo "Built unsigned/ad-hoc preview: $APP"
    echo "Set CRATEFLOW_CODESIGN_IDENTITY to a Developer ID Application identity for trusted downloads."
else
    echo "Built Developer ID signed app: $APP"
    if [[ -n "${CRATEFLOW_NOTARY_PROFILE:-}" ]]; then
        NOTARY_ZIP="$ROOT/dist/CrateFlow-${APP_VERSION}-arm64-notarize.zip"
        ditto -c -k --keepParent "$APP" "$NOTARY_ZIP"
        xcrun notarytool submit "$NOTARY_ZIP" \
            --keychain-profile "$CRATEFLOW_NOTARY_PROFILE" \
            --wait
        xcrun stapler staple "$APP"
        xcrun stapler validate "$APP"
    else
        echo "Set CRATEFLOW_NOTARY_PROFILE to submit this build to Apple notarization."
    fi
fi

STAGE="$(mktemp -d /private/tmp/crateflow-dmg.XXXXXX)"
trap 'rm -rf "$STAGE"' EXIT
ditto "$APP" "$STAGE/CrateFlow.app"
ln -s /Applications "$STAGE/Applications"
DMG="$ROOT/dist/CrateFlow-${APP_VERSION}-arm64.dmg"
hdiutil create \
    -volname "CrateFlow ${APP_VERSION}" \
    -srcfolder "$STAGE" \
    -ov \
    -format UDZO \
    "$DMG" >/dev/null

echo "$DMG"
