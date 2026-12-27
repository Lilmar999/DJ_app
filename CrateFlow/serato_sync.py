from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import fcntl
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import config
import serato_process
import bpm_tags


ROOT_LIBRARY_CONTAINER_ID = 3
MASTER_LIBRARY_CONTAINER_ID = 5
ROOT_LIBRARY_SPACE_ID = 2
MASTER_LIBRARY_SPACE_ID = 5
LOCAL_LOCATION_ID = 2
CRATE_TYPE = 1
BPM_DOUBLE_THRESHOLD = 90.0
SERATO_ANALYSIS_READY_FLAGS = 24
NEW_IMPORT_STATE_FILE = config.STATE_DIR / "serato_new_imports.json"
BACKGROUND_QUEUE_FILE = config.STATE_DIR / "serato_background_queue.json"
SERATO_WRITE_LOCK_FILE = config.STATE_DIR / "serato-write.lock"
PENDING_QUEUE_LOCK_FILE = config.STATE_DIR / "pending-serato.lock"
def _now() -> int:
    return int(datetime.now().timestamp())


@contextmanager
def serato_write_lock():
    """Serialize database writes between the watcher and the V2 automation helper."""
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    with SERATO_WRITE_LOCK_FILE.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _serato_str_norm(value: Any) -> str:
    return value.casefold() if isinstance(value, str) else ""


def _serato_raw_key_string_to_key_type(_value: Any) -> int:
    # The live Serato application provides a richer key parser. This DAEMON
    # only adds tracks with empty key tags, which Serato maps to -1.
    return -1


def _register_master_functions(conn: sqlite3.Connection) -> None:
    conn.create_function(
        "serato_str_norm",
        1,
        _serato_str_norm,
        deterministic=True,
    )
    conn.create_function(
        "serato_raw_key_string_to_key_type",
        1,
        _serato_raw_key_string_to_key_type,
        deterministic=True,
    )


def is_serato_running() -> bool:
    return serato_process.is_serato_running()


def _load_json(path: Path) -> list[Any]:
    if not path.is_file():
        return []
    try:
        with path.open("r", encoding="utf-8") as src:
            value = json.load(src)
        return value if isinstance(value, list) else []
    except Exception:
        return []


def _save_json(path: Path, value: list[Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as dst:
        json.dump(value, dst, ensure_ascii=False, indent=2)
    temp_path.replace(path)


@contextmanager
def pending_queue_lock():
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    with PENDING_QUEUE_LOCK_FILE.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _load_new_import_state() -> dict[str, dict[str, Any]]:
    if not NEW_IMPORT_STATE_FILE.is_file():
        return {}
    try:
        with NEW_IMPORT_STATE_FILE.open("r", encoding="utf-8") as src:
            value = json.load(src)
    except Exception:
        return {}
    if not isinstance(value, dict):
        return {}
    return {
        str(portable_id): record
        for portable_id, record in value.items()
        if isinstance(record, dict)
    }


def _save_new_import_state(state: dict[str, dict[str, Any]]) -> None:
    NEW_IMPORT_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp_path = NEW_IMPORT_STATE_FILE.with_suffix(".json.tmp")
    with temp_path.open("w", encoding="utf-8") as dst:
        json.dump(state, dst, ensure_ascii=False, indent=2)
    temp_path.replace(NEW_IMPORT_STATE_FILE)


def _record_new_import(portable_id: str) -> None:
    state = _load_new_import_state()
    record = state.setdefault(portable_id, {})
    record.setdefault("imported_at", _now())
    _save_new_import_state(state)


def _mark_new_import_processed(
    portable_ids: set[str],
    field_name: str,
) -> None:
    if not portable_ids:
        return
    state = _load_new_import_state()
    timestamp = _now()
    for portable_id in portable_ids:
        record = state.setdefault(portable_id, {})
        record.setdefault("imported_at", timestamp)
        record[field_name] = timestamp
    _save_new_import_state(state)


def _pending_new_imports(field_name: str) -> set[str]:
    return {
        portable_id
        for portable_id, record in _load_new_import_state().items()
        if not record.get(field_name)
    }


def _normalized_target_bpm(
    master_bpm: Any,
    root_bpm: Any,
    embedded_bpms: list[float],
    threshold: float = BPM_DOUBLE_THRESHOLD,
) -> float | None:
    known_values = [
        float(value)
        for value in (master_bpm, root_bpm, *embedded_bpms)
        if value is not None and float(value) > 0
    ]
    if not known_values:
        return None

    low_bpm = min(known_values)
    high_bpm = max(known_values)
    ratio = high_bpm / low_bpm if low_bpm > 0 else 0
    if 1.8 <= ratio <= 2.2:
        return round(high_bpm, 2)
    if low_bpm <= threshold:
        return round(low_bpm * 2.0, 2)
    return round(low_bpm, 2)


def _portable_id(file_path: Path) -> str:
    return file_path.resolve().as_posix().lstrip("/")


def _file_stem(path: str) -> str:
    return Path(path).name


def _backup_database(db_path: Path) -> Path:
    if not db_path.is_file():
        raise FileNotFoundError(db_path)
    config.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = config.BACKUP_DIR / f"{db_path.stem}-{stamp}.sqlite"
    src = sqlite3.connect(str(db_path), timeout=2)
    dst = sqlite3.connect(str(backup))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return backup


def _root_revision(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT revision FROM serato LIMIT 1").fetchone()
    return int(row[0]) if row else 0


def _ensure_root_named_container(
    conn: sqlite3.Connection,
    name: str,
    list_order: int | None = None,
) -> int:
    row = conn.execute(
        """
        SELECT id
        FROM container
        WHERE parent_id = ? AND name = ? AND type = ?
        LIMIT 1
        """,
        (ROOT_LIBRARY_CONTAINER_ID, name, CRATE_TYPE),
    ).fetchone()
    if row:
        if list_order is not None:
            conn.execute(
                "UPDATE container SET list_order = ? WHERE id = ?",
                (list_order, int(row[0])),
            )
        return int(row[0])

    if list_order is None:
        list_order = conn.execute(
            """
            SELECT COALESCE(MAX(list_order), 0) + 1
            FROM container
            WHERE parent_id = ?
            """,
            (ROOT_LIBRARY_CONTAINER_ID,),
        ).fetchone()[0]
    revision = _root_revision(conn)
    cursor = conn.execute(
        """
        INSERT INTO container (
            revision, parent_id, name, type, list_order, space_id,
            time_added, expanded, portable_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 0, '')
        """,
        (
            revision,
            ROOT_LIBRARY_CONTAINER_ID,
            name,
            CRATE_TYPE,
            list_order,
            ROOT_LIBRARY_SPACE_ID,
            _now(),
        ),
    )
    return int(cursor.lastrowid)


def _ensure_master_named_container(
    conn: sqlite3.Connection,
    name: str,
    list_order: int | None = None,
) -> int:
    row = conn.execute(
        """
        SELECT id
        FROM container
        WHERE parent_id = ? AND name = ? AND type = ?
        LIMIT 1
        """,
        (MASTER_LIBRARY_CONTAINER_ID, name, CRATE_TYPE),
    ).fetchone()
    if row:
        if list_order is not None:
            conn.execute(
                "UPDATE container SET list_order = ? WHERE id = ?",
                (list_order, int(row[0])),
            )
        return int(row[0])

    if list_order is None:
        list_order = conn.execute(
            """
            SELECT COALESCE(MAX(list_order), 0) + 1
            FROM container
            WHERE parent_id = ?
            """,
            (MASTER_LIBRARY_CONTAINER_ID,),
        ).fetchone()[0]
    cursor = conn.execute(
        """
        INSERT INTO container (
            parent_id, name, type, list_order, space_id,
            time_added, expanded, portable_id
        )
        VALUES (?, ?, ?, ?, ?, ?, 0, '')
        """,
        (
            MASTER_LIBRARY_CONTAINER_ID,
            name,
            CRATE_TYPE,
            list_order,
            MASTER_LIBRARY_SPACE_ID,
            _now(),
        ),
    )
    return int(cursor.lastrowid)


def _ensure_root_container(
    conn: sqlite3.Connection, revision: int
) -> int:
    del revision
    return _ensure_root_named_container(conn, config.SERATO_CRATE_NAME)


def _ensure_master_container(conn: sqlite3.Connection) -> int:
    return _ensure_master_named_container(conn, config.SERATO_CRATE_NAME)


def _root_asset_by_portable(conn: sqlite3.Connection, portable_id: str) -> int | None:
    row = conn.execute(
        "SELECT id FROM asset WHERE portable_id = ? LIMIT 1",
        (portable_id,),
    ).fetchone()
    return int(row[0]) if row else None


def _master_asset_by_portable(
    conn: sqlite3.Connection, portable_id: str
) -> int | None:
    row = conn.execute(
        """
        SELECT id
        FROM asset
        WHERE portable_id = ? AND location_id = ?
        LIMIT 1
        """,
        (portable_id, LOCAL_LOCATION_ID),
    ).fetchone()
    return int(row[0]) if row else None


def _root_space_asset(
    conn: sqlite3.Connection, asset_id: int
) -> int | None:
    row = conn.execute(
        """
        SELECT id
        FROM space_asset
        WHERE asset_id = ? AND space_id = ?
        LIMIT 1
        """,
        (asset_id, ROOT_LIBRARY_SPACE_ID),
    ).fetchone()
    return int(row[0]) if row else None


def _master_space_asset(
    conn: sqlite3.Connection, asset_id: int
) -> int | None:
    row = conn.execute(
        """
        SELECT id
        FROM space_asset
        WHERE asset_id = ? AND space_id = ?
        LIMIT 1
        """,
        (asset_id, MASTER_LIBRARY_SPACE_ID),
    ).fetchone()
    return int(row[0]) if row else None


def _insert_root_asset(
    conn: sqlite3.Connection,
    revision: int,
    track: dict[str, Any],
    portable_id: str,
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO asset (
            revision, portable_id, file_name, file_size, file_bit_rate,
            file_sample_rate, type, format, artist, name, album,
            length_sec, length_ms, time_added, time_modified
        )
        VALUES (?, ?, ?, ?, ?, ?, 'audio', ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            revision,
            portable_id,
            _file_stem(track["file_path"]),
            int(track["file_size"]),
            float(track["bit_rate"]),
            float(track["sample_rate"]),
            track["format"],
            track["artist"],
            track["title"],
            track.get("album", ""),
            int(track.get("length_sec", 0)),
            int(track.get("length_ms", 0)),
            _now(),
            _now(),
        ),
    )
    return int(cursor.lastrowid)


def _insert_master_asset(
    conn: sqlite3.Connection,
    root_asset_id: int,
    track: dict[str, Any],
    portable_id: str,
) -> int:
    file_name = _file_stem(track["file_path"])
    title = track["title"]
    artist = track["artist"]
    album = track.get("album", "")
    cursor = conn.execute(
        """
        INSERT INTO asset (
            external_id, location_id, portable_id, file_name, file_size,
            file_bit_rate, file_sample_rate, type, format, artist, name,
            album, length_sec, length_ms, time_added, time_modified,
            file_name_norm, name_norm, artist_norm, album_norm,
            genre_norm, comments_norm, label_norm, remixer_norm,
            grouping_norm, composer_norm, year_norm, key_norm
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 'audio', ?, ?, ?, ?, ?, ?, ?, ?,
                lower(?), lower(?), lower(?), lower(?),
                '', '', '', '', '', '', '', '')
        """,
        (
            root_asset_id,
            LOCAL_LOCATION_ID,
            portable_id,
            file_name,
            int(track["file_size"]),
            float(track["bit_rate"]),
            float(track["sample_rate"]),
            track["format"],
            artist,
            title,
            album,
            int(track.get("length_sec", 0)),
            int(track.get("length_ms", 0)),
            _now(),
            _now(),
            file_name,
            title,
            artist,
            album,
        ),
    )
    return int(cursor.lastrowid)


def _root_space_asset_id(
    conn: sqlite3.Connection, asset_id: int
) -> int:
    existing = _root_space_asset(conn, asset_id)
    if existing is not None:
        return existing
    cursor = conn.execute(
        "INSERT INTO space_asset (asset_id, space_id) VALUES (?, ?)",
        (asset_id, ROOT_LIBRARY_SPACE_ID),
    )
    return int(cursor.lastrowid)


def _master_space_asset_id(
    conn: sqlite3.Connection, asset_id: int
) -> int:
    existing = _master_space_asset(conn, asset_id)
    if existing is not None:
        return existing
    cursor = conn.execute(
        "INSERT INTO space_asset (asset_id, space_id) VALUES (?, ?)",
        (asset_id, MASTER_LIBRARY_SPACE_ID),
    )
    return int(cursor.lastrowid)


def _root_container_asset_id(
    conn: sqlite3.Connection,
    revision: int,
    container_id: int,
    space_asset_id: int,
) -> int:
    row = conn.execute(
        """
        SELECT id
        FROM container_asset
        WHERE container_id = ? AND space_asset_id = ?
        LIMIT 1
        """,
        (container_id, space_asset_id),
    ).fetchone()
    if row:
        return int(row[0])

    list_order = conn.execute(
        """
        SELECT COALESCE(MAX(list_order), 0) + 1
        FROM container_asset
        WHERE container_id = ?
        """,
        (container_id,),
    ).fetchone()[0]
    cursor = conn.execute(
        """
        INSERT INTO container_asset (
            revision, container_id, space_asset_id, list_order, time_added
        )
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            revision,
            container_id,
            space_asset_id,
            list_order,
            _now(),
        ),
    )
    return int(cursor.lastrowid)


def _master_location_container_id(
    conn: sqlite3.Connection,
    container_id: int,
    root_container_id: int,
) -> int:
    row = conn.execute(
        """
        SELECT id
        FROM location_container
        WHERE container_id = ? AND location_id = ?
        LIMIT 1
        """,
        (container_id, LOCAL_LOCATION_ID),
    ).fetchone()
    if row:
        return int(row[0])
    cursor = conn.execute(
        """
        INSERT INTO location_container (
            container_id, location_id, external_container_id
        )
        VALUES (?, ?, ?)
        """,
        (container_id, LOCAL_LOCATION_ID, root_container_id),
    )
    return int(cursor.lastrowid)


def _master_container_asset_id(
    conn: sqlite3.Connection,
    asset_id: int,
    location_container_id: int,
    space_asset_id: int,
    root_container_asset_id: int,
) -> int:
    row = conn.execute(
        """
        SELECT id
        FROM container_asset
        WHERE asset_id = ? AND location_container_id = ?
        LIMIT 1
        """,
        (asset_id, location_container_id),
    ).fetchone()
    if row:
        return int(row[0])

    list_order = conn.execute(
        """
        SELECT COALESCE(MAX(list_order), 0) + 1
        FROM container_asset
        WHERE location_container_id = ?
        """,
        (location_container_id,),
    ).fetchone()[0]
    cursor = conn.execute(
        """
        INSERT INTO container_asset (
            asset_id, location_container_id, space_asset_id,
            external_container_asset_id, list_order, time_added
        )
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            asset_id,
            location_container_id,
            space_asset_id,
            root_container_asset_id,
            list_order,
            _now(),
        ),
    )
    return int(cursor.lastrowid)


def _bump_location_revision(conn: sqlite3.Connection) -> None:
    conn.execute(
        "UPDATE location SET revision = revision + 1 WHERE id = ?",
        (LOCAL_LOCATION_ID,),
    )


def _sync_root_revision(
    root_conn: sqlite3.Connection,
    master_conn: sqlite3.Connection,
) -> None:
    row = master_conn.execute(
        "SELECT revision FROM location WHERE id = ?",
        (LOCAL_LOCATION_ID,),
    ).fetchone()
    if row:
        root_conn.execute(
            "UPDATE serato SET revision = ?",
            (int(row[0]),),
        )


def _container_id_by_name(conn: sqlite3.Connection, name: str) -> int | None:
    row = conn.execute(
        """
        SELECT id
        FROM container
        WHERE name = ? AND type = ?
        ORDER BY id
        LIMIT 1
        """,
        (name, CRATE_TYPE),
    ).fetchone()
    return int(row[0]) if row else None


def _update_bpm_tags_if_supported(path: Path, new_bpm: float) -> bool:
    if path.suffix.lower() not in {".mp3", ".flac"}:
        return True
    try:
        bpm_tags.update_embedded_bpm(path, new_bpm)
        return True
    except Exception:
        return False


def _add_one_track(track: dict[str, Any]) -> None:
    file_path = Path(track["file_path"])
    portable_id = _portable_id(file_path)

    root_conn = sqlite3.connect(config.SERATO_ROOT_DB)
    master_conn = sqlite3.connect(config.SERATO_MASTER_DB)
    created_asset = False
    try:
        _register_master_functions(master_conn)
        root_conn.execute("BEGIN IMMEDIATE")
        master_conn.execute("BEGIN IMMEDIATE")

        root_revision = _root_revision(root_conn)
        root_container_id = _ensure_root_container(root_conn, root_revision)
        master_container_id = _ensure_master_container(master_conn)

        root_asset_id = _root_asset_by_portable(root_conn, portable_id)
        if root_asset_id is None:
            created_asset = True
            root_asset_id = _insert_root_asset(
                root_conn, root_revision, track, portable_id
            )

        root_space_asset_id = _root_space_asset_id(root_conn, root_asset_id)
        root_container_asset_id = _root_container_asset_id(
            root_conn,
            root_revision,
            root_container_id,
            root_space_asset_id,
        )

        master_asset_id = _master_asset_by_portable(master_conn, portable_id)
        if master_asset_id is None:
            created_asset = True
            master_asset_id = _insert_master_asset(
                master_conn,
                root_asset_id,
                track,
                portable_id,
            )

        master_space_asset_id = _master_space_asset_id(
            master_conn, master_asset_id
        )
        location_container_id = _master_location_container_id(
            master_conn, master_container_id, root_container_id
        )
        _master_container_asset_id(
            master_conn,
            master_asset_id,
            location_container_id,
            master_space_asset_id,
            root_container_asset_id,
        )
        _bump_location_revision(master_conn)
        _sync_root_revision(root_conn, master_conn)

        root_conn.commit()
        master_conn.commit()
    except Exception:
        root_conn.rollback()
        master_conn.rollback()
        raise
    finally:
        root_conn.close()
        master_conn.close()

    if created_asset:
        _record_new_import(portable_id)


def backup_databases() -> list[Path]:
    return [
        _backup_database(config.SERATO_MASTER_DB),
        _backup_database(config.SERATO_ROOT_DB),
    ]


def create_artist_crate(
    artists: list[str],
    crate_name: str,
    apply: bool = True,
) -> dict[str, Any]:
    names = [str(name).strip() for name in artists if str(name).strip()]
    if not names or not crate_name.strip():
        return {
            "ok": False,
            "reason": "artist_and_crate_required",
        }
    patterns = [
        re.compile(
            rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])",
            re.IGNORECASE,
        )
        for name in names
    ]
    if not apply:
        import recommendations

        conn = recommendations._connect_readonly(config.SERATO_MASTER_DB)
        try:
            rows = conn.execute(
                """
                SELECT id, portable_id, name, artist, bpm
                FROM asset
                WHERE location_id = ?
                  AND is_missing = 0
                  AND portable_id NOT LIKE 'streaming://%'
                ORDER BY artist, name, portable_id
                """,
                (LOCAL_LOCATION_ID,),
            ).fetchall()
        finally:
            conn.close()
        preview = []
        seen: set[str] = set()
        for asset_id, portable_id, name, artist, bpm in rows:
            artist_text = str(artist or "")
            if not any(pattern.search(artist_text) for pattern in patterns):
                continue
            portable_id = str(portable_id or "")
            if not portable_id or portable_id in seen:
                continue
            file_path = Path("/") / portable_id.lstrip("/")
            if not file_path.is_file():
                continue
            seen.add(portable_id)
            preview.append(
                {
                    "asset_id": int(asset_id),
                    "portable_id": portable_id,
                    "name": str(name or file_path.stem),
                    "artist": artist_text,
                    "bpm": float(bpm or 0.0),
                }
            )
        return {
            "ok": True,
            "apply": False,
            "artists": names,
            "crate": crate_name,
            "matched": len(preview),
            "tracks": preview,
        }
    if is_serato_running():
        return {
            "ok": False,
            "reason": "serato_running",
            "error": "请先完全退出 Serato，再创建和写入 Crate。",
        }
    master_conn = sqlite3.connect(config.SERATO_MASTER_DB, timeout=10)
    root_conn = sqlite3.connect(config.SERATO_ROOT_DB, timeout=10)
    try:
        _register_master_functions(master_conn)
        rows = master_conn.execute(
            """
            SELECT id, portable_id, name, artist, bpm
            FROM asset
            WHERE location_id = ?
              AND is_missing = 0
              AND portable_id NOT LIKE 'streaming://%'
            ORDER BY artist, name, portable_id
            """,
            (LOCAL_LOCATION_ID,),
        ).fetchall()
        matched: list[tuple[int, str, int]] = []
        seen: set[str] = set()
        skipped: list[dict[str, Any]] = []
        for asset_id, portable_id, name, artist, bpm in rows:
            artist_text = str(artist or "")
            if not any(pattern.search(artist_text) for pattern in patterns):
                continue
            portable_id = str(portable_id or "")
            if not portable_id or portable_id in seen:
                continue
            file_path = Path("/") / portable_id.lstrip("/")
            if not file_path.is_file():
                skipped.append(
                    {
                        "portable_id": portable_id,
                        "name": str(name or file_path.stem),
                        "reason": "file_missing",
                    }
                )
                continue
            root_row = root_conn.execute(
                "SELECT id FROM asset WHERE portable_id = ? LIMIT 1",
                (portable_id,),
            ).fetchone()
            if root_row is None:
                skipped.append(
                    {
                        "portable_id": portable_id,
                        "name": str(name or file_path.stem),
                        "reason": "root_asset_missing",
                    }
                )
                continue
            seen.add(portable_id)
            matched.append(
                (int(asset_id), portable_id, int(root_row[0]))
            )
        if not matched:
            return {
                "ok": True,
                "apply": True,
                "artists": names,
                "crate": crate_name,
                "matched": 0,
                "added": 0,
                "existing": 0,
                "skipped": skipped,
                "backups": [],
            }
        backups = [str(path) for path in backup_databases()]
        master_conn.execute("BEGIN IMMEDIATE")
        root_conn.execute("BEGIN IMMEDIATE")
        root_revision = _root_revision(root_conn)
        master_crate_id = _ensure_master_named_container(
            master_conn,
            crate_name,
        )
        root_crate_id = _ensure_root_named_container(
            root_conn,
            crate_name,
        )
        location_container_id = _master_location_container_id(
            master_conn,
            master_crate_id,
            root_crate_id,
        )
        added = 0
        existing = 0
        for master_asset_id, _portable_id, root_asset_id in matched:
            master_space_id = _master_space_asset_id(
                master_conn,
                master_asset_id,
            )
            root_space_id = _root_space_asset_id(
                root_conn,
                root_asset_id,
            )
            root_link = root_conn.execute(
                """
                SELECT id
                FROM container_asset
                WHERE container_id = ? AND space_asset_id = ?
                LIMIT 1
                """,
                (root_crate_id, root_space_id),
            ).fetchone()
            root_container_asset_id = (
                int(root_link[0])
                if root_link
                else _root_container_asset_id(
                    root_conn,
                    root_revision,
                    root_crate_id,
                    root_space_id,
                )
            )
            master_link = master_conn.execute(
                """
                SELECT id, external_container_asset_id
                FROM container_asset
                WHERE location_container_id = ? AND space_asset_id = ?
                LIMIT 1
                """,
                (location_container_id, master_space_id),
            ).fetchone()
            if master_link:
                master_conn.execute(
                    """
                    UPDATE container_asset
                    SET external_container_asset_id = ?
                    WHERE id = ?
                    """,
                    (root_container_asset_id, int(master_link[0])),
                )
                existing += 1
            else:
                _master_container_asset_id(
                    master_conn,
                    master_asset_id,
                    location_container_id,
                    master_space_id,
                    root_container_asset_id,
                )
                added += 1
        if added or existing:
            _bump_location_revision(master_conn)
            _sync_root_revision(root_conn, master_conn)
        root_conn.commit()
        master_conn.commit()
        return {
            "ok": True,
            "apply": True,
            "artists": names,
            "crate": crate_name,
            "matched": len(matched),
            "added": added,
            "existing": existing,
            "skipped": skipped,
            "backups": backups,
            "master_container_id": int(master_crate_id),
            "root_container_id": int(root_crate_id),
        }
    except Exception as exc:
        root_conn.rollback()
        master_conn.rollback()
        return {
            "ok": False,
            "reason": "artist_crate_failed",
            "error": str(exc),
        }
    finally:
        root_conn.close()
        master_conn.close()


def _sync_pending_unlocked() -> str:
    if is_serato_running():
        return "skipped_serato_running"

    pending = _load_json(config.PENDING_SERATO_FILE)
    if not pending:
        return "nothing_to_sync"

    backup_databases()
    failed: list[Any] = []
    synced: list[Any] = []

    for track in pending:
        try:
            _add_one_track(track)
            synced.append(track)
        except Exception:
            failed.append(track)

    _save_json(config.PENDING_SERATO_FILE, failed)
    return f"synced_{len(synced)}_failed_{len(failed)}"


def sync_pending() -> str:
    with serato_write_lock():
        return _sync_pending_unlocked()


def double_low_bpm_in_new_crate(
    threshold: float = BPM_DOUBLE_THRESHOLD,
    file_name_filter: str | None = None,
    portable_ids: set[str] | None = None,
) -> str:
    if is_serato_running():
        return "bpm_fix_serato_running"

    pending_portable_ids = (
        set(portable_ids)
        if portable_ids is not None
        else _pending_new_imports("bpm_processed_at")
    )
    if not pending_portable_ids:
        return "nothing_to_fix"

    root_conn = sqlite3.connect(config.SERATO_ROOT_DB)
    master_conn = sqlite3.connect(config.SERATO_MASTER_DB)
    try:
        query = """
            SELECT DISTINCT a.id, a.portable_id, a.bpm, a.file_name
            FROM asset a
            JOIN container_asset ca ON ca.asset_id = a.id
            JOIN location_container lc ON lc.id = ca.location_container_id
            JOIN container c ON c.id = lc.container_id
            WHERE a.location_id = ?
              AND c.type = ?
              AND c.name = ?
              AND c.parent_id = ?
        """
        parameters: list[Any] = [
            LOCAL_LOCATION_ID,
            CRATE_TYPE,
            config.SERATO_CRATE_NAME,
            MASTER_LIBRARY_CONTAINER_ID,
        ]
        if file_name_filter:
            query += " AND a.file_name = ?"
            parameters.append(file_name_filter)
        master_rows = master_conn.execute(query, parameters).fetchall()

        updates: list[tuple[int, int | None, float, str, str]] = []
        already_normalized: set[str] = set()
        for master_id, portable_id, master_bpm, file_name in master_rows:
            portable_id = str(portable_id or "")
            if portable_id not in pending_portable_ids:
                continue

            file_path = Path("/") / portable_id.lstrip("/")
            root_row = root_conn.execute(
                "SELECT id, bpm FROM asset WHERE portable_id = ? LIMIT 1",
                (portable_id,),
            ).fetchone()
            root_id = int(root_row[0]) if root_row else None
            root_bpm = float(root_row[1] or 0) if root_row else 0.0
            master_bpm_value = float(master_bpm or 0)
            try:
                embedded_bpms = bpm_tags.read_embedded_bpms(file_path)
            except Exception:
                embedded_bpms = []

            target_bpm = _normalized_target_bpm(
                master_bpm_value,
                root_bpm,
                embedded_bpms,
                threshold,
            )
            if target_bpm is None:
                continue

            known_values = [
                master_bpm_value,
                root_bpm,
                *embedded_bpms,
            ]
            if all(
                value <= 0 or abs(float(value) - target_bpm) < 0.01
                for value in known_values
            ):
                already_normalized.add(portable_id)
                continue

            updates.append(
                (
                    int(master_id),
                    root_id,
                    target_bpm,
                    str(file_name or ""),
                    str(portable_id or ""),
                )
            )

        if not updates and not already_normalized:
            return "nothing_to_fix"

        if updates:
            backup_databases()
        tag_updates: list[tuple[int, int | None, float, str, str]] = []
        for master_id, root_id, new_bpm, file_name, portable_id in updates:
            file_path = Path("/") / portable_id
            if not _update_bpm_tags_if_supported(file_path, new_bpm):
                continue
            tag_updates.append(
                (master_id, root_id, new_bpm, file_name, portable_id)
            )

        if updates and not tag_updates:
            return "bpm_fix_file_failed"

        fixed = 0
        processed_portable_ids = set(already_normalized)
        if tag_updates:
            root_conn.execute("BEGIN IMMEDIATE")
            master_conn.execute("BEGIN IMMEDIATE")

            revision_row = master_conn.execute(
                "SELECT revision FROM location WHERE id = ?",
                (LOCAL_LOCATION_ID,),
            ).fetchone()
            revision = int(revision_row[0]) if revision_row else 0

            for (
                master_id,
                root_id,
                new_bpm,
                _file_name,
                portable_id,
            ) in tag_updates:
                master_conn.execute(
                    "UPDATE asset SET bpm = ? WHERE id = ?",
                    (new_bpm, master_id),
                )
                if root_id is not None:
                    root_conn.execute(
                        "UPDATE asset SET bpm = ?, revision = ? WHERE id = ?",
                        (new_bpm, revision, root_id),
                    )
                fixed += 1
                processed_portable_ids.add(portable_id)

            master_conn.execute(
                "UPDATE location SET revision = ? WHERE id = ?",
                (revision + 1, LOCAL_LOCATION_ID),
            )
            root_conn.execute(
                "UPDATE serato SET revision = ?",
                (revision + 1,),
            )

            root_conn.commit()
            master_conn.commit()

        _mark_new_import_processed(
            processed_portable_ids,
            "bpm_processed_at",
        )
        return f"bpm_fixed_{fixed}"
    except sqlite3.OperationalError:
        root_conn.rollback()
        master_conn.rollback()
        return "bpm_fix_locked"
    except Exception:
        root_conn.rollback()
        master_conn.rollback()
        return "bpm_fix_failed"
    finally:
        root_conn.close()
        master_conn.close()


def pending_sync_count() -> int:
    pending = _load_json(config.PENDING_SERATO_FILE)
    return len(pending) if isinstance(pending, list) else 0


def _new_crate_local_assets(
    master_conn: sqlite3.Connection,
) -> dict[str, tuple[float, int]]:
    rows = master_conn.execute(
        """
        SELECT DISTINCT a.portable_id, a.bpm, a.analysis_flags
        FROM asset a
        JOIN container_asset ca ON ca.asset_id = a.id
        JOIN location_container lc ON lc.id = ca.location_container_id
        JOIN container c ON c.id = lc.container_id
        WHERE a.location_id = ?
          AND c.type = ?
          AND c.name = ?
          AND c.parent_id = ?
          AND a.is_missing = 0
        """,
        (
            LOCAL_LOCATION_ID,
            CRATE_TYPE,
            config.SERATO_CRATE_NAME,
            MASTER_LIBRARY_CONTAINER_ID,
        ),
    ).fetchall()
    return {
        str(portable_id or ""): (float(bpm or 0), int(flags or 0))
        for portable_id, bpm, flags in rows
        if portable_id
    }


def _staging_container_id(
    conn: sqlite3.Connection,
    parent_id: int,
) -> int | None:
    row = conn.execute(
        """
        SELECT id
        FROM container
        WHERE parent_id = ? AND name = ? AND type = ?
        ORDER BY id
        LIMIT 1
        """,
        (parent_id, config.ANALYSIS_STAGING_CRATE_NAME, CRATE_TYPE),
    ).fetchone()
    return int(row[0]) if row else None


def auto_pipeline_status(serato_running: bool | None = None) -> dict[str, Any]:
    """Return read-only state for the V2 automatic Serato workflow."""
    running = is_serato_running() if serato_running is None else serato_running
    pending_sync = pending_sync_count()
    state = _load_new_import_state()
    pending_analysis = 0
    unanalyzed = 0
    analyzed = 0
    staging_exists = False
    staged_count = 0

    try:
        db_uri = config.SERATO_MASTER_DB.as_uri() + "?mode=ro"
        conn = sqlite3.connect(db_uri, uri=True, timeout=2)
        try:
            assets = _new_crate_local_assets(conn)
            for portable_id, (bpm, flags) in assets.items():
                record = state.get(portable_id)
                if not record:
                    continue
                if not record.get("bpm_processed_at"):
                    pending_analysis += 1
                    if bpm > 0 or flags != 0:
                        analyzed += 1
                    else:
                        unanalyzed += 1

            staging_id = _staging_container_id(conn, MASTER_LIBRARY_CONTAINER_ID)
            if staging_id is not None:
                staging_exists = True
                row = conn.execute(
                    """
                    SELECT COUNT(*)
                    FROM container_asset ca
                    JOIN location_container lc ON lc.id = ca.location_container_id
                    WHERE lc.container_id = ? AND lc.location_id = ?
                    """,
                    (staging_id, LOCAL_LOCATION_ID),
                ).fetchone()
                staged_count = int(row[0] or 0) if row else 0
        finally:
            conn.close()
    except sqlite3.Error:
        pass

    return {
        "ok": True,
        "serato_running": running,
        "pending_sync": pending_sync,
        "pending_analysis": pending_analysis,
        "unanalyzed": unanalyzed,
        "analyzed": analyzed,
        "staging_exists": staging_exists,
        "staged_count": staged_count,
    }


def _delete_container_side_rows(
    conn: sqlite3.Connection,
    container_id: int,
) -> None:
    existing_tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    for table in (
        "container_asset_list_columns",
        "dj_container_metadata",
        "smart_crate_rules",
        "expanded_container_backup",
    ):
        if table not in existing_tables:
            continue
        column = "container_id"
        try:
            conn.execute(
                f"DELETE FROM {table} WHERE {column} = ?",
                (container_id,),
            )
        except sqlite3.Error:
            continue


def _stage_pending_for_analysis_unlocked() -> int:
    pending_ids = _pending_new_imports("bpm_processed_at")
    if not pending_ids:
        return 0

    root_conn = sqlite3.connect(config.SERATO_ROOT_DB)
    master_conn = sqlite3.connect(config.SERATO_MASTER_DB)
    try:
        _register_master_functions(master_conn)
        root_conn.execute("PRAGMA foreign_keys = ON")
        master_conn.execute("PRAGMA foreign_keys = ON")

        assets = _new_crate_local_assets(master_conn)
        stage_portable_ids = [
            portable_id
            for portable_id in assets
            if portable_id in pending_ids
        ]
        if not stage_portable_ids:
            return 0

        backup_databases()
        root_conn.execute("BEGIN IMMEDIATE")
        master_conn.execute("BEGIN IMMEDIATE")

        root_revision = _root_revision(root_conn)
        root_container_id = _ensure_root_named_container(
            root_conn,
            config.ANALYSIS_STAGING_CRATE_NAME,
            list_order=0,
        )
        master_container_id = _ensure_master_named_container(
            master_conn,
            config.ANALYSIS_STAGING_CRATE_NAME,
            list_order=0,
        )
        location_container_id = _master_location_container_id(
            master_conn,
            master_container_id,
            root_container_id,
        )
        root_conn.execute(
            "DELETE FROM container_asset WHERE container_id = ?",
            (root_container_id,),
        )
        master_conn.execute(
            "DELETE FROM container_asset WHERE location_container_id = ?",
            (location_container_id,),
        )

        staged = 0
        for portable_id in stage_portable_ids:
            root_asset_id = _root_asset_by_portable(root_conn, portable_id)
            master_asset_id = _master_asset_by_portable(
                master_conn, portable_id
            )
            if root_asset_id is None or master_asset_id is None:
                continue
            root_space_id = _root_space_asset_id(root_conn, root_asset_id)
            master_space_id = _master_space_asset_id(
                master_conn, master_asset_id
            )
            root_container_asset_id = _root_container_asset_id(
                root_conn,
                root_revision,
                root_container_id,
                root_space_id,
            )
            _master_container_asset_id(
                master_conn,
                master_asset_id,
                location_container_id,
                master_space_id,
                root_container_asset_id,
            )
            staged += 1

        if staged:
            _bump_location_revision(master_conn)
            _sync_root_revision(root_conn, master_conn)
        root_conn.commit()
        master_conn.commit()
        return staged
    except Exception:
        root_conn.rollback()
        master_conn.rollback()
        raise
    finally:
        root_conn.close()
        master_conn.close()


def _remove_staging_crate_unlocked() -> bool:
    root_conn = sqlite3.connect(config.SERATO_ROOT_DB)
    master_conn = sqlite3.connect(config.SERATO_MASTER_DB)
    try:
        root_conn.execute("PRAGMA foreign_keys = ON")
        master_conn.execute("PRAGMA foreign_keys = ON")
        root_id = _staging_container_id(
            root_conn, ROOT_LIBRARY_CONTAINER_ID
        )
        master_id = _staging_container_id(
            master_conn, MASTER_LIBRARY_CONTAINER_ID
        )
        if root_id is None and master_id is None:
            return False

        backup_databases()
        root_conn.execute("BEGIN IMMEDIATE")
        master_conn.execute("BEGIN IMMEDIATE")

        if root_id is not None:
            root_conn.execute(
                "DELETE FROM container_asset WHERE container_id = ?",
                (root_id,),
            )
            _delete_container_side_rows(root_conn, root_id)
            root_conn.execute("DELETE FROM container WHERE id = ?", (root_id,))

        if master_id is not None:
            location_rows = master_conn.execute(
                "SELECT id FROM location_container WHERE container_id = ?",
                (master_id,),
            ).fetchall()
            for (location_container_id,) in location_rows:
                master_conn.execute(
                    """
                    DELETE FROM container_asset
                    WHERE location_container_id = ?
                    """,
                    (int(location_container_id),),
                )
            master_conn.execute(
                "DELETE FROM location_container WHERE container_id = ?",
                (master_id,),
            )
            _delete_container_side_rows(master_conn, master_id)
            master_conn.execute(
                "DELETE FROM container WHERE id = ?",
                (master_id,),
            )

        _bump_location_revision(master_conn)
        _sync_root_revision(root_conn, master_conn)
        root_conn.commit()
        master_conn.commit()
        return True
    except Exception:
        root_conn.rollback()
        master_conn.rollback()
        raise
    finally:
        root_conn.close()
        master_conn.close()


def _reconcile_unresolved_new_imports_unlocked() -> int:
    state = _load_new_import_state()
    if not state:
        return 0

    changed = 0
    timestamp = _now()
    conn = sqlite3.connect(config.SERATO_MASTER_DB)
    try:
        for portable_id, record in state.items():
            if record.get("bpm_processed_at"):
                continue
            row = conn.execute(
                """
                SELECT bpm, analysis_flags, is_missing
                FROM asset
                WHERE location_id = ? AND portable_id = ?
                LIMIT 1
                """,
                (LOCAL_LOCATION_ID, portable_id),
            ).fetchone()
            if not row or int(row[2] or 0):
                continue
            bpm = float(row[0] or 0)
            analysis_flags = int(row[1] or 0)
            if analysis_flags != 0 and bpm <= 0:
                record["bpm_processed_at"] = timestamp
                record["bpm_unresolved"] = True
                changed += 1
    finally:
        conn.close()

    if changed:
        _save_new_import_state(state)
    return changed


def auto_stage_pending() -> dict[str, Any]:
    """Sync converted files, then stage only pending new imports for Serato analysis."""
    if is_serato_running():
        return {"ok": False, "reason": "serato_running"}
    with serato_write_lock():
        sync_result = _sync_pending_unlocked()
        if is_serato_running():
            return {
                "ok": False,
                "reason": "serato_running",
                "sync_result": sync_result,
            }
        staged = _stage_pending_for_analysis_unlocked()
    status = auto_pipeline_status(serato_running=False)
    status.update(
        {
            "sync_result": sync_result,
            "staged_count_now": staged,
        }
    )
    return status


def auto_finish_pending() -> dict[str, Any]:
    """Normalize BPM, align BeatGrids, and remove staging."""
    if is_serato_running():
        return {"ok": False, "reason": "serato_running"}
    pending_ids = _pending_new_imports("bpm_processed_at")
    with serato_write_lock():
        bpm_result = double_low_bpm_in_new_crate()
    if bpm_result in {
        "bpm_fix_locked",
        "bpm_fix_failed",
        "bpm_fix_file_failed",
    }:
        return {
            "ok": False,
            "reason": "bpm_write_failed",
            "bpm_result": bpm_result,
        }
    beatgrid_result = repair_beatgrids_for_ids(pending_ids)
    if beatgrid_result.get("reason") == "serato_running":
        return {
            "ok": False,
            "reason": "serato_running",
            "beatgrid_result": beatgrid_result,
        }
    if beatgrid_result.get("invoked") and not beatgrid_result.get("ok"):
        return {
            "ok": False,
            "reason": "beatgrid_failed",
            "beatgrid_result": beatgrid_result,
        }
    with serato_write_lock():
        _mark_new_import_processed(pending_ids, "bpm_processed_at")
        staging_removed = _remove_staging_crate_unlocked()
        reconciled = _reconcile_unresolved_new_imports_unlocked()
    status = auto_pipeline_status(serato_running=False)
    status.update(
        {
            "bpm_result": bpm_result,
            "beatgrid_result": beatgrid_result,
            "staging_removed": staging_removed,
            "reconciled": reconciled,
        }
    )
    return status


def _pending_tracks() -> list[dict[str, Any]]:
    pending = _load_json(config.PENDING_SERATO_FILE)
    if not isinstance(pending, list):
        return []
    return [
        item
        for item in pending
        if isinstance(item, dict) and item.get("file_path")
    ]


def _ui_local_assets(conn: sqlite3.Connection) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    rows = conn.execute(
        """
        SELECT
            id, portable_id, file_name, name, artist, bpm,
            analysis_flags, is_missing
        FROM asset
        WHERE location_id = ?
        """,
        (LOCAL_LOCATION_ID,),
    ).fetchall()
    by_portable: dict[str, dict[str, Any]] = {}
    by_name: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        asset = {
            "id": int(row[0]),
            "portable_id": str(row[1] or ""),
            "file_name": str(row[2] or ""),
            "name": str(row[3] or ""),
            "artist": str(row[4] or ""),
            "bpm": float(row[5] or 0),
            "analysis_flags": int(row[6] or 0),
            "is_missing": int(row[7] or 0),
        }
        by_portable[asset["portable_id"]] = asset
        if asset["file_name"]:
            by_name.setdefault(asset["file_name"], []).append(asset)
    return by_portable, by_name


def _find_ui_asset(
    portable_id: str,
    file_name: str,
    by_portable: dict[str, dict[str, Any]],
    by_name: dict[str, list[dict[str, Any]]],
) -> dict[str, Any] | None:
    direct = by_portable.get(portable_id)
    if direct:
        return direct
    candidates = by_name.get(file_name, [])
    if len(candidates) == 1:
        return candidates[0]
    return None


def _new_crate_id(conn: sqlite3.Connection) -> int | None:
    row = conn.execute(
        """
        SELECT id
        FROM container
        WHERE parent_id = ? AND name = ? AND type = ?
        ORDER BY id
        LIMIT 1
        """,
        (MASTER_LIBRARY_CONTAINER_ID, config.SERATO_CRATE_NAME, CRATE_TYPE),
    ).fetchone()
    return int(row[0]) if row else None


def _new_crate_members(conn: sqlite3.Connection, crate_id: int) -> set[str]:
    rows = conn.execute(
        """
        SELECT DISTINCT a.portable_id
        FROM container_asset ca
        JOIN location_container lc ON lc.id = ca.location_container_id
        JOIN asset a ON a.id = ca.asset_id
        WHERE lc.location_id = ? AND lc.container_id = ?
        """,
        (LOCAL_LOCATION_ID, crate_id),
    ).fetchall()
    return {str(row[0]) for row in rows if row[0]}


def ui_pipeline_snapshot() -> dict[str, Any]:
    """Read-only plan for the open-Serato UI workflow.

    Nothing in Serato's SQLite databases is written here. The app reads this
    plan, uses Finder drag/drop and Serato's own UI, then verifies the result
    through the same read-only queries.
    """
    running = is_serato_running()
    pending = _pending_tracks()
    state = _load_new_import_state()
    items_by_pid: dict[str, dict[str, Any]] = {}

    try:
        conn = sqlite3.connect(
            config.SERATO_MASTER_DB.as_uri() + "?mode=ro",
            uri=True,
            timeout=2,
        )
        try:
            by_portable, by_name = _ui_local_assets(conn)
            crate_id = _new_crate_id(conn)
            new_members = (
                _new_crate_members(conn, crate_id)
                if crate_id is not None
                else set()
            )
        finally:
            conn.close()
    except sqlite3.Error:
        by_portable, by_name = {}, {}
        new_members = set()

    pending_by_pid: dict[str, dict[str, Any]] = {}
    for track in pending:
        file_path = Path(str(track.get("file_path", "")))
        if not file_path:
            continue
        portable_id = _portable_id(file_path)
        pending_by_pid[portable_id] = track

    candidate_pids = set(pending_by_pid)
    new_member_pids = {pid for pid in new_members if pid}
    for portable_id, record in state.items():
        if record.get("bpm_processed_at"):
            continue
        if portable_id in new_member_pids:
            candidate_pids.add(portable_id)

    for portable_id in candidate_pids:
        pending_track = pending_by_pid.get(portable_id, {})
        file_path = str(pending_track.get("file_path", ""))
        if not file_path:
            file_path = str(Path("/") / portable_id.lstrip("/"))
        file_name = Path(file_path).name
        asset = _find_ui_asset(
            portable_id, file_name, by_portable, by_name
        )
        db_portable_id = str(asset["portable_id"]) if asset else portable_id
        in_library = asset is not None
        in_new_crate = bool(asset and db_portable_id in new_members)
        analyzed = bool(
            asset
            and (
                int(asset["analysis_flags"]) != 0
                or float(asset["bpm"]) > 0
            )
        )
        bpm = float(asset["bpm"]) if asset else 0.0
        needs_bpm_fix = bool(analyzed and 0 < bpm <= BPM_DOUBLE_THRESHOLD)
        target_bpm = 0.0
        unresolved = False
        if analyzed:
            if bpm > 0:
                target_bpm = round(
                    bpm * 2.0 if bpm <= BPM_DOUBLE_THRESHOLD else bpm,
                    2,
                )
            else:
                unresolved = True

        item = {
            "portable_id": portable_id,
            "db_portable_id": db_portable_id,
            "file_path": file_path,
            "file_name": file_name,
            "title": str(asset["name"]) if asset else Path(file_path).stem,
            "artist": str(asset["artist"]) if asset else "",
            "in_library": in_library,
            "in_new_crate": in_new_crate,
            "analyzed": analyzed,
            "bpm": round(bpm, 2),
            "target_bpm": target_bpm,
            "needs_bpm_fix": needs_bpm_fix,
            "unresolved": unresolved,
        }
        items_by_pid[portable_id] = item

    items = sorted(
        items_by_pid.values(),
        key=lambda item: item["file_name"].casefold(),
    )
    import_needed = [
        item for item in items if not item["in_new_crate"]
    ]
    analysis_needed = [
        item for item in items if not item["analyzed"]
    ]
    bpm_fix_needed = [
        item
        for item in items
        if item["analyzed"] and item["needs_bpm_fix"]
    ]
    unresolved = [
        item for item in items if item["analyzed"] and item["unresolved"]
    ]
    complete = not (
        import_needed
        or analysis_needed
        or bpm_fix_needed
    )

    return {
        "ok": True,
        "serato_running": running,
        "items": items,
        "item_count": len(items),
        "import_needed_count": len(import_needed),
        "analysis_needed_count": len(analysis_needed),
        "bpm_fix_needed_count": len(bpm_fix_needed),
        "unresolved": [
            item["portable_id"] for item in unresolved
        ],
        "complete": complete,
    }


def ui_prepare_bpm_tags() -> dict[str, Any]:
    """Correct low/half BPM values in audio tags without writing Serato DBs."""
    snapshot = ui_pipeline_snapshot()
    root_bpms: dict[str, float] = {}
    try:
        conn = sqlite3.connect(
            config.SERATO_ROOT_DB.as_uri() + "?mode=ro",
            uri=True,
            timeout=2,
        )
        try:
            for row in conn.execute(
                "SELECT portable_id, bpm FROM asset"
            ).fetchall():
                root_bpms[str(row[0] or "")] = float(row[1] or 0)
        finally:
            conn.close()
    except sqlite3.Error:
        root_bpms = {}

    changed: list[str] = []
    failed: list[str] = []
    rescan_needed = False
    targets: dict[str, float] = {}
    for item in snapshot["items"]:
        if not item["analyzed"] or float(item["bpm"]) <= 0:
            continue
        file_path = Path(str(item["file_path"]))
        if not file_path.is_file():
            continue
        portable_id = str(item["portable_id"])
        db_portable = str(item["db_portable_id"] or portable_id)
        try:
            embedded_bpms = bpm_tags.read_embedded_bpms(file_path)
        except Exception:
            embedded_bpms = []
        target_bpm = _normalized_target_bpm(
            item["bpm"],
            root_bpms.get(db_portable, 0),
            embedded_bpms,
        )
        if target_bpm is None:
            continue
        targets[portable_id] = target_bpm
        db_needs_update = abs(float(item["bpm"]) - target_bpm) >= 0.01
        file_needs_update = (
            not embedded_bpms
            or any(
                abs(float(value) - target_bpm) >= 0.01
                for value in embedded_bpms
            )
        )
        if db_needs_update:
            rescan_needed = True
        if file_needs_update:
            if _update_bpm_tags_if_supported(file_path, target_bpm):
                changed.append(portable_id)
            else:
                failed.append(portable_id)

    return {
        "ok": not failed,
        "changed": changed,
        "failed": failed,
        "rescan_needed": bool(rescan_needed),
        "target_bpms": targets,
    }


def acknowledge_ui_batch(
    items: list[dict[str, Any]],
    unresolved_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Clear the UI-handled queue and mark state without writing Serato DBs."""
    unresolved = set(unresolved_ids or [])
    handled_pids: set[str] = set()
    handled_paths: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        for key in ("portable_id", "db_portable_id"):
            value = str(item.get(key) or "")
            if value:
                handled_pids.add(value)
        file_path = str(item.get("file_path") or "")
        if file_path:
            handled_paths.add(
                str(Path(file_path).expanduser().resolve(strict=False))
            )

    with serato_write_lock():
        pending = _pending_tracks()
        remaining: list[dict[str, Any]] = []
        for track in pending:
            track_path = Path(str(track.get("file_path", "")))
            pid = _portable_id(track_path) if str(track_path) else ""
            path_key = str(track_path.expanduser().resolve(strict=False))
            if pid in handled_pids or path_key in handled_paths:
                continue
            remaining.append(track)
        _save_json(config.PENDING_SERATO_FILE, remaining)

        state = _load_new_import_state()
        timestamp = _now()
        for portable_id in handled_pids:
            record = state.setdefault(portable_id, {})
            record.setdefault("imported_at", timestamp)
            record["imported_via_ui_at"] = timestamp
            record["bpm_processed_at"] = timestamp
            if portable_id in unresolved:
                record["bpm_unresolved"] = True
        _save_new_import_state(state)

    return {
        "ok": True,
        "remaining_pending": len(remaining),
        "marked": len(handled_pids),
    }


def add_pending(track: dict[str, Any]) -> None:
    with pending_queue_lock():
        pending = _load_json(config.PENDING_SERATO_FILE)
        if any(item.get("file_path") == track.get("file_path") for item in pending):
            return
        pending.append(track)
        _save_json(config.PENDING_SERATO_FILE, pending)


def _remove_pending_paths(paths: set[str]) -> None:
    if not paths:
        return
    with pending_queue_lock():
        pending = _pending_tracks()
        remaining = [
            item
            for item in pending
            if str(item.get("file_path") or "") not in paths
        ]
        _save_json(config.PENDING_SERATO_FILE, remaining)


def _load_background_entries() -> list[dict[str, Any]]:
    entries = _load_json(BACKGROUND_QUEUE_FILE)
    return [item for item in entries if isinstance(item, dict)]


def _save_background_entries(entries: list[dict[str, Any]]) -> None:
    _save_json(BACKGROUND_QUEUE_FILE, entries)


def background_queue_entries() -> list[dict[str, Any]]:
    return _load_background_entries()


def background_queue_count() -> int:
    return len(_load_background_entries())


def background_queue_portable_ids() -> set[str]:
    return {
        str(item.get("portable_id") or "")
        for item in _load_background_entries()
        if item.get("portable_id")
    }


def add_background_entries(
    items: list[dict[str, Any]],
    source: str,
) -> None:
    if not items:
        return
    with serato_write_lock():
        existing = _load_background_entries()
        by_pid = {
            str(item.get("portable_id") or ""): item
            for item in existing
            if item.get("portable_id")
        }
        for item in items:
            portable_id = str(item.get("portable_id") or "")
            if not portable_id:
                continue
            entry = by_pid.get(portable_id, {})
            entry.update(
                {
                    "portable_id": portable_id,
                    "file_path": str(item.get("file_path") or entry.get("file_path") or ""),
                    "source": source,
                    "queued_at": entry.get("queued_at") or _now(),
                }
            )
            by_pid[portable_id] = entry
        _save_background_entries(list(by_pid.values()))


def remove_background_entries(portable_ids: set[str]) -> None:
    if not portable_ids:
        return
    with serato_write_lock():
        remaining = [
            item
            for item in _load_background_entries()
            if str(item.get("portable_id") or "") not in portable_ids
        ]
        _save_background_entries(remaining)


def _import_tracks_to_serato(
    pending: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    imported: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    if not pending:
        return imported, failed

    backed_up = False
    with serato_write_lock():
        for track in pending:
            file_path = str(track.get("file_path") or "")
            if not file_path:
                continue
            path = Path(file_path)
            if not path.is_file():
                failed.append({**track, "_error": "file_missing"})
                continue
            try:
                if not backed_up:
                    backup_databases()
                    backed_up = True
                _add_one_track(track)
                portable_id = _portable_id(path)
                _record_new_import(portable_id)
                imported.append(
                    {
                        "portable_id": portable_id,
                        "file_path": str(path),
                    }
                )
            except sqlite3.OperationalError as exc:
                failed.append({**track, "_error": f"locked:{exc}"})
            except Exception as exc:
                failed.append({**track, "_error": str(exc)})
    return imported, failed


def hot_import_pending() -> dict[str, Any]:
    """Import pending files into Serato while Serato is already running.

    This deliberately performs import only. Serato's own analysis and the
    later BPM/crate stage are left for the closed-Serato background worker.
    """
    with pending_queue_lock():
        pending = _pending_tracks()
    if not pending:
        return {"ok": True, "imported": [], "failed": []}

    imported, failed = _import_tracks_to_serato(pending)
    if imported:
        add_background_entries(imported, source="open")
        _remove_pending_paths(
            {
                str(Path(item["file_path"]).expanduser().resolve(strict=False))
                for item in imported
            }
        )
    return {
        "ok": len(failed) == 0,
        "imported": imported,
        "failed": failed,
    }


def import_pending_for_closed_pipeline() -> dict[str, Any]:
    """Import pending files while Serato is closed and register the batch."""
    with pending_queue_lock():
        pending = _pending_tracks()
    if not pending:
        return {"ok": True, "imported": [], "failed": []}

    imported, failed = _import_tracks_to_serato(pending)
    if imported:
        # Register the durable background batch before clearing pending, so a
        # crash between the two writes can never lose a song.
        add_background_entries(imported, source="closed")
        _remove_pending_paths(
            {
                str(Path(item["file_path"]).expanduser().resolve(strict=False))
                for item in imported
            }
        )
    return {
        "ok": len(failed) == 0,
        "imported": imported,
        "failed": failed,
    }


def analysis_state_for_portable_ids(
    portable_ids: set[str],
) -> dict[str, dict[str, Any]]:
    if not portable_ids:
        return {}
    conn = sqlite3.connect(
        config.SERATO_MASTER_DB.as_uri() + "?mode=ro",
        uri=True,
        timeout=2,
    )
    try:
        placeholders = ", ".join("?" for _ in portable_ids)
        rows = conn.execute(
            f"""
            SELECT portable_id, bpm, analysis_flags, is_missing
            FROM asset
            WHERE location_id = ? AND portable_id IN ({placeholders})
            """,
            (LOCAL_LOCATION_ID, *sorted(portable_ids)),
        ).fetchall()
        return {
            str(portable_id): {
                "bpm": float(bpm or 0),
                "analysis_flags": int(flags or 0),
                "is_missing": int(missing or 0),
            }
            for portable_id, bpm, flags, missing in rows
        }
    finally:
        conn.close()


def serato_analysis_ready(state: dict[str, Any] | None) -> bool:
    if not isinstance(state, dict):
        return False
    if int(state.get("is_missing") or 0):
        return False
    flags = int(state.get("analysis_flags") or 0)
    return (flags & SERATO_ANALYSIS_READY_FLAGS) == SERATO_ANALYSIS_READY_FLAGS


def _record_beatgrid_quality_report(
    results: list[dict[str, Any]],
    backup_root: str = "",
) -> None:
    if not results:
        return
    target = config.BEATGRID_QUALITY_FILE
    existing: dict[str, Any] = {}
    try:
        loaded = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            existing = loaded
    except (OSError, ValueError):
        pass
    recent = [
        dict(item)
        for item in (existing.get("recent") or [])
        if isinstance(item, dict)
    ]
    checked_at = time.time()
    for result in results:
        if not isinstance(result, dict):
            continue
        path = str(result.get("path") or "")
        alignment = result.get("proposed_alignment")
        if not isinstance(alignment, dict):
            alignment = result.get("existing_alignment")
        if not isinstance(alignment, dict):
            alignment = {}
        entry = {
            "path": path,
            "name": Path(path).name if path else "",
            "ok": bool(result.get("ok")),
            "status": str(result.get("status") or ""),
            "written": bool(result.get("written")),
            "classification": str(result.get("classification") or ""),
            "target_bpm": float(result.get("target_bpm") or 0.0),
            "serato_bpm": float(result.get("serato_bpm") or 0.0),
            "tempo_confidence": float(
                result.get("tempo_confidence") or 0.0
            ),
            "alignment_ok": bool(alignment.get("good")),
            "median_abs_ms": float(
                alignment.get("median_abs_ms") or 0.0
            ),
            "p90_abs_ms": float(alignment.get("p90_abs_ms") or 0.0),
            "max_abs_ms": float(alignment.get("max_abs_ms") or 0.0),
            "repair_reasons": [
                str(reason)
                for reason in (result.get("repair_reasons") or [])
            ],
            "backup_root": str(backup_root or ""),
            "checked_at": checked_at,
        }
        recent = [item for item in recent if item.get("path") != path]
        recent.append(entry)
    recent.sort(key=lambda item: float(item.get("checked_at") or 0.0))
    recent = recent[-100:]
    repaired = sum(1 for item in recent if item.get("written"))
    issues = sum(
        1
        for item in recent
        if not item.get("alignment_ok")
        or item.get("status") not in {"rewritten", "already_ok"}
    )
    payload = {
        "version": 1,
        "updated_at": checked_at,
        "summary": {
            "recent_count": len(recent),
            "repaired": repaired,
            "issues": issues,
            "passed": max(0, len(recent) - issues),
        },
        "recent": recent,
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".json.tmp")
    with temp.open("w", encoding="utf-8") as dst:
        json.dump(payload, dst, ensure_ascii=False, indent=2)
    temp.replace(target)


def repair_beatgrids_for_ids(
    portable_ids: set[str],
) -> dict[str, Any]:
    """Run the unified BeatGrid doctor for newly analyzed MP3 files."""
    if not portable_ids:
        return {
            "ok": True,
            "invoked": False,
            "count": 0,
            "written": 0,
            "bpm_updated": 0,
            "variable": 0,
            "reason": "nothing_to_repair",
        }
    if is_serato_running():
        return {
            "ok": False,
            "invoked": False,
            "reason": "serato_running",
        }
    paths: list[str] = []
    for portable_id in sorted(portable_ids):
        candidate = Path("/") / str(portable_id).lstrip("/")
        try:
            if (
                candidate.suffix.lower() == ".mp3"
                and candidate.is_file()
            ):
                paths.append(str(candidate))
        except OSError:
            continue
    if not paths:
        return {
            "ok": True,
            "invoked": False,
            "count": 0,
            "written": 0,
            "bpm_updated": 0,
            "variable": 0,
            "reason": "no_local_mp3",
        }
    python_path = config.ANALYSIS_PYTHON
    script_path = config.PROJECT_DIR / "beatgrid_doctor.py"
    if not python_path.is_file() or not script_path.is_file():
        return {
            "ok": False,
            "invoked": False,
            "reason": "missing_analysis_runtime",
            "count": len(paths),
            "written": 0,
            "bpm_updated": 0,
            "variable": 0,
        }
    env = os.environ.copy()
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault(
        "NUMBA_CACHE_DIR",
        str(config.STATE_DIR / "numba-cache"),
    )
    command = [
        str(python_path),
        "-B",
        str(script_path),
        "--apply",
        "--json",
        "--paths",
        *paths,
    ]
    timeout = max(300.0, 60.0 * len(paths))
    try:
        proc = subprocess.run(
            command,
            cwd=str(config.PROJECT_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "invoked": True,
            "reason": "timeout",
            "count": len(paths),
        }
    except OSError as exc:
        return {
            "ok": False,
            "invoked": True,
            "reason": "launch_failed",
            "error": str(exc),
            "count": len(paths),
        }
    payload: dict[str, Any] | None = None
    for line in reversed((proc.stdout or "").splitlines()):
        text = line.strip()
        if not text.startswith("{"):
            continue
        try:
            value = json.loads(text)
        except Exception:
            continue
        if isinstance(value, dict):
            payload = value
            break
    if payload is None:
        return {
            "ok": False,
            "invoked": True,
            "reason": "invalid_output",
            "exit_code": int(proc.returncode),
            "error": (proc.stderr or proc.stdout or "")[-600:],
            "count": len(paths),
        }
    results = list(payload.get("results") or [])
    summary = payload.get("summary") or {}
    backup_root = str(payload.get("backup_root") or "")
    _record_beatgrid_quality_report(results, backup_root)
    written = int(summary.get("rewritten") or 0)
    bpm_updated = int(summary.get("bpm_updated_db") or 0)
    variable = int(summary.get("variable") or 0)
    return {
        "ok": bool(payload.get("ok")) and proc.returncode == 0,
        "invoked": True,
        "count": len(paths),
        "written": written,
        "bpm_updated": bpm_updated,
        "variable": variable,
        "summary": summary,
        "backup_root": backup_root,
        "exit_code": int(proc.returncode),
        "results": results,
    }


def refine_variable_beatgrids_for_ids(
    portable_ids: set[str],
) -> dict[str, Any]:
    """Backward-compatible alias for the unified BeatGrid repair."""
    return repair_beatgrids_for_ids(portable_ids)


def finalize_background_imports(
    portable_ids: set[str],
) -> dict[str, Any]:
    """Run low-BPM correction and BeatGrid calibration for one closed batch."""
    if not portable_ids:
        return {
            "ok": True,
            "bpm_result": "nothing_to_fix",
            "beatgrid_result": {
                "ok": True,
                "invoked": False,
                "reason": "nothing_to_repair",
            },
            "unresolved": [],
        }
    if is_serato_running():
        return {"ok": False, "reason": "serato_running"}

    analysis = analysis_state_for_portable_ids(portable_ids)
    incomplete = {
        portable_id
        for portable_id in portable_ids
        if portable_id not in analysis
        or not serato_analysis_ready(analysis[portable_id])
    }
    if incomplete:
        return {
            "ok": False,
            "reason": "analysis_incomplete",
            "incomplete": sorted(incomplete),
        }

    pre_bpm_ids = {
        portable_id
        for portable_id in portable_ids
        if analysis.get(portable_id, {}).get("bpm", 0) > 0
    }
    bpm_result = "nothing_to_fix"
    if pre_bpm_ids:
        with serato_write_lock():
            if is_serato_running():
                return {"ok": False, "reason": "serato_running"}
            bpm_result = double_low_bpm_in_new_crate(
                portable_ids=pre_bpm_ids
            )
        if bpm_result in {
            "bpm_fix_locked",
            "bpm_fix_failed",
            "bpm_fix_file_failed",
        }:
            return {
                "ok": False,
                "reason": "bpm_write_failed",
                "bpm_result": bpm_result,
            }

    beatgrid_result = repair_beatgrids_for_ids(portable_ids)
    if beatgrid_result.get("reason") == "serato_running":
        return {
            "ok": False,
            "reason": "serato_running",
            "beatgrid_result": beatgrid_result,
        }
    if beatgrid_result.get("invoked") and not beatgrid_result.get("ok"):
        return {
            "ok": False,
            "reason": "beatgrid_failed",
            "beatgrid_result": beatgrid_result,
        }
    post_analysis = analysis_state_for_portable_ids(portable_ids)
    valid_bpm_ids = {
        portable_id
        for portable_id in portable_ids
        if post_analysis.get(portable_id, {}).get("bpm", 0) > 0
    }
    unresolved_ids = portable_ids - valid_bpm_ids

    with serato_write_lock():
        if is_serato_running():
            return {"ok": False, "reason": "serato_running"}
        state = _load_new_import_state()
        timestamp = _now()
        changed = False
        for portable_id in portable_ids:
            record = state.setdefault(portable_id, {})
            record.setdefault("imported_at", timestamp)
            if not record.get("bpm_processed_at"):
                record["bpm_processed_at"] = timestamp
                changed = True
            if portable_id in unresolved_ids and not record.get("bpm_unresolved"):
                record["bpm_unresolved"] = True
                changed = True
        if changed:
            _save_new_import_state(state)

    return {
        "ok": True,
        "bpm_result": bpm_result,
        "beatgrid_result": beatgrid_result,
        "unresolved": sorted(unresolved_ids),
        "processed": sorted(portable_ids),
    }
