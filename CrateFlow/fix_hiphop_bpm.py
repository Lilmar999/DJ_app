from __future__ import annotations

import sys
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import serato_sync  # noqa: E402


def main() -> None:
    result = serato_sync.double_low_bpm_in_crate_trees(
        ["hiphopEN", "hiphop中文"]
    )
    if result == "bpm_fix_serato_running":
        print("\u8bf7\u5148\u5b8c\u5168\u9000\u51fa Serato\uff0c\u518d\u6267\u884c\u4fee\u590d\u3002")
        raise SystemExit(2)
    if result == "nothing_to_fix":
        print("hiphopEN \u548c hiphop\u4e2d\u6587\u4e0b\u6ca1\u6709\u9700\u8981\u4fee\u590d\u7684 BPM\u3002")
        return
    if result.startswith("bpm_fixed_"):
        count = int(result.rsplit("_", 1)[1])
        print(
            f"\u4fee\u590d\u5b8c\u6210\uff1a{count} \u9996\u6b4c\u66f2\u7684 MP3 \u5185\u5d4c\u6807\u7b7e"
            "\u548c\u4e24\u4e2a\u6570\u636e\u5e93 BPM \u5df2\u540c\u6b65\u3002"
        )
        return
    if result == "bpm_fix_file_failed":
        print("MP3 \u6807\u7b7e\u4fee\u590d\u5931\u8d25\u3002")
        raise SystemExit(2)
    if result == "bpm_fix_locked":
        print("Serato \u6570\u636e\u5e93\u6b63\u5fd9\uff0c\u8bf7\u7a0d\u540e\u91cd\u8bd5\u3002")
        raise SystemExit(2)
    print("BPM \u4fee\u590d\u5931\u8d25\u3002")
    raise SystemExit(2)


if __name__ == "__main__":
    main()
