from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import queue
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Native math libraries must stay single-threaded: the recommender used to
# deadlock after OpenBLAS initialized when it later forked pgrep.
for _thread_env in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
):
    os.environ.setdefault(_thread_env, "1")

import artwork
import config
import serato_process
import dj_session
import energy
import energy_calibration
import id3
import recommendation_feedback
import task_center


KEY_NUMBER_RE = re.compile(r"^\s*(\d{1,2})\s*([ABab])\s*$")
OPEN_KEY_RE = re.compile(r"^\s*(\d{1,2})\s*([mdMD])\s*$")
STANDARD_KEY_RE = re.compile(
    r"^\s*([A-Ga-g])\s*([#b\u266f\u266d]?)\s*(maj|major|min|minor|m|M)?\s*$"
)
LOCATION_URI_RE = re.compile(r"^(.+)/_Serato_/Library/location\.sqlite$")
MAX_BPM_DIFFERENCE = 5.0
ENERGY_TREND_THRESHOLD = 0.04
LIVE_DECK_BPM_PITCH_THRESHOLD = 0.1
LIVE_DECK_BPM_DELTA_THRESHOLD = 0.35

MAJOR_TO_CAMELOT = {
    "C": (8, "B"),
    "C#": (3, "B"),
    "Db": (3, "B"),
    "D": (10, "B"),
    "D#": (5, "B"),
    "Eb": (5, "B"),
    "E": (12, "B"),
    "F": (7, "B"),
    "F#": (2, "B"),
    "Gb": (2, "B"),
    "G": (9, "B"),
    "G#": (4, "B"),
    "Ab": (4, "B"),
    "A": (11, "B"),
    "A#": (6, "B"),
    "Bb": (6, "B"),
    "B": (1, "B"),
}

MINOR_TO_CAMELOT = {
    "C": (5, "A"),
    "C#": (12, "A"),
    "Db": (12, "A"),
    "D": (7, "A"),
    "D#": (2, "A"),
    "Eb": (2, "A"),
    "E": (9, "A"),
    "F": (4, "A"),
    "F#": (11, "A"),
    "Gb": (11, "A"),
    "G": (6, "A"),
    "G#": (1, "A"),
    "Ab": (1, "A"),
    "A": (8, "A"),
    "A#": (3, "A"),
    "Bb": (3, "A"),
    "B": (10, "A"),
}


@dataclass(frozen=True)
class CamelotKey:
    number: int
    letter: str

    @property
    def label(self) -> str:
        return f"{self.number}{self.letter}"

    @property
    def standard(self) -> str:
        for root, value in MAJOR_TO_CAMELOT.items():
            if value == (self.number, "B"):
                return root
        for root, value in MINOR_TO_CAMELOT.items():
            if value == (self.number, "A"):
                return f"{root}m"
        return self.label


def parse_camelot_key(value: Any) -> CamelotKey | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    match = KEY_NUMBER_RE.match(text)
    if match:
        number = int(match.group(1))
        if 1 <= number <= 12:
            return CamelotKey(number, match.group(2).upper())
    match = OPEN_KEY_RE.match(text)
    if match:
        number = int(match.group(1))
        if 1 <= number <= 12:
            suffix = match.group(2)
            letter = "A" if suffix == "m" else "B"
            return CamelotKey(number, letter)
    match = STANDARD_KEY_RE.match(text)
    if not match:
        return None
    root = match.group(1).upper() + match.group(2).replace("\u266f", "#").replace(
        "\u266d", "b"
    )
    suffix = match.group(3) or ""
    minor = suffix in {"m", "min", "minor"}
    table = MINOR_TO_CAMELOT if minor else MAJOR_TO_CAMELOT
    mapped = table.get(root)
    if mapped is None:
        return None
    return CamelotKey(mapped[0], mapped[1])


def key_compatibility(
    current: CamelotKey | None,
    candidate: CamelotKey | None,
) -> tuple[float, str, int]:
    if current is None:
        return 0.55, "无调性参考", 1
    if candidate is None:
        return 0.12, "未知调性", 0
    same_letter = current.letter == candidate.letter
    delta = (candidate.number - current.number) % 12
    if same_letter:
        if delta == 0:
            return 1.0, "同调", 10
        if delta == 1:
            return 0.90, "升 1", 9
        if delta == 11:
            return 0.84, "降 1", 8
        if delta == 2:
            return 0.66, "升 2", 6
        if delta == 10:
            return 0.52, "降 2", 5
        return 0.18, "跳调", 2
    if delta == 0:
        return 0.86, "关系调", 7
    if delta == 1:
        return 0.56, "斜接 +1", 4
    if delta == 11:
        return 0.50, "斜接 -1", 3
    return 0.10, "跳调", 1


def bpm_compatibility(
    current_bpm: float,
    candidate_bpm: float,
) -> tuple[float, str, float, float, bool]:
    if current_bpm <= 0 or candidate_bpm <= 0:
        return 0.20, "BPM 未知", candidate_bpm, 0.0, True

    # Compare at the higher BPM scale. For a 90 BPM current track,
    # 176 BPM is checked as 180 vs 176 (4 BPM, accepted), while 174 BPM
    # is 180 vs 174 (6 BPM, rejected).
    options = (
        (abs(candidate_bpm - current_bpm), 1.0, "直混", candidate_bpm),
        (
            abs(candidate_bpm - current_bpm * 2.0),
            0.5,
            "半速",
            candidate_bpm * 0.5,
        ),
        (
            abs(candidate_bpm * 2.0 - current_bpm),
            2.0,
            "倍速",
            candidate_bpm * 2.0,
        ),
    )
    allowed = [
        option for option in options if option[0] <= MAX_BPM_DIFFERENCE
    ]
    if not allowed:
        closest = min(options, key=lambda option: option[0])
        return 0.0, "BPM 差 >5", candidate_bpm, closest[0], False

    diff_bpm, _factor, label, effective = min(
        allowed,
        key=lambda option: (option[0], abs(option[1] - 1.0)),
    )
    if diff_bpm <= 0.5:
        score = 1.0
    else:
        score = max(0.05, 1.0 - 0.95 * ((diff_bpm - 0.5) / 4.5))
    return score, label, effective, diff_bpm, True


def ramp_bpm_match(
    current_bpm: float,
    candidate_bpm: float,
) -> tuple[float, str, float, float, float] | None:
    """Find a same-scale effective BPM that is incrementally above current."""
    if current_bpm <= 0 or candidate_bpm <= 0:
        return None
    options = [
        (
            candidate_bpm - current_bpm,
            1.0,
            "直混",
            candidate_bpm,
        ),
        (
            candidate_bpm * 0.5 - current_bpm,
            0.5,
            "半速",
            candidate_bpm * 0.5,
        ),
        (
            candidate_bpm * 2.0 - current_bpm,
            2.0,
            "倍速",
            candidate_bpm * 2.0,
        ),
    ]
    allowed = [
        option
        for option in options
        if RAMP_MIN_STEP_BPM <= option[0] <= RAMP_MAX_STEP_BPM
    ]
    if not allowed:
        return None
    delta, factor, label, effective = min(
        allowed,
        key=lambda option: (
            abs(option[1] - 1.0),
            abs(option[0] - 5.0),
        ),
    )
    step_score = max(
        0.55,
        1.0 - 0.45 * abs(delta - 5.0) / 5.0,
    )
    return step_score, label, effective, delta, factor


def _base_path(database_uri: str) -> str:
    if database_uri.endswith("/root.sqlite"):
        return "/"
    match = LOCATION_URI_RE.match(database_uri)
    if match:
        return match.group(1).rstrip("/") + "/"
    return "/"


def _resolve_locations(conn: sqlite3.Connection) -> dict[int, str]:
    try:
        rows = conn.execute(
            "SELECT location_id, database_uri FROM connection"
        ).fetchall()
    except sqlite3.Error:
        return {}
    return {
        int(location_id): _base_path(str(uri or ""))
        for location_id, uri in rows
    }


def _resolve_track_path(
    portable_id: str,
    location_id: int,
    locations: dict[int, str],
) -> str:
    if not portable_id:
        return ""
    normalized = portable_id.replace("\\", "/")
    if normalized.startswith("/"):
        return normalized
    base = locations.get(location_id, "/")
    return base + normalized


def _normalized_track_identity(
    portable_id: str,
    file_path: str,
    title: str,
    artist: str,
) -> str:
    if portable_id:
        return portable_id.casefold()
    if file_path:
        return file_path.casefold()
    return f"{title.casefold()}::{artist.casefold()}"


def _normalized_song_key(track: dict[str, Any]) -> str:
    title = str(track.get("title") or "").strip().casefold()
    artist = str(track.get("artist") or "").strip().casefold()
    if not title and not artist:
        return ""
    seconds = int(
        round(float(track.get("length_ms") or 0.0) / 1000.0)
    )
    return f"{title}::{artist}::{seconds}"


def energy_trend(
    delta: float,
    energy_range: dict[str, Any] | tuple[float, float] | None = None,
) -> tuple[str, str]:
    value = float(delta or 0.0)
    span = 1.0
    if isinstance(energy_range, dict):
        low = float(energy_range.get("min") or 0.0)
        high = float(energy_range.get("max") or 1.0)
        span = max(0.05, high - low)
    elif isinstance(energy_range, (tuple, list)) and len(energy_range) == 2:
        span = max(
            0.05,
            float(energy_range[1]) - float(energy_range[0]),
        )
    normalized = value / span
    percent = int(math.floor(abs(normalized) * 100.0 + 0.5))
    if normalized >= ENERGY_TREND_THRESHOLD:
        return "up", f"能量上升{percent}%"
    if normalized <= -ENERGY_TREND_THRESHOLD:
        return "down", f"能量下降{percent}%"
    return "steady", f"能量维持{percent}%"


def _load_target_deck(source_deck: Any) -> int:
    try:
        number = int(source_deck or 0)
    except (TypeError, ValueError):
        return 0
    if number in {1, 3}:
        return number + 1
    if number in {2, 4}:
        return number - 1
    return 0


def _library_energy_range(
    library: list[dict[str, Any]],
    energy_cache: energy.EnergyCache,
    library_signature: tuple[tuple[str, int, int], ...],
    energy_version: int,
) -> dict[str, float]:
    global _ENERGY_RANGE_CACHE
    calibration_signature = str(
        getattr(energy_cache, "calibration_signature", "0")
    )
    cache_key = (
        f"{repr(library_signature)}|{energy_version}|"
        f"{len(library)}|{calibration_signature}"
    )
    if _ENERGY_RANGE_CACHE[0] == cache_key:
        low, high, span = _ENERGY_RANGE_CACHE[1]
        return {
            "min": low,
            "max": high,
            "range": span,
            "min_percent": low * 100.0,
            "max_percent": high * 100.0,
        }
    values: list[float] = []
    for track in library:
        path = str(
            track.get("resolved_file_path")
            or track.get("file_path")
            or ""
        )
        bpm = float(
            track.get("recommendation_bpm")
            or track.get("bpm")
            or 0.0
        )
        if not path or bpm <= 0.0:
            continue
        profile = _profile_for(
            energy_cache,
            path,
            bpm,
            str(track.get("genre") or ""),
            include_embedding=False,
            already_resolved=bool(track.get("resolved_file_path")),
        )
        value = float(
            profile.get("energy")
            if profile.get("energy") is not None
            else energy.bpm_proxy_energy(bpm)
        )
        if math.isfinite(value):
            values.append(max(0.0, min(1.0, value)))
    if values:
        low = min(values)
        high = max(values)
        span = max(0.05, high - low)
    else:
        low, high, span = 0.0, 1.0, 1.0
    _ENERGY_RANGE_CACHE = (cache_key, (low, high, span))
    return {
        "min": low,
        "max": high,
        "range": span,
        "min_percent": low * 100.0,
        "max_percent": high * 100.0,
    }


def cover_path_for_track(file_path: str) -> str:
    if not file_path:
        return ""
    path = Path(file_path).expanduser()
    if not path.is_file():
        return ""
    try:
        resolved = str(path.resolve())
    except OSError:
        resolved = str(path)
    digest = hashlib.sha1(resolved.encode("utf-8")).hexdigest()[:20]
    covers_dir = config.STATE_DIR / "covers"
    for extension in (".jpg", ".png"):
        candidate = covers_dir / f"{digest}{extension}"
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return str(candidate)
        except OSError:
            continue

    image: tuple[bytes, str] | None = None
    try:
        image = id3.read_apic(path)
    except Exception:
        image = None
    if image is None:
        try:
            track = artwork.find_netease_track(path)
            if track is not None:
                image = artwork.find_track_cover_bytes(track)
        except Exception:
            image = None
    if image is None:
        return ""

    data, mime = image
    extension = (
        ".png"
        if mime == "image/png" or data.startswith(b"\x89PNG\r\n\x1a\n")
        else ".jpg"
    )
    covers_dir.mkdir(parents=True, exist_ok=True)
    target = covers_dir / f"{digest}{extension}"
    temporary = target.with_suffix(
        target.suffix + f".{os.getpid()}.tmp"
    )
    try:
        temporary.write_bytes(data)
        temporary.replace(target)
    except OSError:
        return ""
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass
    return str(target)


_VARIABLE_INDEX_CACHE: tuple[
    tuple[str, int, int] | None,
    dict[str, dict[str, Any]],
] = (None, {})


def load_variable_track_index() -> dict[str, dict[str, Any]]:
    global _VARIABLE_INDEX_CACHE
    path = config.VARIABLE_TRACKS_FILE
    try:
        stat = path.stat()
        signature = (str(path), int(stat.st_size), int(stat.st_mtime_ns))
    except OSError:
        _VARIABLE_INDEX_CACHE = (None, {})
        return {}
    if _VARIABLE_INDEX_CACHE[0] == signature:
        return _VARIABLE_INDEX_CACHE[1]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        _VARIABLE_INDEX_CACHE = (signature, {})
        return {}
    tracks = payload.get("tracks") if isinstance(payload, dict) else None
    index: dict[str, dict[str, Any]] = {}
    if isinstance(tracks, dict):
        for raw_path, value in tracks.items():
            if not isinstance(value, dict):
                continue
            try:
                resolved = str(Path(str(raw_path)).expanduser().resolve())
            except OSError:
                resolved = str(raw_path)
            index[resolved] = dict(value)
    _VARIABLE_INDEX_CACHE = (signature, index)
    return index


def _first_variable_bpm(variable: dict[str, Any]) -> float:
    segments = variable.get("segments")
    if isinstance(segments, list):
        ordered: list[tuple[float, int, float]] = []
        for index, segment in enumerate(segments):
            if not isinstance(segment, dict):
                continue
            try:
                bpm = float(segment.get("bpm") or 0.0)
            except (TypeError, ValueError):
                continue
            if bpm <= 0:
                continue
            try:
                start = float(segment.get("start_s") or 0.0)
            except (TypeError, ValueError):
                start = float(index)
            ordered.append((start, index, bpm))
        if ordered:
            ordered.sort(key=lambda item: (item[0], item[1]))
            return ordered[0][2]

    try:
        first = float(variable.get("bpm_before") or 0.0)
    except (TypeError, ValueError):
        first = 0.0
    if first > 0:
        return first

    for key in ("bpm_path", "bpm_label"):
        match = re.search(r"\d+(?:\.\d+)?", str(variable.get(key) or ""))
        if match:
            try:
                parsed = float(match.group(0))
            except ValueError:
                continue
            if parsed > 0:
                return parsed
    return 0.0


def _variable_bpm_segments(
    variable: dict[str, Any],
) -> list[dict[str, float]]:
    raw_segments = variable.get("segments")
    if not isinstance(raw_segments, list):
        return []
    prepared: list[tuple[float, int, float, float]] = []
    for index, segment in enumerate(raw_segments):
        if not isinstance(segment, dict):
            continue
        try:
            bpm = float(segment.get("bpm") or 0.0)
            start = float(segment.get("start_s") or 0.0)
            end = float(segment.get("end_s") or 0.0)
        except (TypeError, ValueError):
            continue
        if bpm <= 0 or start < 0:
            continue
        prepared.append((start, index, bpm, end))
    prepared.sort(key=lambda item: (item[0], item[1]))
    result: list[dict[str, float]] = []
    for index, (start, _original_index, bpm, end) in enumerate(prepared):
        next_start = (
            prepared[index + 1][0]
            if index + 1 < len(prepared)
            else float("inf")
        )
        if end <= start:
            end = next_start if next_start > start else float("inf")
        result.append(
            {
                "start_s": start,
                "end_s": end,
                "bpm": bpm,
            }
        )
    return result


def _hot_cue_recommendation_bpm(
    track_path: Any,
    variable: dict[str, Any],
) -> float:
    path_text = str(track_path or "").strip()
    if not path_text:
        return 0.0
    try:
        cues = id3.read_serato_hot_cues(Path(path_text).expanduser())
    except (OSError, ValueError):
        return 0.0
    if len(cues) < 2:
        return 0.0
    first_s, second_s = cues[0], cues[1]
    segments = _variable_bpm_segments(variable)
    if not segments:
        return 0.0

    overlapping: list[tuple[float, float, float]] = []
    for segment in segments:
        overlap = max(
            0.0,
            min(segment["end_s"], second_s)
            - max(segment["start_s"], first_s),
        )
        if overlap > 0:
            overlapping.append(
                (overlap, -segment["start_s"], segment["bpm"])
            )
    if overlapping:
        overlapping.sort(reverse=True)
        return overlapping[0][2]

    midpoint = (first_s + second_s) / 2.0
    for segment in segments:
        if segment["start_s"] <= midpoint <= segment["end_s"]:
            return segment["bpm"]
    nearest = min(
        segments,
        key=lambda segment: min(
            abs(midpoint - segment["start_s"]),
            abs(midpoint - segment["end_s"])
            if math.isfinite(segment["end_s"])
            else float("inf"),
        ),
    )
    return nearest["bpm"]


def _apply_variable_tempo(
    track: dict[str, Any],
    variable: dict[str, Any] | None,
) -> dict[str, Any]:
    raw_bpm = float(track.get("bpm") or 0.0)
    title = str(track.get("title") or "")
    if variable:
        base_title = str(variable.get("title") or title)
        first_bpm = _first_variable_bpm(variable)
        hot_cue_bpm = _hot_cue_recommendation_bpm(
            track.get("file_path"),
            variable,
        )
        if hot_cue_bpm > 0:
            recommendation_bpm = hot_cue_bpm
            recommendation_bpm_source = "hot_cues"
        elif first_bpm > 0:
            recommendation_bpm = first_bpm
            recommendation_bpm_source = "first_segment"
        else:
            recommendation_bpm = raw_bpm
            recommendation_bpm_source = "serato"
        bpm_after = float(
            variable.get("bpm_after")
            or variable.get("bpm_max")
            or raw_bpm
        )
        label = str(variable.get("bpm_label") or "")
        track.update(
            {
                "variable_tempo": True,
                "bpm_before": float(variable.get("bpm_before") or 0.0),
                "bpm_after": bpm_after,
                "bpm_min": float(variable.get("bpm_min") or 0.0),
                "bpm_max": float(variable.get("bpm_max") or 0.0),
                "bpm_label": label,
                "bpm_path": str(variable.get("bpm_path") or label),
                "bpm_segments": list(variable.get("segments") or []),
                "recommendation_bpm": recommendation_bpm,
                "recommendation_bpm_source": recommendation_bpm_source,
                "display_title": (
                    f"{base_title} [{label}]" if label else base_title
                ),
            }
        )
    else:
        track.update(
            {
                "variable_tempo": False,
                "bpm_before": 0.0,
                "bpm_after": 0.0,
                "bpm_min": 0.0,
                "bpm_max": 0.0,
                "bpm_label": "",
                "bpm_path": "",
                "bpm_segments": [],
                "recommendation_bpm": raw_bpm,
                "recommendation_bpm_source": "serato",
                "display_title": title,
            }
        )
    return track


class LibraryCache:
    def __init__(self, master_db: Path | None = None) -> None:
        self.master_db = master_db or config.SERATO_MASTER_DB
        self.signature: tuple[Any, ...] = ()
        self.structure_signature: tuple[Any, ...] = ()
        self.play_count_signature: tuple[int, ...] = ()
        self.tracks: list[dict[str, Any]] = []
        self.by_identity: dict[str, dict[str, Any]] = {}
        self.by_path: dict[str, dict[str, Any]] = {}
        self.variable_by_path: dict[str, dict[str, Any]] = {}
        self.max_play_count = 0
        self._asset_columns: tuple[str, ...] | None = None

    def _signature(
        self,
        conn: sqlite3.Connection,
    ) -> tuple[tuple[Any, ...], tuple[Any, ...], tuple[int, ...]]:
        # Serato writes deck/history rows into the same WAL throughout a set.
        # A WAL mtime signature used to invalidate the whole asset library on
        # every track change, adding a ~0.4s cold rebuild to the live path.
        # Track only asset/connection changes that can affect recommendations.
        try:
            if self._asset_columns is None:
                self._asset_columns = tuple(
                    str(row[1])
                    for row in conn.execute("PRAGMA table_info(asset)").fetchall()
                )
            columns = set(self._asset_columns)
            expressions = ["COUNT(*)"]
            if "id" in columns:
                expressions.append("COALESCE(MAX(id), 0)")
            if "time_modified" in columns:
                expressions.append("COALESCE(MAX(time_modified), 0)")
            if "bpm" in columns:
                expressions.append(
                    "COALESCE(CAST(SUM(COALESCE(bpm, 0)) * 100 AS INTEGER), 0)"
                )
            if "length_ms" in columns:
                expressions.append(
                    "COALESCE(SUM(COALESCE(length_ms, 0)), 0)"
                )
            if "is_missing" in columns:
                expressions.append(
                    "COALESCE(SUM(COALESCE(is_missing, 0)), 0)"
                )
            asset_row = tuple(
                conn.execute(
                    f"SELECT {', '.join(expressions)} FROM asset"
                ).fetchone()
                or ()
            )
            if "dj_play_count" in columns:
                play_row = tuple(
                    int(value or 0)
                    for value in (
                        conn.execute(
                            """
                            SELECT COALESCE(SUM(COALESCE(dj_play_count, 0)), 0),
                                   COALESCE(MAX(COALESCE(dj_play_count, 0)), 0),
                                   COALESCE(
                                       COUNT(
                                           NULLIF(
                                               COALESCE(dj_play_count, 0),
                                               0
                                           )
                                       ),
                                       0
                                   )
                            FROM asset
                            """
                        ).fetchone()
                        or ()
                    )
                )
            else:
                play_row = ()
        except sqlite3.Error:
            asset_row = ()
            play_row = ()
        try:
            connection_rows = tuple(
                conn.execute(
                    """
                    SELECT location_id, database_uri
                    FROM connection
                    ORDER BY location_id
                    """
                ).fetchall()
            )
        except sqlite3.Error:
            connection_rows = ()
        variable_stat: tuple[str, int, int] | None = None
        try:
            stat = config.VARIABLE_TRACKS_FILE.stat()
            variable_stat = (
                str(config.VARIABLE_TRACKS_FILE),
                stat.st_size,
                stat.st_mtime_ns,
            )
        except OSError:
            pass
        structure_signature: tuple[Any, ...] = (
            asset_row,
            connection_rows,
            variable_stat,
        )
        return (
            (structure_signature, play_row),
            structure_signature,
            play_row,
        )

    def _refresh_play_counts(self, conn: sqlite3.Connection) -> None:
        columns = set(self._asset_columns or ())
        if "dj_play_count" not in columns or "portable_id" not in columns:
            return
        counts: dict[tuple[int, str], int] = {}
        maximum = 0
        try:
            rows = conn.execute(
                """
                SELECT location_id, portable_id, COALESCE(dj_play_count, 0)
                FROM asset
                WHERE COALESCE(dj_play_count, 0) > 0
                """
            ).fetchall()
        except sqlite3.Error:
            return
        for location_id, portable_id, play_count in rows:
            count = int(play_count or 0)
            if count > maximum:
                maximum = count
            counts[(int(location_id or 0), str(portable_id or ""))] = count
        for track in self.tracks:
            key = (
                int(track.get("location_id") or 0),
                str(track.get("portable_id") or ""),
            )
            track["play_count"] = counts.get(key, 0)
        self.max_play_count = maximum

    def load(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        signature, structure_signature, play_signature = self._signature(conn)
        if structure_signature == self.structure_signature and self.tracks:
            if play_signature != self.play_count_signature:
                self._refresh_play_counts(conn)
                self.play_count_signature = play_signature
            self.signature = signature
            return self.tracks

        locations = _resolve_locations(conn)
        rows = conn.execute(
            """
            SELECT portable_id, location_id, file_name, artist, name,
                   album, genre, bpm, key, length_ms, dj_play_count,
                   time_added
            FROM asset
            WHERE is_missing = 0
              AND bpm > 0
              AND portable_id NOT LIKE 'streaming://%'
            """
        ).fetchall()
        tracks: list[dict[str, Any]] = []
        by_identity: dict[str, dict[str, Any]] = {}
        by_path: dict[str, dict[str, Any]] = {}
        variable_by_path: dict[str, dict[str, Any]] = {}
        variable_index = load_variable_track_index()
        for row in rows:
            portable_id = str(row[0] or "")
            if not portable_id:
                continue
            location_id = int(row[1] or 0)
            file_name = str(row[2] or "")
            title = str(row[4] or file_name or "")
            artist = str(row[3] or "")
            key_text = str(row[8] or "")
            camelot = parse_camelot_key(key_text)
            file_path = _resolve_track_path(
                portable_id,
                location_id,
                locations,
            )
            track = {
                "portable_id": portable_id,
                "location_id": location_id,
                "file_name": file_name,
                "file_path": file_path,
                "resolved_file_path": "",
                "title": title,
                "artist": artist,
                "album": str(row[5] or ""),
                "genre": str(row[6] or ""),
                "bpm": float(row[7] or 0),
                "key": key_text,
                "camelot": camelot,
                "length_ms": int(row[9] or 0),
                "play_count": int(row[10] or 0),
                "time_added": int(row[11] or 0),
            }
            resolved_path = ""
            if file_path:
                try:
                    resolved_path = str(Path(file_path).expanduser().resolve())
                except OSError:
                    resolved_path = str(file_path)
            track["resolved_file_path"] = resolved_path or file_path
            variable = variable_index.get(resolved_path)
            _apply_variable_tempo(track, variable)
            tracks.append(track)
            if resolved_path:
                by_path[resolved_path] = track
            if variable:
                variable_by_path[resolved_path] = variable
            identity = _normalized_track_identity(
                portable_id,
                file_path,
                title,
                artist,
            )
            by_identity[identity] = track
        self.signature = signature
        self.structure_signature = structure_signature
        self.play_count_signature = play_signature
        self.tracks = tracks
        self.by_identity = by_identity
        self.by_path = by_path
        self.variable_by_path = variable_by_path
        self.max_play_count = max(
            (int(track.get("play_count") or 0) for track in tracks),
            default=0,
        )
        return tracks


def _track_summary(track: dict[str, Any]) -> dict[str, Any]:
    camelot = parse_camelot_key(track.get("key"))
    title = str(track.get("title") or "")
    raw_bpm = float(track.get("bpm") or 0)
    recommendation_bpm = float(
        track.get("recommendation_bpm") or raw_bpm
    )
    style = energy.normalize_style(track.get("style") or track.get("genre"))
    return {
        "portable_id": str(track.get("portable_id") or ""),
        "file_path": str(track.get("file_path") or ""),
        "title": title,
        "display_title": str(track.get("display_title") or title),
        "artist": str(track.get("artist") or ""),
        "album": str(track.get("album") or ""),
        "genre": str(track.get("genre") or ""),
        "style": style,
        "style_display": energy.style_display(style),
        "style_source": "metadata" if style else "unknown",
        "bpm": recommendation_bpm,
        "serato_bpm": raw_bpm,
        "variable_tempo": bool(track.get("variable_tempo")),
        "bpm_before": float(track.get("bpm_before") or 0),
        "bpm_after": float(track.get("bpm_after") or 0),
        "bpm_min": float(track.get("bpm_min") or 0),
        "bpm_max": float(track.get("bpm_max") or 0),
        "bpm_label": str(track.get("bpm_label") or ""),
        "bpm_path": str(track.get("bpm_path") or ""),
        "bpm_segments": list(track.get("bpm_segments") or []),
        "recommendation_bpm_source": str(
            track.get("recommendation_bpm_source") or "serato"
        ),
        "live_bpm": float(track.get("live_bpm") or 0.0),
        "live_pitch_percent": float(track.get("live_pitch_percent") or 0.0),
        "key": str(track.get("key") or ""),
        "camelot": camelot.label if camelot else "",
        "camelot_number": camelot.number if camelot else 0,
        "camelot_letter": camelot.letter if camelot else "",
        "standard_key": camelot.standard if camelot else str(track.get("key") or ""),
        "length_ms": int(track.get("length_ms") or 0),
        "play_count": int(track.get("play_count") or 0),
        "cover_path": "",
    }


def _load_live_deck_bpm_state() -> dict[str, Any]:
    path = config.LIVE_DECK_BPM_FILE
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _apply_live_deck_bpm_overrides(
    decks: list[dict[str, Any]],
    live_state: dict[str, Any],
) -> None:
    if not decks or not live_state:
        return
    for side, deck_numbers in (("left", (1, 3)), ("right", (2, 4))):
        side_state = live_state.get(side)
        if not isinstance(side_state, dict):
            continue
        try:
            live_bpm = float(side_state.get("bpm") or 0.0)
            pitch_percent = float(side_state.get("pitch_percent") or 0.0)
        except (TypeError, ValueError):
            continue
        pitch_available = bool(
            side_state.get(
                "pitch_available",
                "pitch_percent" in side_state,
            )
        )
        if live_bpm <= 0.0:
            continue

        present = [
            deck for deck in decks
            if int(deck.get("deck") or 0) in deck_numbers
        ]
        if not present:
            continue
        active = [deck for deck in present if deck.get("is_active")]
        pool = active or present
        default_side = [deck for deck in pool if int(deck.get("deck") or 0) <= 2]
        target = max(
            default_side or pool,
            key=lambda deck: int(deck.get("start_time") or 0),
        )

        library_bpm = float(target.get("bpm") or 0.0)
        variable_track = bool(target.get("variable_tempo"))
        moved_pitch = (
            pitch_available
            and abs(pitch_percent) >= LIVE_DECK_BPM_PITCH_THRESHOLD
        )
        changed_bpm = (
            library_bpm > 0.0
            and abs(live_bpm - library_bpm) >= LIVE_DECK_BPM_DELTA_THRESHOLD
        )
        target["live_bpm"] = live_bpm
        target["live_pitch_percent"] = pitch_percent
        target["live_pitch_available"] = pitch_available
        if (
            moved_pitch
            or (not variable_track and changed_bpm)
            or library_bpm <= 0.0
        ):
            target["recommendation_bpm"] = live_bpm
            target["recommendation_bpm_source"] = "live_deck"


def _read_deck_tracks(
    conn: sqlite3.Connection,
    locations: dict[int, str],
    library_by_identity: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], set[str], int | None, int | None]:
    try:
        session_row = conn.execute(
            """
            SELECT id, end_time
            FROM history_session
            ORDER BY start_time DESC
            LIMIT 1
            """
        ).fetchone()
    except sqlite3.Error:
        # Older Serato databases did not have history_session.end_time.
        try:
            session_row = conn.execute(
                """
                SELECT id, NULL
                FROM history_session
                ORDER BY start_time DESC
                LIMIT 1
                """
            ).fetchone()
        except sqlite3.Error:
            return [], set(), None, None
    if not session_row:
        return [], set(), None, None
    session_id = int(session_row[0])
    if int(session_row[1] or 0) > 0:
        # A closed session is history, not the currently loaded deck. Serato
        # creates a new session when the next performance starts.
        return [], set(), None, session_id
    try:
        rows = conn.execute(
            """
            SELECT deck, name, artist, bpm, key, file_name,
                   portable_id, location_id, start_time, end_time,
                   played, id
            FROM history_entry
            WHERE session_id = ?
            ORDER BY deck ASC, start_time DESC, id DESC
            """,
            (session_id,),
        ).fetchall()
    except sqlite3.Error:
        return [], set(), None, session_id

    seen_decks: set[int] = set()
    decks: list[dict[str, Any]] = []
    played_identities: set[str] = set()
    for row in rows:
        deck = int(row[0] or 0)
        portable_id = str(row[6] or "")
        file_name = str(row[5] or "")
        title = str(row[1] or file_name)
        artist = str(row[2] or "")
        location_id = int(row[7] or 0)
        file_path = _resolve_track_path(portable_id, location_id, locations)
        identity = _normalized_track_identity(
            portable_id,
            file_path,
            title,
            artist,
        )
        if int(row[10] or 0) == 1:
            played_identities.add(identity)
        if deck <= 0 or deck in seen_decks:
            continue
        seen_decks.add(deck)
        library_track = library_by_identity.get(identity, {})
        merged = {
            **library_track,
            "deck": deck,
            "portable_id": portable_id or library_track.get("portable_id", ""),
            "location_id": location_id or library_track.get("location_id", 0),
            "file_path": file_path or library_track.get("file_path", ""),
            "title": title or library_track.get("title", ""),
            "artist": artist or library_track.get("artist", ""),
            # Repairs update the library asset first; prefer that current BPM
            # over the immutable snapshot stored in an older history row.
            "bpm": float(library_track.get("bpm") or row[3] or 0),
            "key": str(library_track.get("key") or row[4] or ""),
            "start_time": int(row[8] or 0),
            "end_time": int(row[9]) if row[9] is not None else 0,
            "is_active": int(row[9] or 0) == -1,
        }
        decks.append(merged)

    decks.sort(key=lambda item: item["deck"])
    active_deck: int | None = None
    active_candidates = [item for item in decks if item["is_active"]]
    if active_candidates:
        active_deck = max(active_candidates, key=lambda item: item["start_time"])["deck"]
    elif decks:
        active_deck = max(decks, key=lambda item: item["start_time"])["deck"]
    return decks, played_identities, active_deck, session_id


WARM_CANDIDATE_LIMIT = 40
KEY_WEIGHT = 0.13
BPM_WEIGHT = 0.15
ENERGY_WEIGHT = 0.47
STYLE_WEIGHT = 0.19
FRESHNESS_WEIGHT = 0.03
PLAY_WEIGHT = 0.03
WARM_KEY_WEIGHT = 0.30
WARM_BPM_WEIGHT = 0.24
WARM_ENERGY_WEIGHT = 0.18
WARM_STYLE_WEIGHT = 0.14
WARM_FRESHNESS_WEIGHT = 0.07
WARM_PLAY_WEIGHT = 0.07
RAMP_LIMIT = 5
RAMP_MIN_STEP_BPM = 0.25
RAMP_MAX_STEP_BPM = 10.0
RAMP_STRICT_ENERGY_DELTA = 0.24
RAMP_FALLBACK_ENERGY_DELTA = 0.36
RAMP_ENERGY_WEIGHT = 0.44
RAMP_STYLE_WEIGHT = 0.28
RAMP_KEY_WEIGHT = 0.10
RAMP_STEP_WEIGHT = 0.12
RAMP_FRESHNESS_WEIGHT = 0.03
RAMP_PLAY_WEIGHT = 0.03

_SCORE_CACHE: dict[
    str,
    tuple[list[dict[str, Any]], list[dict[str, Any]]],
] = {}
_RAMP_CACHE: dict[
    str,
    tuple[list[dict[str, Any]], list[dict[str, Any]]],
] = {}
_ENERGY_RANGE_CACHE: tuple[
    str,
    tuple[float, float, float],
] = ("", (0.0, 1.0, 1.0))


def _write_energy_backfill_status(
    *,
    state: str,
    running: bool,
    total: int = 0,
    analyzed: int = 0,
    remaining: int = 0,
    current_file: str = "",
    mode: str = "priority",
    error: str = "",
) -> None:
    control = task_center.energy_control()
    payload = {
        "state": state,
        "running": bool(running),
        "paused": bool(control.get("paused")),
        "mode": mode,
        "total": int(total),
        "analyzed": int(analyzed),
        "remaining": int(remaining),
        "current_file": current_file,
        "error": error,
        "updated_at": time.time(),
    }
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    temp = config.ENERGY_BACKFILL_FILE.with_suffix(".json.tmp")
    with temp.open("w", encoding="utf-8") as dst:
        json.dump(payload, dst, ensure_ascii=False, indent=2)
    temp.replace(config.ENERGY_BACKFILL_FILE)
    try:
        task_center.snapshot()
    except Exception:
        pass


def _energy_helper_batch(
    chunk: list[tuple[str, float, str]],
) -> list[dict[str, Any] | None]:
    script = config.PROJECT_DIR / "energy_worker.py"
    if not script.is_file():
        return [None for _ in chunk]
    payload = {
        "items": [
            {
                "path": path,
                "bpm": float(bpm or 0.0),
                "genre": genre,
            }
            for path, bpm, genre in chunk
        ]
    }
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    try:
        proc = subprocess.run(
            [sys.executable, "-B", str(script)],
            input=json.dumps(payload, ensure_ascii=False),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=max(120.0, 30.0 * len(chunk)),
            cwd=str(config.PROJECT_DIR),
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return [None for _ in chunk]
    decoded: dict[str, Any] | None = None
    for line in reversed((proc.stdout or "").splitlines()):
        text = line.strip()
        if not text.startswith("{"):
            continue
        try:
            value = json.loads(text)
        except Exception:
            continue
        if isinstance(value, dict):
            decoded = value
            break
    if not decoded or not decoded.get("ok"):
        return [None for _ in chunk]
    results = decoded.get("results")
    if not isinstance(results, list):
        return [None for _ in chunk]
    output: list[dict[str, Any] | None] = []
    for index in range(len(chunk)):
        item = results[index] if index < len(results) else None
        analysis = item.get("analysis") if isinstance(item, dict) else None
        output.append(analysis if isinstance(analysis, dict) else None)
    return output


class EnergyWorker:
    batch_size = 2

    def __init__(
        self,
        cache: energy.EnergyCache,
        max_items: int = 60,
    ) -> None:
        self.cache = cache
        self.max_items = max_items
        self._queue = queue.Queue(maxsize=1)
        self._stop_event = threading.Event()
        self._last_signature: tuple[Any, ...] = ()
        self._active = False
        self._thread = threading.Thread(
            target=self._run,
            name="energy-worker",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def is_busy(self) -> bool:
        return bool(self._active or not self._queue.empty())

    def stop(self) -> None:
        self._stop_event.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass

    def enqueue(
        self,
        items: list[tuple[Any, ...]],
        *,
        mode: str = "priority",
        total: int = 0,
        missing_count: int = 0,
    ) -> None:
        if not items or not energy.analysis_available():
            return
        missing: list[tuple[str, float, str]] = []
        seen: set[str] = set()
        for item in items:
            if len(item) >= 3:
                file_path, bpm, genre = item[0], item[1], str(item[2] or "")
            elif len(item) == 2:
                file_path, bpm = item[0], item[1]
                genre = ""
            else:
                continue
            resolved = energy.resolve_track_path(file_path)
            if not resolved or resolved in seen:
                continue
            missing_check = getattr(
                self.cache,
                "is_profile_missing",
                self.cache.is_missing,
            )
            if not missing_check(resolved):
                continue
            if not Path(resolved).is_file():
                continue
            seen.add(resolved)
            missing.append(
                (resolved, float(bpm or 0.0), genre)
            )
            if len(missing) >= self.max_items:
                break
        if not missing:
            return
        signature = (
            mode,
            int(total),
            int(missing_count),
            tuple(
                (path, round(bpm, 2), energy.normalize_style(genre))
                for path, bpm, genre in missing
            ),
        )
        if signature == self._last_signature:
            return
        self._last_signature = signature
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        payload = {
            "items": missing,
            "mode": mode,
            "total": int(total or len(missing)),
            "missing": int(missing_count or len(missing)),
        }
        try:
            self._queue.put_nowait(payload)
        except queue.Full:
            pass

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                payload = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if payload is None:
                break
            self._active = True
            items = list(payload.get("items") or [])
            mode = str(payload.get("mode") or "priority")
            total = int(payload.get("total") or len(items))
            missing_before = int(payload.get("missing") or len(items))
            analyzed_base = max(0, total - missing_before)
            analyzed = analyzed_base
            changed = False

            for offset in range(0, len(items), self.batch_size):
                if self._stop_event.is_set():
                    break
                while not self._stop_event.is_set():
                    control = task_center.energy_control()
                    if control.get("paused"):
                        _write_energy_backfill_status(
                            state="paused",
                            running=False,
                            total=total,
                            analyzed=analyzed,
                            remaining=max(0, total - analyzed),
                            mode=mode,
                        )
                        self._stop_event.wait(0.5)
                        continue
                    break
                if self._stop_event.is_set():
                    break
                if mode == "library" and serato_process.is_serato_running():
                    _write_energy_backfill_status(
                        state="waiting_serato",
                        running=False,
                        total=total,
                        analyzed=analyzed,
                        remaining=max(0, total - analyzed),
                        mode=mode,
                    )
                    break
                chunk = items[offset : offset + self.batch_size]
                pending = [
                    (path, bpm, genre)
                    for path, bpm, genre in chunk
                    if getattr(
                        self.cache,
                        "is_profile_missing",
                        self.cache.is_missing,
                    )(path)
                ]
                if not pending:
                    continue
                analyses = _energy_helper_batch(pending)
                for index, (path, bpm, genre) in enumerate(pending):
                    if self._stop_event.is_set():
                        break
                    _write_energy_backfill_status(
                        state="analyzing",
                        running=True,
                        total=total,
                        analyzed=analyzed,
                        remaining=max(0, total - analyzed),
                        current_file=Path(path).name,
                        mode=mode,
                    )
                    analysis = analyses[index] if index < len(analyses) else None
                    if analysis is None:
                        analysis = energy.analyze_audio_energy(
                            Path(path),
                            bpm,
                            allow_essentia=False,
                        )
                    self.cache.update(path, bpm, analysis, genre=genre)
                    changed = True
                    analyzed += 1
                self.cache.flush()
            if changed:
                self.cache.flush()
            remaining = max(0, total - analyzed)
            _write_energy_backfill_status(
                state="complete" if remaining == 0 else "waiting",
                running=False,
                total=total,
                analyzed=analyzed,
                remaining=remaining,
                current_file="",
                mode=mode,
            )
            self._active = False


def _profile_for(
    energy_cache: energy.EnergyCache | Any | None,
    file_path: str,
    bpm: float,
    genre: str,
    *,
    include_embedding: bool = True,
    already_resolved: bool = False,
) -> dict[str, Any]:
    normalized_genre = energy.normalize_style(genre)
    if energy_cache is None:
        return {
            "energy": energy.bpm_proxy_energy(bpm),
            "source": "bpm",
            "style": normalized_genre or "unknown",
            "style_display": energy.style_display(normalized_genre),
            "style_source": "metadata" if normalized_genre else "unknown",
            "style_confidence": 0.0,
            "style_scores": {},
            "features": {},
            "embedding": [],
        }
    get_profile = getattr(energy_cache, "get_profile", None)
    if callable(get_profile):
        try:
            result = get_profile(
                file_path,
                bpm,
                genre=genre,
                include_embedding=include_embedding,
                already_resolved=already_resolved,
            )
            if isinstance(result, dict):
                return result
        except TypeError:
            try:
                result = get_profile(file_path, bpm)
                if isinstance(result, dict):
                    return result
            except Exception:
                pass
        except Exception:
            pass
    try:
        value, source = energy_cache.get_or_proxy(
            file_path,
            bpm,
            already_resolved=already_resolved,
        )
    except TypeError:
        value, source = energy_cache.get_or_proxy(file_path, bpm)
    return {
        "energy": float(value),
        "source": str(source),
        "style": normalized_genre or "unknown",
        "style_display": energy.style_display(normalized_genre),
        "style_source": "metadata" if normalized_genre else "unknown",
        "style_confidence": 0.0,
        "style_scores": {},
        "features": {},
        "embedding": [],
    }


def _score_candidates(
    current: dict[str, Any],
    library: list[dict[str, Any]],
    played_identities: set[str],
    library_signature: tuple[tuple[str, int, int], ...],
    max_play_count: int = 0,
    energy_cache: energy.EnergyCache | None = None,
    current_energy: float | None = None,
    energy_version: int = 0,
    limit: int = 20,
    current_profile: dict[str, Any] | None = None,
    excluded_identities: set[str] | None = None,
    excluded_song_keys: set[str] | None = None,
    dj_model: dict[str, Any] | None = None,
    energy_range: dict[str, float] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    excluded_identities = excluded_identities or set()
    excluded_song_keys = excluded_song_keys or set()
    current_identity = _normalized_track_identity(
        str(current.get("portable_id") or ""),
        str(current.get("file_path") or ""),
        str(current.get("title") or ""),
        str(current.get("artist") or ""),
    )
    current_song_key = _normalized_song_key(current)
    current_artist = str(current.get("artist") or "")
    current_bpm = float(
        current.get("recommendation_bpm")
        or current.get("bpm")
        or 0
    )
    if current_profile is None:
        current_profile_path = str(
            current.get("resolved_file_path")
            or current.get("file_path")
            or ""
        )
        current_profile = _profile_for(
            energy_cache,
            current_profile_path,
            current_bpm,
            str(current.get("genre") or ""),
            already_resolved=bool(current.get("resolved_file_path")),
        )
    current_energy_level = (
        float(current_energy)
        if current_energy is not None
        else float(
            current_profile.get("energy")
            if isinstance(current_profile, dict)
            else energy.bpm_proxy_energy(current_bpm)
        )
    )
    current_style = energy.normalize_style(
        current_profile.get("style")
        if isinstance(current_profile, dict)
        else ""
    ) or energy.normalize_style(current.get("genre"))
    current_embedding = (
        list(current_profile.get("embedding") or [])
        if isinstance(current_profile, dict)
        else []
    )
    embedding_token = (
        hashlib.sha1(repr(current_embedding).encode("utf-8")).hexdigest()[:12]
        if current_embedding
        else ""
    )
    calibration_token = str(
        getattr(energy_cache, "calibration_signature", "0")
    )
    feedback_token = recommendation_feedback.signature()
    cache_key = "|".join(
        (
            current_identity,
            str(current_bpm),
            str(current.get("key") or ""),
            str(current.get("genre") or ""),
            current_style,
            embedding_token,
            repr(library_signature),
            str(hash(frozenset(played_identities))),
            str(hash(frozenset(excluded_identities))),
            str(hash(frozenset(excluded_song_keys))),
            dj_session.model_signature(dj_model),
            (
                f"{float(energy_range.get('min') or 0.0):.4f}:"
                f"{float(energy_range.get('max') or 1.0):.4f}"
                if isinstance(energy_range, dict)
                else "0:1"
            ),
            str(max_play_count),
            str(energy_version),
            calibration_token,
            feedback_token,
            f"{current_energy_level:.4f}",
            str(limit),
        )
    )
    cached = _SCORE_CACHE.get(cache_key)
    if cached is not None:
        return cached
    current_camelot = parse_camelot_key(current.get("key"))
    scored: list[tuple[float, int, float, dict[str, Any], dict[str, Any]]] = []
    warm_scored: list[tuple[float, dict[str, Any]]] = []
    seen_identities: set[str] = set()

    for candidate in library:
        identity = _normalized_track_identity(
            str(candidate.get("portable_id") or ""),
            str(candidate.get("file_path") or ""),
            str(candidate.get("title") or ""),
            str(candidate.get("artist") or ""),
        )
        if (
            identity == current_identity
            or identity in seen_identities
            or identity in excluded_identities
        ):
            continue
        title = str(candidate.get("title") or "")
        artist = str(candidate.get("artist") or "")
        if not title and not candidate.get("file_name"):
            continue
        if not str(candidate.get("file_path") or ""):
            continue
        candidate_song_key = _normalized_song_key(candidate)
        if candidate_song_key and (
            candidate_song_key == current_song_key
            or candidate_song_key in excluded_song_keys
        ):
            continue
        seen_identities.add(identity)

        candidate_camelot = candidate.get("camelot") or parse_camelot_key(
            candidate.get("key")
        )
        key_score, key_label, key_rank = key_compatibility(
            current_camelot,
            candidate_camelot,
        )
        (
            bpm_score,
            bpm_label,
            effective_bpm,
            bpm_diff,
            bpm_allowed,
        ) = bpm_compatibility(
            current_bpm,
            float(
                candidate.get("recommendation_bpm")
                or candidate.get("bpm")
                or 0
            ),
        )
        if not bpm_allowed:
            continue
        candidate_genre = str(candidate.get("genre") or "")
        candidate_path = str(candidate.get("file_path") or "")
        candidate_profile_path = str(
            candidate.get("resolved_file_path") or candidate_path
        )
        candidate_profile = _profile_for(
            energy_cache,
            candidate_profile_path,
            effective_bpm,
            candidate_genre,
            already_resolved=bool(candidate.get("resolved_file_path")),
        )
        candidate_energy = float(
            candidate_profile.get("energy")
            or energy.bpm_proxy_energy(effective_bpm)
        )
        energy_source = str(
            candidate_profile.get("source") or "bpm"
        )
        candidate_style = (
            energy.normalize_style(candidate_profile.get("style"))
            or energy.normalize_style(candidate.get("style"))
            or energy.normalize_style(candidate_genre)
            or "unknown"
        )
        style_label_score = energy.style_compatibility(
            current_style,
            candidate_style,
        )
        embedding_score = energy.embedding_similarity(
            current_embedding,
            candidate_profile.get("embedding"),
        )
        style_score = (
            0.72 * style_label_score + 0.28 * embedding_score
            if embedding_score is not None
            else style_label_score
        )
        energy_score = energy.transition_score(
            current_energy_level,
            candidate_energy,
        )
        context_score = 0.45 * style_score + 0.55 * energy_score
        freshness = 0.0 if identity in played_identities else 1.0
        play_count = int(candidate.get("play_count") or 0)
        play_score = (
            math.log1p(play_count) / math.log1p(max_play_count)
            if play_count > 0 and max_play_count > 0
            else 0.0
        )
        score = (
            KEY_WEIGHT * key_score
            + BPM_WEIGHT * bpm_score
            + ENERGY_WEIGHT * energy_score
            + STYLE_WEIGHT * style_score
            + FRESHNESS_WEIGHT * freshness
            + PLAY_WEIGHT * play_score
        )
        warm_score = (
            WARM_KEY_WEIGHT * key_score
            + WARM_BPM_WEIGHT * bpm_score
            + WARM_ENERGY_WEIGHT * energy_score
            + WARM_STYLE_WEIGHT * style_score
            + WARM_FRESHNESS_WEIGHT * freshness
            + WARM_PLAY_WEIGHT * play_score
        )
        learned_score = dj_session.transition_affinity(
            dj_model,
            from_identity=current_identity,
            from_bpm=current_bpm,
            from_energy=current_energy_level,
            from_style=current_style,
            from_artist=current_artist,
            to_identity=identity,
            to_bpm=float(
                candidate.get("recommendation_bpm")
                or candidate.get("bpm")
                or 0.0
            ),
            to_energy=candidate_energy,
            to_style=candidate_style,
            to_artist=artist,
        )
        learned_weight = dj_session.learning_weight(dj_model)
        if learned_score is not None and learned_weight > 0.0:
            score = (
                score * (1.0 - learned_weight)
                + learned_score * learned_weight
            )
            warm_score = (
                warm_score * (1.0 - learned_weight)
                + learned_score * learned_weight
            )
        feedback_state = recommendation_feedback.adjustment(
            current_identity,
            identity,
        )
        feedback_value = float(feedback_state.get("value") or 0.0)
        feedback_text = recommendation_feedback.explanation(
            current_identity,
            identity,
        )
        score = max(0.0, min(1.25, score + feedback_value))
        warm_score = max(
            0.0,
            min(1.25, warm_score + 0.5 * feedback_value),
        )
        summary = _track_summary(candidate)
        candidate_features = (
            candidate_profile.get("features")
            if isinstance(candidate_profile.get("features"), dict)
            else {}
        )
        compact_features = {
            key: round(float(candidate_features[key]), 4)
            for key in (
                "rms_db",
                "sub_bass",
                "onset_mean",
                "onset_rate",
                "pulse_clarity",
                "percussive",
                "centroid",
                "dynamics_db",
            )
            if isinstance(candidate_features.get(key), (int, float))
        }
        style_name = (
            str(candidate_profile.get("style_display") or "")
            or energy.style_display(candidate_style)
        )
        energy_change = candidate_energy - current_energy_level
        trend_key, trend_label = energy_trend(
            energy_change,
            energy_range=energy_range,
        )
        energy_span = (
            max(
                0.05,
                float(energy_range.get("max") or 1.0)
                - float(energy_range.get("min") or 0.0),
            )
            if isinstance(energy_range, dict)
            else 1.0
        )
        embedding_label = (
            f"{embedding_score * 100:.0f}%"
            if embedding_score is not None
            else "无缓存"
        )
        explanation_parts = [
            (
                f"BPM：{current_bpm:.1f} → {effective_bpm:.1f} "
                f"（{bpm_label}，差 {bpm_diff:.1f}）"
            ),
            (
                f"能量：{current_energy_level * 100:.0f} → "
                f"{candidate_energy * 100:.0f}，{trend_label}"
            ),
            (
                f"曲风：{style_name or '未知'}，"
                f"风格匹配 {style_label_score * 100:.0f}%，"
                f"音频相似 {embedding_label}"
            ),
            (
                f"调性：{current_camelot.label if current_camelot else '--'} → "
                f"{candidate_camelot.label if candidate_camelot else '--'}"
                f"（{key_label}）"
            ),
            f"播放次数：{play_count}",
            (
                f"历史接歌学习：{learned_score * 100:.0f}%"
                if learned_score is not None
                else "历史接歌学习：暂无"
            ),
        ]
        if feedback_text:
            explanation_parts.append(f"你的反馈：{feedback_text}")
        explanation_text = "\n".join(explanation_parts)
        summary.update(
            {
                "identity": identity,
                "from_identity": current_identity,
                "from_title": str(current.get("title") or ""),
                "load_target_deck": _load_target_deck(
                    current.get("deck")
                ),
                "effective_bpm": round(effective_bpm, 2),
                "bpm_diff_bpm": round(bpm_diff, 2),
                "bpm_diff_percent": (
                    round(bpm_diff / current_bpm * 100.0, 2)
                    if current_bpm > 0
                    else 0.0
                ),
                "score": round(score, 4),
                "match": int(round(score * 100)),
                "key_label": key_label,
                "key_rank": key_rank,
                "bpm_label": bpm_label,
                "style": candidate_style,
                "style_display": style_name,
                "style_source": str(
                    candidate_profile.get("style_source") or "unknown"
                ),
                "style_confidence": round(
                    float(candidate_profile.get("style_confidence") or 0.0),
                    3,
                ),
                "style_score": round(style_score, 4),
                "embedding_score": (
                    round(embedding_score, 4)
                    if embedding_score is not None
                    else 0.0
                ),
                "energy": round(candidate_energy, 4),
                "energy_change": round(energy_change, 4),
                "energy_trend": trend_key,
                "energy_trend_label": trend_label,
                "energy_lift_percent": round(
                    energy_change / energy_span * 100.0,
                    2,
                ),
                "content_energy": round(
                    float(
                        candidate_profile.get("content_energy")
                        or candidate_energy
                    ),
                    4,
                ),
                "energy_source": energy_source,
                "energy_score": round(energy_score, 4),
                "learning_score": (
                    round(float(learned_score), 4)
                    if learned_score is not None
                    else None
                ),
                "energy_features": compact_features,
                "genre_score": round(style_label_score, 4),
                "context_score": round(context_score, 4),
                "play_count": play_count,
                "play_score": round(play_score, 4),
                "feedback_adjustment": round(feedback_value, 4),
                "explanation": explanation_text,
                "already_played": identity in played_identities,
                "reason": (
                    f"{current_camelot.label if current_camelot else '--'} → "
                    f"{candidate_camelot.label if candidate_camelot else '--'} · "
                    f"{bpm_label} · 差 {bpm_diff:.1f} BPM · "
                    f"{style_name or '风格未知'} · "
                    f"{trend_label} · "
                    f"衔接 {energy_score * 100:.0f}%"
                    + (
                        f" · 播 {play_count}"
                        if play_count > 0
                        else ""
                    )
                    + (
                        f" · {feedback_text}"
                        if feedback_text
                        else ""
                    )
                ),
            }
        )
        scored.append(
            (
                score,
                key_rank,
                -bpm_diff,
                summary,
                candidate,
            )
        )
        warm_scored.append((warm_score, candidate))

    scored.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    warm_scored.sort(key=lambda item: item[0], reverse=True)
    results: list[dict[str, Any]] = []
    for _score, _rank, _neg_diff, summary, candidate in scored:
        path = Path(str(candidate.get("file_path") or "")).expanduser()
        try:
            if not path.is_file():
                continue
        except OSError:
            continue
        results.append(summary)
        if len(results) >= limit:
            break
    warm_items: list[dict[str, Any]] = []
    for _warm_score, candidate in warm_scored:
        path = Path(str(candidate.get("file_path") or "")).expanduser()
        try:
            if not path.is_file():
                continue
        except OSError:
            continue
        warm_items.append(
            {
                "file_path": str(path),
                "bpm": float(
                    candidate.get("recommendation_bpm")
                    or candidate.get("bpm")
                    or 0.0
                ),
                "genre": str(candidate.get("genre") or ""),
            }
        )
        if len(warm_items) >= WARM_CANDIDATE_LIMIT:
            break
    cached_pair = (results, warm_items)
    if len(_SCORE_CACHE) >= 32:
        _SCORE_CACHE.clear()
    _SCORE_CACHE[cache_key] = cached_pair
    return cached_pair


def _score_ramp_candidates(
    current: dict[str, Any],
    library: list[dict[str, Any]],
    played_identities: set[str],
    library_signature: tuple[tuple[str, int, int], ...],
    max_play_count: int = 0,
    energy_cache: energy.EnergyCache | None = None,
    current_energy: float | None = None,
    energy_version: int = 0,
    limit: int = RAMP_LIMIT,
    current_profile: dict[str, Any] | None = None,
    excluded_identities: set[str] | None = None,
    excluded_song_keys: set[str] | None = None,
    dj_model: dict[str, Any] | None = None,
    energy_range: dict[str, float] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    excluded_identities = excluded_identities or set()
    excluded_song_keys = excluded_song_keys or set()
    current_identity = _normalized_track_identity(
        str(current.get("portable_id") or ""),
        str(current.get("file_path") or ""),
        str(current.get("title") or ""),
        str(current.get("artist") or ""),
    )
    current_artist = str(current.get("artist") or "")
    current_bpm = float(
        current.get("recommendation_bpm")
        or current.get("bpm")
        or 0.0
    )
    if current_bpm <= 0:
        return [], []
    if current_profile is None:
        current_profile_path = str(
            current.get("resolved_file_path")
            or current.get("file_path")
            or ""
        )
        current_profile = _profile_for(
            energy_cache,
            current_profile_path,
            current_bpm,
            str(current.get("genre") or ""),
            already_resolved=bool(current.get("resolved_file_path")),
        )
    current_energy_level = (
        float(current_energy)
        if current_energy is not None
        else float(current_profile.get("energy") or 0.5)
    )
    current_style = energy.normalize_style(
        current_profile.get("style")
        if isinstance(current_profile, dict)
        else ""
    ) or energy.normalize_style(current.get("genre"))
    current_embedding = (
        list(current_profile.get("embedding") or [])
        if isinstance(current_profile, dict)
        else []
    )
    embedding_token = (
        hashlib.sha1(repr(current_embedding).encode("utf-8")).hexdigest()[:12]
        if current_embedding
        else ""
    )
    calibration_token = str(
        getattr(energy_cache, "calibration_signature", "0")
    )
    feedback_token = recommendation_feedback.signature()
    cache_key = "|".join(
        (
            "ramp",
            current_identity,
            f"{current_bpm:.4f}",
            current_style,
            embedding_token,
            str(current.get("genre") or ""),
            repr(library_signature),
            str(hash(frozenset(played_identities))),
            str(hash(frozenset(excluded_identities))),
            str(hash(frozenset(excluded_song_keys))),
            dj_session.model_signature(dj_model),
            (
                f"{float(energy_range.get('min') or 0.0):.4f}:"
                f"{float(energy_range.get('max') or 1.0):.4f}"
                if isinstance(energy_range, dict)
                else "0:1"
            ),
            str(max_play_count),
            str(energy_version),
            calibration_token,
            feedback_token,
            f"{current_energy_level:.4f}",
            str(limit),
        )
    )
    cached = _RAMP_CACHE.get(cache_key)
    if cached is not None:
        return cached
    current_camelot = parse_camelot_key(current.get("key"))
    current_song_key = (
        f"{str(current.get('title') or '').strip().casefold()}::"
        f"{str(current.get('artist') or '').strip().casefold()}::"
        f"{int(round(float(current.get('length_ms') or 0) / 1000.0))}"
    )
    scored: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    warm_scored: list[tuple[float, dict[str, Any]]] = []
    seen_identities: set[str] = set()
    seen_song_keys: set[str] = set()

    for candidate in library:
        identity = _normalized_track_identity(
            str(candidate.get("portable_id") or ""),
            str(candidate.get("file_path") or ""),
            str(candidate.get("title") or ""),
            str(candidate.get("artist") or ""),
        )
        if (
            identity == current_identity
            or identity in seen_identities
            or identity in excluded_identities
        ):
            continue
        seen_identities.add(identity)
        title = str(candidate.get("title") or "")
        if not title and not candidate.get("file_name"):
            continue
        candidate_path = str(candidate.get("file_path") or "")
        candidate_profile_path = str(
            candidate.get("resolved_file_path") or candidate_path
        )
        if not candidate_path:
            continue
        candidate_bpm = float(
            candidate.get("recommendation_bpm")
            or candidate.get("bpm")
            or 0.0
        )
        ramp_match = ramp_bpm_match(current_bpm, candidate_bpm)
        if ramp_match is None:
            continue
        try:
            if not Path(candidate_path).expanduser().is_file():
                continue
        except OSError:
            continue
        candidate_title = str(candidate.get("title") or "").strip()
        candidate_artist = str(candidate.get("artist") or "").strip()
        candidate_song_key = (
            f"{candidate_title.casefold()}::"
            f"{candidate_artist.casefold()}::"
            f"{int(round(float(candidate.get('length_ms') or 0) / 1000.0))}"
            if candidate_title or candidate_artist
            else ""
        )
        if candidate_song_key and (
            candidate_song_key == current_song_key
            or candidate_song_key in seen_song_keys
            or candidate_song_key in excluded_song_keys
        ):
            continue
        if candidate_song_key:
            seen_song_keys.add(candidate_song_key)
        step_score, bpm_label, effective_bpm, bpm_diff, _factor = ramp_match
        candidate_camelot = candidate.get("camelot") or parse_camelot_key(
            candidate.get("key")
        )
        key_score, key_label, key_rank = key_compatibility(
            current_camelot,
            candidate_camelot,
        )
        candidate_genre = str(candidate.get("genre") or "")
        candidate_profile = _profile_for(
            energy_cache,
            candidate_profile_path,
            effective_bpm,
            candidate_genre,
            already_resolved=bool(candidate.get("resolved_file_path")),
        )
        candidate_energy = float(
            candidate_profile.get("energy")
            or energy.bpm_proxy_energy(effective_bpm)
        )
        energy_delta = abs(candidate_energy - current_energy_level)
        energy_source = str(
            candidate_profile.get("source") or "bpm"
        )
        candidate_style = (
            energy.normalize_style(candidate_profile.get("style"))
            or energy.normalize_style(candidate.get("style"))
            or energy.normalize_style(candidate_genre)
            or "unknown"
        )
        style_label_score = energy.style_compatibility(
            current_style,
            candidate_style,
        )
        embedding_score = energy.embedding_similarity(
            current_embedding,
            candidate_profile.get("embedding"),
        )
        style_score = (
            0.72 * style_label_score + 0.28 * embedding_score
            if embedding_score is not None
            else style_label_score
        )
        energy_score = energy.transition_score(
            current_energy_level,
            candidate_energy,
        )
        freshness = 0.0 if identity in played_identities else 1.0
        play_count = int(candidate.get("play_count") or 0)
        play_score = (
            math.log1p(play_count) / math.log1p(max_play_count)
            if play_count > 0 and max_play_count > 0
            else 0.0
        )
        score = (
            RAMP_ENERGY_WEIGHT * energy_score
            + RAMP_STYLE_WEIGHT * style_score
            + RAMP_KEY_WEIGHT * key_score
            + RAMP_STEP_WEIGHT * step_score
            + RAMP_FRESHNESS_WEIGHT * freshness
            + RAMP_PLAY_WEIGHT * play_score
        )
        learned_score = dj_session.transition_affinity(
            dj_model,
            from_identity=current_identity,
            from_bpm=current_bpm,
            from_energy=current_energy_level,
            from_style=current_style,
            from_artist=current_artist,
            to_identity=identity,
            to_bpm=candidate_bpm,
            to_energy=candidate_energy,
            to_style=candidate_style,
            to_artist=str(candidate.get("artist") or ""),
        )
        learned_weight = dj_session.learning_weight(dj_model)
        if learned_score is not None and learned_weight > 0.0:
            score = (
                score * (1.0 - learned_weight)
                + learned_score * learned_weight
            )
        feedback_state = recommendation_feedback.adjustment(
            current_identity,
            identity,
        )
        feedback_value = float(feedback_state.get("value") or 0.0)
        feedback_text = recommendation_feedback.explanation(
            current_identity,
            identity,
        )
        score = max(0.0, min(1.25, score + feedback_value))
        summary = _track_summary(candidate)
        candidate_features = (
            candidate_profile.get("features")
            if isinstance(candidate_profile.get("features"), dict)
            else {}
        )
        compact_features = {
            feature: round(float(candidate_features[feature]), 4)
            for feature in (
                "rms_db",
                "sub_bass",
                "onset_mean",
                "onset_rate",
                "pulse_clarity",
                "percussive",
                "centroid",
                "dynamics_db",
            )
            if isinstance(candidate_features.get(feature), (int, float))
        }
        style_name = (
            str(candidate_profile.get("style_display") or "")
            or energy.style_display(candidate_style)
        )
        energy_change = candidate_energy - current_energy_level
        trend_key, trend_label = energy_trend(
            energy_change,
            energy_range=energy_range,
        )
        energy_span = (
            max(
                0.05,
                float(energy_range.get("max") or 1.0)
                - float(energy_range.get("min") or 0.0),
            )
            if isinstance(energy_range, dict)
            else 1.0
        )
        embedding_label = (
            f"{embedding_score * 100:.0f}%"
            if embedding_score is not None
            else "无缓存"
        )
        explanation_parts = [
            (
                f"BPM：{current_bpm:.1f} → {effective_bpm:.1f} "
                f"（目标 {current_bpm:.0f}–"
                f"{current_bpm + RAMP_MAX_STEP_BPM:.0f}，"
                f"递增 +{bpm_diff:.1f}）"
            ),
            (
                f"能量：{current_energy_level * 100:.0f} → "
                f"{candidate_energy * 100:.0f}，{trend_label}"
            ),
            (
                f"曲风：{style_name or '未知'}，"
                f"风格匹配 {style_label_score * 100:.0f}%，"
                f"音频相似 {embedding_label}"
            ),
            (
                f"调性：{current_camelot.label if current_camelot else '--'} → "
                f"{candidate_camelot.label if candidate_camelot else '--'}"
                f"（{key_label}）"
            ),
            f"播放次数：{play_count}",
            (
                f"历史接歌学习：{learned_score * 100:.0f}%"
                if learned_score is not None
                else "历史接歌学习：暂无"
            ),
        ]
        if feedback_text:
            explanation_parts.append(f"你的反馈：{feedback_text}")
        explanation_text = "\n".join(explanation_parts)
        summary.update(
            {
                "identity": identity,
                "from_identity": current_identity,
                "from_title": str(current.get("title") or ""),
                "load_target_deck": _load_target_deck(
                    current.get("deck")
                ),
                "effective_bpm": round(effective_bpm, 2),
                "bpm_diff_bpm": round(bpm_diff, 2),
                "bpm_diff_percent": round(
                    bpm_diff / current_bpm * 100.0,
                    2,
                ),
                "score": round(score, 4),
                "match": int(round(score * 100)),
                "key_label": key_label,
                "key_rank": key_rank,
                "bpm_label": bpm_label,
                "ramp_bpm_start": round(current_bpm, 2),
                "ramp_bpm_end": round(
                    current_bpm + RAMP_MAX_STEP_BPM,
                    2,
                ),
                "ramp_bpm": round(effective_bpm, 2),
                "ramp_step_bpm": round(bpm_diff, 2),
                "style": candidate_style,
                "style_display": style_name,
                "style_source": str(
                    candidate_profile.get("style_source") or "unknown"
                ),
                "style_confidence": round(
                    float(candidate_profile.get("style_confidence") or 0.0),
                    3,
                ),
                "style_score": round(style_score, 4),
                "embedding_score": (
                    round(embedding_score, 4)
                    if embedding_score is not None
                    else 0.0
                ),
                "energy": round(candidate_energy, 4),
                "energy_change": round(
                    energy_change,
                    4,
                ),
                "energy_trend": trend_key,
                "energy_trend_label": trend_label,
                "energy_lift_percent": round(
                    energy_change / energy_span * 100.0,
                    2,
                ),
                "content_energy": round(
                    float(
                        candidate_profile.get("content_energy")
                        or candidate_energy
                    ),
                    4,
                ),
                "energy_source": energy_source,
                "energy_score": round(energy_score, 4),
                "learning_score": (
                    round(float(learned_score), 4)
                    if learned_score is not None
                    else None
                ),
                "energy_features": compact_features,
                "genre_score": round(style_label_score, 4),
                "context_score": round(
                    0.55 * style_score + 0.45 * energy_score,
                    4,
                ),
                "play_count": play_count,
                "play_score": round(play_score, 4),
                "feedback_adjustment": round(feedback_value, 4),
                "explanation": explanation_text,
                "already_played": identity in played_identities,
                "reason": (
                    f"递增 +{bpm_diff:.1f} BPM · "
                    f"目标 {current_bpm:.0f}–"
                    f"{current_bpm + RAMP_MAX_STEP_BPM:.0f} · "
                    f"{bpm_label} · {style_name or '风格未知'} · "
                    f"{trend_label} · "
                    f"衔接 {energy_score * 100:.0f}%"
                    + (
                        f" · 播 {play_count}"
                        if play_count > 0
                        else ""
                    )
                    + (
                        f" · {feedback_text}"
                        if feedback_text
                        else ""
                    )
                ),
            }
        )
        scored.append((score, summary, candidate))
        warm_scored.append((score, candidate))

    scored.sort(key=lambda item: item[0], reverse=True)
    warm_scored.sort(key=lambda item: item[0], reverse=True)
    selected: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    strict_pool = [
        item
        for item in scored
        if abs(
            float(item[1].get("energy") or 0.0) - current_energy_level
        )
        <= RAMP_STRICT_ENERGY_DELTA
    ]
    fallback_pool = [
        item
        for item in scored
        if RAMP_STRICT_ENERGY_DELTA
        < abs(
            float(item[1].get("energy") or 0.0) - current_energy_level
        )
        <= RAMP_FALLBACK_ENERGY_DELTA
    ]
    band_count = max(1, limit)
    bpm_span = max(RAMP_MAX_STEP_BPM - RAMP_MIN_STEP_BPM, 1e-6)
    selected_candidate_ids: set[int] = set()

    def ramp_band(item: tuple[float, dict[str, Any], dict[str, Any]]) -> int:
        step = float(item[1].get("ramp_step_bpm") or 0.0)
        progress = max(
            0.0,
            min(0.999999, (step - RAMP_MIN_STEP_BPM) / bpm_span),
        )
        return min(band_count - 1, int(progress * band_count))

    def choose_best(
        pool: list[tuple[float, dict[str, Any], dict[str, Any]]],
        penalize_close_bpm: bool = False,
    ) -> tuple[float, dict[str, Any], dict[str, Any]] | None:
        best: tuple[float, dict[str, Any], dict[str, Any]] | None = None
        best_adjusted = float("-inf")
        for item in pool:
            candidate_id = id(item[2])
            if candidate_id in selected_candidate_ids:
                continue
            base_score, summary, _candidate = item
            candidate_energy = float(summary.get("energy") or 0.0)
            candidate_step = float(summary.get("ramp_step_bpm") or 0.0)
            penalty = 0.0
            for _chosen_score, chosen, _chosen_candidate in selected:
                if abs(
                    candidate_energy - float(chosen.get("energy") or 0.0)
                ) < 0.035:
                    penalty += 0.045
                if penalize_close_bpm:
                    distance = abs(
                        candidate_step
                        - float(chosen.get("ramp_step_bpm") or 0.0)
                    )
                    if distance < 1.2:
                        penalty += (1.2 - distance) * 0.025
            adjusted = base_score - penalty
            if adjusted > best_adjusted:
                best_adjusted = adjusted
                best = item
        return best

    strict_by_band: list[
        list[tuple[float, dict[str, Any], dict[str, Any]]]
    ] = [[] for _ in range(band_count)]
    fallback_by_band: list[
        list[tuple[float, dict[str, Any], dict[str, Any]]]
    ] = [[] for _ in range(band_count)]
    for item in strict_pool:
        strict_by_band[ramp_band(item)].append(item)
    for item in fallback_pool:
        fallback_by_band[ramp_band(item)].append(item)

    represented_bands: set[int] = set()
    for band in range(band_count):
        chosen = choose_best(strict_by_band[band])
        if chosen is not None:
            selected.append(chosen)
            selected_candidate_ids.add(id(chosen[2]))
            represented_bands.add(band)

    while len(selected) < limit:
        chosen = choose_best(strict_pool, penalize_close_bpm=True)
        if chosen is None:
            break
        selected.append(chosen)
        selected_candidate_ids.add(id(chosen[2]))

    for band in range(band_count):
        if len(selected) >= limit:
            break
        if band in represented_bands:
            continue
        chosen = choose_best(fallback_by_band[band])
        if chosen is not None:
            selected.append(chosen)
            selected_candidate_ids.add(id(chosen[2]))
            represented_bands.add(band)

    while len(selected) < limit:
        chosen = choose_best(fallback_pool, penalize_close_bpm=True)
        if chosen is None:
            break
        selected.append(chosen)
        selected_candidate_ids.add(id(chosen[2]))

    selected.sort(
        key=lambda item: (
            float(item[1].get("ramp_step_bpm") or 0.0),
            -float(item[0]),
        )
    )

    results: list[dict[str, Any]] = []
    for rank, (_score, summary, candidate) in enumerate(selected, 1):
        ordered = dict(summary)
        ordered["ramp_rank"] = rank
        ordered["ramp_primary"] = True
        results.append(ordered)
    warm_items: list[dict[str, Any]] = []
    for _warm_score, candidate in warm_scored:
        path = Path(str(candidate.get("file_path") or "")).expanduser()
        warm_items.append(
            {
                "file_path": str(path),
                "bpm": float(
                    candidate.get("recommendation_bpm")
                    or candidate.get("bpm")
                    or 0.0
                ),
                "genre": str(candidate.get("genre") or ""),
            }
        )
        if len(warm_items) >= WARM_CANDIDATE_LIMIT:
            break
    cached_pair = (results, warm_items)
    if len(_RAMP_CACHE) >= 32:
        _RAMP_CACHE.clear()
    _RAMP_CACHE[cache_key] = cached_pair
    return cached_pair


def _pgrep_serato() -> bool:
    return serato_process.is_serato_running()


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    last_error: sqlite3.Error | None = None
    attempts: list[tuple[bool, str]] = [
        (True, "?mode=ro"),
        (False, ""),
        (True, "?mode=ro&immutable=1"),
    ]
    for use_uri, suffix in attempts:
        conn: sqlite3.Connection | None = None
        try:
            if use_uri:
                conn = sqlite3.connect(
                    db_path.as_uri() + suffix,
                    uri=True,
                    timeout=1.5,
                )
            else:
                # A normal connection with query_only can read a live WAL.
                # immutable=1 does not see Serato's un-checkpointed deck
                # changes, so it must remain the final fallback only.
                conn = sqlite3.connect(str(db_path), timeout=1.5)
                conn.execute("PRAGMA query_only = ON")
            conn.execute("SELECT 1").fetchone()
            return conn
        except sqlite3.Error as exc:
            last_error = exc
            if conn is not None:
                conn.close()
    assert last_error is not None
    raise last_error


def load_recommendation_mode(path: Path | None = None) -> str:
    target = path or config.RECOMMENDATION_VIEW_FILE
    try:
        value = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "ramp"
    mode = str(value.get("mode") or "ramp").strip().lower()
    return mode if mode in {"ramp", "same"} else "ramp"


def _refresh_request_token(path: Path | None = None) -> float:
    target = path or config.RECOMMENDATION_REFRESH_FILE
    try:
        value = json.loads(target.read_text(encoding="utf-8"))
        return float(value.get("requested_at") or 0.0)
    except (OSError, TypeError, ValueError):
        return 0.0


def _serato_database_change_stamp() -> tuple[tuple[str, int, int], ...]:
    values: list[tuple[str, int, int]] = []
    for suffix in ("", "-wal"):
        path = Path(str(config.SERATO_MASTER_DB) + suffix)
        try:
            stat = path.stat()
        except OSError:
            continue
        values.append((suffix, stat.st_size, stat.st_mtime_ns))
    return tuple(values)


def build_snapshot(
    master_db: Path | None = None,
    cache: LibraryCache | None = None,
    serato_running: bool | None = None,
    energy_cache: energy.EnergyCache | None = None,
    energy_worker: EnergyWorker | None = None,
    recommendation_mode: str = "both",
) -> dict[str, Any]:
    db_path = master_db or config.SERATO_MASTER_DB
    cache = cache or LibraryCache(db_path)
    energy_cache = energy_cache or energy.EnergyCache()
    mode = str(recommendation_mode or "both").strip().lower()
    if mode not in {"both", "ramp", "same"}:
        mode = "both"
    running = _pgrep_serato() if serato_running is None else serato_running
    dj_model = dj_session.load_model()
    dj_set_state = dj_session.load_active_state()
    payload: dict[str, Any] = {
        "updated_at": time.time(),
        "serato_running": bool(running),
        "database": str(db_path),
        "error": None,
        "recommendation_mode": mode,
        "session_id": None,
        "active_deck": None,
        "decks": [],
        "dj_set": dj_session.public_status(dj_set_state, dj_model),
        "energy_range": None,
    }
    if not db_path.is_file():
        payload["error"] = "serato_database_missing"
        return payload
    try:
        conn = _connect_readonly(db_path)
        try:
            locations = _resolve_locations(conn)
            library = cache.load(conn)
            (
                decks,
                played_identities,
                active_deck,
                session_id,
            ) = _read_deck_tracks(
                conn,
                locations,
                cache.by_identity,
            )
            _apply_live_deck_bpm_overrides(
                decks,
                _load_live_deck_bpm_state(),
            )
            dj_set_state = dj_session.sync_active_session(
                conn,
                locations,
                cache.by_identity,
                energy_cache,
                now=payload["updated_at"],
            )
            payload["session_id"] = session_id
        finally:
            conn.close()
    except sqlite3.Error as exc:
        payload["error"] = f"sqlite_error: {exc}"
        return payload

    payload["active_deck"] = active_deck
    payload["dj_set"] = dj_session.public_status(
        dj_set_state,
        dj_model,
    )
    energy_range = _library_energy_range(
        library,
        energy_cache,
        cache.structure_signature,
        energy_cache.version,
    )
    payload["energy_range"] = {
        "min": round(float(energy_range["min"]), 4),
        "max": round(float(energy_range["max"]), 4),
        "range": round(float(energy_range["range"]), 4),
        "min_percent": round(float(energy_range["min"]) * 100.0, 1),
        "max_percent": round(float(energy_range["max"]) * 100.0, 1),
    }
    excluded_identities = set(
        dj_set_state.get("excluded_identities") or []
    )
    excluded_song_keys = set(
        dj_set_state.get("excluded_song_keys") or []
    )
    warm_by_deck: dict[int, list[tuple[str, float, str]]] = {}
    for deck in decks:
        current_summary = _track_summary(deck)
        current_path = str(current_summary.get("file_path") or "")
        current_profile_path = str(
            deck.get("resolved_file_path") or current_path
        )
        current_bpm = float(current_summary.get("bpm") or 0.0)
        current_genre = str(current_summary.get("genre") or "")
        current_profile = _profile_for(
            energy_cache,
            current_profile_path,
            current_bpm,
            current_genre,
            already_resolved=bool(deck.get("resolved_file_path")),
        )
        current_energy = float(current_profile.get("energy") or 0.0)
        current_energy_source = str(
            current_profile.get("source") or "bpm"
        )
        current_style = (
            energy.normalize_style(current_profile.get("style"))
            or energy.normalize_style(current_genre)
            or "unknown"
        )
        current_summary["cover_path"] = cover_path_for_track(current_path)
        current_summary["energy"] = round(current_energy, 4)
        current_summary["content_energy"] = round(
            float(
                current_profile.get("content_energy")
                or current_energy
            ),
            4,
        )
        current_summary["energy_source"] = current_energy_source
        current_summary["style"] = current_style
        current_summary["style_display"] = (
            str(current_profile.get("style_display") or "")
            or energy.style_display(current_style)
        )
        current_summary["style_source"] = str(
            current_profile.get("style_source") or "unknown"
        )
        current_summary["style_confidence"] = round(
            float(current_profile.get("style_confidence") or 0.0),
            3,
        )
        current_summary["deck"] = deck["deck"]
        current_summary["is_active"] = bool(deck.get("is_active"))
        current_summary["start_time"] = deck.get("start_time", 0)
        recommendations: list[dict[str, Any]] = []
        warm_items: list[dict[str, Any]] = []
        ramp_recommendations: list[dict[str, Any]] = []
        ramp_warm_items: list[dict[str, Any]] = []
        if mode in {"same", "both"}:
            recommendations, warm_items = _score_candidates(
                deck,
                library,
                played_identities,
                cache.structure_signature,
                cache.max_play_count,
                energy_cache,
                current_energy,
                energy_cache.version,
                current_profile=current_profile,
                excluded_identities=excluded_identities,
                excluded_song_keys=excluded_song_keys,
                dj_model=dj_model,
                energy_range=energy_range,
            )
        if mode in {"ramp", "both"}:
            ramp_recommendations, ramp_warm_items = (
                _score_ramp_candidates(
                    deck,
                    library,
                    played_identities,
                    cache.structure_signature,
                    cache.max_play_count,
                    energy_cache,
                    current_energy,
                    energy_cache.version,
                    current_profile=current_profile,
                    excluded_identities=excluded_identities,
                    excluded_song_keys=excluded_song_keys,
                    dj_model=dj_model,
                    energy_range=energy_range,
                )
            )
        for item in recommendations + ramp_recommendations:
            if not item.get("cover_path"):
                item["cover_path"] = cover_path_for_track(
                    str(item.get("file_path") or "")
                )
        deck_warm: list[tuple[str, float, str]] = [
            (current_path, current_bpm, current_genre)
        ]
        deck_warm.extend(
            (
                str(item.get("file_path") or ""),
                float(item.get("bpm") or 0.0),
                str(item.get("genre") or ""),
            )
            for item in recommendations
        )
        deck_warm.extend(
            (
                str(item.get("file_path") or ""),
                float(item.get("bpm") or 0.0),
                str(item.get("genre") or ""),
            )
            for item in ramp_recommendations
        )
        deck_warm.extend(
            (
                str(item.get("file_path") or ""),
                float(item.get("bpm") or 0.0),
                str(item.get("genre") or ""),
            )
            for item in warm_items
        )
        deck_warm.extend(
            (
                str(item.get("file_path") or ""),
                float(item.get("bpm") or 0.0),
                str(item.get("genre") or ""),
            )
            for item in ramp_warm_items
        )
        warm_by_deck[int(deck["deck"])] = deck_warm
        payload["decks"].append(
            {
                "deck": deck["deck"],
                "target_deck": _load_target_deck(deck["deck"]),
                "is_active": bool(deck.get("is_active")),
                "track": current_summary,
                "ramp_recommendations": ramp_recommendations,
                "ramp_bpm_min": round(current_bpm, 2),
                "ramp_bpm_max": (
                    round(current_bpm + RAMP_MAX_STEP_BPM, 2)
                    if current_bpm > 0
                    else 0.0
                ),
                "recommendations": recommendations,
            }
        )
    payload["energy_version"] = energy_cache.version
    if energy_worker is not None:
        ordered_warm: list[tuple[str, float, str]] = []
        if active_deck in warm_by_deck:
            ordered_warm.extend(warm_by_deck[active_deck])
        for deck_number, items in warm_by_deck.items():
            if deck_number != active_deck:
                ordered_warm.extend(items)
        energy_worker.enqueue(ordered_warm)
    return payload


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as dst:
        json.dump(payload, dst, ensure_ascii=False, indent=2)
    temporary.replace(path)


def _library_energy_backfill_items(
    cache: LibraryCache,
    energy_cache: energy.EnergyCache,
) -> tuple[list[tuple[str, float, str]], list[tuple[str, float, str]], int]:
    db_path = config.SERATO_MASTER_DB
    if not db_path.is_file():
        return [], [], 0
    conn = _connect_readonly(db_path)
    try:
        locations = _resolve_locations(conn)
        rows = conn.execute(
            """
            SELECT portable_id, location_id, file_name, artist, name,
                   genre, bpm
            FROM asset
            WHERE is_missing = 0
              AND portable_id NOT LIKE 'streaming://%'
            """
        ).fetchall()
    finally:
        conn.close()
    items: list[tuple[str, float, str]] = []
    missing: list[tuple[str, float, str]] = []
    for row in rows:
        file_path = _resolve_track_path(
            str(row[0] or ""),
            int(row[1] or 0),
            locations,
        )
        if not file_path:
            continue
        try:
            path = str(Path(file_path).expanduser().resolve())
        except OSError:
            path = file_path
        if not Path(path).is_file():
            continue
        bpm = float(row[6] or 0.0)
        item = (path, bpm, str(row[5] or ""))
        items.append(item)
        if energy_cache.is_profile_missing(path):
            missing.append(item)
    return items, missing, len(items)


def watch(interval: float = 2.5, parent_pid: int = 0) -> int:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock_handle = config.RECOMMENDER_LOCK_FILE.open("a+", encoding="utf-8")
    try:
        fcntl.flock(
            lock_handle.fileno(),
            fcntl.LOCK_EX | fcntl.LOCK_NB,
        )
    except BlockingIOError:
        lock_handle.close()
        return 0

    stop = False

    def _stop(_signum, _frame) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    cache = LibraryCache()
    energy_cache = energy.EnergyCache()
    energy_worker = EnergyWorker(energy_cache)
    energy_worker.start()
    last_signature = ""
    last_refresh_token = 0.0
    last_written_timestamp = 0.0
    try:
        while not stop:
            if parent_pid > 0:
                try:
                    os.kill(parent_pid, 0)
                except OSError:
                    stop = True
                    break
            database_stamp = _serato_database_change_stamp()
            snapshot = build_snapshot(
                cache=cache,
                energy_cache=energy_cache,
                energy_worker=energy_worker,
                recommendation_mode="both",
            )
            if (
                not snapshot.get("serato_running")
                and not energy_worker.is_busy()
            ):
                try:
                    _items, missing, total = (
                        _library_energy_backfill_items(
                            cache,
                            energy_cache,
                        )
                    )
                    if missing:
                        _write_energy_backfill_status(
                            state="queued",
                            running=True,
                            total=total,
                            analyzed=max(0, total - len(missing)),
                            remaining=len(missing),
                            mode="library",
                        )
                        energy_worker.enqueue(
                            missing,
                            mode="library",
                            total=total,
                            missing_count=len(missing),
                        )
                    elif total:
                        _write_energy_backfill_status(
                            state="complete",
                            running=False,
                            total=total,
                            analyzed=total,
                            remaining=0,
                            mode="library",
                        )
                except Exception:
                    pass
            try:
                task_center.snapshot()
            except Exception:
                pass
            signature = json.dumps(
                {
                    key: value
                    for key, value in snapshot.items()
                    if key != "updated_at"
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            now = time.monotonic()
            refresh_token = _refresh_request_token()
            force_refresh = (
                refresh_token > 0.0
                and refresh_token != last_refresh_token
            )
            if (
                signature != last_signature
                or force_refresh
                or not config.RECOMMENDATIONS_FILE.is_file()
            ):
                try:
                    snapshot["updated_at"] = max(
                        time.time(),
                        last_written_timestamp + 0.000001,
                    )
                    _write_json_atomic(config.RECOMMENDATIONS_FILE, snapshot)
                    last_signature = signature
                    last_refresh_token = refresh_token
                    last_written_timestamp = float(snapshot["updated_at"])
                except OSError:
                    pass
            deadline = time.monotonic() + interval
            while not stop and time.monotonic() < deadline:
                pending_refresh = _refresh_request_token()
                if (
                    pending_refresh > 0.0
                    and pending_refresh != last_refresh_token
                ):
                    break
                if _serato_database_change_stamp() != database_stamp:
                    break
                time.sleep(
                    min(
                        0.05,
                        max(0.0, deadline - time.monotonic()),
                    )
                )
    finally:
        energy_worker.stop()
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
        finally:
            lock_handle.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Serato next-track recommendation engine."
    )
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--mode",
        choices=("both", "ramp", "same"),
        default="both",
    )
    parser.add_argument("--interval", type=float, default=2.5)
    parser.add_argument("--parent-pid", type=int, default=0)
    args = parser.parse_args()
    if args.watch:
        return watch(
            interval=max(0.2, args.interval),
            parent_pid=max(0, args.parent_pid),
        )
    snapshot = build_snapshot(recommendation_mode=args.mode)
    if args.output:
        _write_json_atomic(args.output, snapshot)
    print(json.dumps(snapshot, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
