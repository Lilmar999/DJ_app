from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import serato_sync  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Add all local tracks by an artist to one Serato Crate."
    )
    parser.add_argument("--artist", required=True)
    parser.add_argument("--crate", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    artists = [
        value.strip()
        for value in args.artist.split(",")
        if value.strip()
    ]
    result = serato_sync.create_artist_crate(
        artists,
        args.crate.strip(),
        apply=args.apply,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        if not result.get("ok"):
            print(
                result.get("error")
                or result.get("reason")
                or "创建 Crate 失败",
                file=sys.stderr,
            )
        elif not args.apply:
            print(
                f"预览：匹配 {result.get('matched', 0)} 首，"
                f"目标 Crate：{args.crate}"
            )
        else:
            print(
                f"Crate {args.crate} 完成："
                f"匹配 {result.get('matched', 0)} 首，"
                f"新增 {result.get('added', 0)} 首，"
                f"已存在 {result.get('existing', 0)} 首。"
            )
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
