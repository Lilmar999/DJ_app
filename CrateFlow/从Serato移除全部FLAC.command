#!/bin/zsh
cd "$(dirname "$0")"
/usr/bin/python3 -B remove_all_flac_from_serato.py
echo
echo "按回车键关闭窗口..."
read
