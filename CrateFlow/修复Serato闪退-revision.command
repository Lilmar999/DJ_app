#!/bin/zsh
cd "$(dirname "$0")"
/usr/bin/python3 -B repair_serato_revision.py
echo
echo "按回车键关闭窗口..."
read
