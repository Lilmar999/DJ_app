#!/bin/zsh
cd "$(dirname "$0")"
echo "只处理 hiphopEN / hiphop中文 下的 BPM 子 crate"
/usr/bin/python3 -B dedupe_hiphop_crates.py
echo
echo "按回车键关闭窗口..."
read
