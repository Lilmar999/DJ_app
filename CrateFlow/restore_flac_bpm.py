from __future__ import annotations

import sqlite3
import sys
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import bpm_tags  # noqa: E402
import config  # noqa: E402
import serato_sync  # noqa: E402


BACKUP_MASTER = (
    PROJECT_DIR
    / "backups"
    / "master-20260914-214641-079484.sqlite"
)


def main() -> None:
    if serato_sync.is_serato_running():
        print("\u8bf7\u5148\u5b8c\u5168\u9000\u51fa Serato\uff0c\u518d\u6267\u884c FLAC BPM \u6062\u590d\u3002")
        raise SystemExit(2)

    if not BACKUP_MASTER.is_file():
        print(f"\u5907\u4efd\u4e0d\u5b58\u5728\uff1a{BACKUP_MASTER}")
        raise SystemExit(2)

    backup = sqlite3.connect(
        f"file:{BACKUP_MASTER}?immutable=1",
        uri=True,
    )
    rows = backup.execute(
        """
        SELECT portable_id, bpm, file_name
        FROM asset
        WHERE location_id = ?
          AND lower(format) = 'flac'
          AND bpm IS NOT NULL
          AND bpm > 0
        """,
        (serato_sync.LOCAL_LOCATION_ID,),
    ).fetchall()
    backup.close()

    if not rows:
        print("\u5907\u4efd\u4e2d\u6ca1\u6709\u53ef\u6062\u590d\u7684 FLAC BPM\u3002")
        return

    serato_sync.backup_databases()
    root_conn = sqlite3.connect(config.SERATO_ROOT_DB)
    master_conn = sqlite3.connect(config.SERATO_MASTER_DB)
    try:
        root_revision_row = root_conn.execute(
            "SELECT revision FROM serato LIMIT 1"
        ).fetchone()
        master_revision_row = master_conn.execute(
            "SELECT revision FROM location WHERE id = ?",
            (serato_sync.LOCAL_LOCATION_ID,),
        ).fetchone()
        current_revision = max(
            int(root_revision_row[0]) if root_revision_row else 0,
            int(master_revision_row[0]) if master_revision_row else 0,
        )
        target_revision = current_revision + 1

        root_conn.execute("BEGIN IMMEDIATE")
        master_conn.execute("BEGIN IMMEDIATE")
        restored = 0

        for portable_id, original_bpm, file_name in rows:
            file_path = Path("/") / str(portable_id).lstrip("/")
            if not file_path.is_file():
                continue

            try:
                bpm_tags.update_embedded_bpm(file_path, float(original_bpm))
            except Exception:
                continue

            master_row = master_conn.execute(
                """
                SELECT id
                FROM asset
                WHERE location_id = ? AND portable_id = ?
                LIMIT 1
                """,
                (serato_sync.LOCAL_LOCATION_ID, portable_id),
            ).fetchone()
            root_row = root_conn.execute(
                "SELECT id FROM asset WHERE portable_id = ? LIMIT 1",
                (portable_id,),
            ).fetchone()
            if master_row is None or root_row is None:
                continue

            master_conn.execute(
                "UPDATE asset SET bpm = ? WHERE id = ?",
                (float(original_bpm), int(master_row[0])),
            )
            root_conn.execute(
                "UPDATE asset SET bpm = ?, revision = ? WHERE id = ?",
                (
                    float(original_bpm),
                    target_revision,
                    int(root_row[0]),
                ),
            )
            restored += 1

        master_conn.execute(
            "UPDATE location SET revision = ? WHERE id = ?",
            (target_revision, serato_sync.LOCAL_LOCATION_ID),
        )
        root_conn.execute(
            "UPDATE serato SET revision = ?",
            (target_revision,),
        )
        root_conn.commit()
        master_conn.commit()

        print(f"\u5df2\u6062\u590d {restored} \u9996 FLAC \u7684\u539f\u59cb BPM\u3002")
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
