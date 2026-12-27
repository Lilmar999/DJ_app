from __future__ import annotations

import argparse
import json
import os
import statistics
import time
from pathlib import Path
from typing import Any

import config


STATE_VERSION = 1
ACTIVATION_COUNT = 50
BAND_TARGETS = {
    "1": 0.20,
    "2": 0.40,
    "3": 0.60,
    "4": 0.80,
    "5": 0.95,
}
BAND_ORDER = ("1", "2", "3", "4", "5")
LEGACY_BAND_MAP = {
    "low": "2",
    "mid": "3",
    "high": "5",
}


def _resolve_path(path: Path | str | None = None) -> Path:
    return Path(path) if path is not None else config.ENERGY_CALIBRATION_FILE


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _normalize_band(value: Any, target_energy: float = 0.60) -> str:
    band = str(value or "").strip().lower()
    if band in LEGACY_BAND_MAP:
        return LEGACY_BAND_MAP[band]
    if band in BAND_TARGETS:
        return band
    try:
        numeric = float(band)
    except ValueError:
        numeric = None
    if (
        numeric is not None
        and 1.0 <= numeric <= 5.0
        and abs(numeric - round(numeric)) < 1e-6
    ):
        return str(int(round(numeric)))
    target = _clamp(target_energy)
    if target < 0.30:
        return "1"
    if target < 0.50:
        return "2"
    if target < 0.70:
        return "3"
    if target < 0.88:
        return "4"
    return "5"


def _empty_payload() -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "revision": 0,
        "updated_at": 0.0,
        "anchors": {},
    }


def _load(path: Path | str | None = None) -> dict[str, Any]:
    target = _resolve_path(path)
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty_payload()
    if not isinstance(payload, dict):
        return _empty_payload()
    result = _empty_payload()
    result.update(payload)
    anchors = result.get("anchors")
    if not isinstance(anchors, dict):
        anchors = {}
    cleaned: dict[str, dict[str, Any]] = {}
    for raw_key, item in anchors.items():
        if not isinstance(item, dict):
            continue
        try:
            raw_energy = _clamp(float(item.get("raw_energy")))
            target_energy = _clamp(float(item.get("target_energy")))
        except (TypeError, ValueError):
            continue
        cleaned[str(raw_key)] = {
            "path": str(item.get("path") or raw_key),
            "title": str(item.get("title") or ""),
            "artist": str(item.get("artist") or ""),
            "raw_energy": raw_energy,
            "target_energy": target_energy,
            "band": _normalize_band(
                item.get("band"),
                target_energy,
            ),
            "model_backend": str(item.get("model_backend") or ""),
            "updated_at": float(item.get("updated_at") or 0.0),
        }
    result["anchors"] = cleaned
    return result


def _save(payload: dict[str, Any], path: Path | str | None = None) -> None:
    target = _resolve_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + f".{os.getpid()}.tmp")
    with temp.open("w", encoding="utf-8") as dst:
        json.dump(payload, dst, ensure_ascii=False, indent=2)
    temp.replace(target)


def signature(path: Path | str | None = None) -> str:
    target = _resolve_path(path)
    try:
        stat = target.stat()
    except OSError:
        return "0"
    payload = _load(target)
    return ":".join(
        (
            str(int(payload.get("revision") or 0)),
            str(stat.st_size),
            str(stat.st_mtime_ns),
        )
    )


def anchors(path: Path | str | None = None) -> list[dict[str, Any]]:
    payload = _load(path)
    items = list((payload.get("anchors") or {}).values())
    items.sort(key=lambda item: float(item.get("raw_energy") or 0.0))
    return items


def band_counts(
    items: list[dict[str, Any]] | None = None,
    *,
    path: Path | str | None = None,
) -> dict[str, int]:
    source = items if items is not None else anchors(path)
    counts = {band: 0 for band in BAND_ORDER}
    for item in source:
        band = _normalize_band(
            item.get("band"),
            float(item.get("target_energy") or 0.60),
        )
        counts[band] = counts.get(band, 0) + 1
    return counts


def activation_state(
    items: list[dict[str, Any]] | None = None,
    *,
    path: Path | str | None = None,
) -> dict[str, Any]:
    source = items if items is not None else anchors(path)
    counts = band_counts(source)
    total = len(source)
    missing_bands = [band for band in BAND_ORDER if counts[band] <= 0]
    remaining = max(0, ACTIVATION_COUNT - total)
    active = total >= ACTIVATION_COUNT and not missing_bands
    if active:
        reason = "active"
    elif total < ACTIVATION_COUNT:
        reason = "not_enough_anchors"
    else:
        reason = "missing_band"
    return {
        "active": active,
        "anchor_count": total,
        "required": ACTIVATION_COUNT,
        "remaining": remaining,
        "counts": counts,
        "missing_bands": missing_bands,
        "reason": reason,
    }


def _band_interpolation_points(
    items: list[dict[str, Any]],
) -> list[tuple[float, float]]:
    raw_by_band: dict[str, list[float]] = {
        band: [] for band in BAND_ORDER
    }
    for item in items:
        band = _normalize_band(
            item.get("band"),
            float(item.get("target_energy") or 0.60),
        )
        raw_by_band[band].append(float(item["raw_energy"]))
    points: list[tuple[float, float]] = []
    for band in BAND_ORDER:
        values = raw_by_band[band]
        if not values:
            continue
        points.append(
            (
                float(statistics.median(values)),
                float(BAND_TARGETS[band]),
            )
        )
    points.sort(key=lambda item: item[0])
    return points


def _interpolate(raw: float, points: list[tuple[float, float]]) -> float:
    points = sorted(points)
    if not points:
        return raw
    if len(points) == 1:
        x0, y0 = points[0]
        return _clamp(raw + 0.5 * (y0 - x0))
    if raw <= points[0][0]:
        (x0, y0), (x1, y1) = points[0], points[1]
        slope = (y1 - y0) / (x1 - x0) if x1 > x0 else 0.0
        return _clamp(y0 + slope * (raw - x0))
    if raw >= points[-1][0]:
        (x0, y0), (x1, y1) = points[-2], points[-1]
        slope = (y1 - y0) / (x1 - x0) if x1 > x0 else 0.0
        return _clamp(y1 + slope * (raw - x1))
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 <= raw <= x1:
            if x1 <= x0:
                return _clamp(y1)
            ratio = (raw - x0) / (x1 - x0)
            return _clamp(y0 + (y1 - y0) * ratio)
    return raw


def apply(raw_energy: float, path: Path | str | None = None) -> tuple[float, dict[str, Any]]:
    raw = _clamp(raw_energy)
    items = anchors(path)
    state = activation_state(items)
    if not state["active"]:
        return raw, {
            "applied": False,
            **state,
            "signature": signature(path),
        }
    points = _band_interpolation_points(items)
    calibrated = _interpolate(raw, points)
    return calibrated, {
        "applied": True,
        **state,
        "raw_energy": raw,
        "target_energy": calibrated,
        "signature": signature(path),
    }


def set_anchor(
    file_path: str | Path,
    target_energy: float,
    *,
    title: str = "",
    artist: str = "",
    bpm: float = 0.0,
    genre: str = "",
    band: str = "",
    state_path: Path | str | None = None,
) -> dict[str, Any]:
    import energy

    resolved = energy.resolve_track_path(file_path)
    if not resolved:
        raise ValueError("missing track path")
    cache = energy.EnergyCache()
    if cache.is_profile_missing(resolved):
        analysis = energy.analyze_audio_energy(
            Path(resolved),
            float(bpm or 0.0),
        )
        cache.update(resolved, float(bpm or 0.0), analysis, genre=genre)
        cache.flush()
    profile = cache.get_profile(
        resolved,
        float(bpm or 0.0),
        genre=genre,
        include_embedding=False,
    )
    raw_energy = _clamp(float(profile.get("content_energy") or 0.5))
    target = _clamp(target_energy)
    normalized_band = _normalize_band(band, target)
    payload = _load(state_path)
    payload_anchors = dict(payload.get("anchors") or {})
    payload_anchors[resolved] = {
        "path": resolved,
        "title": str(title or Path(resolved).stem),
        "artist": str(artist or ""),
        "raw_energy": raw_energy,
        "target_energy": target,
        "band": normalized_band,
        "model_backend": str(profile.get("model_backend") or ""),
        "updated_at": time.time(),
    }
    payload["anchors"] = payload_anchors
    payload["revision"] = int(payload.get("revision") or 0) + 1
    payload["updated_at"] = time.time()
    _save(payload, state_path)
    state = activation_state(
        list(payload_anchors.values())
    )
    return {
        "ok": True,
        "action": "set",
        "path": resolved,
        "raw_energy": raw_energy,
        "target_energy": target,
        "band": normalized_band,
        "anchor_count": len(payload_anchors),
        **{key: value for key, value in state.items() if key != "anchor_count"},
    }


def clear_anchor(
    file_path: str | Path | None = None,
    *,
    state_path: Path | str | None = None,
) -> dict[str, Any]:
    payload = _load(state_path)
    if file_path is None:
        payload["anchors"] = {}
    else:
        import energy

        resolved = energy.resolve_track_path(file_path)
        anchors_map = dict(payload.get("anchors") or {})
        anchors_map.pop(resolved, None)
        payload["anchors"] = anchors_map
    payload["revision"] = int(payload.get("revision") or 0) + 1
    payload["updated_at"] = time.time()
    _save(payload, state_path)
    state = activation_state(list((payload.get("anchors") or {}).values()))
    return {
        "ok": True,
        "action": "clear",
        "anchor_count": len(payload.get("anchors") or {}),
        **{key: value for key, value in state.items() if key != "anchor_count"},
    }


def status(path: Path | str | None = None) -> dict[str, Any]:
    items = anchors(path)
    state = activation_state(items)
    return {
        "ok": True,
        **state,
        "anchors": items,
        "signature": signature(path),
        "updated_at": _load(path).get("updated_at") or 0.0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Calibrate CrateFlow track energy.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    set_parser = sub.add_parser("set")
    set_parser.add_argument("--path", required=True)
    set_parser.add_argument("--target", type=float, required=True)
    set_parser.add_argument("--title", default="")
    set_parser.add_argument("--artist", default="")
    set_parser.add_argument("--bpm", type=float, default=0.0)
    set_parser.add_argument("--genre", default="")
    set_parser.add_argument("--band", choices=sorted(BAND_TARGETS))
    clear_parser = sub.add_parser("clear")
    clear_parser.add_argument("--path")
    args = parser.parse_args()

    if args.command == "set":
        payload = set_anchor(
            args.path,
            args.target,
            title=args.title,
            artist=args.artist,
            bpm=args.bpm,
            genre=args.genre,
            band=args.band or "",
        )
    elif args.command == "clear":
        payload = clear_anchor(args.path)
    else:
        payload = status()
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
