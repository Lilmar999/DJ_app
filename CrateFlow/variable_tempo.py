from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

for _thread_env in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
):
    os.environ.setdefault(_thread_env, "1")

import beatgrid
import config
import recommendations


SCAN_VERSION = 2
MIN_SPAN_BPM = beatgrid.MIN_DYNAMIC_SPAN_BPM
MIN_TRACK_SECONDS = 12.0
MAX_TRACK_SECONDS = 720.0
LOCAL_EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".aiff", ".aif"}
VARIABLE_TITLE_SUFFIX_RE = re.compile(
    r"\s*\[\d+(?:\.\d+)?(?:→\d+(?:\.\d+)?)+(?:\s*BPM)?\]\s*$"
)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as dst:
        json.dump(payload, dst, ensure_ascii=False, indent=2)
    temporary.replace(path)


def _file_signature(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return int(stat.st_size), int(stat.st_mtime_ns)


def _format_bpm(value: float) -> str:
    if not math.isfinite(value) or value <= 0:
        return "--"
    if abs(value - round(value)) <= 0.15:
        return str(int(round(value)))
    return f"{value:.1f}"


def _label_for_bpms(bpms: list[float]) -> str:
    if not bpms:
        return ""
    return "→".join(
        _format_bpm(float(value))
        for value in _collapse_bpms(bpms)
    )


def _collapse_bpms(bpms: list[float]) -> list[float]:
    collapsed: list[float] = []
    for value in bpms:
        if collapsed and abs(float(value) - collapsed[-1]) <= 1.0:
            continue
        collapsed.append(float(value))
    return collapsed


def _quick_analyze(
    path: Path,
    serato_bpm: float,
) -> dict[str, Any]:
    import soundfile

    try:
        info = soundfile.info(str(path))
        duration = (
            float(info.frames) / float(info.samplerate)
            if info.samplerate > 0
            else 0.0
        )
        if duration < MIN_TRACK_SECONDS or duration > MAX_TRACK_SECONDS:
            return {
                "tempo": 0.0,
                "beats": [],
                "segments": [],
                "quick_variable": False,
                "quick_span": 0.0,
                "analysis_error": "",
                "skipped": (
                    "too_short" if duration < MIN_TRACK_SECONDS else "too_long"
                ),
            }
    except Exception:
        pass

    analyzed = beatgrid._analyze_audio(
        path,
        serato_bpm if serato_bpm > 0 else None,
        quick=True,
    )
    segments = [
        {
            "start_s": float(segment["start_s"]),
            "end_s": float(segment["end_s"]),
            "bpm": float(segment["bpm"]),
            "score": float(segment.get("score") or 0.0),
        }
        for segment in analyzed.get("segments") or []
        if 45.0 <= float(segment.get("bpm") or 0.0) <= 220.0
    ]
    bpms = [float(segment["bpm"]) for segment in segments]
    span = max(bpms) - min(bpms) if len(bpms) >= 2 else 0.0
    return {
        "tempo": float(analyzed.get("tempo") or 0.0),
        "beats": list(analyzed.get("beats") or []),
        "segments": segments,
        "quick_variable": len(bpms) >= 2 and span >= MIN_SPAN_BPM,
        "quick_span": float(span),
        "analysis_error": "",
        "skipped": "",
    }


def _refine_variable(
    path: Path,
    serato_bpm: float,
) -> dict[str, Any]:
    analyzed = beatgrid._analyze_audio(
        path,
        serato_bpm if serato_bpm > 0 else None,
        quick=False,
    )
    beats = [
        float(value)
        for value in analyzed.get("beats") or []
        if math.isfinite(float(value))
    ]
    segments = [
        {
            "start_s": float(segment["start_s"]),
            "end_s": float(segment["end_s"]),
            "bpm": float(segment["bpm"]),
            "score": float(segment.get("score") or 0.0),
        }
        for segment in analyzed.get("segments") or []
        if 45.0 <= float(segment.get("bpm") or 0.0) <= 220.0
    ]
    bpms = [
        float(segment["bpm"])
        for segment in segments
    ]
    span = max(bpms) - min(bpms) if len(bpms) >= 2 else 0.0
    durations = [
        float(segment["end_s"]) - float(segment["start_s"])
        for segment in segments
    ]
    scores = [
        float(segment.get("score") or 0.0)
        for segment in segments
    ]
    if len(segments) >= 2 and min(durations, default=0.0) >= 10.0 and min(
        scores,
        default=0.0,
    ) >= 0.55:
        confidence = "high"
    elif len(segments) >= 2:
        confidence = "medium"
    else:
        confidence = "low"
    variable = (
        len(bpms) >= 2
        and span >= MIN_SPAN_BPM
        and confidence in {"high", "medium"}
    )
    return {
        "tempo": float(analyzed.get("tempo") or 0.0),
        "beats": beats,
        "segments": segments,
        "bpms": bpms,
        "span": float(span),
        "variable": variable,
        "confidence": confidence,
        "timeline": segments,
        "duration": float(analyzed.get("duration") or 0.0),
        "consistency": float(analyzed.get("consistency") or 0.0),
    }


def scan_track(task: tuple[str, float]) -> dict[str, Any]:
    raw_path, serato_bpm = task
    path = Path(raw_path).expanduser().resolve()
    checked_at = time.time()
    try:
        size, mtime_ns = _file_signature(path)
    except OSError as exc:
        return {
            "path": str(path),
            "size": 0,
            "mtime_ns": 0,
            "serato_bpm": float(serato_bpm or 0.0),
            "variable": False,
            "bpm_min": 0.0,
            "bpm_max": 0.0,
            "bpm_before": 0.0,
            "bpm_after": 0.0,
            "bpm_label": "",
            "bpm_path": "",
            "segments": [],
            "checked_at": checked_at,
            "error": str(exc),
            "skipped": "",
        }

    try:
        quick = _quick_analyze(path, float(serato_bpm or 0.0))
        if quick.get("skipped"):
            return {
                "path": str(path),
                "size": size,
                "mtime_ns": mtime_ns,
                "serato_bpm": float(serato_bpm or 0.0),
                "variable": False,
                "bpm_min": 0.0,
                "bpm_max": 0.0,
                "bpm_before": 0.0,
                "bpm_after": 0.0,
                "bpm_label": "",
                "bpm_path": "",
                "segments": [],
                "checked_at": checked_at,
                "error": "",
                "skipped": str(quick["skipped"]),
            }
        if quick["quick_variable"]:
            refined = _refine_variable(path, float(serato_bpm or 0.0))
            bpms = refined["bpms"]
            variable = bool(refined["variable"])
            timeline = refined["timeline"]
            tempo = refined["tempo"]
            consistency = refined["consistency"]
            confidence = str(refined.get("confidence") or "low")
            refined_used = True
        else:
            bpms = [
                float(segment["bpm"])
                for segment in quick["segments"]
                if 45.0 <= float(segment["bpm"]) <= 220.0
            ]
            variable = False
            timeline = []
            tempo = float(quick["tempo"])
            consistency = 0.0
            confidence = "low"
            refined_used = False
        if not bpms:
            bpm_min = 0.0
            bpm_max = 0.0
            bpm_before = 0.0
            bpm_after = 0.0
            bpm_label = ""
            bpm_path = ""
        else:
            bpm_min = float(min(bpms))
            bpm_max = float(max(bpms))
            bpm_before = float(bpms[0])
            bpm_after = float(bpms[-1])
            display_bpms = _collapse_bpms(bpms)
            bpm_label = _label_for_bpms(display_bpms)
            bpm_path = "→".join(
                _format_bpm(value) for value in display_bpms
            )
        return {
            "path": str(path),
            "size": size,
            "mtime_ns": mtime_ns,
            "serato_bpm": float(serato_bpm or 0.0),
            "tempo": float(tempo),
            "consistency": float(consistency),
            "variable": bool(variable),
            "confidence": confidence,
            "refined": refined_used,
            "bpm_min": bpm_min,
            "bpm_max": bpm_max,
            "bpm_before": bpm_before,
            "bpm_after": bpm_after,
            "bpm_label": bpm_label,
            "bpm_path": bpm_path,
            "segments": timeline,
            "checked_at": checked_at,
            "error": "",
            "skipped": "",
        }
    except Exception as exc:
        return {
            "path": str(path),
            "size": size,
            "mtime_ns": mtime_ns,
            "serato_bpm": float(serato_bpm or 0.0),
            "variable": False,
            "bpm_min": 0.0,
            "bpm_max": 0.0,
            "bpm_before": 0.0,
            "bpm_after": 0.0,
            "bpm_label": "",
            "bpm_path": "",
            "segments": [],
            "checked_at": checked_at,
            "error": str(exc),
            "skipped": "",
        }


def _load_cache(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"version": SCAN_VERSION, "revision": 0, "tracks": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"version": SCAN_VERSION, "revision": 0, "tracks": {}}
    if not isinstance(payload, dict) or payload.get("version") != SCAN_VERSION:
        return {"version": SCAN_VERSION, "revision": 0, "tracks": {}}
    if not isinstance(payload.get("tracks"), dict):
        payload["tracks"] = {}
    return payload


def _library_tracks(
    master_db: Path | None = None,
) -> list[dict[str, Any]]:
    db_path = master_db or config.SERATO_MASTER_DB
    if not db_path.is_file():
        raise RuntimeError(f"Serato database not found: {db_path}")
    conn = recommendations._connect_readonly(db_path)
    try:
        locations = recommendations._resolve_locations(conn)
        rows = conn.execute(
            """
            SELECT portable_id, location_id, file_name, artist, name,
                   album, bpm, is_missing
            FROM asset
            WHERE portable_id NOT LIKE 'streaming://%'
            ORDER BY artist COLLATE NOCASE, name COLLATE NOCASE
            """
        ).fetchall()
    finally:
        conn.close()

    by_path: dict[str, dict[str, Any]] = {}
    for row in rows:
        portable_id = str(row[0] or "")
        if not portable_id:
            continue
        location_id = int(row[1] or 0)
        file_name = str(row[2] or "")
        artist = str(row[3] or "")
        title = str(row[4] or file_name or "")
        title = VARIABLE_TITLE_SUFFIX_RE.sub("", title).strip() or title
        album = str(row[5] or "")
        bpm = float(row[6] or 0.0)
        is_missing = int(row[7] or 0)
        if is_missing:
            continue
        file_path = recommendations._resolve_track_path(
            portable_id,
            location_id,
            locations,
        )
        if not file_path:
            continue
        path = Path(file_path).expanduser()
        if path.suffix.lower() not in LOCAL_EXTENSIONS:
            continue
        try:
            resolved = str(path.resolve())
        except OSError:
            continue
        if not Path(resolved).is_file():
            continue
        if resolved in by_path:
            existing = by_path[resolved]
            if not existing.get("artist") and artist:
                existing["artist"] = artist
            if not existing.get("title") and title:
                existing["title"] = title
            if not existing.get("album") and album:
                existing["album"] = album
            if not existing.get("bpm") and bpm:
                existing["bpm"] = bpm
            continue
        by_path[resolved] = {
            "path": resolved,
            "portable_id": portable_id,
            "location_id": location_id,
            "file_name": file_name,
            "title": title,
            "artist": artist,
            "album": album,
            "bpm": bpm,
        }
    return list(by_path.values())


def _is_fresh(
    entry: dict[str, Any] | None,
    path: Path,
) -> bool:
    if not isinstance(entry, dict) or entry.get("error"):
        return False
    try:
        size, mtime_ns = _file_signature(path)
    except OSError:
        return False
    return (
        int(entry.get("size") or 0) == size
        and int(entry.get("mtime_ns") or 0) == mtime_ns
    )


def _variable_payload(
    cache: dict[str, Any],
    tracks_by_path: dict[str, dict[str, Any]],
    revision: int,
) -> tuple[dict[str, Any], str]:
    variable: list[dict[str, Any]] = []
    for path, entry in cache["tracks"].items():
        if not entry.get("variable") or entry.get("error"):
            continue
        if tracks_by_path and path not in tracks_by_path:
            continue
        track = tracks_by_path.get(path, {})
        variable.append(
            {
                "path": path,
                "title": str(track.get("title") or Path(path).stem),
                "artist": str(track.get("artist") or ""),
                "album": str(track.get("album") or ""),
                "serato_bpm": float(entry.get("serato_bpm") or 0.0),
                "bpm_min": float(entry.get("bpm_min") or 0.0),
                "bpm_max": float(entry.get("bpm_max") or 0.0),
                "bpm_before": float(entry.get("bpm_before") or 0.0),
                "bpm_after": float(entry.get("bpm_after") or 0.0),
                "bpm_label": str(entry.get("bpm_label") or ""),
                "bpm_path": str(entry.get("bpm_path") or ""),
                "confidence": str(entry.get("confidence") or ""),
                "segments": list(entry.get("segments") or []),
            }
        )
    variable.sort(
        key=lambda item: (
            item["artist"].casefold(),
            item["title"].casefold(),
            item["path"].casefold(),
        )
    )
    payload = {
        "revision": int(revision),
        "updated_at": time.time(),
        "min_span_bpm": float(MIN_SPAN_BPM),
        "count": len(variable),
        "tracks": {item["path"]: item for item in variable},
    }
    lines = [
        f"变速歌曲清单（共 {len(variable)} 首）",
        f"判定阈值：稳定阶段 BPM 跨度 ≥ {MIN_SPAN_BPM:g}",
        "",
    ]
    for index, item in enumerate(variable, 1):
        artist = item["artist"]
        title = item["title"]
        label = item["bpm_label"] or "--"
        after = _format_bpm(item["bpm_after"])
        name = f"{artist} - {title}" if artist else title
        qualifier = "（中置信）" if item["confidence"] == "medium" else ""
        lines.append(
            f"{index}. {name} [{label} BPM]（变速后 {after} BPM）{qualifier}"
        )
        if item["bpm_path"] and item["bpm_path"] != label:
            lines.append(f"   BPM 路径：{item['bpm_path']}")
        lines.append(f"   {item['path']}")
    return payload, "\n".join(lines) + "\n"


def write_outputs(
    cache: dict[str, Any],
    tracks_by_path: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], str]:
    revision = int(cache.get("revision") or 0) + 1
    cache["revision"] = revision
    _write_json_atomic(config.TEMPO_SCAN_CACHE_FILE, cache)
    payload, report = _variable_payload(
        cache,
        tracks_by_path,
        revision,
    )
    _write_json_atomic(config.VARIABLE_TRACKS_FILE, payload)
    config.VARIABLE_TRACKS_REPORT_FILE.parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    config.VARIABLE_TRACKS_REPORT_FILE.write_text(
        report,
        encoding="utf-8",
    )
    return payload, report


def scan_library(
    master_db: Path | None = None,
    workers: int = 4,
    force: bool = False,
    limit: int = 0,
) -> dict[str, Any]:
    tracks = _library_tracks(master_db)
    if limit > 0:
        tracks = tracks[:limit]
    tracks_by_path = {track["path"]: track for track in tracks}
    cache = _load_cache(config.TEMPO_SCAN_CACHE_FILE)
    cache_tracks = cache.setdefault("tracks", {})

    tasks: list[tuple[str, float]] = []
    for track in tracks:
        path = Path(track["path"])
        entry = cache_tracks.get(track["path"])
        if not force and _is_fresh(entry, path):
            continue
        tasks.append((track["path"], float(track.get("bpm") or 0.0)))

    variable_paths = {
        path
        for path, entry in cache_tracks.items()
        if path in tracks_by_path
        and isinstance(entry, dict)
        and entry.get("variable")
        and not entry.get("error")
    }
    variable_cached = len(variable_paths)
    progress = {
        "running": True,
        "started_at": time.time(),
        "updated_at": time.time(),
        "total": len(tasks),
        "processed": 0,
        "remaining": len(tasks),
        "cached_total": len(tracks) - len(tasks),
        "variable_count": variable_cached,
        "last_track": "",
    }
    _write_json_atomic(config.TEMPO_SCAN_PROGRESS_FILE, progress)
    print(
        f"Library tracks: {len(tracks)}, cached: {len(tracks) - len(tasks)}, "
        f"to scan: {len(tasks)}, workers: {workers}",
        flush=True,
    )
    if not tasks:
        payload, report = write_outputs(cache, tracks_by_path)
        progress.update(
            {
                "running": False,
                "finished_at": time.time(),
                "updated_at": time.time(),
                "processed": 0,
                "remaining": 0,
                "variable_count": payload["count"],
            }
        )
        _write_json_atomic(config.TEMPO_SCAN_PROGRESS_FILE, progress)
        return payload

    process_pool = concurrent.futures.ProcessPoolExecutor(
        max_workers=max(1, workers)
    )
    variable_count = variable_cached
    processed = 0
    interrupted = False
    try:
        future_map = {
            process_pool.submit(scan_track, task): task
            for task in tasks
        }
        for future in concurrent.futures.as_completed(future_map):
            result = future.result()
            cache_tracks[result["path"]] = result
            processed += 1
            if result.get("variable"):
                variable_paths.add(result["path"])
                track = tracks_by_path.get(result["path"], {})
                print(
                    "VARIABLE {} - {} [{} BPM]".format(
                        track.get("artist") or "?",
                        track.get("title") or Path(result["path"]).name,
                        result.get("bpm_label") or "--",
                    ),
                    flush=True,
                )
            else:
                variable_paths.discard(result["path"])
                if result.get("error"):
                    print(
                        f"ERROR {result['path']}: {result['error']}",
                        flush=True,
                    )
            variable_count = len(variable_paths)
            progress.update(
                {
                    "updated_at": time.time(),
                    "processed": processed,
                    "remaining": len(tasks) - processed,
                    "variable_count": variable_count,
                    "last_track": result["path"],
                }
            )
            if processed % 10 == 0 or result.get("variable"):
                _write_json_atomic(config.TEMPO_SCAN_CACHE_FILE, cache)
                _write_json_atomic(
                    config.TEMPO_SCAN_PROGRESS_FILE,
                    progress,
                )
            if processed % 50 == 0:
                print(
                    f"Progress {processed}/{len(tasks)} "
                    f"variable={variable_count}",
                    flush=True,
                )
            if processed % 50 == 0:
                cache["revision"] = int(cache.get("revision") or 0) + 1
                _write_json_atomic(config.TEMPO_SCAN_CACHE_FILE, cache)
                payload, _report = _variable_payload(
                    cache,
                    tracks_by_path,
                    cache["revision"],
                )
                _write_json_atomic(config.VARIABLE_TRACKS_FILE, payload)
    except KeyboardInterrupt:
        interrupted = True
    finally:
        process_pool.shutdown(
            wait=True,
            cancel_futures=interrupted,
        )
        progress.update(
            {
                "running": False,
                "finished_at": time.time(),
                "updated_at": time.time(),
                "remaining": max(0, len(tasks) - processed),
                "variable_count": variable_count,
            }
        )
        _write_json_atomic(config.TEMPO_SCAN_PROGRESS_FILE, progress)
        payload, report = write_outputs(cache, tracks_by_path)
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan the Serato library for variable-tempo tracks."
    )
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--master-db", type=Path)
    args = parser.parse_args()
    payload = scan_library(
        master_db=args.master_db,
        workers=max(1, args.workers),
        force=args.force,
        limit=max(0, args.limit),
    )
    print(
        json.dumps(
            {
                "ok": True,
                "variable_count": payload.get("count", 0),
                "cache": str(config.TEMPO_SCAN_CACHE_FILE),
                "result": str(config.VARIABLE_TRACKS_FILE),
                "report": str(config.VARIABLE_TRACKS_REPORT_FILE),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
