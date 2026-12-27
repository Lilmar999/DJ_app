from __future__ import annotations

import collections
import sqlite3
import sys
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import config  # noqa: E402
import serato_sync  # noqa: E402


def _delete_master_membership(
    conn: sqlite3.Connection,
    asset_id: int,
    location_container_id: int,
) -> int:
    cursor = conn.execute(
        """
        DELETE FROM container_asset
        WHERE asset_id = ? AND location_container_id = ?
        """,
        (asset_id, location_container_id),
    )
    return cursor.rowcount


def _delete_root_membership(
    conn: sqlite3.Connection,
    space_asset_id: int,
    container_id: int,
) -> int:
    cursor = conn.execute(
        """
        DELETE FROM container_asset
        WHERE space_asset_id = ? AND container_id = ?
        """,
        (space_asset_id, container_id),
    )
    return cursor.rowcount


def main() -> None:
    if serato_sync.is_serato_running():
        print("\u8bf7\u5148\u5b8c\u5168\u9000\u51fa Serato\uff0c\u518d\u6267\u884c Crate \u53bb\u91cd\u3002")
        raise SystemExit(2)

    serato_sync.backup_databases()
    root_conn = sqlite3.connect(config.SERATO_ROOT_DB)
    master_conn = sqlite3.connect(config.SERATO_MASTER_DB)
    try:
        root_conn.execute("BEGIN IMMEDIATE")
        master_conn.execute("BEGIN IMMEDIATE")
        root_revision = serato_sync._root_revision(root_conn)

        added = 0
        removed = 0
        duplicate_named = 0
        allowed_child_names = {
            "hiphop(EN 70-100)",
            "hiphop(EN 101-120)",
            "hiphop(EN 121-140)",
            "hiphop(EN 141-150)",
            "hiphop(EN 151-200)",
            "hiphop(ch 70-100)",
            "hiphop(ch 101-120)",
            "hiphop(ch 121-150)",
            "hiphop(ch 151-200)",
        }

        for parent_name, language in (
            ("hiphopEN", "english"),
            ("hiphop中文", "chinese"),
        ):
            parent_master_id = serato_sync._container_id_by_name(
                master_conn, parent_name
            )
            parent_root_id = serato_sync._container_id_by_name(
                root_conn, parent_name
            )
            if parent_master_id is None or parent_root_id is None:
                continue

            master_children = master_conn.execute(
                """
                SELECT id, name
                FROM container
                WHERE parent_id = ? AND type = ?
                """,
                (parent_master_id, serato_sync.CRATE_TYPE),
            ).fetchall()
            root_children = root_conn.execute(
                """
                SELECT id, name
                FROM container
                WHERE parent_id = ? AND type = ?
                """,
                (parent_root_id, serato_sync.CRATE_TYPE),
            ).fetchall()
            master_child_ids = {
                str(name): int(cid)
                for cid, name in master_children
                if str(name) in allowed_child_names
            }
            root_child_ids = {
                str(name): int(cid)
                for cid, name in root_children
                if str(name) in allowed_child_names
            }

            master_links: dict[str, int] = {}
            for child_name, child_id in master_child_ids.items():
                row = master_conn.execute(
                    """
                    SELECT id
                    FROM location_container
                    WHERE container_id = ? AND location_id = ?
                    LIMIT 1
                    """,
                    (child_id, serato_sync.LOCAL_LOCATION_ID),
                ).fetchone()
                if row:
                    master_links[child_name] = int(row[0])

            rows = master_conn.execute(
                """
                SELECT DISTINCT a.id, a.portable_id, a.bpm, a.file_name, c.name
                FROM container c
                JOIN location_container lc ON lc.container_id = c.id
                JOIN container_asset ca ON ca.location_container_id = lc.id
                JOIN asset a ON a.id = ca.asset_id
                WHERE c.parent_id = ? AND c.type = ?
                """,
                (parent_master_id, serato_sync.CRATE_TYPE),
            ).fetchall()

            grouped: dict[int, list[tuple[str, str, float, str]]] = (
                collections.defaultdict(list)
            )
            for asset_id, portable_id, bpm, file_name, child_name in rows:
                grouped[int(asset_id)].append(
                    (
                        str(child_name or ""),
                        str(file_name or ""),
                        float(bpm or 0),
                        str(portable_id or ""),
                    )
                )

            for asset_id, items in grouped.items():
                portable_id = items[0][3]
                bpm = items[0][2]
                target_name = serato_sync._bpm_child_name(language, bpm)
                if not target_name:
                    continue
                target_master_id = master_child_ids.get(target_name)
                target_root_id = root_child_ids.get(target_name)
                if target_master_id is None or target_root_id is None:
                    continue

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
                target_master_lc = serato_sync._master_location_container_id(
                    master_conn, target_master_id, target_root_id
                )

                root_target = root_conn.execute(
                    """
                    SELECT id
                    FROM container_asset
                    WHERE container_id = ? AND space_asset_id = ?
                    LIMIT 1
                    """,
                    (target_root_id, root_space_asset_id),
                ).fetchone()
                root_target_id = (
                    int(root_target[0])
                    if root_target
                    else serato_sync._root_container_asset_id(
                        root_conn,
                        root_revision,
                        target_root_id,
                        root_space_asset_id,
                    )
                )

                master_target = master_conn.execute(
                    """
                    SELECT id
                    FROM container_asset
                    WHERE location_container_id = ? AND space_asset_id = ?
                    LIMIT 1
                    """,
                    (target_master_lc, master_space_asset_id),
                ).fetchone()
                if master_target:
                    master_conn.execute(
                        """
                        UPDATE container_asset
                        SET external_container_asset_id = ?
                        WHERE id = ?
                        """,
                        (root_target_id, int(master_target[0])),
                    )
                else:
                    serato_sync._master_container_asset_id(
                        master_conn,
                        asset_id,
                        target_master_lc,
                        master_space_asset_id,
                        root_target_id,
                    )
                    added += 1

                for child_name, _file_name, _bpm, _portable_id in items:
                    if child_name == target_name:
                        continue
                    master_lc = master_links.get(child_name)
                    root_child_id = root_child_ids.get(child_name)
                    if master_lc is not None:
                        removed += _delete_master_membership(
                            master_conn, asset_id, master_lc
                        )
                    if root_child_id is not None:
                        removed += _delete_root_membership(
                            root_conn,
                            root_space_asset_id,
                            root_child_id,
                        )

            for target_name in (
                "hiphop(EN 70-100)",
                "hiphop(EN 101-120)",
                "hiphop(EN 121-140)",
                "hiphop(EN 141-150)",
                "hiphop(EN 151-200)",
                "hiphop(ch 70-100)",
                "hiphop(ch 101-120)",
                "hiphop(ch 121-150)",
                "hiphop(ch 151-200)",
            ):
                target_master_id = master_child_ids.get(target_name)
                target_root_id = root_child_ids.get(target_name)
                if target_master_id is None or target_root_id is None:
                    continue
                target_master_lc = master_links.get(target_name)
                if target_master_lc is None:
                    continue
                named = master_conn.execute(
                    """
                    SELECT a.id, a.file_name, a.time_added
                    FROM container_asset ca
                    JOIN asset a ON a.id = ca.asset_id
                    WHERE ca.location_container_id = ?
                    """,
                    (target_master_lc,),
                ).fetchall()
                by_name: dict[str, list[tuple[int, int]]] = (
                    collections.defaultdict(list)
                )
                for asset_id, file_name, time_added in named:
                    by_name[str(file_name or "").casefold()].append(
                        (int(asset_id), int(time_added or 0))
                    )
                for _file_key, entries in by_name.items():
                    if len(entries) < 2:
                        continue
                    entries.sort(key=lambda item: item[1], reverse=True)
                    for asset_id, _time_added in entries[1:]:
                        removed += _delete_master_membership(
                            master_conn, asset_id, target_master_lc
                        )
                        root_asset_id = master_conn.execute(
                            "SELECT external_id FROM asset WHERE id = ?",
                            (asset_id,),
                        ).fetchone()
                        if root_asset_id is None:
                            continue
                        root_space_asset_id = serato_sync._root_space_asset_id(
                            root_conn, int(root_asset_id[0])
                        )
                        removed += _delete_root_membership(
                            root_conn,
                            root_space_asset_id,
                            target_root_id,
                        )
                        duplicate_named += 1

        if added or removed:
            serato_sync._bump_location_revision(master_conn)
            serato_sync._sync_root_revision(root_conn, master_conn)

        root_conn.commit()
        master_conn.commit()
        print(
            f"\u53bb\u91cd\u5b8c\u6210\uff1a"
            f"\u8865\u9f50\u76ee\u6807 crate {added} \u6761\uff0c"
            f"\u5220\u9664\u91cd\u590d\u5173\u8054 {removed} \u6761\uff0c"
            f"\u540c\u540d\u91cd\u590d\u8fc1\u79fb {duplicate_named} \u6761\u3002"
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
