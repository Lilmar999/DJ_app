from __future__ import annotations

import shutil
import sqlite3
import sys
import time
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import serato_sync  # noqa: E402


MASTER_BACKUP = (
    PROJECT_DIR
    / "backups"
    / "master-20260914-214641-079484.sqlite"
)
ROOT_BACKUP = (
    PROJECT_DIR
    / "backups"
    / "root-20260914-214641-093532.sqlite"
)


def _quick_check(path: Path) -> bool:
    connection = sqlite3.connect(f"file:{path}?immutable=1", uri=True)
    try:
        row = connection.execute("PRAGMA quick_check").fetchone()
        return bool(row and row[0] == "ok")
    finally:
        connection.close()


def _backup_current(path: Path, stamp: str) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        source = Path(str(path) + suffix)
        if source.is_file():
            target = PROJECT_DIR / "backups" / f"pre-restore-{stamp}-{source.name}"
            shutil.copy2(source, target)


def _remove_sidecars(path: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists():
            sidecar.unlink()


def main() -> None:
    force = "--force" in sys.argv[1:]
    if not force and serato_sync.is_serato_running():
        print("\u8bf7\u5148\u5b8c\u5168\u9000\u51fa Serato\uff0c\u518d\u6267\u884c\u6062\u590d\u3002")
        raise SystemExit(2)

    for path in (MASTER_BACKUP, ROOT_BACKUP):
        if not path.is_file():
            print(f"\u5907\u4efd\u6587\u4ef6\u4e0d\u5b58\u5728\uff1a{path}")
            raise SystemExit(2)
        if not _quick_check(path):
            print(f"\u5907\u4efd\u6587\u4ef6\u68c0\u67e5\u5931\u8d25\uff1a{path}")
            raise SystemExit(2)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    _backup_current(serato_sync.config.SERATO_MASTER_DB, stamp)
    _backup_current(serato_sync.config.SERATO_ROOT_DB, stamp)

    shutil.copy2(MASTER_BACKUP, serato_sync.config.SERATO_MASTER_DB)
    shutil.copy2(ROOT_BACKUP, serato_sync.config.SERATO_ROOT_DB)
    _remove_sidecars(serato_sync.config.SERATO_MASTER_DB)
    _remove_sidecars(serato_sync.config.SERATO_ROOT_DB)

    if not _quick_check(serato_sync.config.SERATO_MASTER_DB):
        print("master.sqlite \u6062\u590d\u540e\u68c0\u67e5\u5931\u8d25\u3002")
        raise SystemExit(2)
    if not _quick_check(serato_sync.config.SERATO_ROOT_DB):
        print("root.sqlite \u6062\u590d\u540e\u68c0\u67e5\u5931\u8d25\u3002")
        raise SystemExit(2)

    print("\u5df2\u6062\u590d master.sqlite \u548c root.sqlite\u3002")
    print("\u6062\u590d\u524d\u7684\u5f53\u524d\u6570\u636e\u5e93\u5df2\u5907\u4efd\u5230 ncm-auto/backups\u3002")


if __name__ == "__main__":
    main()
