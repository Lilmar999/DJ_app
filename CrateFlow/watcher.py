from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import artwork
import config
import id3
import ncm_decoder
import serato_sync


logger = logging.getLogger("ncm-auto")

PROJECT_DIR = Path(__file__).resolve().parent
ANALYZER_BINARY = PROJECT_DIR / "bin" / "serato_background_analyzer"
BACKGROUND_STATUS_FILE = config.STATE_DIR / "background_status.json"

_serato_worker_lock = threading.Lock()
_serato_worker_thread: threading.Thread | None = None
_serato_retry_after = 0.0
_serato_closed_since: float | None = None
_closed_batch_fingerprint: tuple[Any, ...] | None = None
_closed_batch_last_activity_at: float | None = None


def _ensure_directories() -> None:
    for path in (
        config.NCM_DIR,
        config.OUTPUT_DIR,
        config.PROCESSED_DIR,
        config.FAILED_DIR,
        config.STATE_DIR,
        config.BACKUP_DIR,
        config.LOG_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)


def _load_manifest() -> dict[str, Any]:
    if not config.MANIFEST_FILE.is_file():
        return {}
    try:
        with config.MANIFEST_FILE.open("r", encoding="utf-8") as src:
            value = json.load(src)
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _save_manifest(manifest: dict[str, Any]) -> None:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    with config.MANIFEST_FILE.open("w", encoding="utf-8") as dst:
        json.dump(manifest, dst, ensure_ascii=False, indent=2)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as src:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _afinfo(path: Path) -> tuple[float, float, float]:
    proc = subprocess.run(
        ["/usr/bin/afinfo", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    out = proc.stdout or ""
    sample_rate = 0.0
    bit_rate = 0.0
    duration = 0.0

    match = re.search(r"(\d+) Hz", out)
    if match:
        sample_rate = float(match.group(1))
    match = re.search(r"bit rate:\s+(\d+) bits per second", out)
    if match:
        bit_rate = float(match.group(1))
    match = re.search(r"estimated duration:\s+([0-9.]+) sec", out)
    if match:
        duration = float(match.group(1))
    return sample_rate, bit_rate, duration


def _unique_target(target: Path) -> Path:
    if not target.exists():
        return target
    for index in range(1, 10000):
        candidate = target.with_name(f"{target.stem} ({index}){target.suffix}")
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"\u65e0\u6cd5\u4e3a {target} \u5206\u914d\u552f\u4e00\u8f93\u51fa\u8def\u5f84")


def _serato_sync_message(result: str) -> str:
    if result == "skipped_serato_running":
        return (
            "Serato \u6b63\u5728\u8fd0\u884c\uff0c\u5df2\u6682\u505c\u5199\u5165"
            "\uff1b\u9000\u51fa Serato \u540e\u4f1a\u81ea\u52a8\u540c\u6b65"
        )

    if result.startswith("synced_"):
        parts = result.split("_")
        synced = int(parts[1])
        failed = int(parts[3])
        return (
            "Serato \u6b4c\u5355\u540c\u6b65\u5b8c\u6210\uff1a"
            f"\u6210\u529f {synced} \u9996\uff0c\u5931\u8d25 {failed} \u9996"
        )

    return f"Serato \u540c\u6b65\u72b6\u6001\uff1a{result}"


def _write_background_status(
    phase: str,
    title: str,
    detail: str,
    busy: bool = False,
    extra: dict[str, Any] | None = None,
) -> None:
    payload: dict[str, Any] = {
        "phase": phase,
        "title": title,
        "detail": detail,
        "busy": bool(busy),
        "pending_count": serato_sync.pending_sync_count(),
        "queue_count": serato_sync.background_queue_count(),
        "serato_running": serato_sync.is_serato_running(),
        "updated_at": time.time(),
    }
    if extra:
        payload.update(extra)
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    temp_path = BACKGROUND_STATUS_FILE.with_suffix(".json.tmp")
    with temp_path.open("w", encoding="utf-8") as dst:
        json.dump(payload, dst, ensure_ascii=False, indent=2)
    temp_path.replace(BACKGROUND_STATUS_FILE)


def _write_idle_status() -> None:
    _write_background_status(
        "idle",
        "\u540e\u53f0\u76d1\u542c\u8fd0\u884c\u4e2d",
        "",
        False,
    )


def _reset_closed_batch_tracking() -> None:
    global _closed_batch_fingerprint, _closed_batch_last_activity_at
    _closed_batch_fingerprint = None
    _closed_batch_last_activity_at = None


def _path_stat_token(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_size, stat.st_mtime_ns)


def _closed_batch_activity_fingerprint() -> tuple[Any, ...]:
    tokens: list[tuple[str, str, int, int]] = []

    # Include every top-level file, not only supported audio extensions, so a
    # partial NetEase download or temporary transfer also keeps the batch open.
    for folder in (config.NCM_DIR, config.RADIO_DIR):
        try:
            children = list(folder.iterdir())
        except OSError:
            continue
        for child in children:
            try:
                if not child.is_file():
                    continue
            except OSError:
                continue
            token = _path_stat_token(child)
            if token is not None:
                tokens.append(("file", str(child), token[0], token[1]))

    for label, folder in (
        ("ncm_dir", config.NCM_DIR),
        ("meta_dir", config.META_DIR),
        ("radio_dir", config.RADIO_DIR),
        ("output_dir", config.OUTPUT_DIR),
    ):
        token = _path_stat_token(folder)
        if token is not None:
            tokens.append(("dir", label, 0, token[1]))

    for label, path in (
        ("pending", config.PENDING_SERATO_FILE),
        ("background_queue", serato_sync.BACKGROUND_QUEUE_FILE),
    ):
        token = _path_stat_token(path)
        if token is not None:
            tokens.append(("state", label, token[0], token[1]))

    return tuple(sorted(tokens))


def _mark_closed_batch_activity(now: float) -> float:
    global _closed_batch_fingerprint, _closed_batch_last_activity_at
    fingerprint = _closed_batch_activity_fingerprint()
    if (
        _closed_batch_fingerprint != fingerprint
        or _closed_batch_last_activity_at is None
    ):
        _closed_batch_fingerprint = fingerprint
        _closed_batch_last_activity_at = now
    assert _closed_batch_last_activity_at is not None
    return max(
        0.0,
        float(config.SERATO_BATCH_QUIET_SECONDS)
        - (now - _closed_batch_last_activity_at),
    )


def _write_collecting_status(total_count: int, remaining: float) -> None:
    seconds = max(1, int(math.ceil(remaining)))
    _write_background_status(
        "collecting",
        "\u6b63\u5728\u6536\u96c6\u672c\u6279\u65b0\u6b4c",
        f"\u5df2\u6536\u96c6 {total_count} \u9996\uff0c"
        "\u7b49\u5f85\u672c\u8f6e\u4e0b\u8f7d\u5b8c\u6210\uff1b"
        f"\u7ea6 {seconds} \u79d2\u540e\u7edf\u4e00\u5206\u6790",
        True,
        {
            "batch_count": total_count,
            "batch_wait_seconds": round(remaining, 1),
        },
    )


def _run_analyzer_helper(
    portable_ids: set[str],
    timeout: float = 240.0,
) -> dict[str, Any]:
    if not ANALYZER_BINARY.is_file():
        return {
            "ok": False,
            "reason": "missing_helper",
            "error": "\u6ca1\u6709\u627e\u5230 Serato \u540e\u53f0\u5206\u6790\u7ec4\u4ef6",
        }
    try:
        proc = subprocess.run(
            [str(ANALYZER_BINARY)],
            input="\n".join(sorted(portable_ids)) + "\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "reason": "timeout"}
    except OSError as exc:
        return {"ok": False, "reason": "helper_failed", "error": str(exc)}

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
            "reason": "helper_failed",
            "error": (proc.stderr or proc.stdout or "\u672a\u77e5\u9519\u8bef")[-600:],
        }
    return payload


def _analysis_progress(
    portable_ids: set[str],
) -> tuple[set[str], set[str], dict[str, dict[str, Any]]]:
    try:
        state = serato_sync.analysis_state_for_portable_ids(portable_ids)
    except Exception:
        return set(), set(portable_ids), {}
    complete = {
        portable_id
        for portable_id in portable_ids
        if (
            portable_id in state
            and serato_sync.serato_analysis_ready(state[portable_id])
        )
    }
    return complete, portable_ids - complete, state


def _run_serato_round() -> bool:
    global _serato_retry_after

    pending_count = serato_sync.pending_sync_count()
    if pending_count > 0:
        if serato_sync.is_serato_running():
            _write_background_status(
                "importing",
                "\u6b63\u5728\u5bfc\u5165\u65b0\u6b4c",
                "Serato \u6b63\u5728\u8fd0\u884c\uff0c\u540e\u53f0\u5199\u5165\u66f2\u5e93\uff0c\u4e0d\u5173\u95ed\u5f53\u524d\u4f1a\u8bdd",
                True,
            )
            result = serato_sync.hot_import_pending()
            imported = result.get("imported", [])
            failed = result.get("failed", [])
            if imported:
                detail = (
                    f"\u5df2\u70ed\u5bfc\u5165 {len(imported)} \u9996\uff0c"
                    "\u5f53\u524d Serato \u4f1a\u8bdd\u4e0d\u53d7\u5f71\u54cd\uff1b"
                    "\u5173\u95ed Serato \u540e\u4f1a\u81ea\u52a8\u8865\u9f50"
                    "\u5206\u6790\u3001BPM \u548c Crate"
                )
                _write_background_status(
                    "imported_open",
                    "\u65b0\u6b4c\u5df2\u5bfc\u5165 Serato",
                    detail,
                    False,
                )
                logger.info("%s", detail)
            if failed:
                _serato_retry_after = time.monotonic() + 10.0
                if not imported:
                    _write_background_status(
                        "error",
                        "\u5bfc\u5165\u7b49\u5f85\u91cd\u8bd5",
                        f"{len(failed)} \u9996\u6b4c\u66f2\u6682\u672a\u5199\u5165\uff0c"
                        "\u7a0d\u540e\u81ea\u52a8\u91cd\u8bd5",
                        False,
                    )
                return False
            return True

        _write_background_status(
            "importing",
            "\u6b63\u5728\u540e\u53f0\u5bfc\u5165\u65b0\u6b4c",
            f"{pending_count} \u9996\u65b0\u6b4c\u5c06\u76f4\u63a5\u5199\u5165 Serato \u66f2\u5e93",
            True,
        )
        result = serato_sync.import_pending_for_closed_pipeline()
        imported = result.get("imported", [])
        failed = result.get("failed", [])
        if failed:
            _serato_retry_after = time.monotonic() + 10.0
            _write_background_status(
                "error",
                "\u5bfc\u5165\u7b49\u5f85\u91cd\u8bd5",
                f"{len(failed)} \u9996\u6b4c\u66f2\u6682\u672a\u5199\u5165\uff0c"
                "\u7a0d\u540e\u81ea\u52a8\u91cd\u8bd5",
                False,
            )
            if not imported:
                return False
        if serato_sync.is_serato_running():
            _write_background_status(
                "imported_open",
                "\u65b0\u6b4c\u5df2\u5bfc\u5165 Serato",
                f"\u5df2\u5bfc\u5165 {len(imported)} \u9996\uff0c"
                "\u5f53\u524d Serato \u6b63\u5728\u4f7f\u7528\uff0c\u5173\u95ed\u540e\u81ea\u52a8\u7ee7\u7eed",
                False,
            )
            return True

    entries = serato_sync.background_queue_entries()
    portable_ids = {
        str(item.get("portable_id") or "")
        for item in entries
        if item.get("portable_id")
    }
    if not portable_ids:
        return True
    if serato_sync.is_serato_running():
        return True

    complete, incomplete, _state = _analysis_progress(portable_ids)
    if incomplete:
        _write_background_status(
            "starting_serato",
            "\u6b63\u5728\u542f\u52a8 Serato \u81ea\u5e26\u5206\u6790",
            f"\u4e3a {len(incomplete)} \u9996\u65b0\u6b4c\u542f\u52a8"
            " Serato \u540e\u53f0\u5206\u6790",
            True,
        )
        response = _run_analyzer_helper(incomplete)
        complete, incomplete, _state = _analysis_progress(portable_ids)
        if serato_sync.is_serato_running():
            _write_background_status(
                "imported_open",
                "\u68c0\u6d4b\u5230 Serato \u6b63\u5728\u4f7f\u7528",
                f"\u5f53\u524d\u4f1a\u8bdd\u4fdd\u6301\u4e0d\u52a8\uff0c"
                f"\u5269\u4f59 {len(incomplete)} \u9996\u5728\u5173\u95ed\u540e\u81ea\u52a8\u7ee7\u7eed",
                False,
            )
            return True
        reason = str(response.get("reason") or "")
        if reason == "needs_accessibility":
            _write_background_status(
                "needs_permissions",
                "\u540e\u53f0\u5206\u6790\u7b49\u5f85\u8f85\u52a9\u529f\u80fd\u6388\u6743",
                "\u81ea\u52a8\u70b9\u51fb Serato \u5185\u7f6e\u201c\u5206\u6790\u6587\u4ef6\u201d"
                "\u9700\u8981\u4e00\u6b21\u8f85\u52a9\u529f\u80fd\u6388\u6743\uff0c"
                "\u5f00\u542f\u540e\u4f1a\u81ea\u52a8\u7ee7\u7eed",
                False,
            )
            _serato_retry_after = time.monotonic() + 15.0
            return False
        if reason == "needs_screen_recording":
            _write_background_status(
                "needs_permissions",
                "\u540e\u53f0\u5206\u6790\u7b49\u5f85\u5c4f\u5e55\u5f55\u5236\u6388\u6743",
                "\u81ea\u52a8\u5b9a\u4f4d Serato \u5185\u7f6e\u201c\u5206\u6790\u6587\u4ef6\u201d"
                "\u6309\u94ae\u9700\u8981\u4e00\u6b21\u5c4f\u5e55\u5f55\u5236\u6388\u6743\uff0c"
                "\u5f00\u542f\u540e\u4f1a\u81ea\u52a8\u7ee7\u7eed",
                False,
            )
            _serato_retry_after = time.monotonic() + 15.0
            return False
        if reason in {"serato_running", "user_took_over"}:
            _write_background_status(
                "imported_open",
                "\u68c0\u6d4b\u5230 Serato \u6b63\u5728\u4f7f\u7528",
                f"\u5f53\u524d\u4f1a\u8bdd\u4fdd\u6301\u4e0d\u52a8\uff0c"
                f"\u5269\u4f59 {len(incomplete)} \u9996\u5728\u5173\u95ed\u540e\u81ea\u52a8\u7ee7\u7eed",
                False,
            )
            return True
        if not complete:
            _write_background_status(
                "error",
                "Serato \u540e\u53f0\u5206\u6790\u672a\u5b8c\u6210",
                response.get("error")
                or f"\u539f\u56e0\uff1a{reason or 'unknown'}\uff0c\u7a0d\u540e\u81ea\u52a8\u91cd\u8bd5",
                False,
            )
            _serato_retry_after = time.monotonic() + 15.0
            return False

    if not complete:
        _write_background_status(
            "error",
            "\u7b49\u5f85 Serato \u5b8c\u6210\u5206\u6790",
            "Serato \u5c1a\u672a\u5199\u56de\u5206\u6790\u7ed3\u679c\uff0c\u7a0d\u540e\u81ea\u52a8\u91cd\u8bd5",
            False,
        )
        _serato_retry_after = time.monotonic() + 10.0
        return False

    _write_background_status(
        "finishing",
        "\u6b63\u5728\u6821\u51c6 BPM \u548c BeatGrid",
        f"\u5df2\u7531 Serato \u5206\u6790 {len(complete)} \u9996\uff0c"
        "\u6b63\u5728\u540e\u53f0\u590d\u6838\u8282\u62cd\u3001BPM \u5e76\u5f52\u7c7b Crate",
        True,
    )
    final = serato_sync.finalize_background_imports(complete)
    if not final.get("ok"):
        _write_background_status(
            "error",
            "\u6574\u7406\u7b49\u5f85\u91cd\u8bd5",
            f"\u540e\u53f0\u5199\u5165\u66f2\u5e93\u5931\u8d25\uff08{final.get('reason') or 'unknown'}\uff09\uff0c"
            "\u7a0d\u540e\u81ea\u52a8\u91cd\u8bd5",
            False,
        )
        _serato_retry_after = time.monotonic() + 10.0
        return False

    serato_sync.remove_background_entries(complete)
    remaining = (
        serato_sync.background_queue_count()
        + serato_sync.pending_sync_count()
    )
    if remaining > 0:
        _write_background_status(
            "analyzing",
            "\u6b63\u5728\u7ee7\u7eed\u6574\u7406\u5269\u4f59\u6b4c\u66f2",
            f"\u5df2\u5904\u7406 {len(complete)} \u9996\uff0c\u5269\u4f59 {remaining} \u9996",
            True,
        )
        return False

    unresolved = final.get("unresolved") or []
    detail = (
        f"\u5df2\u4f7f\u7528 Serato \u81ea\u5e26\u5206\u6790 \u00b7 "
        f"\u5b8c\u6210 {len(complete)} \u9996\u65b0\u6b4c\u7684 BPM\u3001"
        "BeatGrid \u548c Crate \u6574\u7406"
    )
    beatgrid_result = final.get("beatgrid_result") or {}
    refined_grids = int(beatgrid_result.get("written") or 0)
    if refined_grids > 0:
        detail += f" \u00b7 \u5df2\u4fee\u590d {refined_grids} \u9996 BPM/\u7f51\u683c"
    elif (
        beatgrid_result.get("invoked")
        and not beatgrid_result.get("ok", True)
    ):
        detail += " \u00b7 BeatGrid \u6821\u51c6\u672a\u5b8c\u6210"
    if unresolved:
        detail += f" \u00b7 {len(unresolved)} \u9996\u672a\u8bc6\u522b\u5230 BPM"
    _write_background_status(
        "complete",
        "\u6574\u7406\u5b8c\u6210",
        detail,
        False,
        {
            "completed_count": len(complete),
            "unresolved_count": len(unresolved),
        },
    )
    logger.info("%s", detail)
    return True


def _serato_worker_main() -> None:
    global _serato_worker_thread, _serato_retry_after
    try:
        _run_serato_round()
    except Exception:
        logger.exception("\u540e\u53f0 Serato \u6574\u7406\u6d41\u7a0b\u51fa\u9519")
        _serato_retry_after = time.monotonic() + 15.0
        try:
            _write_background_status(
                "error",
                "\u540e\u53f0\u6574\u7406\u7b49\u5f85\u91cd\u8bd5",
                "\u540e\u53f0\u5904\u7406\u51fa\u73b0\u9519\u8bef\uff0c\u7a0d\u540e\u81ea\u52a8\u91cd\u8bd5",
                False,
            )
        except Exception:
            pass
    finally:
        with _serato_worker_lock:
            _serato_worker_thread = None


def _update_serato_closed_state(running: bool, now: float | None = None) -> None:
    global _serato_closed_since, _closed_batch_fingerprint
    global _closed_batch_last_activity_at
    current = time.monotonic() if now is None else now
    if running:
        _serato_closed_since = None
        _closed_batch_fingerprint = None
        _closed_batch_last_activity_at = None
        return
    if _serato_closed_since is None:
        _serato_closed_since = current
        _closed_batch_fingerprint = None
        _closed_batch_last_activity_at = current


def _ensure_serato_worker() -> None:
    global _serato_worker_thread
    now = time.monotonic()
    running = serato_sync.is_serato_running()
    _update_serato_closed_state(running, now)
    pending_count = serato_sync.pending_sync_count()
    queue_count = serato_sync.background_queue_count()
    if pending_count == 0 and queue_count == 0:
        _reset_closed_batch_tracking()
        return
    if running and pending_count == 0:
        _reset_closed_batch_tracking()
        return

    with _serato_worker_lock:
        worker_alive = (
            _serato_worker_thread is not None
            and _serato_worker_thread.is_alive()
        )

    if not running:
        wait_remaining = _mark_closed_batch_activity(now)
        if wait_remaining > 0.0:
            if not worker_alive and now >= _serato_retry_after:
                _write_collecting_status(
                    pending_count + queue_count,
                    wait_remaining,
                )
            return

    if worker_alive:
        return
    if now < _serato_retry_after:
        return
    with _serato_worker_lock:
        if _serato_worker_thread is not None and _serato_worker_thread.is_alive():
            return
        worker = threading.Thread(
            target=_serato_worker_main,
            name="serato-background-worker",
            daemon=True,
        )
        _serato_worker_thread = worker
    worker.start()


def _move_processed(ncm_path: Path) -> None:
    target = _unique_target(config.PROCESSED_DIR / ncm_path.name)
    ncm_path.rename(target)

    lrc_path = ncm_path.with_suffix(".lrc")
    if lrc_path.is_file():
        lrc_target = _unique_target(config.PROCESSED_DIR / lrc_path.name)
        lrc_path.rename(lrc_target)


def _move_failed(audio_path: Path) -> None:
    target = _unique_target(config.FAILED_DIR / audio_path.name)
    audio_path.rename(target)

    lrc_path = audio_path.with_suffix(".lrc")
    if lrc_path.is_file():
        lrc_target = _unique_target(config.FAILED_DIR / lrc_path.name)
        lrc_path.rename(lrc_target)


def _artist_text(metadata: dict[str, Any]) -> str:
    artist = metadata.get("artist")
    if not artist:
        return ""
    names: list[str] = []
    for item in artist:
        if isinstance(item, list) and item:
            names.append(str(item[0]))
        elif isinstance(item, str):
            names.append(item)
    return ", ".join(name for name in names if name)


def _metadata_from_audio_path(path: Path) -> dict[str, str]:
    title = path.stem
    artist = ""
    if " - " in path.stem:
        artist, title = path.stem.split(" - ", 1)
    return {
        "musicName": title.strip(),
        "artist": artist.strip(),
        "album": "",
        "format": path.suffix.lower().lstrip("."),
    }


def _resolve_ncm_cover(
    metadata: dict[str, Any],
) -> tuple[Path | None, tuple[bytes, str] | None]:
    cover_path = ncm_decoder.resolve_cover(metadata)
    if (
        cover_path is not None
        and artwork.read_cover_image(cover_path) is not None
    ):
        return cover_path, None
    try:
        cover_image = artwork.find_cover_for_metadata(
            metadata,
            allow_network=True,
        )
    except Exception:
        cover_image = None
    return None, cover_image


def _process_audio(path: Path, manifest: dict[str, Any]) -> None:
    if path.stat().st_size <= 0:
        raise ValueError(f"\u6587\u4ef6\u4e3a\u7a7a\uff1a{path}")

    file_hash = _sha256(path)
    if file_hash in manifest:
        _move_processed(path)
        logger.info("\u5df2\u5904\u7406\u8fc7\uff0c\u8df3\u8fc7\uff1a%s", path.name)
        return

    is_ncm = path.suffix.lower() == ".ncm"
    if is_ncm:
        with path.open("rb") as src:
            if src.read(len(ncm_decoder.NCM_MAGIC)) != ncm_decoder.NCM_MAGIC:
                raise ValueError(f"Not an NCM file: {path}")
        metadata = ncm_decoder.read_metadata(path)
        audio_format = str(metadata.get("format", "mp3")).lower()
        if audio_format not in {"mp3", "flac"}:
            audio_format = "mp3"
    else:
        metadata = _metadata_from_audio_path(path)
        audio_format = str(metadata.get("format", "mp3")).lower()
        if audio_format not in {"mp3", "flac"}:
            audio_format = "mp3"

    output_name = f"{path.stem}.{audio_format}" if is_ncm else path.name
    final_path = config.OUTPUT_DIR / output_name
    final_path = _unique_target(final_path)
    raw_path = config.STATE_DIR / f"{file_hash}.raw.{audio_format}"

    try:
        if is_ncm:
            ncm_decoder.decode_ncm(path, raw_path)
            cover_path, cover_image = _resolve_ncm_cover(metadata)
            if audio_format == "mp3":
                id3.write_tagged_mp3(
                    raw_path,
                    final_path,
                    metadata,
                    cover_path,
                    cover_image,
                )
            else:
                shutil.copy2(raw_path, final_path)
        else:
            shutil.copy2(path, final_path)
    finally:
        if raw_path.exists():
            raw_path.unlink()

    if audio_format == "mp3":
        try:
            artwork.ensure_cover(final_path, allow_network=True)
        except Exception:
            logger.warning(
                "\u81ea\u52a8\u8865\u5145\u5c01\u9762\u5931\u8d25\uff0c\u5df2\u4fdd\u7559\u539f\u97f3\u9891\uff1a%s",
                final_path.name,
                exc_info=True,
            )

    sample_rate, bit_rate, duration = _afinfo(final_path)
    if bit_rate <= 0:
        bit_rate = float(metadata.get("bitrate", 0))
    if sample_rate <= 0:
        sample_rate = 44100.0

    track: dict[str, Any] = {
        "file_path": str(final_path),
        "file_size": final_path.stat().st_size,
        "sample_rate": sample_rate,
        "bit_rate": bit_rate,
        "format": audio_format,
        "artist": _artist_text(metadata) if is_ncm else str(metadata.get("artist", "")),
        "title": str(metadata.get("musicName", path.stem)),
        "album": str(metadata.get("album", "")),
        "length_sec": int(duration),
        "length_ms": int(duration * 1000),
        "source_hash": file_hash,
    }

    _move_processed(path)
    manifest[file_hash] = {
        "source": path.name,
        "output": str(final_path),
        "created": time.time(),
    }
    _save_manifest(manifest)
    serato_sync.add_pending(track)
    logger.info(
        "\u6b4c\u66f2\u5df2\u6210\u529f\u8f6c\u6362\uff1a%s -> %s\uff08%.0f Hz\uff0c%.0f kbps\uff09",
        path.name,
        final_path,
        sample_rate,
        bit_rate / 1000,
    )


def _stable_candidates() -> list[Path]:
    candidates: list[Path] = []
    for pattern in ("*.ncm", "*.mp3", "*.flac"):
        candidates.extend(config.NCM_DIR.glob(pattern))
        if config.RADIO_DIR.exists():
            candidates.extend(config.RADIO_DIR.glob(pattern))
    return sorted(set(candidates))


def _repair_missing_output_covers(allow_network: bool = True) -> int:
    if not config.OUTPUT_DIR.is_dir():
        return 0
    repaired = 0
    for path in sorted(config.OUTPUT_DIR.glob("*.mp3")):
        try:
            if id3.has_apic(path):
                continue
            if artwork.ensure_cover(path, allow_network=allow_network):
                repaired += 1
                logger.info(
                    "\u5df2\u8865\u9f50\u4e13\u8f91\u5c01\u9762\uff1a%s",
                    path.name,
                )
        except Exception:
            logger.warning(
                "\u8865\u9f50\u4e13\u8f91\u5c01\u9762\u5931\u8d25\uff1a%s",
                path.name,
                exc_info=True,
            )
    if repaired:
        logger.info(
            "\u672c\u6b21\u542f\u52a8\u5171\u8865\u9f50 %d \u9996\u6b4c\u66f2\u7684\u4e13\u8f91\u5c01\u9762",
            repaired,
        )
    return repaired


def _start_cover_repair() -> None:
    threading.Thread(
        target=_repair_missing_output_covers,
        name="cover-repair",
        daemon=True,
    ).start()


def run_forever(
    stop_event: threading.Event | None = None,
    parent_pid: int = 0,
) -> None:
    _ensure_directories()
    _start_cover_repair()
    manifest = _load_manifest()
    candidates: dict[str, tuple[int, int, float]] = {}
    _write_idle_status()

    logger.info("\u5df2\u6253\u5f00\u76d1\u542c\uff1a%s", config.NCM_DIR)
    while True:
        if parent_pid > 0:
            try:
                os.kill(parent_pid, 0)
            except OSError:
                logger.info("\u7236\u8fdb\u7a0b\u5df2\u9000\u51fa\uff0c\u505c\u6b62\u76d1\u542c")
                break
        if stop_event is not None and stop_event.is_set():
            logger.info("\u5df2\u505c\u6b62\u76d1\u542c")
            break
        try:
            paths = {path: path.stat() for path in _stable_candidates()}
            now = time.time()

            for path in list(candidates):
                if path not in paths:
                    candidates.pop(path, None)

            for path, stat in paths.items():
                signature = (stat.st_size, stat.st_mtime_ns)
                previous = candidates.get(path)
                if previous is None:
                    candidates[path] = (*signature, now)
                elif previous[:2] != signature:
                    candidates[path] = (*signature, now)
                elif now - previous[2] >= config.STABLE_SECONDS:
                    try:
                        _process_audio(path, manifest)
                    except ValueError as exc:
                        logger.error(
                            "\u65e0\u6548\u97f3\u9891\u5df2\u79fb\u5165\u65e0\u6cd5\u8f6c\u6362\u76ee\u5f55\uff1a%s\uff08%s\uff09",
                            path.name,
                            exc,
                        )
                        _move_failed(path)
                    except Exception:
                        logger.exception(
                            "\u5904\u7406\u97f3\u9891\u5931\u8d25\uff0c\u5c06\u5728\u540e\u7eed\u5faa\u73af\u91cd\u8bd5\uff1a%s",
                            path.name,
                        )
                    candidates.pop(path, None)

        except Exception:
            logger.exception(
                "\u76d1\u542c\u5faa\u73af\u51fa\u73b0\u9519\u8bef"
                "\uff0c\u5df2\u8df3\u8fc7\u672c\u8f6e\uff0c\u7ee7\u7eed\u8fd0\u884c"
            )

        _ensure_serato_worker()

        if stop_event is not None:
            stop_event.wait(config.POLL_INTERVAL_SECONDS)
        else:
            time.sleep(config.POLL_INTERVAL_SECONDS)


def run_once() -> None:
    """Process every currently visible NCM once and then sync Serato if safe."""

    _ensure_directories()
    manifest = _load_manifest()
    for path in _stable_candidates():
        try:
            _process_audio(path, manifest)
        except ValueError as exc:
            logger.error(
                "\u65e0\u6548\u97f3\u9891\u5df2\u79fb\u5165\u65e0\u6cd5\u8f6c\u6362\u76ee\u5f55\uff1a%s\uff08%s\uff09",
                path.name,
                exc,
            )
            _move_failed(path)
        except Exception:
            logger.exception(
                "\u5904\u7406\u97f3\u9891\u5931\u8d25\uff0c\u5df2\u8df3\u8fc7\uff1a%s",
                path.name,
            )

    _run_serato_round()



def setup_logging() -> None:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    handlers = [
        logging.FileHandler(config.LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(),
    ]
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
    )


def main() -> None:
    setup_logging()
    arguments = sys.argv[1:]
    parent_pid = 0
    if "--parent-pid" in arguments:
        index = arguments.index("--parent-pid")
        if index + 1 < len(arguments):
            try:
                parent_pid = max(0, int(arguments[index + 1]))
            except ValueError:
                parent_pid = 0
    if "--once" in arguments:
        run_once()
    else:
        run_forever(parent_pid=parent_pid)


if __name__ == "__main__":
    main()
