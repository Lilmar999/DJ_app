from __future__ import annotations

import sys
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import serato_sync  # noqa: E402


def main() -> None:
    print("hiphop 70-100 BPM 迁移脚本 v4")
    move_result = serato_sync.move_low_bpm_from_70100_crates()
    if move_result == "move_serato_running":
        print("\u8bf7\u5148\u5b8c\u5168\u9000\u51fa Serato\uff0c\u518d\u6267\u884c\u8fc1\u79fb\u3002")
        raise SystemExit(2)
    if move_result == "nothing_to_move":
        print("\u5f53\u524d 70-100 \u5b50 crate \u4e2d\u6ca1\u6709\u9700\u8981\u7ffb\u500d\u5e76\u8fc1\u79fb\u7684\u6b4c\u66f2\u3002")
    elif move_result == "move_missing_target":
        print("\u672a\u627e\u5230\u76ee\u6807 BPM \u5b50 crate\u3002")
        raise SystemExit(2)
    elif move_result == "move_file_failed":
        print("MP3 \u6807\u7b7e\u4fee\u590d\u5931\u8d25\u3002")
        raise SystemExit(2)
    elif move_result == "move_locked":
        print("Serato \u6570\u636e\u5e93\u6b63\u5fd9\uff0c\u8bf7\u7a0d\u540e\u91cd\u8bd5\u3002")
        raise SystemExit(2)
    elif move_result == "move_failed":
        print("\u8fc1\u79fb\u5931\u8d25\u3002")
        raise SystemExit(2)
    elif move_result.startswith("moved_"):
        count = int(move_result.rsplit("_", 1)[1])
        print(f"\u5df2\u7ffb\u500d\u5e76\u8fc1\u79fb {count} \u9996\u6b4c\u66f2\u3002")
    else:
        print(f"\u8fc1\u79fb\u8fd4\u56de\uff1a{move_result}")

    fix_result = serato_sync.double_low_bpm_in_crate_trees(
        ["hiphopEN", "hiphop中文"]
    )
    if fix_result.startswith("bpm_fixed_"):
        count = int(fix_result.rsplit("_", 1)[1])
        print(f"\u989d\u5916\u4fee\u6b63 {count} \u9996\u6b4c\u66f2\u7684\u5185\u5d4c BPM \u6807\u7b7e\u3002")
    elif fix_result == "nothing_to_fix":
        print("\u4e24\u4e2a\u5927 crate \u5185\u6ca1\u6709\u5176\u4ed6\u9700\u4fee\u6b63\u7684 BPM\u3002")
    else:
        print(f"BPM \u8865\u5145\u4fee\u6b63\u8fd4\u56de\uff1a{fix_result}")


if __name__ == "__main__":
    main()
