#!/bin/zsh
# 一键更新 CrateFlow：停止旧版 → 按 VERSION 重新构建 → 更新桌面快捷方式 → 重新启动。
# 用法：在 Finder 中双击本文件。
set -u
cd "$(dirname "$0")"
ROOT="$PWD"
APP_VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"

finish() {
    echo
    echo "按回车键关闭窗口..."
    read
}

if [[ -z "$APP_VERSION" ]]; then
    echo "VERSION 为空，无法构建。"
    finish
    exit 1
fi

echo "即将构建 CrateFlow V${APP_VERSION} ..."

# 先停掉正在运行的旧版，避免占用 bin/serato_background_analyzer 等文件。
pkill -x DJ_LilmarAudioV2 2>/dev/null || true
sleep 1

if ! ./build_v2_app.sh; then
    echo
    echo "构建失败：请把上面的报错信息发给 Claude。"
    finish
    exit 1
fi

APP="$ROOT/dist/CrateFlow V${APP_VERSION}.app"
if [[ ! -d "$APP" ]]; then
    echo "构建完成，但找不到：$APP"
    finish
    exit 1
fi

# 更新桌面快捷方式：移除旧的 CrateFlow V*.app，指向新版本。
for old in "$HOME/Desktop"/CrateFlow\ V*.app; do
    if [[ -e "$old" || -L "$old" ]]; then
        rm -rf "$old"
    fi
done
ln -sfn "$APP" "$HOME/Desktop/CrateFlow V${APP_VERSION}.app"

open "$HOME/Desktop/CrateFlow V${APP_VERSION}.app"

echo
echo "已更新到 CrateFlow V${APP_VERSION} 并重新启动。"
finish
