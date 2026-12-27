from __future__ import annotations

import argparse
import json
import os
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any

import config


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _mounted_user_volumes() -> list[Path]:
    volumes = Path("/Volumes")
    if not volumes.is_dir():
        return []
    ignored = {"Macintosh HD", "Recovery"}
    result: list[Path] = []
    try:
        for child in volumes.iterdir():
            if child.name.startswith(".") or child.name in ignored:
                continue
            if child.is_dir():
                result.append(child)
    except OSError:
        return []
    return result


def _asset_file_path(
    location_id: int,
    portable_id: str,
    volumes: list[Path],
) -> Path | None:
    if not portable_id:
        return None
    portable = Path(portable_id)
    if portable.is_absolute():
        return portable
    if location_id == 2:
        return Path("/") / portable
    for volume in volumes:
        candidate = volume / portable
        if candidate.is_file():
            return candidate
    return None


def _serato_group(path: Path) -> tuple[str, str]:
    music = Path.home() / "Music"
    new_songs_dir = config.OUTPUT_DIR
    pioneer = music / "PioneerDJ"
    rekordbox = music / "rekordbox"
    if _is_within(path, new_songs_dir):
        return str(new_songs_dir), config.SERATO_CRATE_NAME
    if _is_within(path, pioneer):
        return str(pioneer), "PioneerDJ \u5176\u4ed6\u76ee\u5f55"
    if _is_within(path, rekordbox):
        return str(rekordbox), "rekordbox"
    if _is_within(path, music):
        try:
            first = path.resolve().relative_to(music.resolve()).parts[0]
            root = music / first
            return str(root), first
        except (OSError, ValueError, IndexError):
            pass
    return str(path.parent), path.parent.name or str(path.parent)


def _serato_report() -> dict[str, Any]:
    db_path = config.SERATO_MASTER_DB
    empty = {
        "available": False,
        "path": str(db_path),
        "total_tracks": 0,
        "total_bytes": 0,
        "offline_tracks": 0,
        "folders": [],
    }
    if not db_path.is_file():
        return empty

    try:
        conn = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=2)
        rows = conn.execute(
            """
            SELECT location_id, portable_id
            FROM asset
            WHERE is_missing = 0
            """
        ).fetchall()
        conn.close()
    except sqlite3.Error:
        return empty

    volumes = _mounted_user_volumes()
    seen_paths: set[str] = set()
    groups: dict[str, dict[str, Any]] = {}
    total_tracks = 0
    total_bytes = 0

    for location_id, portable_id in rows:
        path = _asset_file_path(
            int(location_id or 0),
            str(portable_id or ""),
            volumes,
        )
        if path is None:
            continue
        try:
            resolved = path.resolve()
            key = str(resolved)
            if key in seen_paths or not resolved.is_file():
                continue
            size = resolved.stat().st_size
        except OSError:
            continue

        seen_paths.add(key)
        group_path, label = _serato_group(resolved)
        group = groups.setdefault(
            group_path,
            {
                "path": group_path,
                "label": label,
                "tracks": 0,
                "bytes": 0,
            },
        )
        group["tracks"] += 1
        group["bytes"] += size
        total_tracks += 1
        total_bytes += size

    folders = sorted(
        groups.values(),
        key=lambda item: (-int(item["bytes"]), str(item["path"])),
    )
    return {
        "available": True,
        "path": str(db_path),
        "total_tracks": total_tracks,
        "total_bytes": total_bytes,
        "offline_tracks": 0,
        "folders": folders,
    }


def _walk_files(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if not name.startswith(".")]
        for filename in filenames:
            files.append(Path(dirpath) / filename)
    return files


def _is_source_file(path: Path) -> bool:
    return (
        path.suffix.lower() in config.SOURCE_FILE_EXTENSIONS
        and not path.name.startswith(".")
        and not _is_within(path, config.FAILED_DIR)
    )


def _collect_netease_source_files() -> list[Path]:
    candidates: dict[str, Path] = {}
    root = config.NCM_DIR
    if root.is_dir():
        try:
            for path in root.iterdir():
                if path.is_file() and _is_source_file(path):
                    candidates[str(path.resolve())] = path
        except OSError:
            pass
    for directory in (config.PROCESSED_DIR, config.RADIO_DIR):
        for path in _walk_files(directory):
            if _is_source_file(path):
                try:
                    candidates[str(path.resolve())] = path
                except OSError:
                    continue
    return sorted(candidates.values(), key=lambda item: str(item).casefold())


def _allowed_delete_path(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return False
    if not _is_within(resolved, config.NCM_DIR):
        return False
    if _is_within(resolved, config.FAILED_DIR):
        return False
    return resolved.suffix.lower() in config.SOURCE_FILE_EXTENSIONS


def _netease_report() -> dict[str, Any]:
    root = config.NCM_DIR
    folder_files = _walk_files(root)
    folder_bytes = 0
    for path in folder_files:
        try:
            folder_bytes += path.stat().st_size
        except OSError:
            continue

    source_files = _collect_netease_source_files()
    source_bytes = 0
    groups: dict[str, dict[str, Any]] = {}
    for path in source_files:
        try:
            size = path.stat().st_size
        except OSError:
            continue
        source_bytes += size
        parent = path.parent
        if parent == root:
            label = "\u4e0b\u8f7d\u76ee\u5f55"
        elif parent == config.PROCESSED_DIR:
            label = "\u5df2\u5904\u7406"
        elif parent == config.RADIO_DIR:
            label = "\u7535\u53f0\u8282\u76ee"
        else:
            label = parent.name
        group = groups.setdefault(
            str(parent),
            {"path": str(parent), "label": label, "files": 0, "bytes": 0},
        )
        group["files"] += 1
        group["bytes"] += size

    return {
        "path": str(root),
        "exists": root.is_dir(),
        "folder_bytes": folder_bytes,
        "source_bytes": source_bytes,
        "source_count": len(source_files),
        "groups": sorted(
            groups.values(),
            key=lambda item: (-int(item["bytes"]), item["path"]),
        ),
    }


def _recent_tracks(limit: int = 8) -> list[dict[str, Any]]:
    if not config.MANIFEST_FILE.is_file():
        return []
    try:
        with config.MANIFEST_FILE.open("r", encoding="utf-8") as src:
            manifest = json.load(src)
    except (OSError, ValueError):
        return []
    if not isinstance(manifest, dict):
        return []

    tracks: list[dict[str, Any]] = []
    for item in manifest.values():
        if not isinstance(item, dict):
            continue
        output = str(item.get("output", ""))
        if not output:
            continue
        output_path = Path(output)
        stem = output_path.stem
        title = stem
        artist = ""
        if " - " in stem:
            title, artist = stem.split(" - ", 1)
        tracks.append(
            {
                "title": title,
                "artist": artist,
                "file_name": output_path.name,
                "output": output,
                "source": str(item.get("source", "")),
                "created": float(item.get("created", 0) or 0),
                "exists": output_path.is_file(),
            }
        )
    tracks.sort(key=lambda item: item["created"], reverse=True)
    return tracks[:limit]


def build_report() -> dict[str, Any]:
    converted_count = 0
    if config.MANIFEST_FILE.is_file():
        try:
            with config.MANIFEST_FILE.open("r", encoding="utf-8") as src:
                manifest = json.load(src)
            if isinstance(manifest, dict):
                converted_count = len(manifest)
        except (OSError, ValueError):
            converted_count = 0
    return {
        "ok": True,
        "serato": _serato_report(),
        "netease": _netease_report(),
        "converted_count": converted_count,
        "recent_tracks": _recent_tracks(),
    }


def delete_netease_sources() -> dict[str, Any]:
    deleted: list[str] = []
    freed_bytes = 0
    failed: list[str] = []
    for path in _collect_netease_source_files():
        if not _allowed_delete_path(path):
            continue
        try:
            size = path.stat().st_size
            path.unlink()
            deleted.append(str(path))
            freed_bytes += size
        except FileNotFoundError:
            continue
        except OSError:
            failed.append(str(path))

    report = build_report()
    report.update(
        {
            "deleted_count": len(deleted),
            "freed_bytes": freed_bytes,
            "failed_count": len(failed),
            "failed": failed[:20],
        }
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--json", action="store_true")
    group.add_argument("--delete-sources", action="store_true")
    args = parser.parse_args()

    try:
        if args.json:
            payload = build_report()
        else:
            payload = delete_netease_sources()
    except Exception as exc:
        payload = {"ok": False, "error": str(exc)}
        print(json.dumps(payload, ensure_ascii=False))
        return 1
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
