from __future__ import annotations

import sys
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import serato_sync  # noqa: E402


def main() -> None:
    result = serato_sync.double_low_bpm_in_new_crate()
    if result == "bpm_fix_serato_running":
        print("\u8bf7\u5148\u5b8c\u5168\u9000\u51fa Serato\uff0c\u518d\u6267\u884c BPM \u6574\u7406\u3002")
        raise SystemExit(2)
    if result == "nothing_to_fix":
        print("\u5f53\u524d\u6ca1\u6709\u5f85\u6574\u7406 BPM \u7684\u65b0\u5bfc\u5165\u6b4c\u66f2\u3002")
        return
    if result.startswith("bpm_fixed_"):
        count = int(result.rsplit("_", 1)[1])
        if count == 0:
            print("\u65b0\u5bfc\u5165\u6b4c\u66f2\u7684 BPM \u5df2\u7ecf\u6b63\u786e\uff0c\u65e0\u9700\u7ffb\u500d\u3002")
            return
        print(f"\u5df2\u6574\u7406 {count} \u9996\u6b4c\u66f2\uff0cMP3 \u5185\u5d4c\u6807\u7b7e\u548c\u4e24\u4e2a\u6570\u636e\u5e93\u7684 BPM \u5df2\u540c\u6b65\u7ffb\u500d\u3002")
        return
    if result == "bpm_fix_file_failed":
        print("BPM \u6807\u7b7e\u5199\u5165\u5931\u8d25\uff0c\u8bf7\u68c0\u67e5 MP3 \u6587\u4ef6\u72b6\u6001\u3002")
        raise SystemExit(2)
        return
    if result == "bpm_fix_locked":
        print("Serato \u6570\u636e\u5e93\u6b63\u5fd9\uff0c\u8bf7\u7a0d\u540e\u91cd\u8bd5\u3002")
        raise SystemExit(2)
    print("BPM \u6574\u7406\u5931\u8d25\uff0c\u8bf7\u68c0\u67e5 Serato \u6570\u636e\u5e93\u72b6\u6001\u3002")
    raise SystemExit(2)


if __name__ == "__main__":
    main()
