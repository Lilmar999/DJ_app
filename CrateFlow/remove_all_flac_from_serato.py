from __future__ import annotations

import sqlite3
import sys
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import config  # noqa: E402
import serato_sync  # noqa: E402


def _placeholders(values: list[int]) -> str:
    return ",".join("?" for _ in values)


def main() -> None:
    if serato_sync.is_serato_running():
        print("\u8bf7\u5148\u5b8c\u5168\u9000\u51fa Serato\uff0c\u518d\u6267\u884c FLAC \u79fb\u9664\u3002")
        raise SystemExit(2)

    serato_sync.backup_databases()
    root_conn = sqlite3.connect(config.SERATO_ROOT_DB)
    master_conn = sqlite3.connect(config.SERATO_MASTER_DB)
    try:
        master_rows = master_conn.execute(
            """
            SELECT id, portable_id
            FROM asset
            WHERE location_id = ? AND lower(format) = 'flac'
            """,
            (serato_sync.LOCAL_LOCATION_ID,),
        ).fetchall()
        if not master_rows:
            print("\u5f53\u524d Serato \u66f2\u5e93\u4e2d\u6ca1\u6709 FLAC\u3002")
            return

        master_ids = [int(row[0]) for row in master_rows]
        portable_ids = [str(row[1]) for row in master_rows]
        root_rows = []
        for portable_id in portable_ids:
            row = root_conn.execute(
                "SELECT id FROM asset WHERE portable_id = ? LIMIT 1",
                (portable_id,),
            ).fetchone()
            if row:
                root_rows.append(int(row[0]))
        root_ids = sorted(set(root_rows))

        root_revision_row = root_conn.execute(
            "SELECT revision FROM serato LIMIT 1"
        ).fetchone()
        master_revision_row = master_conn.execute(
            "SELECT revision FROM location WHERE id = ?",
            (serato_sync.LOCAL_LOCATION_ID,),
        ).fetchone()
        target_revision = max(
            int(root_revision_row[0]) if root_revision_row else 0,
            int(master_revision_row[0]) if master_revision_row else 0,
        ) + 1

        root_conn.execute("BEGIN IMMEDIATE")
        master_conn.execute("BEGIN IMMEDIATE")

        master_placeholders = _placeholders(master_ids)
        master_conn.execute(
            f"DELETE FROM container_asset WHERE asset_id IN ({master_placeholders})",
            master_ids,
        )
        master_conn.execute(
            f"DELETE FROM space_asset WHERE asset_id IN ({master_placeholders})",
            master_ids,
        )
        master_conn.execute(
            f"DELETE FROM asset WHERE id IN ({master_placeholders})",
            master_ids,
        )

        if root_ids:
            root_placeholders = _placeholders(root_ids)
            root_space_rows = root_conn.execute(
                f"SELECT id FROM space_asset WHERE asset_id IN ({root_placeholders})",
                root_ids,
            ).fetchall()
            root_space_ids = [int(row[0]) for row in root_space_rows]
            if root_space_ids:
                space_placeholders = _placeholders(root_space_ids)
                root_conn.execute(
                    f"DELETE FROM container_asset WHERE space_asset_id IN ({space_placeholders})",
                    root_space_ids,
                )
            root_conn.execute(
                f"DELETE FROM space_asset WHERE asset_id IN ({root_placeholders})",
                root_ids,
            )
            root_conn.execute(
                f"DELETE FROM asset WHERE id IN ({root_placeholders})",
                root_ids,
            )

        master_conn.execute(
            "UPDATE location SET revision = ? WHERE id = ?",
            (target_revision, serato_sync.LOCAL_LOCATION_ID),
        )
        root_conn.execute(
            "UPDATE serato SET revision = ?",
            (target_revision,),
        )

        master_conn.commit()
        root_conn.commit()
        print(f"\u5df2\u4ece Serato \u66f2\u5e93\u548c\u6240\u6709 crate \u79fb\u9664 {len(master_ids)} \u9996 FLAC\u3002")
        print("\u78c1\u76d8\u4e0a\u7684 FLAC \u6587\u4ef6\u4ecd\u7136\u4fdd\u7559\u3002")
        print(f"revision \u5df2\u7edf\u4e00\u4e3a {target_revision}\u3002")
    except Exception:
        root_conn.rollback()
        master_conn.rollback()
        raise
    finally:
        root_conn.close()
        master_conn.close()


if __name__ == "__main__":
    main()
