from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import serato_sync  # noqa: E402
from config import MANIFEST_FILE, PENDING_SERATO_FILE  # noqa: E402


def _read_pending() -> list[dict[str, Any]]:
    if not PENDING_SERATO_FILE.is_file():
        return []
    try:
        with PENDING_SERATO_FILE.open("r", encoding="utf-8") as src:
            value = json.load(src)
        return value if isinstance(value, list) else []
    except Exception:
        return []


def _save_pending(value: list[dict[str, Any]]) -> None:
    PENDING_SERATO_FILE.parent.mkdir(parents=True, exist_ok=True)
    with PENDING_SERATO_FILE.open("w", encoding="utf-8") as dst:
        json.dump(value, dst, ensure_ascii=False, indent=2)


def _read_recent_outputs(limit: int = 20) -> list[str]:
    if not MANIFEST_FILE.is_file():
        return []
    try:
        with MANIFEST_FILE.open("r", encoding="utf-8") as src:
            manifest = json.load(src)
    except Exception:
        return []
    if not isinstance(manifest, dict):
        return []

    entries = [
        item
        for item in manifest.values()
        if isinstance(item, dict) and item.get("output")
    ]
    entries.sort(key=lambda item: item.get("created", 0), reverse=True)
    return [str(item["output"]) for item in entries[:limit]]


def _afinfo(path: Path) -> tuple[float, float, float]:
    proc = subprocess.run(
        ["/usr/bin/afinfo", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    out = proc.stdout or ""
    sample_rate = 0.0
    bit_rate = 0.0
    duration = 0.0

    match = re.search(r"(\d+) Hz", out)
    if match:
        sample_rate = float(match.group(1))
    match = re.search(r"bit rate:\s+(\d+) bits per second", out)
    if match:
        bit_rate = float(match.group(1))
    match = re.search(r"estimated duration:\s+([0-9.]+) sec", out)
    if match:
        duration = float(match.group(1))
    return sample_rate, bit_rate, duration


def _track_from_file(path: Path) -> dict[str, Any]:
    stem = path.stem
    if " - " in stem:
        title, artist = stem.split(" - ", 1)
    else:
        title, artist = stem, ""

    sample_rate, bit_rate, duration = _afinfo(path)
    if bit_rate <= 0:
        bit_rate = 320000.0
    if sample_rate <= 0:
        sample_rate = 44100.0

    return {
        "file_path": str(path),
        "file_size": path.stat().st_size,
        "sample_rate": sample_rate,
        "bit_rate": bit_rate,
        "format": path.suffix.lower().lstrip("."),
        "artist": artist.strip(),
        "title": title.strip(),
        "album": "",
        "length_sec": int(duration),
        "length_ms": int(duration * 1000),
    }


def main() -> None:
    pending = _read_pending()
    if not pending:
        recent = _read_recent_outputs()
        pending = [{"file_path": path} for path in recent]

    if not pending:
        print("\u5f53\u524d\u6ca1\u6709\u53ef\u5bfc\u5165\u7684\u6b4c\u66f2\u3002")
        return

    serato_sync.backup_databases()
    imported = 0
    for item in pending:
        file_path = item.get("file_path")
        if not file_path:
            continue
        path = Path(file_path)
        if not path.is_file():
            print(f"\u6587\u4ef6\u4e0d\u5b58\u5728\uff0c\u8df3\u8fc7\uff1a{path}")
            continue
        track = _track_from_file(path)
        serato_sync._add_one_track(track)
        imported += 1
        print(f"\u5df2\u5bfc\u5165\uff1a{path.name}")

    _save_pending([])
    print(f"\u5bfc\u5165\u5b8c\u6210\uff0c\u6210\u529f {imported} \u9996\u3002")


if __name__ == "__main__":
    main()
