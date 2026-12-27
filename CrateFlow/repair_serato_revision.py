from __future__ import annotations

import sqlite3
import sys
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import serato_sync  # noqa: E402


def main() -> None:
    if serato_sync.is_serato_running():
        print("\u8bf7\u5148\u5b8c\u5168\u9000\u51fa Serato\uff0c\u518d\u6267\u884c\u4fee\u590d\u3002")
        raise SystemExit(2)

    serato_sync.backup_databases()
    root_conn = sqlite3.connect(serato_sync.config.SERATO_ROOT_DB)
    master_conn = sqlite3.connect(serato_sync.config.SERATO_MASTER_DB)
    try:
        root_revision = root_conn.execute(
            "SELECT revision FROM serato LIMIT 1"
        ).fetchone()[0]
        master_revision = master_conn.execute(
            "SELECT revision FROM location WHERE id = ?",
            (serato_sync.LOCAL_LOCATION_ID,),
        ).fetchone()[0]
        target = max(int(root_revision), int(master_revision))

        root_conn.execute("BEGIN IMMEDIATE")
        master_conn.execute("BEGIN IMMEDIATE")
        root_conn.execute(
            "UPDATE serato SET revision = ?",
            (target,),
        )
        master_conn.execute(
            "UPDATE location SET revision = ? WHERE id = ?",
            (target, serato_sync.LOCAL_LOCATION_ID),
        )
        root_conn.commit()
        master_conn.commit()

        print(f"root revision:   {root_revision} -> {target}")
        print(f"master revision: {master_revision} -> {target}")
        print("\u5df2\u5b8c\u6210 revision \u4e00\u81f4\u5316\u3002")
    except Exception:
        root_conn.rollback()
        master_conn.rollback()
        raise
    finally:
        root_conn.close()
        master_conn.close()


if __name__ == "__main__":
    main()
