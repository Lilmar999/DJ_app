#!/bin/zsh
cd "$(dirname "$0")"
/usr/bin/python3 -B restore_serato_backup.py
echo
echo "按回车键关闭窗口..."
read
