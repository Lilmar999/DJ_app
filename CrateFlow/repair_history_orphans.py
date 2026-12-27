from __future__ import annotations

import sqlite3
import sys
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import config  # noqa: E402
import serato_sync  # noqa: E402


def _foreign_key_issues(path: Path) -> list[tuple]:
    connection = sqlite3.connect(f"file:{path}?immutable=1", uri=True)
    try:
        return connection.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        connection.close()


def main() -> None:
    if serato_sync.is_serato_running():
        print("\u8bf7\u5148\u5b8c\u5168\u9000\u51fa Serato\uff0c\u518d\u6267\u884c\u4fee\u590d\u3002")
        raise SystemExit(2)

    serato_sync.backup_databases()
    master_conn = sqlite3.connect(config.SERATO_MASTER_DB)
    root_conn = sqlite3.connect(config.SERATO_ROOT_DB)
    try:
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

        master_conn.execute("BEGIN IMMEDIATE")
        root_conn.execute("BEGIN IMMEDIATE")

        before = master_conn.execute(
            """
            SELECT COUNT(*)
            FROM history_entry h
            WHERE h.asset_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM asset a WHERE a.id = h.asset_id
              )
            """
        ).fetchone()[0]
        master_conn.execute(
            """
            UPDATE history_entry
            SET asset_id = NULL
            WHERE asset_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM asset a WHERE a.id = history_entry.asset_id
              )
            """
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
        print(f"\u5df2\u4fee\u590d {before} \u6761\u5b64\u7acb\u64ad\u653e\u5386\u53f2\u8bb0\u5f55\u3002")
        print(f"revision \u5df2\u7edf\u4e00\u4e3a {target_revision}\u3002")
    except Exception:
        master_conn.rollback()
        root_conn.rollback()
        raise
    finally:
        master_conn.close()
        root_conn.close()

    issues = _foreign_key_issues(config.SERATO_MASTER_DB)
    if issues:
        print(f"\u4fee\u590d\u540e\u4ecd\u6709 {len(issues)} \u6761\u5916\u952e\u95ee\u9898\u3002")
        raise SystemExit(2)
    print("\u5916\u952e\u68c0\u67e5\u5df2\u901a\u8fc7\u3002")


if __name__ == "__main__":
    main()
