from __future__ import annotations

import argparse
import copy
import json
import os
import time
from pathlib import Path
from typing import Any

import config
import dj_session
import energy


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as dst:
        dst.write(text)
    temporary.replace(path)


def _identity_file_path(identity: str) -> Path | None:
    identity = str(identity or "").strip()
    if not identity or "::" in identity:
        return None
    candidate = Path(identity)
    if not candidate.is_absolute():
        candidate = Path("/") / identity
    try:
        return candidate if candidate.is_file() else None
    except OSError:
        return None


def _resolve_cover_uri(identity: str, cache: dict[str, str]) -> str:
    if identity in cache:
        return cache[identity]
    cover = ""
    path = _identity_file_path(identity)
    if path is not None:
        try:
            import recommendations

            resolved = recommendations.cover_path_for_track(str(path))
            if resolved:
                cover = Path(resolved).expanduser().resolve().as_uri()
        except Exception:
            cover = ""
    cache[identity] = cover
    return cover


def _normalize_track(value: Any, index: int) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    style = str(value.get("style") or "unknown").strip() or "unknown"
    style_display = str(value.get("style_display") or "").strip()
    if not style_display:
        try:
            style_display = energy.style_display(style)
        except Exception:
            style_display = style
    try:
        bpm = round(float(value.get("bpm") or 0.0), 2)
    except (TypeError, ValueError):
        bpm = 0.0
    try:
        energy_value = float(value.get("energy") or 0.0)
    except (TypeError, ValueError):
        energy_value = 0.0
    return {
        "position": index + 1,
        "identity": str(value.get("identity") or ""),
        "title": str(value.get("title") or "").strip() or "未知曲目",
        "artist": str(value.get("artist") or "").strip(),
        "bpm": bpm,
        "energy": round(max(0.0, min(1.0, energy_value)), 4),
        "style": style,
        "style_display": style_display or style,
        "played_at": int(value.get("played_at") or 0),
        "last_played_at": int(value.get("last_played_at") or 0),
        "cover": str(value.get("cover") or ""),
    }


def _normalize_transitions(
    raw_transitions: Any,
    tracks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    computed = [
        dj_session._transition_record(previous, current)
        for previous, current in zip(tracks, tracks[1:])
    ]
    stored = raw_transitions if isinstance(raw_transitions, list) else []
    use_stored = len(stored) == len(computed) and all(
        isinstance(item, dict) for item in stored
    )
    source = stored if use_stored else computed
    transitions: list[dict[str, Any]] = []
    for index, raw in enumerate(source):
        if index + 1 >= len(tracks):
            break
        previous = tracks[index]
        current = tracks[index + 1]
        if use_stored:
            try:
                bpm_delta = float(raw.get("bpm_delta"))
            except (TypeError, ValueError):
                bpm_delta = computed[index].get("bpm_delta", 0.0)
            try:
                energy_delta = float(raw.get("energy_delta"))
            except (TypeError, ValueError):
                energy_delta = computed[index].get("energy_delta", 0.0)
        else:
            bpm_delta = float(raw.get("bpm_delta") or 0.0)
            energy_delta = float(raw.get("energy_delta") or 0.0)
        from_artist = str(previous["artist"] or "").strip()
        to_artist = str(current["artist"] or "").strip()
        same_artist = bool(
            from_artist
            and to_artist
            and from_artist.casefold() == to_artist.casefold()
        )
        transitions.append(
            {
                "from_index": index,
                "to_index": index + 1,
                "from_title": previous["title"],
                "to_title": current["title"],
                "from_artist": from_artist,
                "to_artist": to_artist,
                "from_bpm": float(previous["bpm"] or 0.0),
                "to_bpm": float(current["bpm"] or 0.0),
                "bpm_delta": round(float(bpm_delta or 0.0), 2),
                "from_energy": float(previous["energy"] or 0.0),
                "to_energy": float(current["energy"] or 0.0),
                "energy_delta": round(float(energy_delta or 0.0), 4),
                "from_style": str(previous["style"] or "unknown"),
                "to_style": str(current["style"] or "unknown"),
                "from_style_display": str(
                    previous["style_display"] or "unknown"
                ),
                "to_style_display": str(
                    current["style_display"] or "unknown"
                ),
                "same_artist": same_artist,
            }
        )
    return transitions


def build_history(
    model: dict[str, Any] | None = None,
    limit: int | None = None,
    include_covers: bool = True,
) -> dict[str, Any]:
    normalized = dj_session._normalize_model(
        model if model is not None else dj_session.load_model()
    )
    raw_sessions = [
        item
        for item in (normalized.get("sessions") or [])
        if isinstance(item, dict)
    ]
    sessions: list[dict[str, Any]] = []
    cover_cache: dict[str, str] = {}
    for raw in raw_sessions:
        started_at = int(raw.get("started_at") or 0)
        ended_at = int(raw.get("ended_at") or 0)
        raw_tracks = (
            raw.get("tracks") if isinstance(raw.get("tracks"), list) else []
        )
        tracks = [
            track
            for index, value in enumerate(raw_tracks)
            if (track := _normalize_track(value, index)) is not None
        ]
        if include_covers:
            for track in tracks:
                if not track["cover"]:
                    track["cover"] = _resolve_cover_uri(
                        track["identity"], cover_cache
                    )
        raw_summary = raw.get("summary")
        summary = (
            dict(raw_summary)
            if isinstance(raw_summary, dict)
            else dj_session._session_summary(tracks, started_at, ended_at)
        )
        summary.setdefault("started_at", started_at)
        summary.setdefault("ended_at", ended_at)
        summary.setdefault(
            "duration_seconds", max(0, ended_at - started_at)
        )
        summary.setdefault("played_count", len(tracks))
        summary.setdefault(
            "transition_count", max(0, len(tracks) - 1)
        )
        transitions = _normalize_transitions(
            raw.get("transitions"), tracks
        )
        session_id = str(raw.get("id") or "")
        if not session_id:
            session_id = f"{started_at}-{ended_at}-{len(tracks)}"
        session_meta = dj_session._normalize_session_meta(
            raw, started_at, ended_at
        )
        sessions.append(
            {
                "id": session_id,
                "name": session_meta["name"],
                "date": session_meta["date"],
                "venue": session_meta["venue"],
                "started_at": started_at,
                "ended_at": ended_at,
                "duration_seconds": max(0, ended_at - started_at),
                "played_count": len(tracks),
                "transition_count": len(transitions),
                "summary": summary,
                "tracks": tracks,
                "transitions": transitions,
            }
        )
    sessions.sort(
        key=lambda item: (int(item["started_at"]), str(item["id"])),
        reverse=True,
    )
    totals = {
        "sessions": len(sessions),
        "tracks": sum(int(item["played_count"]) for item in sessions),
        "transitions": sum(int(item["transition_count"]) for item in sessions),
        "learned_sessions": int(normalized.get("session_count") or 0),
        "learned_transitions": int(normalized.get("transition_count") or 0),
    }
    if limit is not None and limit > 0:
        sessions = sessions[: int(limit)]
    return {
        "ok": True,
        "generated_at": int(time.time()),
        "totals": totals,
        "sessions": sessions,
    }


def update_session_meta(
    session_id: str,
    meta: dict[str, Any] | None,
    model_path: Path | None = None,
) -> dict[str, Any]:
    target = model_path or config.DJ_SET_MODEL_FILE
    model = dj_session._normalize_model(dj_session.load_model(target))
    updated = copy.deepcopy(model)
    sessions = updated.get("sessions") or []
    for entry in sessions:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("id") or "") != session_id:
            continue
        applied = dj_session._normalize_session_meta(
            meta,
            int(entry.get("started_at") or 0),
            int(entry.get("ended_at") or 0),
        )
        entry.update(applied)
        updated["revision"] = int(updated.get("revision") or 0) + 1
        updated["updated_at"] = int(time.time())
        dj_session._save_model(target, updated)
        return updated
    raise KeyError(session_id)


def delete_session(
    session_id: str,
    model_path: Path | None = None,
) -> dict[str, Any]:
    target = model_path or config.DJ_SET_MODEL_FILE
    model = dj_session._normalize_model(dj_session.load_model(target))
    existing = [
        entry
        for entry in (model.get("sessions") or [])
        if isinstance(entry, dict)
    ]
    remaining = [
        entry
        for entry in existing
        if str(entry.get("id") or "") != session_id
    ]
    if len(remaining) == len(existing):
        raise KeyError(session_id)
    import profile_transfer

    rebuilt = profile_transfer.rebuild_model_from_sessions(remaining)
    rebuilt["revision"] = int(model.get("revision") or 0) + 1
    rebuilt["updated_at"] = int(time.time())
    dj_session._save_model(target, rebuilt)
    return rebuilt


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>演出历史 · CrateFlow</title>
<style>
:root {
  --bg: #0a0e16;
  --panel: rgba(20, 26, 39, 0.86);
  --line: rgba(255, 255, 255, 0.08);
  --line-strong: rgba(255, 255, 255, 0.14);
  --text: #f2f5fb;
  --text-2: #a2aec2;
  --muted: #6b778c;
  --cyan: #35d6f5;
  --green: #34d399;
  --pink: #ff5fa2;
  --amber: #fbbf24;
  --violet: #a78bfa;
}
* { box-sizing: border-box; }
html, body { height: 100%; margin: 0; }
body {
  background:
    radial-gradient(900px 500px at 88% -10%, rgba(53, 214, 245, 0.14), transparent 60%),
    radial-gradient(700px 420px at 110% 100%, rgba(255, 95, 162, 0.10), transparent 60%),
    var(--bg);
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Helvetica Neue", sans-serif;
  -webkit-font-smoothing: antialiased;
  font-size: 13px;
}
::-webkit-scrollbar { width: 9px; height: 9px; }
::-webkit-scrollbar-thumb { background: rgba(255,255,255,0.14); border-radius: 99px; border: 2px solid transparent; background-clip: padding-box; }
::-webkit-scrollbar-thumb:hover { background: rgba(255,255,255,0.24); border: 2px solid transparent; background-clip: padding-box; }
::-webkit-scrollbar-track { background: transparent; }

.app { display: grid; grid-template-columns: 304px 1fr; height: 100vh; overflow: hidden; }

/* ---------- Sidebar ---------- */
.sidebar {
  display: flex; flex-direction: column;
  background: rgba(13, 18, 28, 0.92);
  border-right: 1px solid var(--line);
  min-height: 0;
}
.brand { display: flex; align-items: center; gap: 12px; padding: 20px 18px 14px; }
.brand-icon {
  width: 38px; height: 38px; border-radius: 11px; flex: none;
  display: grid; place-items: center;
  background: linear-gradient(140deg, rgba(53,214,245,0.95), rgba(255,95,162,0.9));
  box-shadow: 0 10px 24px -10px rgba(53,214,245,0.7);
}
.brand h1 { margin: 0; font-size: 17px; font-weight: 700; letter-spacing: 0.2px; }
.brand p { margin: 3px 0 0; font-size: 11px; color: var(--text-2); }
.session-list { padding: 4px 12px 18px; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; flex: 1; }
.session-card {
  position: relative; padding: 12px 14px 11px; border-radius: 14px; cursor: pointer;
  border: 1px solid var(--line);
  background: linear-gradient(155deg, rgba(255,255,255,0.045), rgba(255,255,255,0.012));
  transition: transform .16s ease, border-color .16s ease, background .16s ease, box-shadow .16s ease;
}
.session-card:hover { transform: translateY(-1px); border-color: rgba(53,214,245,0.35); }
.session-card.active {
  border-color: rgba(53,214,245,0.72);
  background: linear-gradient(155deg, rgba(53,214,245,0.17), rgba(255,95,162,0.07));
  box-shadow: 0 0 0 1px rgba(53,214,245,0.22), 0 14px 30px -18px rgba(53,214,245,0.75);
}
.session-card.active::before {
  content: ""; position: absolute; left: 0; top: 14px; bottom: 14px; width: 3px; border-radius: 0 3px 3px 0;
  background: linear-gradient(180deg, var(--cyan), var(--pink));
}
.session-name { font-size: 15px; font-weight: 700; letter-spacing: 0.2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.session-card-top { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; margin-top: 3px; }
.session-date { font-size: 11.5px; font-weight: 600; color: var(--text-2); letter-spacing: 0.2px; }
.session-weekday { font-size: 11px; color: var(--muted); margin-left: 5px; font-weight: 500; }
.session-year { font-size: 10.5px; color: var(--muted); }
.session-range { margin-top: 3px; font-size: 11px; color: var(--text-2); display: flex; justify-content: space-between; gap: 8px; }
.session-venue { margin-top: 6px; display: flex; align-items: center; gap: 5px; font-size: 11px; font-weight: 600; color: var(--amber); }
.session-venue span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.session-venue svg { flex: none; }
.session-chips { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 9px; }
.chip {
  display: inline-flex; align-items: center; gap: 4px; padding: 2px 8px; border-radius: 99px;
  font-size: 10.5px; font-weight: 600; letter-spacing: 0.2px; white-space: nowrap;
  background: rgba(255,255,255,0.06); color: var(--text-2); border: 1px solid rgba(255,255,255,0.06);
}
.chip.cyan { color: var(--cyan); background: rgba(53,214,245,0.12); border-color: rgba(53,214,245,0.2); }
.chip.green { color: var(--green); background: rgba(52,211,153,0.12); border-color: rgba(52,211,153,0.2); }
.chip.pink { color: var(--pink); background: rgba(255,95,162,0.12); border-color: rgba(255,95,162,0.2); }
.chip.amber { color: var(--amber); background: rgba(251,191,36,0.12); border-color: rgba(251,191,36,0.2); }
.chip.violet { color: var(--violet); background: rgba(167,139,250,0.13); border-color: rgba(167,139,250,0.22); }
.session-spark { margin-top: 9px; height: 30px; }
.session-spark svg { display: block; width: 100%; height: 30px; }

/* ---------- Detail ---------- */
.detail { overflow-y: auto; padding: 26px 30px 44px; min-width: 0; }
.hero { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 18px; }
.hero-date { font-size: 26px; font-weight: 800; letter-spacing: 0.3px; line-height: 1.15; }
.hero-sub { margin-top: 6px; font-size: 12.5px; color: var(--text-2); display: flex; flex-wrap: wrap; gap: 6px 14px; align-items: center; }
.hero-sub .dot { width: 4px; height: 4px; border-radius: 50%; background: var(--muted); display: inline-block; }
.hero-venue { margin-top: 9px; display: inline-flex; align-items: center; gap: 6px; max-width: 100%; padding: 4px 11px; border-radius: 99px; font-size: 12.5px; font-weight: 600; color: var(--amber); background: rgba(251,191,36,0.10); border: 1px solid rgba(251,191,36,0.24); }
.hero-venue span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.hero-venue svg { flex: none; }
.hero-badge {
  display: inline-flex; align-items: center; gap: 6px; padding: 5px 11px; border-radius: 99px; font-size: 11px; font-weight: 700;
  border: 1px solid var(--line-strong); background: var(--panel); color: var(--text-2); white-space: nowrap;
}
.hero-badge .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--green); box-shadow: 0 0 10px var(--green); }
.hero-badge.up .dot { background: var(--green); box-shadow: 0 0 10px var(--green); }
.hero-badge.down .dot { background: var(--amber); box-shadow: 0 0 10px var(--amber); }
.hero-badge.flat .dot { background: var(--cyan); box-shadow: 0 0 10px var(--cyan); }
.hero-actions { display: flex; align-items: center; gap: 8px; flex: none; }
.hero-btn {
  display: inline-flex; align-items: center; gap: 5px; height: 28px; padding: 0 10px; border-radius: 9px;
  border: 1px solid var(--line-strong); background: rgba(255,255,255,0.04); color: var(--text-2);
  font: inherit; font-size: 11.5px; font-weight: 600; cursor: pointer;
  transition: border-color .15s ease, color .15s ease, background .15s ease;
}
.hero-btn:hover { color: var(--text); border-color: rgba(53,214,245,0.5); background: rgba(53,214,245,0.1); }
.hero-btn.danger:hover { color: #ff7b8a; border-color: rgba(255,95,122,0.55); background: rgba(255,95,122,0.12); }
.hero-btn svg { flex: none; }

.stat-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(124px, 1fr)); gap: 10px; margin-bottom: 14px; }
.stat-card {
  padding: 12px 14px 11px; border-radius: 14px; border: 1px solid var(--line);
  background: linear-gradient(160deg, rgba(255,255,255,0.045), rgba(255,255,255,0.012));
}
.stat-label { font-size: 10.5px; color: var(--muted); letter-spacing: 0.6px; font-weight: 600; }
.stat-value { margin-top: 4px; font-size: 20px; font-weight: 800; letter-spacing: 0.2px; font-variant-numeric: tabular-nums; }
.stat-hint { margin-top: 2px; font-size: 10.5px; color: var(--text-2); }

.chart-card {
  border-radius: 16px; border: 1px solid var(--line); padding: 14px 16px 10px; margin-bottom: 16px;
  background: linear-gradient(165deg, rgba(255,255,255,0.04), rgba(255,255,255,0.012));
}
.chart-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 4px; }
.chart-title { font-size: 12px; font-weight: 700; color: var(--text-2); letter-spacing: 0.4px; }
.legend { display: flex; gap: 14px; font-size: 10.5px; color: var(--text-2); }
.legend span { display: inline-flex; align-items: center; gap: 5px; }
.legend i { display: inline-block; width: 14px; height: 3px; border-radius: 2px; }
.legend .en i { background: var(--cyan); }
.legend .bp i { background: var(--pink); }
.chart-card svg { display: block; width: 100%; height: 158px; }
.chart-empty { height: 120px; display: grid; place-items: center; color: var(--muted); font-size: 12px; }

.section-title { font-size: 12px; font-weight: 700; color: var(--text-2); letter-spacing: 0.6px; margin: 18px 0 10px 2px; }
.timeline { display: flex; flex-direction: column; }

.track-row {
  display: grid; grid-template-columns: 50px 1fr auto; gap: 13px; align-items: center;
  padding: 10px 14px 10px 12px; border-radius: 14px; border: 1px solid var(--line);
  background: linear-gradient(160deg, rgba(255,255,255,0.04), rgba(255,255,255,0.012));
}
.track-cover {
  position: relative; width: 50px; height: 50px; border-radius: 12px; overflow: hidden; flex: none;
  background: linear-gradient(150deg, rgba(53,214,245,0.22), rgba(167,139,250,0.16) 55%, rgba(255,95,162,0.2));
  border: 1px solid var(--line-strong);
  box-shadow: 0 10px 22px -14px rgba(0,0,0,0.9);
}
.track-cover img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; display: block; background: #10162a; }
.track-cover-fallback { position: absolute; inset: 0; display: grid; place-items: center; color: rgba(242,245,251,0.6); }
.track-index {
  position: absolute; left: 3px; top: 3px; z-index: 2;
  width: 22px; height: 22px; border-radius: 50%; display: grid; place-items: center;
  font-size: 10px; font-weight: 800; color: var(--cyan); font-variant-numeric: tabular-nums;
  background: rgba(8, 12, 20, 0.82); border: 1px solid rgba(53,214,245,0.3);
  -webkit-backdrop-filter: blur(4px); backdrop-filter: blur(4px);
}
.track-main { min-width: 0; }
.track-title { font-size: 14.5px; font-weight: 700; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.track-artist { margin-top: 2px; font-size: 12px; color: var(--text-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.track-meta { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; justify-content: flex-end; max-width: 300px; }
.bpm-badge {
  font-variant-numeric: tabular-nums; font-weight: 800; font-size: 12px; padding: 3px 9px; border-radius: 8px;
  color: var(--pink); background: rgba(255,95,162,0.12); border: 1px solid rgba(255,95,162,0.2);
}
.bpm-badge small { font-weight: 600; font-size: 9.5px; opacity: 0.8; margin-left: 2px; }
.energy-pill { display: inline-flex; align-items: center; gap: 6px; padding: 3px 9px 3px 7px; border-radius: 8px; border: 1px solid var(--line); background: rgba(255,255,255,0.035); font-size: 11px; font-weight: 700; font-variant-numeric: tabular-nums; }
.energy-bar { width: 34px; height: 5px; border-radius: 99px; background: rgba(255,255,255,0.1); overflow: hidden; }
.energy-bar span { display: block; height: 100%; border-radius: 99px; background: linear-gradient(90deg, var(--cyan), var(--violet), var(--pink)); }
.track-time { font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; min-width: 38px; text-align: right; }

.mix {
  position: relative; display: flex; align-items: center; gap: 7px; flex-wrap: wrap;
  margin: 0 0 0 36px; padding: 7px 0 7px 26px; min-height: 36px;
}
.mix::before { content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 2px; background: linear-gradient(180deg, rgba(53,214,245,0.45), rgba(255,95,162,0.35)); }
.mix::after { content: ""; position: absolute; left: -4px; top: 50%; width: 10px; height: 10px; margin-top: -5px; border-radius: 50%; background: #141a27; border: 2px solid rgba(53,214,245,0.6); }
.mix-tag { font-size: 10.5px; font-weight: 800; color: var(--cyan); letter-spacing: 0.5px; margin-right: 2px; }
.mix-arrow { font-size: 12px; font-weight: 800; }

.empty { height: 100%; display: grid; place-items: center; text-align: center; padding: 40px; }
.empty-icon { width: 78px; height: 78px; margin: 0 auto 18px; border-radius: 24px; display: grid; place-items: center; background: linear-gradient(145deg, rgba(53,214,245,0.16), rgba(255,95,162,0.1)); border: 1px solid var(--line-strong); }
.empty h2 { margin: 0 0 8px; font-size: 19px; font-weight: 800; }
.empty p { margin: 0; color: var(--text-2); font-size: 12.5px; line-height: 1.7; }

@media (max-width: 820px) {
  .app { grid-template-columns: 240px 1fr; }
  .detail { padding: 20px 18px 32px; }
  .track-meta { max-width: 200px; }
}
</style>
</head>
<body>
<div class="app">
  <aside class="sidebar">
    <div class="brand">
      <div class="brand-icon">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#0b1018" stroke-width="2.4" stroke-linecap="round">
          <path d="M4 14v-4M8 18V6M12 15V9M16 19V5M20 14v-4"/>
        </svg>
      </div>
      <div>
        <h1>演出历史</h1>
        <p id="totals">—</p>
      </div>
    </div>
    <div class="session-list" id="sessionList"></div>
  </aside>
  <main class="detail" id="detail"></main>
</div>
<script type="application/json" id="payload">__PAYLOAD__</script>
<script>
(function () {
  var DATA = JSON.parse(document.getElementById("payload").textContent);
  var sessions = DATA.sessions || [];
  var selected = 0;
  try {
    var hashId = decodeURIComponent(String(window.location.hash || "").replace(/^#/, ""));
    for (var hashIndex = 0; hashIndex < sessions.length; hashIndex++) {
      if (String(sessions[hashIndex].id || "") === hashId) { selected = hashIndex; break; }
    }
  } catch (error) {
    selected = 0;
  }
  var WEEKDAYS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];

  function pad(value) { return (value < 10 ? "0" : "") + value; }
  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  function toDate(timestamp) { return new Date(Number(timestamp || 0) * 1000); }
  function sessionDate(session) {
    var match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String((session && session.date) || ""));
    if (match) {
      var parsed = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
      if (!isNaN(parsed.getTime())) { return parsed; }
    }
    return toDate(session && session.started_at);
  }
  function fmtTime(timestamp) { var d = toDate(timestamp); return pad(d.getHours()) + ":" + pad(d.getMinutes()); }
  function fmtDate(day) { return (day.getMonth() + 1) + "月" + day.getDate() + "日"; }
  function fmtWeekday(day) { return WEEKDAYS[day.getDay()]; }
  function fmtYear(day) { return day.getFullYear() + "年"; }
  function fmtFullDate(day) {
    return day.getFullYear() + "年" + (day.getMonth() + 1) + "月" + day.getDate() + "日 " + WEEKDAYS[day.getDay()];
  }
  var PIN_ICON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 21s-6-5.3-6-10a6 6 0 1 1 12 0c0 4.7-6 10-6 10z"/><circle cx="12" cy="11" r="2.2"/></svg>';
  function fmtDuration(seconds) {
    seconds = Math.max(0, Math.round(Number(seconds || 0)));
    var h = Math.floor(seconds / 3600);
    var m = Math.floor((seconds % 3600) / 60);
    var s = seconds % 60;
    if (h > 0) { return h + " 小时 " + m + " 分"; }
    if (m > 0) { return m + " 分 " + (s > 0 ? s + " 秒" : ""); }
    return s + " 秒";
  }
  function hasEnergyData(summary) {
    return Number(summary.energy_start || 0) > 0 || Number(summary.energy_end || 0) > 0 || Number(summary.energy_max || 0) > 0;
  }
  function trendInfo(delta) {
    if (delta > 0.02) { return { cls: "up", text: "能量上升", arrow: "▲" }; }
    if (delta < -0.02) { return { cls: "down", text: "能量下降", arrow: "▼" }; }
    return { cls: "flat", text: "能量维持", arrow: "◆" };
  }
  function cleanStyles(list) {
    return (Array.isArray(list) ? list : []).map(function (item) { return String(item || "").trim(); }).filter(function (item) {
      return item && item.toLowerCase() !== "unknown";
    });
  }
  function isKnownStyle(track) {
    var display = String(track.style_display || "").trim();
    var style = String(track.style || "").trim();
    if (!display || display.toLowerCase() === "unknown") { return false; }
    return !(style && style.toLowerCase() === "unknown" && display.toLowerCase() === "unknown");
  }
  function energyColor(value) {
    var v = Math.max(0, Math.min(1, Number(value || 0)));
    if (v < 0.35) { return "#35d6f5"; }
    if (v < 0.65) { return "#a78bfa"; }
    return "#ff5fa2";
  }
  function sparkline(tracks, id) {
    if (!tracks || !tracks.length) { return ""; }
    var w = 240, h = 30, padX = 2, padY = 3;
    var points = tracks.map(function (track, index) {
      var x = tracks.length === 1 ? w / 2 : padX + (w - padX * 2) * index / (tracks.length - 1);
      var y = padY + (1 - Math.max(0, Math.min(1, Number(track.energy || 0)))) * (h - padY * 2);
      return [x, y];
    });
    var line = points.map(function (p) { return p[0].toFixed(1) + "," + p[1].toFixed(1); }).join(" ");
    var area = "M" + points[0][0].toFixed(1) + "," + h + " " + points.map(function (p) { return "L" + p[0].toFixed(1) + "," + p[1].toFixed(1); }).join(" ") + " L" + points[points.length - 1][0].toFixed(1) + "," + h + " Z";
    return '<svg viewBox="0 0 ' + w + " " + h + '" preserveAspectRatio="none">' +
      '<defs><linearGradient id="' + id + '" x1="0" y1="0" x2="0" y2="1">' +
      '<stop offset="0%" stop-color="rgba(53,214,245,0.42)"/><stop offset="100%" stop-color="rgba(53,214,245,0)"/>' +
      '</linearGradient></defs>' +
      '<path d="' + area + '" fill="url(#' + id + ')"/>' +
      '<polyline points="' + line + '" fill="none" stroke="#35d6f5" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>' +
      '</svg>';
  }

  function renderTotals() {
    var t = DATA.totals || {};
    var parts = [];
    parts.push((t.sessions || 0) + " 场演出");
    parts.push((t.tracks || 0) + " 首歌");
    parts.push((t.transitions || 0) + " 次接歌");
    document.getElementById("totals").textContent = parts.join(" · ");
  }

  function renderSidebar() {
    var container = document.getElementById("sessionList");
    if (!sessions.length) { container.innerHTML = ""; return; }
    container.innerHTML = sessions.map(function (session, index) {
      var summary = session.summary || {};
      var day = sessionDate(session);
      var venue = String(session.venue || "").trim();
      var delta = Number(summary.energy_delta || 0);
      var trend = trendInfo(delta);
      var energyKnown = hasEnergyData(summary);
      var chips = [];
      chips.push('<span class="chip cyan">' + esc(session.played_count) + " 首</span>");
      chips.push('<span class="chip">' + esc(session.transition_count) + " 次接歌</span>");
      if (Number(summary.bpm_start || 0) > 0 || Number(summary.bpm_end || 0) > 0) {
        chips.push('<span class="chip pink">' + Math.round(Number(summary.bpm_start || 0)) + "→" + Math.round(Number(summary.bpm_end || 0)) + " BPM</span>");
      }
      if (energyKnown) {
        chips.push('<span class="chip ' + (trend.cls === "up" ? "green" : (trend.cls === "down" ? "amber" : "violet")) + '">' + trend.arrow + " " + trend.text + "</span>");
      } else {
        chips.push('<span class="chip">未记录能量</span>');
      }
      return '<div class="session-card' + (index === selected ? " active" : "") + '" data-index="' + index + '">' +
        '<div class="session-name">' + esc(session.name || fmtDate(day)) + "</div>" +
        '<div class="session-card-top"><div><span class="session-date">' + esc(fmtDate(day)) + '</span>' +
        '<span class="session-weekday">' + esc(fmtWeekday(day)) + '</span></div>' +
        '<span class="session-year">' + esc(fmtYear(day)) + "</span></div>" +
        '<div class="session-range"><span>' + esc(fmtTime(session.started_at)) + " – " + esc(fmtTime(session.ended_at)) + "</span><span>" + esc(fmtDuration(session.duration_seconds)) + "</span></div>" +
        (venue ? '<div class="session-venue">' + PIN_ICON + "<span>" + esc(venue) + "</span></div>" : "") +
        '<div class="session-chips">' + chips.join("") + "</div>" +
        '<div class="session-spark">' + sparkline(session.tracks, "spark" + index) + "</div>" +
        "</div>";
    }).join("");
    Array.prototype.forEach.call(container.querySelectorAll(".session-card"), function (card) {
      card.addEventListener("click", function () {
        selected = Number(card.getAttribute("data-index")) || 0;
        renderSidebar();
        renderDetail();
      });
    });
  }

  function buildChart(session) {
    var tracks = session.tracks || [];
    var energyHasData = tracks.some(function (track) { return Number(track.energy || 0) > 0; });
    var bpmHasData = tracks.some(function (track) { return Number(track.bpm || 0) > 0; });
    var head = '<div class="chart-head"><div class="chart-title">能量与 BPM 走势</div>' +
      '<div class="legend"><span class="en"><i></i>能量（0–100）</span><span class="bp"><i></i>BPM</span></div></div>';
    if ((!energyHasData && !bpmHasData) || !tracks.length) {
      return '<div class="chart-card">' + head + '<div class="chart-empty">该场次没有保存能量与 BPM 数据</div></div>';
    }
    var w = 720, h = 158, top = 14, bottom = 14, left = 14, right = 14;
    var plotH = h - top - bottom, plotW = w - left - right;
    var grid = [0, 0.5, 1].map(function (ratio) {
      var y = top + plotH * ratio;
      return '<line x1="' + left + '" y1="' + y + '" x2="' + (w - right) + '" y2="' + y + '" stroke="rgba(255,255,255,0.07)" stroke-width="1"/>';
    }).join("");
    function xAt(index) { return tracks.length <= 1 ? w / 2 : left + plotW * index / (tracks.length - 1); }
    var energyMarkup = "";
    if (energyHasData) {
      var energyPoints = tracks.map(function (track, index) {
        return [xAt(index), top + (1 - Math.max(0, Math.min(1, Number(track.energy || 0)))) * plotH];
      });
      var energyLine = energyPoints.map(function (p) { return p[0].toFixed(1) + "," + p[1].toFixed(1); }).join(" ");
      var energyArea = "M" + energyPoints[0][0].toFixed(1) + "," + (top + plotH) + " " +
        energyPoints.map(function (p) { return "L" + p[0].toFixed(1) + "," + p[1].toFixed(1); }).join(" ") +
        " L" + energyPoints[energyPoints.length - 1][0].toFixed(1) + "," + (top + plotH) + " Z";
      energyMarkup = '<path d="' + energyArea + '" fill="url(#energyFill)"/>' +
        '<polyline points="' + energyLine + '" fill="none" stroke="#35d6f5" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>' +
        energyPoints.map(function (p) {
          return '<circle cx="' + p[0].toFixed(1) + '" cy="' + p[1].toFixed(1) + '" r="3" fill="#0f141f" stroke="#35d6f5" stroke-width="2"/>';
        }).join("");
    }
    var bpmMarkup = "";
    if (bpmHasData) {
      var bpms = tracks.map(function (t) { return Number(t.bpm || 0); }).filter(function (v) { return v > 0; });
      var minBpm = Math.min.apply(null, bpms);
      var maxBpm = Math.max.apply(null, bpms);
      var span = maxBpm - minBpm;
      var bpmPoints = [];
      tracks.forEach(function (track, index) {
        var bpm = Number(track.bpm || 0);
        if (bpm <= 0) { return; }
        var ratio = span < 0.001 ? 0.5 : (bpm - minBpm) / span;
        bpmPoints.push([xAt(index), top + (1 - ratio) * plotH]);
      });
      if (bpmPoints.length) {
        var bpmLine = bpmPoints.map(function (p) { return p[0].toFixed(1) + "," + p[1].toFixed(1); }).join(" ");
        bpmMarkup = '<polyline points="' + bpmLine + '" fill="none" stroke="#ff5fa2" stroke-width="2" stroke-dasharray="5 4" stroke-linecap="round" stroke-linejoin="round"/>' +
          bpmPoints.map(function (p) { return '<circle cx="' + p[0].toFixed(1) + '" cy="' + p[1].toFixed(1) + '" r="2.6" fill="#ff5fa2"/>'; }).join("");
      }
    }
    return '<div class="chart-card">' + head +
      '<svg viewBox="0 0 ' + w + " " + h + '" preserveAspectRatio="none">' +
      '<defs><linearGradient id="energyFill" x1="0" y1="0" x2="0" y2="1">' +
      '<stop offset="0%" stop-color="rgba(53,214,245,0.30)"/><stop offset="100%" stop-color="rgba(53,214,245,0)"/>' +
      "</linearGradient></defs>" + grid + energyMarkup + bpmMarkup +
      "</svg></div>";
  }

  function mixMarkup(transition) {
    var chips = [];
    var fromBpm = Number(transition.from_bpm || 0), toBpm = Number(transition.to_bpm || 0);
    var bpmDelta = Number(transition.bpm_delta || 0);
    if (fromBpm > 0 || toBpm > 0) {
      var bpmArrow = bpmDelta > 0.05 ? "↑" : (bpmDelta < -0.05 ? "↓" : "→");
      var bpmClass = Math.abs(bpmDelta) <= 5 ? "green" : (Math.abs(bpmDelta) <= 10 ? "amber" : "pink");
      chips.push('<span class="chip ' + bpmClass + '">' + bpmArrow + " BPM " + Math.round(fromBpm) + " → " + Math.round(toBpm) + "（" + (bpmDelta > 0 ? "+" : "") + bpmDelta.toFixed(1) + "）</span>");
    }
    var fromEnergy = Number(transition.from_energy || 0), toEnergy = Number(transition.to_energy || 0);
    if (fromEnergy > 0 || toEnergy > 0) {
      var energyDelta = Math.round(Number(transition.energy_delta || 0) * 100);
      var energyClass = energyDelta > 0 ? "green" : (energyDelta < 0 ? "amber" : "");
      chips.push('<span class="chip ' + energyClass + '">能量 ' + (energyDelta > 0 ? "+" : "") + energyDelta + "</span>");
    }
    var fromStyle = String(transition.from_style_display || "").trim();
    var toStyle = String(transition.to_style_display || "").trim();
    var fromKnown = fromStyle && fromStyle.toLowerCase() !== "unknown" && String(transition.from_style || "").toLowerCase() !== "unknown";
    var toKnown = toStyle && toStyle.toLowerCase() !== "unknown" && String(transition.to_style || "").toLowerCase() !== "unknown";
    if (fromKnown || toKnown) {
      if (fromKnown && toKnown && fromStyle.toLowerCase() === toStyle.toLowerCase()) {
        chips.push('<span class="chip violet">风格一致 · ' + esc(fromStyle) + "</span>");
      } else if (fromKnown && toKnown) {
        chips.push('<span class="chip pink">' + esc(fromStyle) + " → " + esc(toStyle) + "</span>");
      } else {
        chips.push('<span class="chip violet">' + esc(fromKnown ? fromStyle : toStyle) + "</span>");
      }
    }
    if (transition.same_artist) {
      chips.push('<span class="chip cyan">同艺人</span>');
    }
    if (!chips.length) {
      chips.push('<span class="chip">已播放</span>');
    }
    return '<div class="mix"><span class="mix-tag">接歌</span>' + chips.join("") + "</div>";
  }

  function trackCoverMarkup(track, index, energyValue) {
    var color = energyColor(energyValue);
    var image = track.cover
      ? '<img src="' + esc(track.cover) + '" alt="" loading="lazy" decoding="async" onerror="this.remove()">'
      : "";
    var fallback = '<div class="track-cover-fallback"><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg></div>';
    return '<div class="track-cover">' + fallback + image +
      '<span class="track-index" style="color:' + color + ';border-color:' + color + '44">' + esc(index + 1) + "</span></div>";
  }

  function postSessionAction(action, session) {
    var handlers = window.webkit && window.webkit.messageHandlers;
    var handler = handlers && handlers.sessionAction;
    if (!handler) { return; }
    handler.postMessage({
      action: action,
      id: String(session.id || ""),
      name: String(session.name || ""),
      date: String(session.date || ""),
      venue: String(session.venue || "")
    });
  }

  var EDIT_ICON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>';
  var DELETE_ICON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6M14 11v6"/></svg>';

  function renderDetail() {
    var container = document.getElementById("detail");
    if (!sessions.length) {
      container.innerHTML = '<div class="empty"><div><div class="empty-icon"><svg width="34" height="34" viewBox="0 0 24 24" fill="none" stroke="#35d6f5" stroke-width="1.8" stroke-linecap="round"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg></div>' +
        '<h2>还没有演出记录</h2><p>点击面板里的「开始演出」开始记录。<br>演出结束后，这里会保存每一首歌和每一次接歌。</p></div></div>';
      return;
    }
    var session = sessions[selected] || sessions[0];
    var summary = session.summary || {};
    var day = sessionDate(session);
    var sessionName = String(session.name || "").trim() || fmtDate(day);
    var venue = String(session.venue || "").trim();
    var tracks = session.tracks || [];
    var transitions = session.transitions || [];
    var trend = trendInfo(Number(summary.energy_delta || 0));
    var energyKnown = hasEnergyData(summary);
    var minBpm = Number(summary.bpm_min || 0), maxBpm = Number(summary.bpm_max || 0);
    var bpmKnown = minBpm > 0 || maxBpm > 0;
    var bpmLow = bpmKnown ? Math.round(Math.min(minBpm || maxBpm, maxBpm || minBpm)) : 0;
    var bpmHigh = bpmKnown ? Math.round(Math.max(minBpm, maxBpm)) : 0;
    var bpmRange = bpmKnown ? (bpmLow + "–" + bpmHigh) : "—";
    var styles = cleanStyles(summary.styles).slice(0, 3).join(" / ");
    var html = "";
    html += '<div class="hero"><div><div class="hero-date">' + esc(sessionName) + "</div>" +
      '<div class="hero-sub"><span>' + esc(fmtFullDate(day)) + "</span>" +
      '<span class="dot"></span><span>' + esc(fmtTime(session.started_at)) + " – " + esc(fmtTime(session.ended_at)) + "</span>" +
      '<span class="dot"></span><span>' + esc(fmtDuration(session.duration_seconds)) + "</span>" +
      '<span class="dot"></span><span>' + esc(session.played_count) + " 首曲目</span></div>" +
      (venue ? '<div class="hero-venue">' + PIN_ICON + "<span>" + esc(venue) + "</span></div>" : "") +
      "</div>" +
      '<div class="hero-actions">' +
      (energyKnown
        ? '<div class="hero-badge ' + trend.cls + '"><span class="dot"></span>' + esc(trend.text) + "</div>"
        : '<div class="hero-badge flat" style="color:var(--muted)"><span class="dot" style="background:var(--muted);box-shadow:none"></span>未记录能量</div>') +
      '<button type="button" class="hero-btn" data-action="edit" title="编辑演出名称、日期和地点">' + EDIT_ICON + "编辑</button>" +
      '<button type="button" class="hero-btn danger" data-action="delete" title="删除这场演出">' + DELETE_ICON + "删除</button>" +
      "</div></div>";
    html += '<div class="stat-grid">' +
      '<div class="stat-card"><div class="stat-label">曲目</div><div class="stat-value">' + esc(session.played_count) + '</div><div class="stat-hint">首歌曲</div></div>' +
      '<div class="stat-card"><div class="stat-label">接歌</div><div class="stat-value">' + esc(session.transition_count) + '</div><div class="stat-hint">次衔接</div></div>' +
      '<div class="stat-card"><div class="stat-label">时长</div><div class="stat-value" style="font-size:15.5px;white-space:nowrap">' + esc(fmtDuration(session.duration_seconds)) + '</div><div class="stat-hint">' + esc(fmtTime(session.started_at)) + " – " + esc(fmtTime(session.ended_at)) + "</div></div>" +
      '<div class="stat-card"><div class="stat-label">BPM 区间</div><div class="stat-value" style="font-size:17px">' + esc(bpmRange) + '</div><div class="stat-hint">' + (bpmKnown ? "首尾 " + Math.round(Number(summary.bpm_start || 0)) + " → " + Math.round(Number(summary.bpm_end || 0)) : "未记录") + "</div></div>" +
      '<div class="stat-card"><div class="stat-label">能量</div>' +
      (energyKnown
        ? '<div class="stat-value">' + Math.round(Number(summary.energy_start || 0) * 100) + " → " + Math.round(Number(summary.energy_end || 0) * 100) + '</div><div class="stat-hint">' + (Number(summary.energy_delta || 0) > 0 ? "+" : "") + Math.round(Number(summary.energy_delta || 0) * 100) + " 变化</div>"
        : '<div class="stat-value" style="color:var(--muted)">—</div><div class="stat-hint">未记录</div>') +
      "</div></div>";
    html += buildChart(session);
    if (styles) {
      html += '<div style="margin:-4px 0 14px 2px;display:flex;gap:6px;flex-wrap:wrap"><span class="chip violet">风格 · ' + esc(styles) + "</span></div>";
    }
    html += '<div class="section-title">曲目与接歌顺序</div><div class="timeline">';
    tracks.forEach(function (track, index) {
      var energyValue = Math.max(0, Math.min(1, Number(track.energy || 0)));
      var meta = [];
      if (Number(track.bpm || 0) > 0) {
        meta.push('<span class="bpm-badge">' + Math.round(Number(track.bpm)) + "<small>BPM</small></span>");
      }
      if (energyValue > 0) {
        meta.push('<span class="energy-pill"><span class="energy-bar"><span style="width:' + Math.round(energyValue * 100) + "%;background:linear-gradient(90deg,#35d6f5," + energyColor(energyValue) + ')"></span></span>' + Math.round(energyValue * 100) + "</span>");
      }
      if (isKnownStyle(track)) {
        meta.push('<span class="chip violet">' + esc(track.style_display) + "</span>");
      }
      if (Number(track.played_at || 0) > 0) {
        meta.push('<span class="track-time">' + esc(fmtTime(track.played_at)) + "</span>");
      }
      html += '<div class="track-row">' +
        trackCoverMarkup(track, index, energyValue) +
        '<div class="track-main"><div class="track-title">' + esc(track.title) + '</div><div class="track-artist">' + esc(track.artist || "未知歌手") + "</div></div>" +
        '<div class="track-meta">' + meta.join("") + "</div></div>";
      if (index < transitions.length) {
        html += mixMarkup(transitions[index]);
      }
    });
    html += "</div>";
    container.innerHTML = html;
    Array.prototype.forEach.call(container.querySelectorAll(".hero-btn"), function (button) {
      button.addEventListener("click", function () {
        postSessionAction(button.getAttribute("data-action"), session);
      });
    });
  }

  window.selectSessionById = function (sessionId) {
    for (var i = 0; i < sessions.length; i++) {
      if (String(sessions[i].id || "") === String(sessionId == null ? "" : sessionId)) {
        selected = i;
        renderSidebar();
        renderDetail();
        var detail = document.getElementById("detail");
        if (detail) { detail.scrollTop = 0; }
        return true;
      }
    }
    return false;
  };

  renderTotals();
  renderSidebar();
  renderDetail();
})();
</script>
</body>
</html>
"""


def render_session_history_html(history: dict[str, Any]) -> str:
    payload = json.dumps(history, ensure_ascii=False).replace("</", "<\\/")
    return HTML_TEMPLATE.replace("__PAYLOAD__", payload)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build the CrateFlow performance history view."
    )
    parser.add_argument("--html-out", type=Path)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--update", metavar="SESSION_ID")
    parser.add_argument("--delete", metavar="SESSION_ID")
    parser.add_argument("--name", default="")
    parser.add_argument("--date", default="")
    parser.add_argument("--venue", default="")
    args = parser.parse_args()
    try:
        added: dict[str, Any] = {}
        updated_model: dict[str, Any] | None = None
        if args.update:
            updated_model = update_session_meta(
                args.update,
                {
                    "name": args.name,
                    "date": args.date,
                    "venue": args.venue,
                },
            )
            added = {"action": "updated", "session_id": args.update}
        elif args.delete:
            updated_model = delete_session(args.delete)
            added = {"action": "deleted", "session_id": args.delete}
        history = (
            build_history(updated_model, limit=args.limit)
            if updated_model is not None
            else build_history(limit=args.limit)
        )
        if args.html_out:
            html_text = render_session_history_html(history)
            _write_text_atomic(args.html_out.expanduser(), html_text)
            result = {
                "ok": True,
                "path": str(args.html_out.expanduser()),
                "sessions": len(history["sessions"]),
                "totals": history["totals"],
                **added,
            }
        else:
            result = history
    except KeyError:
        print(
            json.dumps(
                {"ok": False, "error": "找不到这场演出记录，可能已被删除"},
                ensure_ascii=False,
            )
        )
        return 1
    except Exception as exc:
        print(
            json.dumps(
                {"ok": False, "error": f"无法读取演出历史：{exc}"},
                ensure_ascii=False,
            )
        )
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
