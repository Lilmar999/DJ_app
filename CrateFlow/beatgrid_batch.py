from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import beatgrid
import config
import recommendations


def _serato_running() -> bool:
    proc = subprocess.run(
        ["/usr/bin/pgrep", "-x", "Serato DJ Pro"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return proc.returncode != 1


def _artist_tracks(
    artists: list[str],
) -> list[dict[str, Any]]:
    db_path = config.SERATO_MASTER_DB
    if not db_path.is_file():
        raise RuntimeError("serato_database_missing")
    patterns = [
        re.compile(rf"\b{re.escape(artist)}\b", re.IGNORECASE)
        for artist in artists
        if artist
    ]
    conn = recommendations._connect_readonly(db_path)
    try:
        locations = recommendations._resolve_locations(conn)
        rows = conn.execute(
            """
            SELECT portable_id, location_id, file_name, artist, name,
                   bpm, key, dj_play_count
            FROM asset
            WHERE is_missing = 0
              AND portable_id NOT LIKE 'streaming://%'
            """
        ).fetchall()
    finally:
        conn.close()

    seen_paths: set[str] = set()
    tracks: list[dict[str, Any]] = []
    for row in rows:
        artist = str(row[3] or "")
        title = str(row[4] or row[2] or "")
        if not any(pattern.search(artist) for pattern in patterns):
            continue
        file_path = recommendations._resolve_track_path(
            str(row[0] or ""),
            int(row[1] or 0),
            locations,
        )
        if not file_path:
            continue
        path = Path(file_path).expanduser()
        try:
            resolved = str(path.resolve())
            if not path.is_file() or resolved in seen_paths:
                continue
        except OSError:
            continue
        seen_paths.add(resolved)
        tracks.append(
            {
                "file_path": resolved,
                "file_name": str(row[2] or path.name),
                "artist": artist,
                "title": title,
                "bpm": float(row[5] or 0),
                "key": str(row[6] or ""),
                "play_count": int(row[7] or 0),
            }
        )
    tracks.sort(
        key=lambda item: (
            item["artist"].casefold(),
            item["title"].casefold(),
            item["file_path"].casefold(),
        )
    )
    return tracks


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Analyze and write dynamic Serato BeatGrids by artist."
    )
    parser.add_argument("--artist", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--backup-dir", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    artists = [
        value.strip()
        for value in args.artist.split(",")
        if value.strip()
    ]
    if not artists:
        print("No artist specified", file=sys.stderr)
        return 2
    if args.apply and _serato_running():
        message = "Serato DJ Pro is running; close it before writing BeatGrid tags."
        if args.json:
            print(json.dumps({"ok": False, "error": message}))
        else:
            print(message, file=sys.stderr)
        return 2

    try:
        tracks = _artist_tracks(artists)
    except Exception as exc:
        print(f"Failed to read Serato library: {exc}", file=sys.stderr)
        return 1
    if args.limit > 0:
        tracks = tracks[: args.limit]
    if not tracks:
        print("No matching local tracks found.", file=sys.stderr)
        return 0

    backup_dir: Path | None = None
    if args.apply:
        backup_dir = (
            args.backup_dir
            if args.backup_dir is not None
            else config.BACKUP_DIR
            / f"beatgrid-{time.strftime('%Y%m%d-%H%M%S')}"
        )

    progress_stream = sys.stderr if args.json else sys.stdout
    results: list[dict[str, Any]] = []
    counts = {
        "total": len(tracks),
        "dynamic": 0,
        "written": 0,
        "stable": 0,
        "no_grid": 0,
        "error": 0,
    }
    for index, track in enumerate(tracks, 1):
        result = beatgrid.analyze_and_write(
            Path(track["file_path"]),
            force=args.force,
            dry_run=not args.apply,
            backup_dir=backup_dir,
        )
        ok = bool(result.get("ok"))
        written = bool(result.get("written"))
        dynamic = bool(result.get("dynamic"))
        reason = str(result.get("reason") or "")
        if written:
            status = "WRITTEN"
            counts["written"] += 1
        elif dynamic:
            status = "DYNAMIC"
            counts["dynamic"] += 1
        elif reason == "constant_tempo":
            status = "STABLE"
            counts["stable"] += 1
        elif reason == "not_analyzed_by_serato":
            status = "NO_GRID"
            counts["no_grid"] += 1
        else:
            status = "ERROR"
            counts["error"] += 1
        record = {
            "track": track,
            "status": status,
            "result": result,
        }
        results.append(record)
        bpm_range = ""
        if ok and result.get("bpm_min") is not None:
            bpm_range = (
                f" | BPM {result.get('bpm_min'):.1f}-{result.get('bpm_max'):.1f}"
                f" span={result.get('long_tempo_span', 0):.1f}"
                f" cv={result.get('interval_cv', 0):.3f}"
            )
        backup_note = (
            f" | backup={result.get('backup_path')}"
            if result.get("backup_path")
            else ""
        )
        print(
            f"[{index}/{len(tracks)}] [{status}] "
            f"{track['artist']} - {track['title']}{bpm_range}{backup_note}",
            file=progress_stream,
            flush=True,
        )

    summary = {
        "ok": counts["error"] == 0,
        "mode": "apply" if args.apply else "dry-run",
        "artists": artists,
        "backup_dir": str(backup_dir) if backup_dir else "",
        "counts": counts,
        "tracks": results,
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        print(
            "Summary: "
            f"total={counts['total']} "
            f"dynamic={counts['dynamic']} "
            f"written={counts['written']} "
            f"stable={counts['stable']} "
            f"no_grid={counts['no_grid']} "
            f"error={counts['error']}"
        )
        if backup_dir:
            print(f"Backups: {backup_dir}")
    return 1 if counts["error"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
