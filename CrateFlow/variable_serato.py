from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

import config
import id3
import recommendations
import serato_sync
import variable_tempo


DEFAULT_CRATE_NAME = "变速歌曲"


def _annotated_title(item: dict[str, Any]) -> str:
    title = str(item.get("title") or Path(str(item.get("path") or "")).stem)
    stripped = variable_tempo.VARIABLE_TITLE_SUFFIX_RE.sub("", title).strip()
    if stripped:
        title = stripped
    label = str(item.get("bpm_label") or "").strip()
    if not label:
        return title
    return f"{title} [{label} BPM]"


def _master_assets_by_path(
    conn: sqlite3.Connection,
) -> dict[str, list[dict[str, Any]]]:
    locations = recommendations._resolve_locations(conn)
    rows = conn.execute(
        """
        SELECT id, portable_id, location_id, name, artist, bpm
        FROM asset
        WHERE is_missing = 0
          AND portable_id NOT LIKE 'streaming://%'
        """
    ).fetchall()
    by_path: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        portable_id = str(row[1] or "")
        location_id = int(row[2] or 0)
        file_path = recommendations._resolve_track_path(
            portable_id,
            location_id,
            locations,
        )
        if not file_path:
            continue
        try:
            resolved = str(Path(file_path).expanduser().resolve())
        except OSError:
            resolved = str(file_path)
        by_path.setdefault(resolved, []).append(
            {
                "asset_id": int(row[0]),
                "portable_id": portable_id,
                "location_id": location_id,
                "name": str(row[3] or ""),
                "artist": str(row[4] or ""),
                "bpm": float(row[5] or 0.0),
            }
        )
    return by_path


def _load_variable_tracks() -> dict[str, Any]:
    path = config.VARIABLE_TRACKS_FILE
    if not path.is_file():
        raise RuntimeError(f"variable track list not found: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    tracks = payload.get("tracks") if isinstance(payload, dict) else None
    if not isinstance(tracks, dict):
        raise RuntimeError("invalid variable track list")
    return payload


def apply_variable_serato(
    crate_name: str = DEFAULT_CRATE_NAME,
    apply: bool = False,
    backup_dir: Path | None = None,
) -> dict[str, Any]:
    if apply and serato_sync.is_serato_running():
        return {
            "ok": False,
            "reason": "serato_running",
            "error": "请先完全退出 Serato，再写入标题和 Crate。",
        }
    payload = _load_variable_tracks()
    variable_tracks = list(payload["tracks"].values())
    conn = recommendations._connect_readonly(config.SERATO_MASTER_DB)
    try:
        assets_by_path = _master_assets_by_path(conn)
    finally:
        conn.close()

    targets: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for item in variable_tracks:
        raw_path = str(item.get("path") or "")
        try:
            resolved = str(Path(raw_path).expanduser().resolve())
        except OSError:
            resolved = raw_path
        assets = assets_by_path.get(resolved, [])
        if not assets:
            skipped.append({"path": resolved, "reason": "asset_missing"})
            continue
        annotated = _annotated_title(item)
        targets.append(
            {
                "path": resolved,
                "title": annotated,
                "bpm_label": str(item.get("bpm_label") or ""),
                "assets": assets,
            }
        )

    summary: dict[str, Any] = {
        "ok": True,
        "apply": bool(apply),
        "crate": crate_name,
        "variable_count": len(variable_tracks),
        "target_file_count": len(targets),
        "asset_count": sum(len(item["assets"]) for item in targets),
        "updated_titles": 0,
        "updated_id3": 0,
        "crate_members": 0,
        "skipped": skipped,
        "id3_errors": [],
        "backup_dir": "",
        "database_backups": [],
    }
    if not apply:
        summary["preview"] = [
            {
                "path": item["path"],
                "title": item["title"],
                "assets": len(item["assets"]),
            }
            for item in targets
        ]
        return summary

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_root = backup_dir or config.BACKUP_DIR / f"variable-serato-{stamp}"
    backup_root.mkdir(parents=True, exist_ok=True)

    with serato_sync.serato_write_lock():
        summary["database_backups"] = [
            str(path) for path in serato_sync.backup_databases()
        ]
        for item in targets:
            source = Path(item["path"])
            if not source.is_file():
                continue
            file_backup = backup_root / source.name
            if not file_backup.exists():
                shutil.copy2(source, file_backup)
            if source.suffix.lower() != ".mp3":
                continue
            try:
                current = id3.read_text_frame(source, b"TIT2")
                if current != item["title"]:
                    id3.replace_text_frame(
                        source,
                        b"TIT2",
                        item["title"],
                    )
                    summary["updated_id3"] += 1
            except Exception as exc:
                summary["id3_errors"].append(
                    {
                        "path": item["path"],
                        "error": str(exc),
                    }
                )
        summary["backup_dir"] = str(backup_root)

        master_conn = sqlite3.connect(
            config.SERATO_MASTER_DB,
            timeout=10,
        )
        root_conn = sqlite3.connect(
            config.SERATO_ROOT_DB,
            timeout=10,
        )
        try:
            serato_sync._register_master_functions(master_conn)
            serato_sync._register_master_functions(root_conn)
            master_conn.execute("BEGIN IMMEDIATE")
            root_conn.execute("BEGIN IMMEDIATE")
            root_revision = serato_sync._root_revision(root_conn)
            master_crate_id = serato_sync._ensure_master_named_container(
                master_conn,
                crate_name,
            )
            root_crate_id = serato_sync._ensure_root_named_container(
                root_conn,
                crate_name,
            )
            location_container_id = (
                serato_sync._master_location_container_id(
                    master_conn,
                    master_crate_id,
                    root_crate_id,
                )
            )

            timestamp = int(time.time())
            for item in targets:
                for asset in item["assets"]:
                    asset_id = int(asset["asset_id"])
                    portable_id = str(asset["portable_id"] or "")
                    if not portable_id:
                        continue
                    master_conn.execute(
                        """
                        UPDATE asset
                        SET name = ?, time_modified = ?
                        WHERE id = ?
                        """,
                        (item["title"], timestamp, asset_id),
                    )
                    root_conn.execute(
                        """
                        UPDATE asset
                        SET name = ?, time_modified = ?
                        WHERE portable_id = ?
                        """,
                        (item["title"], timestamp, portable_id),
                    )
                    root_asset_id = serato_sync._root_asset_by_portable(
                        root_conn,
                        portable_id,
                    )
                    if root_asset_id is None:
                        continue
                    master_space_asset_id = serato_sync._master_space_asset_id(
                        master_conn,
                        asset_id,
                    )
                    root_space_asset_id = serato_sync._root_space_asset_id(
                        root_conn,
                        root_asset_id,
                    )
                    root_container_asset_id = (
                        serato_sync._root_container_asset_id(
                            root_conn,
                            root_revision,
                            root_crate_id,
                            root_space_asset_id,
                        )
                    )
                    serato_sync._master_container_asset_id(
                        master_conn,
                        asset_id,
                        location_container_id,
                        master_space_asset_id,
                        root_container_asset_id,
                    )
                    summary["updated_titles"] += 1

            serato_sync._bump_location_revision(master_conn)
            serato_sync._sync_root_revision(root_conn, master_conn)
            master_conn.commit()
            root_conn.commit()
        except Exception:
            master_conn.rollback()
            root_conn.rollback()
            raise
        finally:
            master_conn.close()
            root_conn.close()

    check_conn = sqlite3.connect(
        config.SERATO_MASTER_DB.as_uri() + "?mode=ro",
        uri=True,
        timeout=2,
    )
    try:
        row = check_conn.execute(
            """
            SELECT COUNT(*)
            FROM container_asset ca
            JOIN location_container lc ON lc.id = ca.location_container_id
            JOIN container c ON c.id = lc.container_id
            WHERE c.name = ? AND c.parent_id = ?
            """,
            (crate_name, serato_sync.MASTER_LIBRARY_CONTAINER_ID),
        ).fetchone()
        summary["crate_members"] = int(row[0] or 0) if row else 0
    finally:
        check_conn.close()
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Annotate variable-tempo tracks in Serato and add them to a crate."
    )
    parser.add_argument("--crate", default=DEFAULT_CRATE_NAME)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup-dir", type=Path)
    args = parser.parse_args()
    try:
        result = apply_variable_serato(
            crate_name=args.crate,
            apply=args.apply,
            backup_dir=args.backup_dir,
        )
    except Exception as exc:
        result = {
            "ok": False,
            "reason": "exception",
            "error": str(exc),
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
