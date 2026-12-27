from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import struct
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import config


SERATO_DIR_NAME = "_Serato_"
TRACKS_DIR_NAME = "Tracks"
AUDIO_EXTENSIONS = {".mp3", ".flac", ".wav", ".aiff", ".aif", ".m4a", ".ogg"}
DB_VERSION = "2.0/Serato Scratch LIVE Database"
CRATE_VERSION = "1.0/Serato ScratchLive Crate"
MASTER_LIBRARY_CONTAINER_ID = 5
LOCAL_LOCATION_ID = 2
CRATE_TYPE = 1
CRATE_COLUMNS = (
    "song",
    "playCount",
    "artist",
    "bpm",
    "key",
    "album",
    "length",
    "comment",
    "added",
)
PROGRESS_FILE = config.STATE_DIR / "usb_export.json"
EXPORT_LOCK_FILE = config.STATE_DIR / "usb_export.lock"


def _now() -> float:
    return time.time()


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with temp.open("w", encoding="utf-8") as dst:
        json.dump(payload, dst, ensure_ascii=False, indent=2)
    temp.replace(path)


def _pack_value(tag: str, value: Any) -> bytes:
    type_id = "t" if tag == "vrsn" else tag[0]
    if type_id in {"o", "r"}:
        return _pack_entries(value)
    if type_id in {"p", "t"}:
        return str(value).encode("utf-16-be")
    if type_id == "b":
        return b"\x01" if bool(value) else b"\x00"
    if type_id in {"s", "u"}:
        fmt = ">H" if type_id == "s" else ">I"
        maximum = 65535 if type_id == "s" else 4294967295
        return struct.pack(fmt, max(0, min(int(value), maximum)))
    raise ValueError(f"Unsupported Serato field type: {tag}")


def _pack_entry(tag: str, value: Any) -> bytes:
    encoded = _pack_value(tag, value)
    return tag.encode("ascii") + struct.pack(">I", len(encoded)) + encoded


def _pack_entries(entries: list[tuple[str, Any]]) -> bytes:
    return b"".join(_pack_entry(tag, value) for tag, value in entries)


def _database_entries(
    assets: list[dict[str, Any]],
) -> list[tuple[str, Any]]:
    entries: list[tuple[str, Any]] = [("vrsn", DB_VERSION)]
    for asset in assets:
        bpm = float(asset.get("bpm") or 0)
        analysis_flags = int(asset.get("analysis_flags") or 0)
        track_entries: list[tuple[str, Any]] = [
            ("ttyp", (asset.get("format") or asset["source"].suffix.lstrip(".")).lower()),
            ("pfil", asset["dest_rel"]),
            ("tsng", asset.get("name") or asset["source"].stem),
            ("tart", asset.get("artist") or ""),
            ("talb", asset.get("album") or ""),
            ("tgen", asset.get("genre") or ""),
            ("tbpm", f"{bpm:.2f}" if bpm > 0 else "0.00"),
            ("tgrp", asset.get("grouping") or " "),
            ("tlbl", asset.get("label") or ""),
            ("ttyr", str(asset.get("year") or "")),
            ("tadd", str(int(asset.get("time_added") or 0))),
            ("tkey", asset.get("key") or ""),
            (
                "uadd",
                int(asset.get("time_added") or 0),
            ),
            (
                "ulbl",
                int(asset["color"])
                if asset.get("color") is not None
                else 16777215,
            ),
            (
                "utme",
                int(
                    asset.get("time_modified")
                    or asset.get("time_added")
                    or 0
                ),
            ),
            ("utpc", int(asset.get("dj_play_count") or 0)),
            ("bhrt", True),
            ("bmis", False),
            ("bply", False),
            ("blop", False),
            ("bitu", False),
            ("bovc", bool(analysis_flags)),
            ("bcrt", False),
            ("biro", False),
            ("bwlb", False),
            ("bwll", False),
            ("buns", False),
            ("bbgl", bool(asset.get("is_beatgrid_locked"))),
            ("bkrk", False),
            ("bstm", False),
        ]
        entries.append(("otrk", track_entries))
    return entries


def _crate_entries(relative_paths: list[str]) -> list[tuple[str, Any]]:
    entries: list[tuple[str, Any]] = [
        ("vrsn", CRATE_VERSION),
        ("osrt", [("tvcn", "key"), ("brev", False)]),
    ]
    for column in CRATE_COLUMNS:
        entries.append(("ovct", [("tvcn", column), ("tvcw", "0")]))
    for relpath in relative_paths:
        entries.append(("otrk", [("ptrk", relpath)]))
    return entries


def _mounted_volumes() -> list[Path]:
    volumes = Path("/Volumes")
    if not volumes.is_dir():
        return []
    ignored = {"Macintosh HD", "Recovery"}
    return sorted(
        child
        for child in volumes.iterdir()
        if child.is_dir()
        and not child.name.startswith(".")
        and child.name not in ignored
    )


def _resolve_asset_source(
    location_id: int,
    portable_id: str,
    volumes: list[Path],
) -> Path | None:
    if not portable_id:
        return None
    portable = Path(portable_id)
    if portable.is_absolute():
        candidate = portable
        return candidate if candidate.is_file() else None
    if location_id == LOCAL_LOCATION_ID:
        candidate = Path("/") / portable
        return candidate if candidate.is_file() else None
    for volume in volumes:
        candidate = volume / portable
        if candidate.is_file():
            return candidate
    return None


def _safe_folder_component(value: str) -> str:
    cleaned = value.replace("/", "-").replace("\x00", "").strip()
    return cleaned or "Tracks"


def _dest_relative_path(
    source: Path,
    used_casefold: set[str],
) -> str:
    filename = source.name
    candidate = f"{TRACKS_DIR_NAME}/{filename}"
    if candidate.casefold() not in used_casefold:
        used_casefold.add(candidate.casefold())
        return candidate

    parent_name = _safe_folder_component(source.parent.name)
    candidate = f"{TRACKS_DIR_NAME}/{parent_name}/{filename}"
    if candidate.casefold() not in used_casefold:
        used_casefold.add(candidate.casefold())
        return candidate

    for index in range(2, 10000):
        candidate = (
            f"{TRACKS_DIR_NAME}/{parent_name} ({index})/{filename}"
        )
        if candidate.casefold() not in used_casefold:
            used_casefold.add(candidate.casefold())
            return candidate
    raise RuntimeError(f"\u65e0\u6cd5\u4e3a\u91cd\u540d\u6587\u4ef6\u5206\u914d\u8def\u5f84\uff1a{source.name}")


def _sanitize_crate_filename(full_name: str) -> str:
    cleaned = full_name.replace("/", "-").replace("\x00", "").strip()
    encoded = cleaned.encode("utf-8")
    if len(encoded) <= 220:
        return cleaned
    digest = hashlib.sha1(encoded).hexdigest()[:10]
    prefix = encoded[:190].decode("utf-8", errors="ignore")
    return f"{prefix}-{digest}"


def _load_library(master_db: Path) -> dict[str, Any]:
    volumes = _mounted_volumes()
    conn = sqlite3.connect(master_db.as_uri() + "?mode=ro", uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT
                id, location_id, portable_id, file_name, file_size,
                file_bit_rate, file_sample_rate, format, artist, color,
                comments, grouping, remixer, name, album, composer, year,
                genre, key, label, bpm, length_sec, length_ms, time_added,
                time_modified, dj_play_count, analysis_flags,
                is_beatgrid_locked
            FROM asset
            WHERE is_missing = 0
            """
        ).fetchall()

        assets: list[dict[str, Any]] = []
        by_id: dict[int, dict[str, Any]] = {}
        used_paths: set[str] = set()
        for row in rows:
            source = _resolve_asset_source(
                int(row["location_id"] or 0),
                str(row["portable_id"] or ""),
                volumes,
            )
            if source is None or source.suffix.lower() not in AUDIO_EXTENSIONS:
                continue
            try:
                resolved = source.resolve()
            except OSError:
                continue
            if str(resolved) in used_paths:
                continue
            used_paths.add(str(resolved))
            asset = dict(row)
            asset["source"] = resolved
            assets.append(asset)
            by_id[int(row["id"])] = asset

        # Assign collision-safe destination paths after all files are known.
        used_casefold: set[str] = set()
        for asset in assets:
            asset["dest_rel"] = _dest_relative_path(
                asset["source"], used_casefold
            )

        containers = {
            int(row["id"]): dict(row)
            for row in conn.execute(
                """
                SELECT id, parent_id, name, type, space_id
                FROM container
                WHERE type = ?
                """,
                (CRATE_TYPE,),
            ).fetchall()
        }
        location_containers = {
            int(row["id"]): int(row["container_id"])
            for row in conn.execute(
                "SELECT id, container_id FROM location_container"
            ).fetchall()
        }
        membership: dict[int, set[int]] = defaultdict(set)
        for row in conn.execute(
            "SELECT location_container_id, asset_id FROM container_asset"
        ).fetchall():
            container_id = location_containers.get(
                int(row["location_container_id"])
            )
            asset_id = int(row["asset_id"])
            if container_id is not None and asset_id in by_id:
                membership[container_id].add(asset_id)

        def crate_name(container_id: int) -> str | None:
            parts: list[str] = []
            current = container_id
            visited: set[int] = set()
            while current in containers and current not in visited:
                visited.add(current)
                item = containers[current]
                parent_id = item.get("parent_id")
                if parent_id == MASTER_LIBRARY_CONTAINER_ID:
                    parts.append(str(item.get("name") or ""))
                    parts.reverse()
                    return "%%".join(part for part in parts if part)
                if parent_id is None or int(parent_id) not in containers:
                    return None
                parts.append(str(item.get("name") or ""))
                current = int(parent_id)
            return None

        crates_by_file: dict[str, list[int]] = {}
        for container_id, asset_ids in membership.items():
            name = crate_name(container_id)
            if not name or not asset_ids:
                continue
            file_stem = _sanitize_crate_filename(name)
            crates_by_file.setdefault(file_stem, [])
            crates_by_file[file_stem].extend(
                int(asset_id) for asset_id in sorted(asset_ids)
            )

        crates: list[dict[str, Any]] = []
        for file_stem, asset_ids in sorted(crates_by_file.items()):
            unique_ids: list[int] = []
            seen_ids: set[int] = set()
            for asset_id in asset_ids:
                if asset_id not in seen_ids and asset_id in by_id:
                    seen_ids.add(asset_id)
                    unique_ids.append(asset_id)
            relative_paths = sorted(
                by_id[asset_id]["dest_rel"] for asset_id in unique_ids
            )
            if relative_paths:
                crates.append(
                    {
                        "file_stem": file_stem,
                        "track_count": len(relative_paths),
                        "paths": relative_paths,
                    }
                )
    finally:
        conn.close()

    assets.sort(key=lambda item: item["dest_rel"].casefold())
    return {"assets": assets, "crates": crates}


def _file_already_matches(source: Path, destination: Path) -> bool:
    try:
        source_stat = source.stat()
        destination_stat = destination.stat()
    except OSError:
        return False
    return (
        source_stat.st_size == destination_stat.st_size
        and abs(source_stat.st_mtime - destination_stat.st_mtime) < 2.0
    )


def _copy_file(
    source: Path,
    destination: Path,
    on_bytes: Any,
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(
        f".{destination.name}.dj-{os.getpid()}.part"
    )
    try:
        with source.open("rb") as src, temp.open("wb") as dst:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                dst.write(chunk)
                on_bytes(len(chunk))
        shutil.copystat(source, temp)
        temp.replace(destination)
    finally:
        if temp.exists():
            try:
                temp.unlink()
            except OSError:
                pass


def _write_export_library(
    serato_dir: Path,
    assets: list[dict[str, Any]],
    crates: list[dict[str, Any]],
    drive_root: Path,
) -> None:
    serato_dir.mkdir(parents=True, exist_ok=True)
    subcrates_dir = serato_dir / "Subcrates"
    subcrates_dir.mkdir(parents=True, exist_ok=True)

    temp_dir = serato_dir / f".dj-lilmar-tmp-{os.getpid()}"
    if temp_dir.exists():
        shutil.rmtree(temp_dir)
    temp_dir.mkdir(parents=True)

    try:
        for crate in crates:
            file_path = temp_dir / f"{crate['file_stem']}.crate"
            file_path.write_bytes(
                _pack_entries(_crate_entries(crate["paths"]))
            )

        database_temp = temp_dir / "database V2"
        database_temp.write_bytes(
            _pack_entries(_database_entries(assets))
        )

        # Replace regular crate files only after every audio file is in place.
        for existing in subcrates_dir.glob("*.crate"):
            try:
                existing.unlink()
            except OSError:
                pass
        for temp_crate in temp_dir.glob("*.crate"):
            temp_crate.replace(subcrates_dir / temp_crate.name)
        database_temp.replace(serato_dir / "database V2")

        marker = {
            "exporter": f"DJ_Lilmar V{config.APP_VERSION}",
            "exported_at": int(_now()),
            "drive": str(drive_root),
            "tracks": len(assets),
            "crates": len(crates),
            "database_format": "Serato database V2",
        }
        _write_json_atomic(
            serato_dir / f"DJ_Lilmar_V{config.APP_VERSION}_export.json",
            marker,
        )
    finally:
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)


def _verify_export(
    drive_root: Path,
    assets: list[dict[str, Any]],
    crates: list[dict[str, Any]],
) -> dict[str, Any]:
    missing_files: list[str] = []
    size_mismatches: list[str] = []
    for asset in assets:
        destination = drive_root / asset["dest_rel"]
        try:
            if not destination.is_file():
                missing_files.append(asset["dest_rel"])
                continue
            if destination.stat().st_size != asset["source"].stat().st_size:
                size_mismatches.append(asset["dest_rel"])
        except OSError:
            missing_files.append(asset["dest_rel"])
    database = drive_root / SERATO_DIR_NAME / "database V2"
    subcrates = drive_root / SERATO_DIR_NAME / "Subcrates"
    crate_files = list(subcrates.glob("*.crate")) if subcrates.is_dir() else []
    database_ok = database.is_file() and database.stat().st_size > 0
    crates_ok = len(crate_files) == len(crates)
    errors: list[str] = []
    if missing_files:
        errors.append(f"缺少 {len(missing_files)} 首歌曲文件")
    if size_mismatches:
        errors.append(f"{len(size_mismatches)} 首歌曲大小不一致")
    if not database_ok:
        errors.append("便携曲库 database V2 缺失")
    if not crates_ok:
        errors.append("Crate 文件数量不一致")
    return {
        "ok": not errors,
        "missing_files": missing_files[:20],
        "size_mismatches": size_mismatches[:20],
        "missing_count": len(missing_files),
        "size_mismatch_count": len(size_mismatches),
        "database_ok": bool(database_ok),
        "crates_ok": bool(crates_ok),
        "expected_tracks": len(assets),
        "expected_crates": len(crates),
        "written_crates": len(crate_files),
        "errors": errors,
    }


def export_library_to_usb(
    drive_root: Path,
    *,
    dry_run: bool = False,
    progress_file: Path = PROGRESS_FILE,
    master_db: Path = config.SERATO_MASTER_DB,
) -> dict[str, Any]:
    drive_root = Path(drive_root).resolve()
    if not drive_root.is_dir():
        raise FileNotFoundError(f"\u76ee\u6807\u78c1\u76d8\u4e0d\u5b58\u5728\uff1a{drive_root}")
    if drive_root == Path("/"):
        raise ValueError("\u4e0d\u80fd\u5bfc\u51fa\u5230\u7cfb\u7edf\u6839\u76ee\u5f55")

    started = _now()
    progress: dict[str, Any] = {
        "running": True,
        "ok": False,
        "stage": "scanning",
        "drive": str(drive_root),
        "total_tracks": 0,
        "copied_tracks": 0,
        "skipped_tracks": 0,
        "total_bytes": 0,
        "processed_bytes": 0,
        "current_file": "",
        "crates": 0,
        "started_at": started,
        "updated_at": started,
    }
    _write_json_atomic(progress_file, progress)

    library = _load_library(master_db)
    assets = library["assets"]
    crates = library["crates"]
    if not assets:
        raise RuntimeError("\u6ca1\u6709\u627e\u5230\u53ef\u5bfc\u51fa\u7684 Serato \u97f3\u9891\u6587\u4ef6")

    pending_copy: list[tuple[dict[str, Any], int]] = []
    skipped_bytes = 0
    for asset in assets:
        source = asset["source"]
        destination = drive_root / asset["dest_rel"]
        size = source.stat().st_size
        if _file_already_matches(source, destination):
            skipped_bytes += size
            progress["skipped_tracks"] += 1
        else:
            pending_copy.append((asset, size))
            progress["total_bytes"] += size

    progress.update(
        {
            "stage": "ready" if dry_run else "copying",
            "total_tracks": len(assets),
            "crates": len(crates),
            "processed_bytes": skipped_bytes,
            "total_bytes": progress["total_bytes"] + skipped_bytes,
            "updated_at": _now(),
        }
    )
    _write_json_atomic(progress_file, progress)

    if dry_run:
        progress.update(
            {
                "running": False,
                "ok": True,
                "stage": "dry_run",
                "would_copy_tracks": len(pending_copy),
                "would_copy_bytes": sum(size for _, size in pending_copy),
                "updated_at": _now(),
            }
        )
        _write_json_atomic(progress_file, progress)
        return progress

    free_bytes = shutil.disk_usage(drive_root).free
    required_bytes = sum(size for _, size in pending_copy)
    required_bytes += max(32 * 1024 * 1024, len(assets) * 600)
    if required_bytes > free_bytes:
        raise RuntimeError(
            f"U \u76d8\u7a7a\u95f4\u4e0d\u8db3\uff1a\u9700\u8981 "
            f"{required_bytes / 1_000_000_000:.2f} GB\uff0c"
            f"\u4ec5\u5269 {free_bytes / 1_000_000_000:.2f} GB"
        )

    last_progress_write = _now()
    for asset, size in pending_copy:
        progress["current_file"] = asset["source"].name
        progress["updated_at"] = _now()
        _write_json_atomic(progress_file, progress)

        def on_bytes(written: int) -> None:
            nonlocal last_progress_write
            progress["processed_bytes"] += written
            now = _now()
            progress["updated_at"] = now
            if now - last_progress_write >= 0.5:
                _write_json_atomic(progress_file, progress)
                last_progress_write = now

        _copy_file(
            asset["source"],
            drive_root / asset["dest_rel"],
            on_bytes,
        )
        progress["copied_tracks"] += 1
        progress["updated_at"] = _now()
        _write_json_atomic(progress_file, progress)

    progress.update(
        {
            "stage": "writing_serato_library",
            "current_file": "",
            "updated_at": _now(),
        }
    )
    _write_json_atomic(progress_file, progress)
    drive_serato_dir = drive_root / SERATO_DIR_NAME
    _write_export_library(drive_serato_dir, assets, crates, drive_root)
    verification = _verify_export(drive_root, assets, crates)
    progress["verification"] = verification
    if not verification.get("ok"):
        progress.update(
            {
                "running": False,
                "ok": False,
                "stage": "verification_failed",
                "error": "；".join(verification.get("errors") or [])
                or "U 盘导出校验失败",
                "updated_at": _now(),
            }
        )
        _write_json_atomic(progress_file, progress)
        return progress

    progress.update(
        {
            "running": False,
            "ok": True,
            "stage": "done",
            "updated_at": _now(),
            "elapsed_seconds": round(_now() - started, 2),
        }
    )
    _write_json_atomic(progress_file, progress)
    return progress


def _cli_progress_path(value: str | None) -> Path:
    if not value:
        return PROGRESS_FILE
    return Path(value)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--drive", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--progress-file")
    args = parser.parse_args()

    progress_file = _cli_progress_path(args.progress_file)
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock_handle = None
    try:
        lock_handle = EXPORT_LOCK_FILE.open("a+", encoding="utf-8")
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(
            json.dumps(
                {"ok": False, "error": "\u5df2\u6709\u4e00\u4e2a U \u76d8\u5bfc\u51fa\u4efb\u52a1\u5728\u8fd0\u884c"},
                ensure_ascii=False,
            )
        )
        return 1
    except OSError as exc:
        print(
            json.dumps(
                {"ok": False, "error": str(exc)},
                ensure_ascii=False,
            )
        )
        return 1

    try:
        payload = export_library_to_usb(
            Path(args.drive),
            dry_run=args.dry_run,
            progress_file=progress_file,
        )
    except Exception as exc:
        payload = {
            "ok": False,
            "running": False,
            "error": str(exc),
            "drive": args.drive,
            "updated_at": _now(),
        }
        _write_json_atomic(progress_file, payload)
        print(json.dumps(payload, ensure_ascii=False))
        return 1
    finally:
        try:
            if lock_handle is not None:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
                lock_handle.close()
        except Exception:
            pass

    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
