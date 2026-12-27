from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import config


PROJECT_DIR = Path(__file__).resolve().parent
WATCHER_SCRIPT = PROJECT_DIR / "watcher.py"
RUNTIME_FILE = config.STATE_DIR / "runtime.json"
GUI_STDOUT = config.LOG_DIR / "gui.out.log"
GUI_STDERR = config.LOG_DIR / "gui.err.log"


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        with path.open("r", encoding="utf-8") as src:
            return json.load(src)
    except Exception:
        return default


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as dst:
        json.dump(value, dst, ensure_ascii=False, indent=2)


def _read_runtime() -> dict[str, Any]:
    value = _read_json(RUNTIME_FILE, {})
    return value if isinstance(value, dict) else {}


def _write_runtime(value: dict[str, Any]) -> None:
    _write_json(RUNTIME_FILE, value)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def is_running() -> bool:
    runtime = _read_runtime()
    pid = runtime.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return False
    if _pid_alive(pid):
        return bool(runtime.get("running", True))
    _write_runtime({"running": False, "stopped_at": time.time()})
    return False


def start_watcher() -> dict[str, Any]:
    if is_running():
        return {"ok": False, "reason": "already_running"}

    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)

    with GUI_STDOUT.open("a", encoding="utf-8") as stdout:
        with GUI_STDERR.open("a", encoding="utf-8") as stderr:
            proc = subprocess.Popen(
                [sys.executable, "-B", str(WATCHER_SCRIPT)],
                cwd=str(PROJECT_DIR),
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                start_new_session=True,
            )

    _write_runtime(
        {
            "running": True,
            "pid": proc.pid,
            "started_at": time.time(),
        }
    )
    return {"ok": True, "pid": proc.pid}


def stop_watcher() -> dict[str, Any]:
    runtime = _read_runtime()
    pid = runtime.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        _write_runtime({"running": False, "stopped_at": time.time()})
        return {"ok": False, "reason": "not_running"}

    if not _pid_alive(pid):
        _write_runtime({"running": False, "stopped_at": time.time()})
        return {"ok": False, "reason": "not_running"}

    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass

    for _ in range(30):
        if not _pid_alive(pid):
            break
        time.sleep(0.1)
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

    _write_runtime({"running": False, "stopped_at": time.time()})
    return {"ok": True, "pid": pid}


def run_once() -> dict[str, Any]:
    if is_running():
        return {"ok": False, "reason": "already_running"}

    proc = subprocess.run(
        [sys.executable, "-B", str(WATCHER_SCRIPT), "--once"],
        cwd=str(PROJECT_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }


def get_converted_tracks() -> list[dict[str, Any]]:
    manifest = _read_json(config.MANIFEST_FILE, {})
    if not isinstance(manifest, dict):
        return []

    tracks: list[dict[str, Any]] = []
    for source_hash, item in manifest.items():
        if not isinstance(item, dict):
            continue
        output = str(item.get("output", ""))
        source = str(item.get("source", ""))
        created = item.get("created", 0)
        if not output:
            continue
        output_path = Path(output)
        tracks.append(
            {
                "source_hash": source_hash,
                "source": source,
                "file_name": output_path.name,
                "output": output,
                "created": created,
                "size": output_path.stat().st_size if output_path.is_file() else 0,
            }
        )

    tracks.sort(key=lambda item: item.get("created", 0), reverse=True)
    return tracks


def get_pending_count() -> int:
    pending = _read_json(config.PENDING_SERATO_FILE, [])
    return len(pending) if isinstance(pending, list) else 0


def get_log_tail(lines: int = 200) -> str:
    if not config.LOG_FILE.is_file():
        return ""
    try:
        with config.LOG_FILE.open("r", encoding="utf-8", errors="replace") as src:
            all_lines = src.readlines()
        return "".join(all_lines[-lines:])
    except Exception:
        return ""


def get_status() -> dict[str, Any]:
    tracks = get_converted_tracks()
    return {
        "running": is_running(),
        "converted_count": len(tracks),
        "pending_count": get_pending_count(),
    }


def open_output_dir() -> dict[str, Any]:
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.Popen(["open", str(config.OUTPUT_DIR)])
        return {"ok": True}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}


def clear_converted_history() -> dict[str, Any]:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        _write_json(config.MANIFEST_FILE, {})
        return {"ok": True}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}


def clean_old_ncm_files() -> dict[str, Any]:
    roots = [config.NCM_DIR]
    if config.RADIO_DIR.exists():
        roots.append(config.RADIO_DIR)
    if config.PROCESSED_DIR.exists():
        roots.append(config.PROCESSED_DIR)

    deleted: list[str] = []
    patterns = ("*.ncm", "*.lrc")
    for root in roots:
        if not root.exists():
            continue
        for pattern in patterns:
            for path in sorted(root.glob(pattern)):
                try:
                    path.unlink()
                    deleted.append(str(path))
                except OSError:
                    pass

    return {"ok": True, "deleted_count": len(deleted), "deleted": deleted}
