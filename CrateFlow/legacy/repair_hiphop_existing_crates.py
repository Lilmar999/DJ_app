from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import bpm_tags  # noqa: E402
import config  # noqa: E402
import serato_sync  # noqa: E402


PARENTS = (
    ("hiphopEN", "english"),
    ("hiphop\u4e2d\u6587", "chinese"),
)
CHINESE_ARTIST_OVERRIDES = {
    "kenrobb",
    "macoversea",
    "macovaseas",
    "uzzy",
    "lilasian",
    "alyway",
}
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


def _artist_uses_chinese_crate(artist: Any) -> bool:
    value = str(artist or "").strip()
    if not value:
        return False

    parts = re.split(
        r"\s*(?:,|/|&|\bfeat\.?\b|\bft\.?\b|\bwith\b|\bx\b)\s*",
        value,
        flags=re.IGNORECASE,
    )
    for part in parts:
        key = re.sub(r"[^a-z0-9]", "", part.casefold())
        if key in CHINESE_ARTIST_OVERRIDES:
            return True
    return False


def _parent_id(
    conn: sqlite3.Connection,
    parent_name: str,
    library_parent_id: int,
) -> int:
    row = conn.execute(
        """
        SELECT id
        FROM container
        WHERE name = ? AND parent_id = ? AND type = ?
        ORDER BY id
        LIMIT 1
        """,
        (parent_name, library_parent_id, serato_sync.CRATE_TYPE),
    ).fetchone()
    if row is None:
        raise RuntimeError(f"missing parent crate: {parent_name}")
    return int(row[0])


def _child_maps(
    conn: sqlite3.Connection,
    parent_ids: dict[str, int],
) -> dict[tuple[str, str], int]:
    result: dict[tuple[str, str], int] = {}
    for parent_name, parent_id in parent_ids.items():
        rows = conn.execute(
            """
            SELECT id, name
            FROM container
            WHERE parent_id = ? AND type = ?
            """,
            (parent_id, serato_sync.CRATE_TYPE),
        ).fetchall()
        for child_id, child_name in rows:
            result[(parent_name, str(child_name))] = int(child_id)
    return result


def _asset_rows(
    master_conn: sqlite3.Connection,
    master_parent_ids: dict[str, int],
) -> list[tuple[int, str, str, str, float]]:
    parent_ids = tuple(master_parent_ids.values())
    placeholders = ",".join("?" for _ in parent_ids)
    return master_conn.execute(
        f"""
        SELECT DISTINCT
            a.id, a.portable_id, a.artist, a.name, a.bpm
        FROM asset a
        JOIN container_asset ca ON ca.asset_id = a.id
        JOIN location_container lc ON lc.id = ca.location_container_id
        JOIN container c ON c.id = lc.container_id
        WHERE lc.location_id = ?
          AND c.type = ?
          AND c.parent_id IN ({placeholders})
        """,
        (
            serato_sync.LOCAL_LOCATION_ID,
            serato_sync.CRATE_TYPE,
            *parent_ids,
        ),
    ).fetchall()


def _memberships(
    master_conn: sqlite3.Connection,
    master_parent_ids: dict[str, int],
) -> dict[int, set[tuple[str, str]]]:
    parent_ids = tuple(master_parent_ids.values())
    placeholders = ",".join("?" for _ in parent_ids)
    rows = master_conn.execute(
        f"""
        SELECT ca.asset_id, parent.name, child.name
        FROM container_asset ca
        JOIN location_container lc ON lc.id = ca.location_container_id
        JOIN container child ON child.id = lc.container_id
        JOIN container parent ON parent.id = child.parent_id
        WHERE lc.location_id = ?
          AND child.type = ?
          AND child.parent_id IN ({placeholders})
        """,
        (
            serato_sync.LOCAL_LOCATION_ID,
            serato_sync.CRATE_TYPE,
            *parent_ids,
        ),
    ).fetchall()
    result: dict[int, set[tuple[str, str]]] = defaultdict(set)
    for asset_id, parent_name, child_name in rows:
        result[int(asset_id)].add((str(parent_name), str(child_name)))
    return result


def _delete_master_memberships(
    conn: sqlite3.Connection,
    asset_id: int,
    location_container_ids: list[int],
) -> int:
    if not location_container_ids:
        return 0
    placeholders = ",".join("?" for _ in location_container_ids)
    cursor = conn.execute(
        f"""
        DELETE FROM container_asset
        WHERE asset_id = ?
          AND location_container_id IN ({placeholders})
        """,
        (asset_id, *location_container_ids),
    )
    return int(cursor.rowcount)


def _delete_root_memberships(
    conn: sqlite3.Connection,
    space_asset_id: int,
    container_ids: list[int],
) -> int:
    if not container_ids:
        return 0
    placeholders = ",".join("?" for _ in container_ids)
    cursor = conn.execute(
        f"""
        DELETE FROM container_asset
        WHERE space_asset_id = ?
          AND container_id IN ({placeholders})
        """,
        (space_asset_id, *container_ids),
    )
    return int(cursor.rowcount)


def _root_target_link(
    root_conn: sqlite3.Connection,
    root_revision: int,
    target_id: int,
    space_asset_id: int,
) -> tuple[int, bool]:
    row = root_conn.execute(
        """
        SELECT id
        FROM container_asset
        WHERE container_id = ? AND space_asset_id = ?
        LIMIT 1
        """,
        (target_id, space_asset_id),
    ).fetchone()
    if row is not None:
        return int(row[0]), False
    return (
        serato_sync._root_container_asset_id(
            root_conn,
            root_revision,
            target_id,
            space_asset_id,
        ),
        True,
    )


def _master_target_link(
    master_conn: sqlite3.Connection,
    asset_id: int,
    location_container_id: int,
    space_asset_id: int,
    root_container_asset_id: int,
) -> bool:
    row = master_conn.execute(
        """
        SELECT id
        FROM container_asset
        WHERE location_container_id = ? AND space_asset_id = ?
        LIMIT 1
        """,
        (location_container_id, space_asset_id),
    ).fetchone()
    if row is not None:
        master_conn.execute(
            """
            UPDATE container_asset
            SET external_container_asset_id = ?
            WHERE id = ?
            """,
            (root_container_asset_id, int(row[0])),
        )
        return False
    serato_sync._master_container_asset_id(
        master_conn,
        asset_id,
        location_container_id,
        space_asset_id,
        root_container_asset_id,
    )
    return True


def _plan(
    master_conn: sqlite3.Connection,
    root_conn: sqlite3.Connection,
    master_parent_ids: dict[str, int],
    master_children: dict[tuple[str, str], int],
) -> list[dict[str, Any]]:
    rows = _asset_rows(master_conn, master_parent_ids)
    memberships = _memberships(master_conn, master_parent_ids)
    root_bpms = {
        str(portable_id): float(bpm or 0)
        for portable_id, bpm in root_conn.execute(
            "SELECT portable_id, bpm FROM asset"
        )
    }

    result: list[dict[str, Any]] = []
    for asset_id, portable_id, artist, name, bpm in rows:
        portable_id = str(portable_id or "")
        root_bpm = root_bpms.get(portable_id, 0.0)
        try:
            embedded = bpm_tags.read_embedded_bpms(Path("/") / portable_id)
        except Exception:
            embedded = []

        target_bpm = serato_sync._normalized_target_bpm(
            bpm,
            root_bpm,
            embedded,
        )
        if target_bpm is None:
            continue

        language = (
            "chinese"
            if _artist_uses_chinese_crate(artist)
            or CJK_RE.search(f"{name or ''} {artist or ''}")
            else "english"
        )
        child_name = serato_sync._bpm_child_name(language, target_bpm)
        if child_name is None:
            continue

        parent_name = "hiphop\u4e2d\u6587" if language == "chinese" else "hiphopEN"
        target = (parent_name, child_name)
        if target not in master_children:
            continue

        result.append(
            {
                "asset_id": int(asset_id),
                "portable_id": portable_id,
                "artist": str(artist or ""),
                "name": str(name or ""),
                "current": memberships.get(int(asset_id), set()),
                "target": target,
                "target_bpm": target_bpm,
            }
        )
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write the corrected crate memberships",
    )
    args = parser.parse_args()

    if serato_sync.is_serato_running():
        print("\u8bf7\u5148\u5b8c\u5168\u9000\u51fa Serato\uff0c\u518d\u6574\u7406 Crate\u3002")
        raise SystemExit(2)

    master_conn = sqlite3.connect(config.SERATO_MASTER_DB)
    root_conn = sqlite3.connect(config.SERATO_ROOT_DB)
    try:
        master_parent_ids = {
            name: _parent_id(
                master_conn,
                name,
                serato_sync.MASTER_LIBRARY_CONTAINER_ID,
            )
            for name, _language in PARENTS
        }
        root_parent_ids = {
            name: _parent_id(
                root_conn,
                name,
                serato_sync.ROOT_LIBRARY_CONTAINER_ID,
            )
            for name, _language in PARENTS
        }
        master_children = _child_maps(master_conn, master_parent_ids)
        root_children = _child_maps(root_conn, root_parent_ids)
        items = _plan(
            master_conn,
            root_conn,
            master_parent_ids,
            master_children,
        )

        language_moves = 0
        bpm_moves = 0
        duplicates = 0
        need_add = 0
        need_remove = 0
        for item in items:
            current = item["current"]
            target = item["target"]
            if len(current) > 1:
                duplicates += 1
            if target not in current:
                need_add += 1
            wrong = current - {target}
            if wrong:
                need_remove += 1
                if any(parent != target[0] for parent, _child in wrong):
                    language_moves += 1
                else:
                    bpm_moves += 1

        print(
            f"\u9884\u6f14\uff1a\u5171 {len(items)} \u9996\uff0c"
            f"\u8bed\u8a00\u8c03\u6574 {language_moves} \u9996\uff0c"
            f"BPM \u8c03\u6574 {bpm_moves} \u9996\uff0c"
            f"\u91cd\u590d\u5173\u8054 {duplicates} \u9996\uff0c"
            f"\u9700\u8865\u9f50\u76ee\u6807 {need_add} \u9996\uff0c"
            f"\u9700\u5220\u9664\u9519\u8bef\u5173\u8054 {need_remove} \u9996\u3002"
        )
        if not args.apply:
            print("\u5f53\u524d\u4e3a\u9884\u6f14\uff0c\u672a\u4fee\u6539\u6570\u636e\u5e93\u3002")
            return

        serato_sync.backup_databases()
        root_conn.execute("BEGIN IMMEDIATE")
        master_conn.execute("BEGIN IMMEDIATE")
        root_revision = serato_sync._root_revision(root_conn)

        all_master_keys = set(master_children)
        all_root_ids = set(root_children.values())
        added = 0
        removed = 0
        for item in items:
            asset_id = item["asset_id"]
            portable_id = item["portable_id"]
            target = item["target"]

            root_asset_id = serato_sync._root_asset_by_portable(
                root_conn, portable_id
            )
            if root_asset_id is None:
                continue
            root_space_asset_id = serato_sync._root_space_asset_id(
                root_conn, root_asset_id
            )
            master_space_asset_id = serato_sync._master_space_asset_id(
                master_conn, asset_id
            )
            target_master_id = master_children[target]
            target_root_id = root_children[target]
            target_master_lc = serato_sync._master_location_container_id(
                master_conn, target_master_id, target_root_id
            )

            remove_master_lcs: list[int] = []
            for key in all_master_keys - {target}:
                row = master_conn.execute(
                    """
                    SELECT id
                    FROM location_container
                    WHERE container_id = ? AND location_id = ?
                    LIMIT 1
                    """,
                    (master_children[key], serato_sync.LOCAL_LOCATION_ID),
                ).fetchone()
                if row is not None:
                    remove_master_lcs.append(int(row[0]))
            removed += _delete_master_memberships(
                master_conn,
                asset_id,
                remove_master_lcs,
            )
            removed += _delete_root_memberships(
                root_conn,
                root_space_asset_id,
                [
                    root_id
                    for key, root_id in root_children.items()
                    if key != target
                ],
            )

            root_link_id, root_added = _root_target_link(
                root_conn,
                root_revision,
                target_root_id,
                root_space_asset_id,
            )
            master_added = _master_target_link(
                master_conn,
                asset_id,
                target_master_lc,
                master_space_asset_id,
                root_link_id,
            )
            added += int(root_added) + int(master_added)

        if added or removed:
            serato_sync._bump_location_revision(master_conn)
            serato_sync._sync_root_revision(root_conn, master_conn)
        root_conn.commit()
        master_conn.commit()
        print(
            f"\u6574\u7406\u5b8c\u6210\uff1a"
            f"\u65b0\u589e\u76ee\u6807\u5173\u8054 {added} \u6761\uff0c"
            f"\u5220\u9664\u9519\u8bef\u5173\u8054 {removed} \u6761\u3002"
        )
    except Exception:
        root_conn.rollback()
        master_conn.rollback()
        raise
    finally:
        root_conn.close()
        master_conn.close()


if __name__ == "__main__":
    main()
