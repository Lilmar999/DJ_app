from __future__ import annotations

import sys
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import serato_sync  # noqa: E402


def main() -> None:
    result = serato_sync.organize_crates_by_language_bpm()
    if result == "organize_serato_running":
        print("\u8bf7\u5148\u5b8c\u5168\u9000\u51fa Serato\uff0c\u518d\u6267\u884c Crate \u5f52\u7c7b\u3002")
        raise SystemExit(2)
    if result == "nothing_to_organize":
        print("\u5f53\u524d\u6ca1\u6709\u5f85\u5f52\u7c7b\u7684\u65b0\u5bfc\u5165\u6b4c\u66f2\u3002")
        return
    if result == "organize_missing_target":
        print("\u672a\u627e\u5230 hiphopEN \u6216 hiphop\u4e2d\u6587\u7684 BPM \u5b50 Crate\u3002")
        raise SystemExit(2)
    if result == "organize_locked":
        print("Serato \u6570\u636e\u5e93\u6b63\u5fd9\uff0c\u8bf7\u7a0d\u540e\u91cd\u8bd5\u3002")
        raise SystemExit(2)
    if result == "organize_failed":
        print("Crate \u5f52\u7c7b\u5931\u8d25\u3002")
        raise SystemExit(2)
    if result.startswith("organized_"):
        parts = result.split("_")
        print(
            f"\u5f52\u7c7b\u5b8c\u6210\uff1a"
            f"\u65b0\u589e {parts[1]} \u9996\uff0c"
            f"\u5df2\u5b58\u5728 {parts[3]} \u9996\uff0c"
            f"\u8df3\u8fc7 {parts[5]} \u9996\u3002"
        )
        return
    print(f"未知结果：{result}")
    raise SystemExit(2)


if __name__ == "__main__":
    main()
