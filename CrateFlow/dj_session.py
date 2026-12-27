from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

import config
import energy


STATE_VERSION = 1
MODEL_VERSION = 1
MAX_SESSIONS = 100
MAX_COMPLETED_SESSIONS = 500
MAX_PAIR_COUNTS = 5000
LOCATION_URI_RE = re.compile(r"^(.+)/_Serato_/Library/location\.sqlite$")
EVENT_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_MODEL_CACHE: dict[
    str,
    tuple[tuple[int, int], dict[str, Any]],
] = {}


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as dst:
        json.dump(payload, dst, ensure_ascii=False, indent=2)
    temporary.replace(path)


def _normalized_identity(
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


def _song_key(
    title: str,
    artist: str,
    length_ms: int | float,
) -> str:
    clean_title = str(title or "").strip().casefold()
    clean_artist = str(artist or "").strip().casefold()
    if not clean_title and not clean_artist:
        return ""
    seconds = int(round(float(length_ms or 0) / 1000.0))
    return f"{clean_title}::{clean_artist}::{seconds}"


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
    return locations.get(location_id, "/") + normalized


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    last_error: sqlite3.Error | None = None
    for use_uri, suffix in (
        (True, "?mode=ro"),
        (False, ""),
        (True, "?mode=ro&immutable=1"),
    ):
        conn: sqlite3.Connection | None = None
        try:
            if use_uri:
                conn = sqlite3.connect(
                    db_path.as_uri() + suffix,
                    uri=True,
                    timeout=1.5,
                )
            else:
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


def _empty_state() -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "active": False,
        "session_id": "",
        "started_at": 0,
        "ended_at": 0,
        "updated_at": 0,
        "tracks": [],
        "last_session_played_count": 0,
        "last_session_transition_count": 0,
    }


def _normalize_state(value: Any) -> dict[str, Any]:
    base = _empty_state()
    if not isinstance(value, dict):
        return base
    base.update(value)
    if not isinstance(base.get("tracks"), list):
        base["tracks"] = []
    return base


def load_active_state(path: Path | None = None) -> dict[str, Any]:
    target = path or config.DJ_SET_STATE_FILE
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty_state()
    return _normalize_state(payload)


def _empty_model() -> dict[str, Any]:
    return {
        "version": MODEL_VERSION,
        "revision": 0,
        "updated_at": 0,
        "session_count": 0,
        "transition_count": 0,
        "same_artist_count": 0,
        "bpm_delta_bins": {},
        "energy_delta_bins": {},
        "style_transitions": {},
        "pair_counts": {},
        "artist_pair_counts": {},
        "completed_sessions": [],
        "sessions": [],
    }


def _normalize_model(value: Any) -> dict[str, Any]:
    base = _empty_model()
    if not isinstance(value, dict):
        return base
    base.update(value)
    for key in (
        "bpm_delta_bins",
        "energy_delta_bins",
        "style_transitions",
        "pair_counts",
        "artist_pair_counts",
    ):
        if not isinstance(base.get(key), dict):
            base[key] = {}
    for key in ("completed_sessions", "sessions"):
        if not isinstance(base.get(key), list):
            base[key] = []
    return base


def load_model(path: Path | None = None) -> dict[str, Any]:
    target = path or config.DJ_SET_MODEL_FILE
    try:
        stat = target.stat()
        signature = (int(stat.st_size), int(stat.st_mtime_ns))
    except OSError:
        return _empty_model()
    key = str(target)
    cached = _MODEL_CACHE.get(key)
    if cached is not None and cached[0] == signature:
        return cached[1]
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty_model()
    model = _normalize_model(payload)
    _MODEL_CACHE[key] = (signature, model)
    return model


def _save_model(path: Path, model: dict[str, Any]) -> None:
    _write_json_atomic(path, model)
    try:
        stat = path.stat()
        signature = (int(stat.st_size), int(stat.st_mtime_ns))
    except OSError:
        return
    _MODEL_CACHE[str(path)] = (signature, model)


def model_signature(model: dict[str, Any] | None) -> str:
    if not isinstance(model, dict):
        return "0"
    return "|".join(
        (
            str(model.get("revision") or 0),
            str(model.get("transition_count") or 0),
            str(model.get("updated_at") or 0),
        )
    )


def public_status(
    state: dict[str, Any] | None,
    model: dict[str, Any] | None = None,
) -> dict[str, Any]:
    state = _normalize_state(state)
    model = _normalize_model(model)
    tracks = list(state.get("tracks") or [])
    active = bool(state.get("active"))
    played_count = (
        len(tracks)
        if active
        else int(state.get("last_session_played_count") or 0)
    )
    return {
        "active": active,
        "session_id": str(state.get("session_id") or ""),
        "started_at": int(state.get("started_at") or 0),
        "ended_at": int(state.get("ended_at") or 0),
        "played_count": played_count,
        "played_titles": [
            str(track.get("title") or "")
            for track in tracks[:30]
            if str(track.get("title") or "")
        ],
        "learned_sessions": int(model.get("session_count") or 0),
        "learned_transitions": int(model.get("transition_count") or 0),
        "last_session_transition_count": int(
            state.get("last_session_transition_count") or 0
        ),
        "active_transition_count": max(0, len(tracks) - 1) if active else 0,
        "current_session_summary": (
            _session_summary(tracks, int(state.get("started_at") or 0), int(state.get("updated_at") or 0))
            if active
            else None
        ),
        "last_session_summary": _last_session_summary(model),
        "last_session_tracks": _last_session_tracks(model),
    }


def _session_summary(
    tracks: list[dict[str, Any]],
    started_at: int,
    ended_at: int,
) -> dict[str, Any]:
    energies = [
        float(track.get("energy") or 0.0)
        for track in tracks
        if isinstance(track, dict)
    ]
    bpms = [
        float(track.get("bpm") or 0.0)
        for track in tracks
        if isinstance(track, dict)
    ]
    bpms = [value for value in bpms if value > 0.0]
    styles: list[str] = []
    for track in tracks:
        style = str(track.get("style_display") or track.get("style") or "").strip()
        if style and style not in styles:
            styles.append(style)
    return {
        "started_at": int(started_at or 0),
        "ended_at": int(ended_at or 0),
        "duration_seconds": max(0, int(ended_at or 0) - int(started_at or 0)),
        "played_count": len(tracks),
        "transition_count": max(0, len(tracks) - 1),
        "bpm_start": round(bpms[0], 2) if bpms else 0.0,
        "bpm_end": round(bpms[-1], 2) if bpms else 0.0,
        "bpm_min": round(min(bpms), 2) if bpms else 0.0,
        "bpm_max": round(max(bpms), 2) if bpms else 0.0,
        "energy_start": round(energies[0], 4) if energies else 0.0,
        "energy_end": round(energies[-1], 4) if energies else 0.0,
        "energy_min": round(min(energies), 4) if energies else 0.0,
        "energy_max": round(max(energies), 4) if energies else 0.0,
        "energy_delta": round(energies[-1] - energies[0], 4) if len(energies) >= 2 else 0.0,
        "styles": styles[:20],
    }


def _last_session_summary(model: dict[str, Any] | None) -> dict[str, Any] | None:
    normalized = _normalize_model(model)
    sessions = normalized.get("sessions") or []
    if not sessions:
        return None
    last = sessions[-1]
    if not isinstance(last, dict):
        return None
    summary = last.get("summary")
    if isinstance(summary, dict):
        return dict(summary)
    tracks = last.get("tracks") if isinstance(last.get("tracks"), list) else []
    return _session_summary(
        tracks,
        int(last.get("started_at") or 0),
        int(last.get("ended_at") or 0),
    )


def _last_session_tracks(model: dict[str, Any] | None) -> list[dict[str, Any]]:
    normalized = _normalize_model(model)
    sessions = normalized.get("sessions") or []
    if not sessions:
        return []
    last = sessions[-1]
    if not isinstance(last, dict):
        return []
    tracks = last.get("tracks")
    if not isinstance(tracks, list):
        return []
    return [
        {
            "title": str(track.get("title") or ""),
            "artist": str(track.get("artist") or ""),
            "bpm": float(track.get("bpm") or 0.0),
            "energy": float(track.get("energy") or 0.0),
            "style_display": str(track.get("style_display") or ""),
        }
        for track in tracks[-50:]
        if isinstance(track, dict)
    ]


def start_session(
    now: float | None = None,
    path: Path | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    target = path or config.DJ_SET_STATE_FILE
    state = load_active_state(target)
    if state.get("active"):
        return state
    stamp = int(now if now is not None else time.time())
    identifier = session_id or f"{stamp}-{uuid.uuid4().hex[:8]}"
    state = {
        **_empty_state(),
        "active": True,
        "session_id": identifier,
        "started_at": stamp,
        "updated_at": stamp,
    }
    _write_json_atomic(target, state)
    return state


def _query_played_rows(
    conn: sqlite3.Connection,
    started_at: int,
    now: int,
) -> list[sqlite3.Row]:
    previous_factory = conn.row_factory
    try:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            """
            SELECT he.id, he.portable_id, he.location_id, he.file_name,
                   he.name, he.artist, he.genre, he.bpm, he.key,
                   he.length_ms, he.start_time, he.end_time, he.deck
            FROM history_entry he
            JOIN history_session hs ON hs.id = he.session_id
            WHERE he.played = 1
              AND he.start_time <= ?
              AND (
                    he.start_time >= ?
                    OR he.end_time IS NULL
                    OR he.end_time < 0
                    OR he.end_time >= ?
                  )
              AND (
                    hs.end_time IS NULL
                    OR hs.end_time < 0
                    OR hs.end_time >= ?
                  )
            ORDER BY he.start_time ASC, he.id ASC
            """,
            (now, started_at, started_at, started_at),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.row_factory = previous_factory


def _track_feature(
    row: sqlite3.Row,
    locations: dict[int, str],
    library_by_identity: dict[str, dict[str, Any]] | None,
    energy_cache: energy.EnergyCache | None,
) -> dict[str, Any]:
    portable_id = str(row["portable_id"] or "")
    location_id = int(row["location_id"] or 0)
    file_path = _resolve_track_path(
        portable_id,
        location_id,
        locations,
    )
    file_name = str(row["file_name"] or "")
    title = str(row["name"] or file_name or "")
    artist = str(row["artist"] or "")
    identity = _normalized_identity(
        portable_id,
        file_path,
        title,
        artist,
    )
    library_track = (
        library_by_identity.get(identity, {})
        if isinstance(library_by_identity, dict)
        else {}
    )
    title = str(library_track.get("title") or title)
    artist = str(library_track.get("artist") or artist)
    bpm = float(
        library_track.get("recommendation_bpm")
        or library_track.get("bpm")
        or row["bpm"]
        or 0.0
    )
    genre = str(
        library_track.get("genre")
        or row["genre"]
        or ""
    )
    key = str(library_track.get("key") or row["key"] or "")
    length_ms = int(
        library_track.get("length_ms")
        or row["length_ms"]
        or 0
    )
    if energy_cache is not None:
        try:
            profile = energy_cache.get_profile(
                file_path,
                bpm,
                genre,
            )
        except Exception:
            profile = {}
    else:
        profile = {}
    energy_value = float(
        profile.get("energy")
        if profile.get("energy") is not None
        else energy.bpm_proxy_energy(bpm)
    )
    style = energy.normalize_style(
        profile.get("style") or genre
    ) or "unknown"
    return {
        "identity": identity,
        "song_key": _song_key(title, artist, length_ms),
        "portable_id": portable_id,
        "file_path": file_path,
        "title": title,
        "artist": artist,
        "bpm": bpm,
        "energy": energy_value,
        "style": style,
        "style_display": (
            str(profile.get("style_display") or "")
            or energy.style_display(style)
        ),
        "key": key,
        "length_ms": length_ms,
        "played_at": int(row["start_time"] or 0),
        "last_played_at": int(row["end_time"] or row["start_time"] or 0),
        "history_ids": [int(row["id"])],
    }


def sync_active_session(
    conn: sqlite3.Connection,
    locations: dict[int, str] | None = None,
    library_by_identity: dict[str, dict[str, Any]] | None = None,
    energy_cache: energy.EnergyCache | None = None,
    now: float | None = None,
    state_path: Path | None = None,
) -> dict[str, Any]:
    target = state_path or config.DJ_SET_STATE_FILE
    state = load_active_state(target)
    if not state.get("active"):
        return {
            **state,
            "excluded_identities": [],
            "excluded_song_keys": [],
        }
    current_time = int(now if now is not None else time.time())
    started_at = int(state.get("started_at") or 0)
    locations = locations or _resolve_locations(conn)
    rows = _query_played_rows(conn, started_at, current_time)
    tracks: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    for row in rows:
        track = _track_feature(
            row,
            locations,
            library_by_identity,
            energy_cache,
        )
        dedupe_key = str(
            track.get("song_key")
            or track.get("identity")
            or ""
        )
        if not dedupe_key:
            continue
        existing = by_key.get(dedupe_key)
        if existing is not None:
            history_ids = list(existing.get("history_ids") or [])
            history_id = int(row["id"])
            if history_id not in history_ids:
                history_ids.append(history_id)
            existing["history_ids"] = history_ids[-20:]
            existing["last_played_at"] = max(
                int(existing.get("last_played_at") or 0),
                int(track.get("last_played_at") or 0),
            )
            continue
        by_key[dedupe_key] = track
        tracks.append(track)
    if tracks != state.get("tracks"):
        state["tracks"] = tracks
        state["updated_at"] = current_time
        _write_json_atomic(target, state)
    excluded_identities = sorted(
        {
            str(track.get("identity") or "")
            for track in tracks
            if str(track.get("identity") or "")
        }
    )
    excluded_song_keys = sorted(
        {
            str(track.get("song_key") or "")
            for track in tracks
            if str(track.get("song_key") or "")
        }
    )
    return {
        **state,
        "excluded_identities": excluded_identities,
        "excluded_song_keys": excluded_song_keys,
    }


def _effective_bpm_delta(current_bpm: float, next_bpm: float) -> float:
    if current_bpm <= 0.0 or next_bpm <= 0.0:
        return 0.0
    options = (
        (next_bpm - current_bpm, next_bpm),
        (next_bpm * 0.5 - current_bpm, next_bpm * 0.5),
        (next_bpm * 2.0 - current_bpm, next_bpm * 2.0),
    )
    _delta, effective = min(
        options,
        key=lambda item: abs(item[0]),
    )
    return float(effective - current_bpm)


def _bin_value(value: float, step: float) -> str:
    return f"{round(float(value) / step) * step:.2f}"


def _transition_record(
    previous: dict[str, Any],
    current: dict[str, Any],
) -> dict[str, Any]:
    from_bpm = float(previous.get("bpm") or 0.0)
    to_bpm = float(current.get("bpm") or 0.0)
    from_energy = float(previous.get("energy") or 0.0)
    to_energy = float(current.get("energy") or 0.0)
    from_artist = str(previous.get("artist") or "").strip().casefold()
    to_artist = str(current.get("artist") or "").strip().casefold()
    return {
        "from_identity": str(previous.get("identity") or ""),
        "to_identity": str(current.get("identity") or ""),
        "from_title": str(previous.get("title") or ""),
        "to_title": str(current.get("title") or ""),
        "from_artist": str(previous.get("artist") or "").strip().casefold(),
        "to_artist": str(current.get("artist") or "").strip().casefold(),
        "from_bpm": from_bpm,
        "to_bpm": to_bpm,
        "bpm_delta": _effective_bpm_delta(from_bpm, to_bpm),
        "from_energy": from_energy,
        "to_energy": to_energy,
        "energy_delta": to_energy - from_energy,
        "from_style": str(previous.get("style") or "unknown"),
        "to_style": str(current.get("style") or "unknown"),
        "same_artist": bool(
            from_artist
            and to_artist
            and from_artist == to_artist
        ),
    }


def _increment(counter: dict[str, int], key: str) -> None:
    counter[key] = int(counter.get(key) or 0) + 1


def _default_session_meta(started_at: int, ended_at: int = 0) -> dict[str, str]:
    stamp = int(started_at or ended_at or time.time())
    local = time.localtime(stamp)
    return {
        "name": f"{local.tm_mon}月{local.tm_mday}日 演出",
        "date": time.strftime("%Y-%m-%d", local),
        "venue": "",
    }


def _normalize_session_meta(
    meta: dict[str, Any] | None,
    started_at: int,
    ended_at: int = 0,
) -> dict[str, str]:
    defaults = _default_session_meta(started_at, ended_at)
    source = meta if isinstance(meta, dict) else {}
    name = str(source.get("name") or "").strip()[:80] or defaults["name"]
    event_date = str(source.get("date") or "").strip()
    if not EVENT_DATE_RE.match(event_date):
        event_date = defaults["date"]
    venue = str(source.get("venue") or "").strip()[:120]
    return {"name": name, "date": event_date, "venue": venue}


def _record_completed_session(
    model: dict[str, Any],
    state: dict[str, Any],
    ended_at: int,
    meta: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], int]:
    session_id = str(state.get("session_id") or "")
    completed = [str(item) for item in model.get("completed_sessions") or []]
    if session_id and session_id in completed:
        return model, 0
    updated = copy.deepcopy(model)
    tracks = [
        track
        for track in state.get("tracks") or []
        if isinstance(track, dict)
    ]
    transitions = [
        _transition_record(previous, current)
        for previous, current in zip(tracks, tracks[1:])
    ]
    if session_id:
        completed.append(session_id)
    updated["completed_sessions"] = completed[-MAX_COMPLETED_SESSIONS:]
    if tracks:
        updated["revision"] = int(updated.get("revision") or 0) + 1
        updated["updated_at"] = int(ended_at)
        updated["session_count"] = int(
            updated.get("session_count") or 0
        ) + 1
        updated["transition_count"] = int(
            updated.get("transition_count") or 0
        ) + len(transitions)
        bpm_bins = dict(updated.get("bpm_delta_bins") or {})
        energy_bins = dict(updated.get("energy_delta_bins") or {})
        style_rows = {
            str(key): dict(value)
            for key, value in (
                updated.get("style_transitions") or {}
            ).items()
            if isinstance(value, dict)
        }
        pair_counts = dict(updated.get("pair_counts") or {})
        artist_pair_counts = dict(
            updated.get("artist_pair_counts") or {}
        )
        same_artist_count = int(
            updated.get("same_artist_count") or 0
        )
        for transition in transitions:
            _increment(
                bpm_bins,
                _bin_value(float(transition["bpm_delta"]), 0.5),
            )
            _increment(
                energy_bins,
                _bin_value(float(transition["energy_delta"]), 0.05),
            )
            from_style = str(transition.get("from_style") or "unknown")
            to_style = str(transition.get("to_style") or "unknown")
            row = style_rows.setdefault(from_style, {})
            row[to_style] = int(row.get(to_style) or 0) + 1
            pair_key = (
                f"{transition.get('from_identity')}=>"
                f"{transition.get('to_identity')}"
            )
            _increment(pair_counts, pair_key)
            from_artist = str(transition.get("from_artist") or "")
            to_artist = str(transition.get("to_artist") or "")
            if from_artist and to_artist:
                _increment(
                    artist_pair_counts,
                    f"{from_artist}=>{to_artist}",
                )
            if transition.get("same_artist"):
                same_artist_count += 1
        if len(pair_counts) > MAX_PAIR_COUNTS:
            pair_counts = dict(
                sorted(
                    pair_counts.items(),
                    key=lambda item: int(item[1]),
                    reverse=True,
                )[:MAX_PAIR_COUNTS]
            )
        updated["bpm_delta_bins"] = bpm_bins
        updated["energy_delta_bins"] = energy_bins
        updated["style_transitions"] = style_rows
        updated["pair_counts"] = pair_counts
        updated["artist_pair_counts"] = artist_pair_counts
        updated["same_artist_count"] = same_artist_count
        sessions = list(updated.get("sessions") or [])
        session_summary = _session_summary(
            tracks,
            int(state.get("started_at") or 0),
            int(ended_at),
        )
        session_meta = _normalize_session_meta(
            meta,
            int(state.get("started_at") or 0),
            int(ended_at),
        )
        sessions.append(
            {
                "id": session_id,
                "name": session_meta["name"],
                "date": session_meta["date"],
                "venue": session_meta["venue"],
                "started_at": int(state.get("started_at") or 0),
                "ended_at": int(ended_at),
                "played_count": len(tracks),
                "transition_count": len(transitions),
                "summary": session_summary,
                "transitions": transitions,
                "tracks": [
                    {
                        "identity": str(track.get("identity") or ""),
                        "title": str(track.get("title") or ""),
                        "artist": str(track.get("artist") or ""),
                        "bpm": float(track.get("bpm") or 0.0),
                        "energy": float(track.get("energy") or 0.0),
                        "style": str(track.get("style") or "unknown"),
                        "style_display": str(
                            track.get("style_display") or ""
                        ),
                        "played_at": int(track.get("played_at") or 0),
                        "last_played_at": int(
                            track.get("last_played_at") or 0
                        ),
                    }
                    for track in tracks
                ],
            }
        )
        updated["sessions"] = sessions[-MAX_SESSIONS:]
    return updated, len(transitions)


def stop_session(
    now: float | None = None,
    state_path: Path | None = None,
    model_path: Path | None = None,
    master_db: Path | None = None,
    energy_cache: energy.EnergyCache | None = None,
    library_by_identity: dict[str, dict[str, Any]] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    state_target = state_path or config.DJ_SET_STATE_FILE
    model_target = model_path or config.DJ_SET_MODEL_FILE
    state = load_active_state(state_target)
    model = load_model(model_target)
    if not state.get("active"):
        result = public_status(state, model)
        result.update({"ok": True, "already_stopped": True})
        return result
    ended_at = int(now if now is not None else time.time())
    db_path = master_db or config.SERATO_MASTER_DB
    if db_path.is_file():
        try:
            conn = _connect_readonly(db_path)
            try:
                state = sync_active_session(
                    conn,
                    library_by_identity=library_by_identity,
                    energy_cache=energy_cache,
                    now=ended_at,
                    state_path=state_target,
                )
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    session_meta = _normalize_session_meta(
        meta,
        int(state.get("started_at") or 0),
        ended_at,
    )
    updated_model, transition_count = _record_completed_session(
        model,
        state,
        ended_at,
        meta=session_meta,
    )
    if updated_model is not model:
        _save_model(model_target, updated_model)
        model = updated_model
    state = {
        **_normalize_state(state),
        "active": False,
        "ended_at": ended_at,
        "updated_at": ended_at,
        "last_session_played_count": len(state.get("tracks") or []),
        "last_session_transition_count": int(transition_count),
    }
    _write_json_atomic(state_target, state)
    result = public_status(state, model)
    result.update(
        {
            "ok": True,
            "already_stopped": False,
            "last_session_transition_count": int(transition_count),
            "last_session_summary": _last_session_summary(model),
            "last_session_meta": session_meta,
        }
    )
    return result


def _histogram_similarity(
    histogram: dict[str, Any] | None,
    target: float,
    sigma: float,
) -> tuple[float, bool]:
    values: list[tuple[float, float]] = []
    for raw_key, raw_count in (histogram or {}).items():
        try:
            key = float(raw_key)
            count = float(raw_count)
        except (TypeError, ValueError):
            continue
        if count > 0:
            values.append((key, count))
    total = sum(count for _key, count in values)
    if total <= 0.0:
        return 0.5, False
    weighted = sum(
        count
        * math.exp(-0.5 * ((target - key) / max(0.01, sigma)) ** 2)
        for key, count in values
    )
    return max(0.0, min(1.0, weighted / total)), True


def transition_affinity(
    model: dict[str, Any] | None,
    *,
    from_identity: str,
    from_bpm: float,
    from_energy: float,
    from_style: str,
    from_artist: str,
    to_identity: str,
    to_bpm: float,
    to_energy: float,
    to_style: str,
    to_artist: str,
) -> float | None:
    model = _normalize_model(model)
    if int(model.get("transition_count") or 0) <= 0:
        return None
    bpm_delta = _effective_bpm_delta(from_bpm, to_bpm)
    energy_delta = float(to_energy) - float(from_energy)
    bpm_pref, has_bpm = _histogram_similarity(
        model.get("bpm_delta_bins"),
        bpm_delta,
        2.0,
    )
    energy_pref, has_energy = _histogram_similarity(
        model.get("energy_delta_bins"),
        energy_delta,
        0.12,
    )
    style_row = (
        dict(
            (model.get("style_transitions") or {}).get(
                from_style or "unknown"
            )
            or {}
        )
    )
    style_total = sum(int(value or 0) for value in style_row.values())
    if style_total > 0:
        style_pref = (
            float(style_row.get(to_style or "unknown") or 0) + 0.25
        ) / (style_total + 1.0)
        has_style = True
    else:
        style_pref = 0.5
        has_style = False
    transition_count = int(model.get("transition_count") or 0)
    same_artist_count = int(model.get("same_artist_count") or 0)
    same_artist = bool(
        str(from_artist or "").strip().casefold()
        and str(from_artist or "").strip().casefold()
        == str(to_artist or "").strip().casefold()
    )
    probability_same = (same_artist_count + 1.0) / (
        transition_count + 2.0
    )
    artist_continuity = (
        probability_same if same_artist else 1.0 - probability_same
    )
    artist_pair_key = (
        f"{str(from_artist or '').strip().casefold()}=>"
        f"{str(to_artist or '').strip().casefold()}"
    )
    artist_pair_count = int(
        (model.get("artist_pair_counts") or {}).get(
            artist_pair_key
        )
        or 0
    )
    artist_direct = (
        min(1.0, math.log1p(artist_pair_count) / math.log(4.0))
        if artist_pair_count > 0
        else 0.0
    )
    artist_pref = 0.65 * artist_direct + 0.35 * artist_continuity
    pair_key = f"{from_identity}=>{to_identity}"
    pair_count = int(
        (model.get("pair_counts") or {}).get(pair_key) or 0
    )
    direct_pref = (
        min(1.0, math.log1p(pair_count) / math.log(4.0))
        if pair_count > 0
        else 0.0
    )
    weighted = 0.0
    weight_sum = 0.0
    for value, weight, present in (
        (bpm_pref, 0.35, has_bpm),
        (energy_pref, 0.25, has_energy),
        (style_pref, 0.20, has_style),
        (artist_pref, 0.10, True),
        (direct_pref, 0.10, True),
    ):
        if not present:
            continue
        weighted += float(value) * weight
        weight_sum += weight
    if weight_sum <= 0.0:
        return None
    return max(0.0, min(1.0, weighted / weight_sum))


def learning_weight(model: dict[str, Any] | None) -> float:
    model = _normalize_model(model)
    count = int(model.get("transition_count") or 0)
    if count <= 0:
        return 0.0
    return min(0.22, 0.018 * float(count))


def _cli_status(
    state: dict[str, Any],
    model: dict[str, Any],
) -> dict[str, Any]:
    payload = public_status(state, model)
    payload["ok"] = True
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Track and learn DJ set playback history."
    )
    parser.add_argument("action", choices=("start", "stop", "status"))
    parser.add_argument("--name", default="")
    parser.add_argument("--date", default="")
    parser.add_argument("--venue", default="")
    args = parser.parse_args()
    energy_cache = energy.EnergyCache()
    if args.action == "start":
        state = start_session()
        db_path = config.SERATO_MASTER_DB
        if db_path.is_file():
            try:
                conn = _connect_readonly(db_path)
                try:
                    state = sync_active_session(
                        conn,
                        energy_cache=energy_cache,
                    )
                finally:
                    conn.close()
            except sqlite3.Error:
                pass
        payload = _cli_status(state, load_model())
    elif args.action == "stop":
        payload = stop_session(
            energy_cache=energy_cache,
            meta={
                "name": args.name,
                "date": args.date,
                "venue": args.venue,
            },
        )
    else:
        payload = _cli_status(
            load_active_state(),
            load_model(),
        )
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
