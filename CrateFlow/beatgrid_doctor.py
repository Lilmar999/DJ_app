from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import sqlite3
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import beatgrid
import bpm_tags
import config
import id3
import neural_grid
import recommendations
import serato_sync


BEAT_WINDOW_SIZE = 24
BEAT_WINDOW_HOP = 12
MIN_WINDOW_BEATS = 16
MIN_WINDOW_SECONDS = 5.0
MAX_WINDOW_MAD_S = 0.035
DOMINANT_CLUSTER_BPM = 2.2
MIN_VARIABLE_DELTA_BPM = 6.0
MIN_VARIABLE_RUN_SECONDS = 20.0
RUN_JOIN_GAP_SECONDS = 6.0
RUN_MERGE_GAP_SECONDS = 15.0
MIN_GRID_RUN_SECONDS = 5.0
MAX_ANCHORS = beatgrid.MAX_MARKERS - 4
EXISTING_OK_MEDIAN_MS = 25.0
EXISTING_OK_P90_MS = 45.0
EXISTING_OK_BPM_DELTA = 0.6
REPAIR_PHASE_MEDIAN_MS = 5.0
REPAIR_PHASE_IMPROVEMENT_MS = 1.5
REPAIR_PHASE_P90_MS = 12.0
REPAIR_PHASE_P90_IMPROVEMENT_MS = 3.0
SPECTRAL_BEAT_CONSISTENCY_MS = 35.0
VERIFY_MEDIAN_MS = 25.0
VERIFY_P90_MS = 65.0
MIN_SPECTRAL_PHASE_SCORE = 0.25
SPECTRAL_OVERRIDE_MARGIN = 0.20
RED_PEAK_BAND_HZ = (100.0, 500.0)
RED_PEAK_SMOOTH_SIGMA_S = 0.005
RED_PEAK_MIN_Z = 1.0
RED_PEAK_MIN_BAR_RATIO = 0.55


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as dst:
        json.dump(payload, dst, ensure_ascii=False, indent=2)
    temporary.replace(path)


def _format_bpm(value: float) -> str:
    if not math.isfinite(value) or value <= 0:
        return "--"
    if abs(value - round(value)) <= 0.08:
        return str(int(round(value)))
    return f"{value:.1f}"


def _best_scale(raw_bpm: float, reference_bpm: float) -> float:
    return min(
        (0.5, 1.0, 2.0),
        key=lambda scale: abs(
            math.log(
                max(1e-6, raw_bpm * scale)
                / max(1e-6, reference_bpm)
            )
        ),
    )


def _window_weight(window: dict[str, Any]) -> float:
    return float(window["duration"]) / (
        (float(window["mad_ms"]) + 8.0) ** 2
    )


def _window_analysis(beats: list[float]) -> list[dict[str, Any]]:
    import numpy as np

    values = np.asarray(beats, dtype=float)
    windows: list[dict[str, Any]] = []
    for start in range(
        0,
        max(1, len(values) - BEAT_WINDOW_SIZE + 1),
        BEAT_WINDOW_HOP,
    ):
        segment = values[start : start + BEAT_WINDOW_SIZE]
        if len(segment) < MIN_WINDOW_BEATS:
            continue
        axis = np.arange(len(segment), dtype=float)
        design = np.vstack([axis, np.ones_like(axis)]).T
        slope, intercept = np.linalg.lstsq(
            design,
            segment,
            rcond=None,
        )[0]
        if slope <= 0:
            continue
        residual = segment - (slope * axis + intercept)
        mad = float(
            np.median(np.abs(residual - np.median(residual)))
        )
        duration = float(segment[-1] - segment[0])
        bpm = 60.0 / float(slope)
        if (
            mad > MAX_WINDOW_MAD_S
            or duration < MIN_WINDOW_SECONDS
            or not 35.0 <= bpm <= 240.0
        ):
            continue
        windows.append(
            {
                "index_start": int(start),
                "index_end": int(start + len(segment)),
                "start_s": float(segment[0]),
                "end_s": float(segment[-1]),
                "duration": duration,
                "bpm_raw": float(bpm),
                "mad_ms": mad * 1000.0,
            }
        )
    return windows


def _dominant_bpm(
    windows: list[dict[str, Any]],
) -> tuple[float, float, float]:
    import numpy as np

    raw = np.asarray(
        [float(window["bpm_raw"]) for window in windows],
        dtype=float,
    )
    weights = np.asarray(
        [_window_weight(window) for window in windows],
        dtype=float,
    )
    clusters: list[tuple[float, float]] = []
    for value in raw:
        mask = np.abs(raw - value) <= DOMINANT_CLUSTER_BPM
        clusters.append(
            (
                float(weights[mask].sum()),
                float(np.average(raw[mask], weights=weights[mask])),
            )
        )
    _weight, dominant_raw = max(clusters, key=lambda item: item[0])
    if dominant_raw <= 90.0:
        global_scale = 2.0
    elif dominant_raw > 180.0:
        global_scale = 0.5
    else:
        global_scale = 1.0
    return (
        float(dominant_raw),
        float(global_scale),
        float(dominant_raw * global_scale),
    )


def _normalize_windows(
    windows: list[dict[str, Any]],
    dominant_raw: float,
    global_scale: float,
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for window in windows:
        raw_bpm = float(window["bpm_raw"])
        local_scale = _best_scale(raw_bpm, dominant_raw)
        normalized.append(
            {
                **window,
                "local_scale": float(local_scale),
                "grid_multiplier": float(local_scale * global_scale),
                "bpm": float(raw_bpm * local_scale * global_scale),
            }
        )
    return normalized


def _group_runs(
    windows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    runs: list[list[dict[str, Any]]] = []
    ordered = sorted(windows, key=lambda item: item["start_s"])
    for window in ordered:
        if not runs:
            runs.append([window])
            continue
        current = runs[-1]
        current_bpm = statistics.median(
            float(item["bpm"]) for item in current
        )
        gap = float(window["start_s"]) - max(
            float(item["end_s"]) for item in current
        )
        if (
            gap <= RUN_JOIN_GAP_SECONDS
            and abs(float(window["bpm"]) - current_bpm) <= 4.0
        ):
            current.append(window)
        else:
            runs.append([window])

    merged: list[list[dict[str, Any]]] = []
    for run in runs:
        if not merged:
            merged.append(run)
            continue
        previous = merged[-1]
        previous_bpm = statistics.median(
            float(item["bpm"]) for item in previous
        )
        current_bpm = statistics.median(
            float(item["bpm"]) for item in run
        )
        gap = min(float(item["start_s"]) for item in run) - max(
            float(item["end_s"]) for item in previous
        )
        if (
            gap <= RUN_MERGE_GAP_SECONDS
            and abs(current_bpm - previous_bpm) <= 4.0
        ):
            previous.extend(run)
        else:
            merged.append(run)

    result: list[dict[str, Any]] = []
    for run in merged:
        weights = [_window_weight(item) for item in run]
        total_weight = sum(weights) or 1.0
        bpm = sum(
            float(item["bpm"]) * weight
            for item, weight in zip(run, weights)
        ) / total_weight
        multiplier = statistics.median(
            float(item["grid_multiplier"]) for item in run
        )
        start_s = min(float(item["start_s"]) for item in run)
        end_s = max(float(item["end_s"]) for item in run)
        result.append(
            {
                "start_s": start_s,
                "end_s": end_s,
                "duration": max(0.0, end_s - start_s),
                "bpm": float(bpm),
                "grid_multiplier": float(multiplier),
                "mad_ms": float(
                    statistics.median(
                        float(item["mad_ms"]) for item in run
                    )
                ),
            }
        )
    return result


def analyze_beat_profile(beats: list[float]) -> dict[str, Any]:
    windows = _window_analysis(beats)
    if not windows:
        return {
            "ok": False,
            "reason": "insufficient_stable_beats",
            "dominant_bpm": 0.0,
            "global_scale": 1.0,
            "runs": [],
            "variable": False,
            "confidence": "low",
            "unstable_sections": [],
        }
    dominant_raw, global_scale, dominant_bpm = _dominant_bpm(windows)
    normalized = _normalize_windows(
        windows,
        dominant_raw,
        global_scale,
    )
    runs = _group_runs(normalized)
    dominant_runs = [
        run
        for run in runs
        if abs(float(run["bpm"]) - dominant_bpm) < MIN_VARIABLE_DELTA_BPM
    ]
    deviating = [
        run
        for run in runs
        if abs(float(run["bpm"]) - dominant_bpm)
        >= MIN_VARIABLE_DELTA_BPM
    ]
    significant = [
        run
        for run in deviating
        if float(run["duration"]) >= MIN_VARIABLE_RUN_SECONDS
    ]
    unstable_sections = [
        run
        for run in deviating
        if MIN_GRID_RUN_SECONDS
        <= float(run["duration"])
        < MIN_VARIABLE_RUN_SECONDS
    ]
    variable = bool(significant) and bool(dominant_runs)
    if variable:
        confidence = "high"
    elif unstable_sections:
        confidence = "medium"
    else:
        confidence = "high"
    tempo_path = [
        float(run["bpm"])
        for run in sorted(runs, key=lambda item: item["start_s"])
        if float(run["duration"]) >= MIN_GRID_RUN_SECONDS
    ]
    collapsed: list[float] = []
    for bpm in tempo_path:
        if collapsed and abs(bpm - collapsed[-1]) <= 1.0:
            continue
        collapsed.append(bpm)
    return {
        "ok": True,
        "dominant_bpm": float(dominant_bpm),
        "dominant_raw_bpm": float(dominant_raw),
        "global_scale": float(global_scale),
        "runs": runs,
        "variable": bool(variable),
        "confidence": confidence,
        "unstable_sections": unstable_sections,
        "tempo_path": collapsed,
        "bpm_label": "→".join(_format_bpm(value) for value in collapsed),
    }


def _expand_beats(
    raw_beats: Any,
    multiplier: float,
) -> Any:
    import numpy as np

    values = np.asarray(raw_beats, dtype=float)
    if len(values) < 2:
        return values
    if multiplier >= 1.5:
        factor = int(round(multiplier))
        if factor <= 1:
            return values
        expanded: list[float] = []
        for index, value in enumerate(values):
            expanded.append(float(value))
            if index + 1 < len(values):
                step = (float(values[index + 1]) - float(value)) / factor
                for part in range(1, factor):
                    expanded.append(float(value) + step * part)
        return np.asarray(expanded, dtype=float)
    if multiplier <= 0.75:
        divisor = int(round(1.0 / max(multiplier, 0.25)))
        return values[:: max(1, divisor)]
    return values


def _grid_runs(
    runs: list[dict[str, Any]],
    raw_beats: list[float],
) -> list[dict[str, Any]]:
    import numpy as np

    beats = np.asarray(raw_beats, dtype=float)
    result: list[dict[str, Any]] = []
    for run in sorted(runs, key=lambda item: item["start_s"]):
        if float(run["duration"]) < MIN_GRID_RUN_SECONDS:
            continue
        start_s = float(run["start_s"])
        end_s = float(run["end_s"])
        selected = beats[
            (beats >= start_s - 0.05) & (beats <= end_s + 0.05)
        ]
        if len(selected) < 2:
            continue
        times = _expand_beats(selected, float(run["grid_multiplier"]))
        times = np.asarray(
            sorted(
                {
                    round(float(value), 5)
                    for value in times
                    if math.isfinite(float(value))
                }
            ),
            dtype=float,
        )
        if len(times) < 2:
            continue
        result.append(
            {
                "start_s": float(times[0]),
                "end_s": float(times[-1]),
                "bpm": float(run["bpm"]),
                "grid_times": times,
                "raw_beats": selected,
            }
        )
    return result


def _anchor_count(grid_runs: list[dict[str, Any]], stride: int) -> int:
    total = 0
    for run in grid_runs:
        count = len(run["grid_times"])
        if count < 2:
            continue
        total += int(math.ceil((count - 1) / stride)) + 1
    return total


def _build_anchor_markers(
    grid_runs: list[dict[str, Any]],
    terminal_bpm: float,
    serato_offset_s: float,
) -> list[dict[str, Any]]:
    if not grid_runs:
        raise ValueError("no_grid_runs")
    stride = 2
    while (
        _anchor_count(grid_runs, stride) > MAX_ANCHORS
        and stride < 64
    ):
        stride += 1
    markers: list[dict[str, Any]] = []
    for run_index, run in enumerate(grid_runs):
        times = run["grid_times"]
        anchors = list(range(0, len(times), stride))
        if anchors[-1] != len(times) - 1:
            anchors.append(len(times) - 1)
        for anchor_index, beat_index in enumerate(anchors):
            position = float(times[beat_index]) + serato_offset_s
            if anchor_index + 1 < len(anchors):
                markers.append(
                    {
                        "position_s": position,
                        "beats_till_next": int(
                            anchors[anchor_index + 1] - beat_index
                        ),
                    }
                )
            elif run_index + 1 < len(grid_runs):
                markers.append(
                    {
                        "position_s": position,
                        "beats_till_next": 1,
                    }
                )
            else:
                terminal = (
                    float(terminal_bpm)
                    if float(terminal_bpm) > 0
                    else float(run["bpm"])
                )
                markers.append(
                    {
                        "position_s": position,
                        "bpm": terminal,
                    }
                )
    positions = [float(marker["position_s"]) for marker in markers]
    if any(
        positions[index] <= positions[index - 1]
        for index in range(1, len(positions))
    ):
        raise ValueError("markers_not_increasing")
    if len(markers) > beatgrid.MAX_MARKERS:
        raise ValueError("too_many_markers")
    return markers


def _grid_times_from_markers(
    markers: list[dict[str, Any]],
    limit_s: float,
) -> Any:
    import numpy as np

    times: list[float] = []
    for index, marker in enumerate(markers):
        position = float(marker["position_s"])
        if index == len(markers) - 1:
            bpm = float(marker.get("bpm") or 0.0)
            if bpm <= 0:
                break
            period = 60.0 / bpm
            cursor = position
            guard = 0
            while cursor <= limit_s + 1e-6 and guard < 10000:
                times.append(float(cursor))
                cursor += period
                guard += 1
            continue
        next_position = float(markers[index + 1]["position_s"])
        beats = max(1, int(marker.get("beats_till_next") or 1))
        for beat_index in range(beats):
            times.append(
                float(
                    position
                    + (next_position - position)
                    * beat_index
                    / beats
                )
            )
    return np.asarray(times, dtype=float)


def _alignment_metrics(
    markers: list[dict[str, Any]],
    target_beats: list[float],
    serato_offset_s: float,
) -> dict[str, Any]:
    import numpy as np

    if not markers or not target_beats:
        return {
            "ok": False,
            "reason": "missing_grid_or_beats",
            "count": 0,
            "median_abs_ms": 9999.0,
            "p90_abs_ms": 9999.0,
        }
    adjusted = np.asarray(target_beats, dtype=float) + serato_offset_s
    grid_times = _grid_times_from_markers(
        markers,
        float(adjusted[-1]) + 1.0,
    )
    if len(grid_times) == 0:
        return {
            "ok": False,
            "reason": "empty_projected_grid",
            "count": 0,
            "median_abs_ms": 9999.0,
            "p90_abs_ms": 9999.0,
        }
    residuals: list[float] = []
    for value in adjusted:
        index = int(np.searchsorted(grid_times, value))
        candidates = grid_times[
            max(0, index - 1) : min(len(grid_times), index + 2)
        ]
        if not len(candidates):
            continue
        residuals.append(
            float(np.min(np.abs(candidates - value))) * 1000.0
        )
    if not residuals:
        return {
            "ok": False,
            "reason": "no_residuals",
            "count": 0,
            "median_abs_ms": 9999.0,
            "p90_abs_ms": 9999.0,
        }
    array = np.asarray(residuals, dtype=float)
    median_abs = float(np.median(array))
    p90_abs = float(np.percentile(array, 90.0))
    return {
        "ok": True,
        "count": len(residuals),
        "median_abs_ms": round(median_abs, 2),
        "p90_abs_ms": round(p90_abs, 2),
        "max_abs_ms": round(float(array.max()), 2),
        "good": bool(
            median_abs <= EXISTING_OK_MEDIAN_MS
            and p90_abs <= EXISTING_OK_P90_MS
        ),
    }


def _constant_phase_alignment_metrics(
    existing_markers: list[dict[str, Any]],
    reference_marker: dict[str, Any],
    serato_offset_s: float,
    bpm: float,
) -> dict[str, Any]:
    if not existing_markers or float(bpm) <= 0.0:
        return {
            "ok": False,
            "reason": "missing_marker",
            "count": 0,
            "median_abs_ms": 9999.0,
            "p90_abs_ms": 9999.0,
            "max_abs_ms": 9999.0,
            "good": False,
        }
    period = 60.0 / float(bpm)
    existing_phase = (
        float(existing_markers[0].get("position_s") or 0.0)
        - float(serato_offset_s)
    ) % period
    reference_phase = (
        float(reference_marker.get("position_s") or 0.0)
        - float(serato_offset_s)
    ) % period
    delta = abs(
        ((existing_phase - reference_phase + 0.5 * period) % period)
        - 0.5 * period
    )
    delta_ms = float(delta * 1000.0)
    return {
        "ok": True,
        "mode": "constant_phase",
        "count": len(existing_markers),
        "median_abs_ms": round(delta_ms, 2),
        "p90_abs_ms": round(delta_ms, 2),
        "max_abs_ms": round(delta_ms, 2),
        "good": bool(delta_ms <= EXISTING_OK_MEDIAN_MS),
    }


def _early_audio_energy_ratio(
    path: Path,
    start_s: float,
    window_s: float = 0.3,
) -> float:
    import numpy as np

    samples, sample_rate = beatgrid._load_analysis_samples(path, 22050)
    if len(samples) == 0 or sample_rate <= 0:
        return 0.0
    overall = float(np.sqrt(np.mean(np.asarray(samples) ** 2)))
    if overall <= 1e-9:
        return 0.0
    start = max(0, int(round((float(start_s) - 0.05) * sample_rate)))
    end = min(
        len(samples),
        int(round((float(start_s) + float(window_s)) * sample_rate)),
    )
    if end <= start:
        return 0.0
    early = float(np.sqrt(np.mean(np.asarray(samples[start:end]) ** 2)))
    return early / overall


def _marker_anchor_requires_shift(
    path: Path,
    existing_markers: list[dict[str, Any]],
    proposed_marker: dict[str, Any],
    serato_offset_s: float,
    bpm: float,
) -> bool:
    if not existing_markers or float(bpm) <= 0.0:
        return False
    period = 60.0 / float(bpm)
    existing_pos = float(existing_markers[0].get("position_s") or 0.0)
    proposed_pos = float(proposed_marker.get("position_s") or 0.0)
    if not 0.0 < existing_pos <= 1.5 * period:
        return False
    periods = round((existing_pos - proposed_pos) / period)
    if periods < 1 or periods > 2:
        return False
    residual_ms = abs(
        existing_pos - proposed_pos - periods * period
    ) * 1000.0
    if residual_ms > REPAIR_PHASE_MEDIAN_MS:
        return False
    try:
        return (
            _early_audio_energy_ratio(
                path,
                proposed_pos - float(serato_offset_s),
            )
            >= 0.25
        )
    except Exception:
        return False


def _snap_half_step(value: float) -> float:
    return round(float(value) * 2.0) / 2.0


def _is_half_step(value: float) -> bool:
    return abs(float(value) * 2.0 - round(float(value) * 2.0)) < 1e-6


def _normalize_constant_bpm(value: float) -> float:
    bpm = float(value)
    if 0.0 < bpm <= 90.0:
        bpm *= 2.0
    return bpm


def _dominant_runs(profile: dict[str, Any]) -> list[dict[str, Any]]:
    dominant = float(profile["dominant_bpm"])
    return [
        run
        for run in profile.get("runs") or []
        if abs(float(run["bpm"]) - dominant)
        < MIN_VARIABLE_DELTA_BPM
        and float(run["duration"]) >= MIN_GRID_RUN_SECONDS
    ]


def _raw_beats_in_runs(
    raw_beats: list[float],
    runs: list[dict[str, Any]],
) -> list[float]:
    values: list[float] = []
    for run in runs:
        start_s = float(run["start_s"])
        end_s = float(run["end_s"])
        selected = [
            float(beat)
            for beat in raw_beats
            if start_s - 0.05 <= beat <= end_s + 0.05
        ]
        multiplier = float(run.get("grid_multiplier") or 1.0)
        if len(selected) >= 2 and abs(multiplier - 1.0) > 0.01:
            selected = [
                float(value)
                for value in _expand_beats(selected, multiplier)
            ]
        values.extend(selected)
    return sorted(set(values))


def _circular_phase_metrics(
    beats: list[float],
    bpm: float,
) -> dict[str, Any]:
    import numpy as np

    period = 60.0 / float(bpm)
    values = np.asarray(beats, dtype=float)
    if not len(values):
        return {
            "phase_s": 0.0,
            "median_abs_ms": 9999.0,
            "p90_abs_ms": 9999.0,
            "max_abs_ms": 9999.0,
            "count": 0,
        }
    angles = 2.0 * np.pi * (values % period) / period
    phase = (
        math.atan2(
            float(np.mean(np.sin(angles))),
            float(np.mean(np.cos(angles))),
        )
        % (2.0 * math.pi)
    ) * period / (2.0 * math.pi)
    residual = np.abs(
        ((values - phase + 0.5 * period) % period) - 0.5 * period
    ) * 1000.0
    return {
        "phase_s": float(phase),
        "median_abs_ms": round(float(np.median(residual)), 2),
        "p90_abs_ms": round(float(np.percentile(residual, 90.0)), 2),
        "max_abs_ms": round(float(residual.max()), 2),
        "count": len(values),
    }


def _flux_interval(
    path: Path,
    start_s: float,
    end_s: float,
) -> tuple[Any, float, float, float, float]:
    import numpy as np

    samples, sample_rate = beatgrid._load_analysis_samples(path, 22050)
    duration = float(len(samples) / sample_rate)
    start_s = max(0.0, min(float(start_s), max(0.0, duration - 1.0)))
    end_s = max(start_s + 1.0, min(float(end_s), duration))
    if end_s - start_s > 80.0:
        midpoint = 0.5 * (start_s + end_s)
        start_s = max(0.0, midpoint - 40.0)
        end_s = min(duration, midpoint + 40.0)
    padding = 0.75
    sample_start = max(0, int(round((start_s - padding) * sample_rate)))
    sample_end = min(
        len(samples),
        int(round((end_s + padding) * sample_rate)),
    )
    flux, frames_per_second = neural_grid._spectral_flux_curve(
        samples[sample_start:sample_end],
        sample_rate,
    )
    return (
        flux,
        float(frames_per_second),
        float(sample_start) / float(sample_rate),
        float(start_s),
        float(end_s),
    )


def _flux_peak_for_bpm(
    flux: Any,
    frames_per_second: float,
    base_s: float,
    start_s: float,
    end_s: float,
    bpm: float,
    reference_global_s: float | None = None,
) -> dict[str, Any] | None:
    period = 60.0 / float(bpm)
    reference_global = (
        float(start_s)
        if reference_global_s is None
        else float(reference_global_s)
    )
    curve, count, half = neural_grid._fold_flux_cycle(
        flux,
        frames_per_second,
        reference_global - base_s,
        period,
        start_s - base_s,
        end_s - base_s,
    )
    if curve is None or count <= 0:
        return None
    shift_s, sharpness, _local = neural_grid._flux_peak_shift(
        curve,
        frames_per_second,
        half,
    )
    return {
        "shift_s": float(shift_s),
        "sharpness": float(sharpness),
        "peak_phase_s": float(
            (reference_global + float(shift_s)) % period
        ),
        "grid_count": int(count),
    }


def _spectral_phase_bank(
    path: Path,
    start_s: float,
    end_s: float,
) -> dict[str, Any]:
    import numpy as np
    from scipy.signal import stft

    samples, sample_rate = beatgrid._load_analysis_samples(path, 22050)
    duration = float(len(samples) / sample_rate)
    start_s = max(0.0, min(float(start_s), max(0.0, duration - 1.0)))
    end_s = max(start_s + 1.0, min(float(end_s), duration))
    if end_s - start_s > 100.0:
        midpoint = 0.5 * (start_s + end_s)
        start_s = max(0.0, midpoint - 50.0)
        end_s = min(duration, midpoint + 50.0)
    padding_s = 0.6
    sample_start = max(
        0,
        int(round((start_s - padding_s) * sample_rate)),
    )
    sample_end = min(
        len(samples),
        int(round((end_s + padding_s) * sample_rate)),
    )
    segment = samples[sample_start:sample_end]
    frequencies, _times, spectrum = stft(
        segment,
        fs=int(sample_rate),
        nperseg=1024,
        noverlap=896,
        boundary="zeros",
        padded=True,
    )
    frames_per_second = float(sample_rate) / 128.0
    curves: dict[str, Any] = {}
    for low_hz, high_hz, name in (
        (30.0, 150.0, "kick"),
        (150.0, 1200.0, "mid"),
        (1200.0, 8000.0, "hat"),
        (30.0, 8000.0, "full"),
    ):
        mask = (frequencies >= low_hz) & (frequencies <= high_hz)
        magnitude = np.abs(spectrum[mask, :])
        if magnitude.shape[0] == 0 or magnitude.shape[1] < 3:
            curves[name] = np.zeros(3, dtype=float)
            continue
        flux = np.maximum(
            0.0,
            magnitude[:, 2:] - magnitude[:, :-2],
        ).mean(axis=0)
        flux = np.concatenate(
            [np.zeros(2, dtype=float), flux]
        )
        scale = float(np.percentile(flux, 95.0))
        curves[name] = (
            flux / scale if scale > 1e-9 else flux
        )
    return {
        "curves": curves,
        "weights": {
            "kick": 2.0,
            "mid": 1.0,
            "hat": 1.0,
            "full": 2.0,
        },
        "frames_per_second": frames_per_second,
        "base_s": float(sample_start) / float(sample_rate),
        "start_s": float(start_s),
        "end_s": float(end_s),
    }


def _spectral_phase_for_bpm(
    bank: dict[str, Any],
    bpm: float,
) -> dict[str, Any]:
    import numpy as np

    period = 60.0 / float(bpm)
    curves = bank["curves"]
    weights = bank["weights"]
    frames_per_second = float(bank["frames_per_second"])
    start_rel = float(bank["start_s"]) - float(bank["base_s"])
    end_rel = float(bank["end_s"]) - float(bank["base_s"])
    phase_count = max(
        60,
        min(240, int(round(period / 0.002))),
    )
    best_score = float("-inf")
    best_phase = 0.0
    best_contrasts: dict[str, float] = {}
    best_count = 0
    for phase in np.linspace(
        0.0,
        period,
        phase_count,
        endpoint=False,
    ):
        first = int(math.ceil((start_rel - phase) / period))
        last = int(math.floor((end_rel - phase) / period))
        if last < first + 7:
            continue
        beat_times = (
            float(phase)
            + np.arange(first, last + 1, dtype=float) * period
        )
        beat_times = beat_times[
            (beat_times >= start_rel - 1e-6)
            & (beat_times <= end_rel + 1e-6)
        ]
        if len(beat_times) < 8:
            continue
        on_indices = np.rint(
            beat_times * frames_per_second
        ).astype(int)
        off_indices = np.rint(
            (beat_times + 0.5 * period)
            * frames_per_second
        ).astype(int)
        score = 0.0
        contrasts: dict[str, float] = {}
        valid = True
        for name, weight in weights.items():
            curve = curves[name]
            if (
                int(on_indices.max()) >= len(curve)
                or int(off_indices.max()) >= len(curve)
            ):
                valid = False
                break
            contrast = float(
                curve[on_indices].mean()
                - curve[off_indices].mean()
            )
            contrasts[name] = contrast
            score += float(weight) * contrast
        if not valid:
            continue
        if score > best_score:
            best_score = float(score)
            best_phase = float(phase)
            best_contrasts = contrasts
            best_count = int(len(beat_times))
    if best_score == float("-inf"):
        return {
            "phase_s": 0.0,
            "score": -9999.0,
            "good": False,
            "count": 0,
            "contrasts": {},
        }
    return {
        "phase_s": (
            float(bank["base_s"]) + best_phase
        ) % period,
        "score": float(best_score),
        "good": bool(best_score >= MIN_SPECTRAL_PHASE_SCORE),
        "count": best_count,
        "contrasts": {
            name: round(float(value), 4)
            for name, value in best_contrasts.items()
        },
    }


def _spectral_score_for_phase(
    bank: dict[str, Any],
    bpm: float,
    phase_s: float,
) -> dict[str, Any]:
    import numpy as np

    period = 60.0 / float(bpm)
    phase_rel = (
        float(phase_s) - float(bank["base_s"])
    ) % period
    curves = bank["curves"]
    weights = bank["weights"]
    frames_per_second = float(bank["frames_per_second"])
    start_rel = float(bank["start_s"]) - float(bank["base_s"])
    end_rel = float(bank["end_s"]) - float(bank["base_s"])
    first = int(math.ceil((start_rel - phase_rel) / period))
    last = int(math.floor((end_rel - phase_rel) / period))
    beat_times = (
        phase_rel
        + np.arange(first, last + 1, dtype=float) * period
    )
    beat_times = beat_times[
        (beat_times >= start_rel - 1e-6)
        & (beat_times <= end_rel + 1e-6)
    ]
    if len(beat_times) < 8:
        return {
            "phase_s": float(phase_s) % period,
            "score": -9999.0,
            "count": 0,
            "contrasts": {},
        }
    on_indices = np.rint(beat_times * frames_per_second).astype(int)
    off_indices = np.rint(
        (beat_times + 0.5 * period) * frames_per_second
    ).astype(int)
    score = 0.0
    contrasts: dict[str, float] = {}
    for name, weight in weights.items():
        curve = curves[name]
        if (
            int(on_indices.max()) >= len(curve)
            or int(off_indices.max()) >= len(curve)
        ):
            return {
                "phase_s": float(phase_s) % period,
                "score": -9999.0,
                "count": 0,
                "contrasts": {},
            }
        contrast = float(
            curve[on_indices].mean() - curve[off_indices].mean()
        )
        contrasts[name] = contrast
        score += float(weight) * contrast
    return {
        "phase_s": float(phase_s) % period,
        "score": float(score),
        "count": int(len(beat_times)),
        "contrasts": {
            name: round(float(value), 4)
            for name, value in contrasts.items()
        },
    }


def _red_band_peak_phase(
    path: Path,
    start_s: float,
    end_s: float,
    bpm: float,
) -> dict[str, Any]:
    """Align the beat phase to the peak of the low-frequency drum envelope."""
    import numpy as np
    from scipy.ndimage import gaussian_filter1d
    from scipy.signal import butter, sosfiltfilt

    samples, sample_rate = beatgrid._load_analysis_samples(path, 22050)
    duration = float(len(samples) / float(sample_rate))
    start_s = max(0.0, min(float(start_s), max(0.0, duration - 1.0)))
    end_s = max(start_s + 1.0, min(float(end_s), duration))
    if end_s - start_s > 100.0:
        midpoint = 0.5 * (start_s + end_s)
        start_s = max(0.0, midpoint - 50.0)
        end_s = min(duration, midpoint + 50.0)

    padding_s = 0.6
    sample_start = max(
        0,
        int(round((start_s - padding_s) * sample_rate)),
    )
    sample_end = min(
        len(samples),
        int(round((end_s + padding_s) * sample_rate)),
    )
    segment = np.asarray(samples[sample_start:sample_end], dtype=float)
    try:
        filtered = sosfiltfilt(
            butter(
                4,
                list(RED_PEAK_BAND_HZ),
                btype="bandpass",
                fs=int(sample_rate),
                output="sos",
            ),
            segment,
        )
    except Exception:
        return {
            "phase_s": 0.0,
            "score": 0.0,
            "off_score": 0.0,
            "peak_ratio": 0.0,
            "z_score": 0.0,
            "bar_start_energy_ratio": 0.0,
            "count": 0,
            "good": False,
        }
    energy = gaussian_filter1d(
        filtered * filtered,
        sigma=float(sample_rate) * RED_PEAK_SMOOTH_SIGMA_S,
    )
    period = 60.0 / float(bpm)
    base_s = float(sample_start) / float(sample_rate)
    start_rel = start_s - base_s
    end_rel = end_s - base_s
    phase_count = max(
        120,
        min(408, int(round(period / 0.001))),
    )
    phases = np.linspace(0.0, period, phase_count, endpoint=False)
    phase_scores: list[float] = []
    best_score = -1.0
    best_phase = 0.0

    def _beat_indices(phase: float) -> tuple[Any, Any]:
        first = int(math.ceil((start_rel - phase) / period))
        last = int(math.floor((end_rel - phase) / period))
        beat_numbers = np.arange(first, last + 1, dtype=int)
        times = phase + beat_numbers * period
        valid = (times >= start_rel - 1e-6) & (times <= end_rel + 1e-6)
        beat_numbers = beat_numbers[valid]
        times = times[valid]
        indices = np.rint(times * sample_rate).astype(int)
        indices = np.clip(indices, 0, len(energy) - 1)
        return beat_numbers, indices

    for phase in phases:
        _numbers, indices = _beat_indices(float(phase))
        score = float(energy[indices].mean()) if len(indices) else 0.0
        phase_scores.append(score)
        if score > best_score:
            best_score = score
            best_phase = float(phase)

    _best_numbers, best_indices = _beat_indices(best_phase)
    global_phase = float((base_s + best_phase) % period)
    first_global = int(
        math.ceil((start_s - global_phase - 1e-6) / period)
    )
    last_global = int(
        math.floor((end_s - global_phase + 1e-6) / period)
    )
    absolute_numbers = np.arange(
        first_global,
        last_global + 1,
        dtype=int,
    )
    absolute_times = global_phase + absolute_numbers * period
    absolute_indices = np.rint(
        (absolute_times - base_s) * sample_rate
    ).astype(int)
    absolute_indices = np.clip(
        absolute_indices,
        0,
        len(energy) - 1,
    )
    best_values = energy[absolute_indices]
    off_numbers, off_indices = _beat_indices(
        (best_phase + 0.5 * period) % period
    )
    off_score = (
        float(energy[off_indices].mean())
        if len(off_indices)
        else 0.0
    )
    score_array = np.asarray(phase_scores, dtype=float)
    mean_score = float(score_array.mean()) if len(score_array) else 0.0
    std_score = float(score_array.std()) if len(score_array) else 0.0
    z_score = (
        float((best_score - mean_score) / std_score)
        if std_score > 1e-12
        else 0.0
    )
    residue_means = [
        (
            float(
                best_values[absolute_numbers % 4 == residue].mean()
            )
            if np.any(absolute_numbers % 4 == residue)
            else 0.0
        )
        for residue in range(4)
    ]
    max_residue_energy = max(residue_means) if residue_means else 0.0
    bar_start_energy_ratio = (
        float(residue_means[0] / max_residue_energy)
        if max_residue_energy > 1e-12
        else 0.0
    )
    peak_ratio = (
        float(best_score / off_score)
        if off_score > 1e-12
        else 0.0
    )
    good = bool(
        len(absolute_indices) >= 8
        and best_score > 1e-8
        and z_score >= RED_PEAK_MIN_Z
        and bar_start_energy_ratio >= RED_PEAK_MIN_BAR_RATIO
    )
    return {
        "phase_s": float((base_s + best_phase) % period),
        "score": float(best_score),
        "off_score": float(off_score),
        "peak_ratio": round(peak_ratio, 4),
        "z_score": round(z_score, 4),
        "bar_start_energy_ratio": round(bar_start_energy_ratio, 4),
        "count": int(len(absolute_indices)),
        "good": good,
    }


def _constant_bpm_candidates(
    dominant_bpm: float,
    existing_bpm: float,
) -> list[float]:
    bases = [float(dominant_bpm)]
    if existing_bpm > 0:
        bases.append(float(existing_bpm))
    candidates: set[float] = set()
    for base in bases:
        normalized = _normalize_constant_bpm(base)
        snapped = _snap_half_step(normalized)
        for delta in (-1.0, -0.5, 0.0, 0.5, 1.0):
            value = snapped + delta
            if 60.0 <= value <= 200.0:
                candidates.add(round(float(value), 4))
        if not _is_half_step(normalized) and 60.0 <= normalized <= 200.0:
            candidates.add(round(float(normalized), 4))
    return sorted(candidates)


def _choose_constant_marker(
    path: Path,
    profile: dict[str, Any],
    raw_beats: list[float],
    existing_bpm: float,
    serato_offset_s: float,
    bpm_override: float | None = None,
) -> dict[str, Any]:
    dominant_runs = _dominant_runs(profile)
    if not dominant_runs:
        dominant_runs = sorted(
            profile.get("runs") or [],
            key=lambda item: float(item["duration"]),
            reverse=True,
        )[:1]
    if not dominant_runs:
        raise ValueError("no_dominant_run")
    main_run = max(
        dominant_runs,
        key=lambda item: float(item["duration"]),
    )
    start_s = float(main_run["start_s"])
    end_s = float(main_run["end_s"])
    flux, frames_per_second, base_s, start_s, end_s = _flux_interval(
        path,
        start_s,
        end_s,
    )
    local_start = start_s - base_s
    local_end = end_s - base_s
    spectral_bank = _spectral_phase_bank(path, start_s, end_s)
    prior_bpm = (
        _normalize_constant_bpm(existing_bpm)
        if existing_bpm > 0
        else _normalize_constant_bpm(float(profile["dominant_bpm"]))
    )
    candidates = (
        [float(bpm_override)]
        if bpm_override is not None and bpm_override > 0
        else _constant_bpm_candidates(
            float(profile["dominant_bpm"]),
            existing_bpm,
        )
    )
    evaluations: list[dict[str, Any]] = []
    for candidate in candidates:
        flux_score, drift_ms = neural_grid._flux_bpm_score(
            flux,
            frames_per_second,
            0.0,
            float(candidate),
            local_start,
            local_end,
        )
        flux_adjusted = (
            float(flux_score)
            - 0.0008 * abs(float(candidate) - prior_bpm)
            + (0.003 if _is_half_step(float(candidate)) else 0.0)
        )
        spectral = _spectral_phase_for_bpm(
            spectral_bank,
            float(candidate),
        )
        adjusted = (
            float(spectral["score"])
            - 0.015 * abs(float(candidate) - prior_bpm)
            + (0.025 if _is_half_step(float(candidate)) else 0.0)
        )
        evaluations.append(
            {
                "bpm": float(candidate),
                "flux_score": round(float(flux_score), 4),
                "drift_ms": round(float(drift_ms), 2),
                "flux_adjusted_score": round(flux_adjusted, 4),
                "spectral_score": round(
                    float(spectral["score"]),
                    4,
                ),
                "spectral_good": bool(spectral["good"]),
                "spectral_phase_s": round(
                    float(spectral["phase_s"]),
                    6,
                ),
                "spectral_count": int(spectral["count"]),
                "spectral_contrasts": dict(
                    spectral.get("contrasts") or {}
                ),
                "adjusted_score": round(adjusted, 4),
            }
        )
    if any(item["spectral_good"] for item in evaluations):
        best = max(
            evaluations,
            key=lambda item: item["adjusted_score"],
        )
    else:
        best = max(
            evaluations,
            key=lambda item: item["flux_adjusted_score"],
        )
    chosen_bpm = float(
        bpm_override
        if bpm_override is not None and bpm_override > 0
        else best["bpm"]
    )
    chosen_spectral = _spectral_phase_for_bpm(
        spectral_bank,
        chosen_bpm,
    )
    red_peak = _red_band_peak_phase(
        path,
        start_s,
        end_s,
        chosen_bpm,
    )
    main_raw_beats = _raw_beats_in_runs(raw_beats, [main_run])
    beat_phase = _circular_phase_metrics(
        main_raw_beats,
        chosen_bpm,
    )
    period = 60.0 / chosen_bpm
    spectral_phase = float(chosen_spectral["phase_s"]) % period
    beat_phase_value = float(beat_phase["phase_s"]) % period
    beat_spectral = _spectral_score_for_phase(
        spectral_bank,
        chosen_bpm,
        beat_phase_value,
    )
    spectral_override_margin = (
        float(chosen_spectral["score"])
        - float(beat_spectral["score"])
    )
    spectral_beat_delta_ms = (
        abs(
            (
                (spectral_phase - beat_phase_value + 0.5 * period)
                % period
            )
            - 0.5 * period
        )
        * 1000.0
    )
    flux_peak = _flux_peak_for_bpm(
        flux,
        frames_per_second,
        base_s,
        start_s,
        end_s,
        chosen_bpm,
    )
    beat_phase_ok = bool(
        beat_phase["count"] > 0
        and beat_phase["median_abs_ms"] <= 35.0
        and beat_phase["p90_abs_ms"] <= 85.0
    )
    prefer_spectral = bool(
        chosen_spectral["good"]
        and (
            not beat_phase_ok
            or spectral_beat_delta_ms <= SPECTRAL_BEAT_CONSISTENCY_MS
            or (
                spectral_override_margin
                >= SPECTRAL_OVERRIDE_MARGIN
            )
        )
    )
    if red_peak["good"]:
        phase = float(red_peak["phase_s"])
        phase_source = "red_peak"
        alignment = {
            "ok": True,
            "mode": "red_peak",
            "count": int(red_peak["count"]),
            "median_abs_ms": 0.0,
            "p90_abs_ms": 0.0,
            "max_abs_ms": 0.0,
            "peak_ratio": float(red_peak["peak_ratio"]),
            "z_score": float(red_peak["z_score"]),
            "bar_start_energy_ratio": float(
                red_peak["bar_start_energy_ratio"]
            ),
            "good": True,
        }
    elif prefer_spectral:
        phase = spectral_phase
        phase_source = "spectral"
        alignment = {
            "ok": True,
            "mode": "spectral",
            "count": int(chosen_spectral["count"]),
            "median_abs_ms": 0.0,
            "p90_abs_ms": 0.0,
            "max_abs_ms": 0.0,
            "spectral_score": round(
                float(chosen_spectral["score"]),
                4,
            ),
            "contrasts": dict(
                chosen_spectral.get("contrasts") or {}
            ),
            "good": True,
        }
    elif beat_phase_ok:
        phase = float(beat_phase["phase_s"])
        phase_source = "beats"
        alignment = {
            "ok": True,
            "mode": "beats",
            "count": int(beat_phase["count"]),
            "median_abs_ms": float(beat_phase["median_abs_ms"]),
            "p90_abs_ms": float(beat_phase["p90_abs_ms"]),
            "max_abs_ms": float(beat_phase["max_abs_ms"]),
            "good": True,
        }
    elif chosen_spectral["good"]:
        phase = spectral_phase
        phase_source = "spectral"
        alignment = {
            "ok": True,
            "mode": "spectral",
            "count": int(chosen_spectral["count"]),
            "median_abs_ms": 0.0,
            "p90_abs_ms": 0.0,
            "max_abs_ms": 0.0,
            "spectral_score": round(
                float(chosen_spectral["score"]),
                4,
            ),
            "contrasts": dict(
                chosen_spectral.get("contrasts") or {}
            ),
            "good": True,
        }
    elif flux_peak is not None:
        phase = float(flux_peak["peak_phase_s"])
        phase_source = "flux"
        verify = _flux_peak_for_bpm(
            flux,
            frames_per_second,
            base_s,
            start_s,
            end_s,
            chosen_bpm,
            reference_global_s=phase,
        )
        shift_ms = (
            abs(float(verify["shift_s"])) * 1000.0
            if verify is not None
            else 9999.0
        )
        sharpness = (
            float(verify["sharpness"])
            if verify is not None
            else 0.0
        )
        alignment = {
            "ok": True,
            "mode": "flux",
            "count": int(flux_peak["grid_count"]),
            "median_abs_ms": round(shift_ms, 2),
            "p90_abs_ms": round(shift_ms, 2),
            "max_abs_ms": round(shift_ms, 2),
            "sharpness": round(sharpness, 3),
            "flux_score": round(float(best["flux_score"]), 4),
            "spectral_score": round(
                float(chosen_spectral["score"]),
                4,
            ),
            "good": bool(
                sharpness >= 1.30
                and shift_ms <= 25.0
                and float(chosen_spectral["score"]) >= 0.12
            ),
        }
    else:
        phase = float(beat_phase["phase_s"])
        phase_source = "beats"
        alignment = {
            "ok": True,
            "mode": "beats",
            "count": int(beat_phase["count"]),
            "median_abs_ms": float(beat_phase["median_abs_ms"]),
            "p90_abs_ms": float(beat_phase["p90_abs_ms"]),
            "max_abs_ms": float(beat_phase["max_abs_ms"]),
            "good": beat_phase_ok,
        }
    marker = {
        "position_s": float(
            ((phase % period) + serato_offset_s) % period
        ),
        "bpm": float(chosen_bpm),
    }
    return {
        "bpm": float(chosen_bpm),
        "phase_s": float(phase % period),
        "phase_source": phase_source,
        "marker": marker,
        "alignment": alignment,
        "evaluations": evaluations,
        "spectral_phase_s": float(
            chosen_spectral["phase_s"]
        ),
        "spectral_score": float(chosen_spectral["score"]),
        "spectral_good": bool(chosen_spectral["good"]),
        "beat_spectral_score": round(
            float(beat_spectral["score"]),
            4,
        ),
        "spectral_override_margin": round(
            float(spectral_override_margin),
            4,
        ),
        "spectral_beat_delta_ms": round(spectral_beat_delta_ms, 2),
        "red_peak": red_peak,
        "main_start_s": start_s,
        "main_end_s": end_s,
    }


def _quantized_variable_segments(
    profile: dict[str, Any],
) -> list[dict[str, Any]]:
    dominant = float(profile["dominant_bpm"])
    selected: list[dict[str, Any]] = []
    for run in sorted(
        profile.get("runs") or [],
        key=lambda item: float(item["start_s"]),
    ):
        bpm = _snap_half_step(float(run["bpm"]))
        if not 60.0 <= bpm <= 200.0:
            continue
        dominant_run = (
            abs(float(run["bpm"]) - dominant)
            < MIN_VARIABLE_DELTA_BPM
        )
        if not (
            float(run["duration"]) >= MIN_VARIABLE_RUN_SECONDS
            or (
                dominant_run
                and float(run["duration"]) >= 10.0
            )
        ):
            continue
        if (
            selected
            and abs(float(selected[-1]["bpm"]) - bpm) <= 0.51
            and float(run["start_s"])
            - float(selected[-1]["end_s"])
            <= RUN_MERGE_GAP_SECONDS
        ):
            selected[-1]["end_s"] = max(
                float(selected[-1]["end_s"]),
                float(run["end_s"]),
            )
        else:
            selected.append(
                {
                    "start_s": float(run["start_s"]),
                    "end_s": float(run["end_s"]),
                    "bpm": float(bpm),
                    "grid_multiplier": float(
                        run.get("grid_multiplier") or 1.0
                    ),
                }
            )
    return selected


def _build_sparse_variable_grid(
    path: Path,
    beat_data: dict[str, Any],
    raw_beats: list[float],
    profile: dict[str, Any],
    serato_offset_s: float,
) -> dict[str, Any] | None:
    segments = _quantized_variable_segments(profile)
    if len(segments) < 2:
        return None
    bpms = [float(segment["bpm"]) for segment in segments]
    if max(bpms) - min(bpms) < MIN_VARIABLE_DELTA_BPM:
        return None
    plan_segments = [
        {
            "start_s": float(segment["start_s"]),
            "end_s": float(segment["end_s"]),
            "bpm": float(segment["bpm"]),
            "phase": 0.0,
        }
        for segment in segments
    ]
    plan = neural_grid.build_neural_grid_plan(
        path,
        plan_segments,
        beat_data,
    )
    built = neural_grid.build_markers_from_plan(
        plan,
        serato_offset_s,
    )
    markers = list(built["markers"])
    if not markers or len(markers) > beatgrid.MAX_MARKERS:
        return None
    target_beats = _raw_beats_in_runs(raw_beats, segments)
    metrics = _alignment_metrics(
        markers,
        target_beats,
        serato_offset_s,
    )
    if metrics.get("ok"):
        metrics["good"] = bool(
            float(metrics["median_abs_ms"]) <= 35.0
            and float(metrics["p90_abs_ms"]) <= 85.0
        )
    plan_segments_out = [
        {
            "start_s": float(segment["start_s"]),
            "end_s": float(segment["end_s"]),
            "duration": max(
                0.0,
                float(segment["end_s"]) - float(segment["start_s"]),
            ),
            "bpm": round(float(segment["bpm"]), 2),
            "grid_multiplier": 1.0,
        }
        for segment in plan.get("segments") or []
    ]
    label_values: list[float] = []
    for segment in plan_segments_out:
        bpm = float(segment["bpm"])
        if label_values and abs(bpm - label_values[-1]) <= 1.0:
            continue
        label_values.append(bpm)
    return {
        "markers": markers,
        "target_beats": target_beats,
        "metrics": metrics,
        "target_bpm": float(markers[-1]["bpm"]),
        "tempo_runs": plan_segments_out,
        "bpm_label": "→".join(
            _format_bpm(value) for value in label_values
        ),
    }


def _track_diagnostics(
    path: Path,
    bpm_override: float | None = None,
) -> dict[str, Any]:
    path = path.expanduser().resolve()
    if not path.is_file():
        return {"ok": False, "reason": "file_missing", "path": str(path)}
    if path.suffix.lower() != ".mp3":
        return {
            "ok": False,
            "reason": "unsupported_format",
            "path": str(path),
        }
    raw = id3.read_geob(path, beatgrid.BEATGRID_GEOB)
    if raw is None:
        return {
            "ok": False,
            "reason": "not_analyzed_by_serato",
            "path": str(path),
        }
    existing = beatgrid.parse_beatgrid(raw)
    existing_markers = list(existing.get("markers") or [])
    existing_grid_bpm = (
        float(existing_markers[-1].get("bpm") or 0.0)
        if existing_markers
        else 0.0
    )
    tbpm = float(beatgrid._serato_bpm(path) or 0.0)
    beat_data = neural_grid.infer_beats(path)
    raw_beats = [
        float(value) for value in beat_data.get("beats") or []
    ]
    profile = analyze_beat_profile(raw_beats)
    if not profile.get("ok"):
        return {
            "ok": False,
            "reason": str(profile.get("reason") or "analysis_failed"),
            "path": str(path),
            "existing_bpm": existing_grid_bpm,
            "serato_bpm": tbpm,
        }

    offset_info = neural_grid.mp3_serato_offset_info(path)
    serato_offset = float(offset_info["offset_s"])
    variable_grid = None
    if profile.get("variable"):
        variable_grid = _build_sparse_variable_grid(
            path,
            beat_data,
            raw_beats,
            profile,
            serato_offset,
        )
    constant_plan: dict[str, Any] | None = None
    if variable_grid is None:
        try:
            constant_plan = _choose_constant_marker(
                path,
                profile,
                raw_beats,
                existing_grid_bpm,
                serato_offset,
                bpm_override=bpm_override,
            )
        except Exception as exc:
            return {
                "ok": False,
                "reason": "constant_grid_plan_failed",
                "error": str(exc),
                "path": str(path),
                "existing_bpm": existing_grid_bpm,
                "serato_bpm": tbpm,
            }
        classification = "constant"
        proposed_markers = [constant_plan["marker"]]
        target_bpm = float(constant_plan["bpm"])
        dominant_runs = _dominant_runs(profile)
        if not dominant_runs:
            dominant_runs = sorted(
                profile.get("runs") or [],
                key=lambda item: float(item["duration"]),
                reverse=True,
            )[:1]
        target_beats = _raw_beats_in_runs(raw_beats, dominant_runs)
        proposed_metrics = dict(constant_plan["alignment"])
        tempo_confidence = (
            "high" if proposed_metrics.get("good") else "medium"
        )
        tempo_runs = list(profile.get("runs") or [])
        bpm_label = _format_bpm(target_bpm)
        verification_mode = f"constant_{constant_plan['phase_source']}"
    else:
        classification = "variable"
        proposed_markers = list(variable_grid["markers"])
        target_bpm = float(variable_grid["target_bpm"])
        target_beats = list(variable_grid["target_beats"])
        proposed_metrics = dict(variable_grid["metrics"])
        tempo_confidence = str(
            profile.get("confidence") or "medium"
        )
        tempo_runs = list(variable_grid["tempo_runs"])
        bpm_label = str(variable_grid["bpm_label"] or "")
        verification_mode = "variable_sparse"
    if not proposed_markers:
        return {
            "ok": False,
            "reason": "empty_proposed_grid",
            "path": str(path),
            "existing_bpm": existing_grid_bpm,
            "serato_bpm": tbpm,
        }
    if (
        classification == "constant"
        and constant_plan is not None
        and constant_plan.get("phase_source") in {
            "spectral",
            "red_peak",
        }
    ):
        existing_metrics = _constant_phase_alignment_metrics(
            existing_markers,
            proposed_markers[0],
            serato_offset,
            target_bpm,
        )
    else:
        existing_metrics = _alignment_metrics(
            existing_markers,
            target_beats,
            serato_offset,
        )
    expected_marker_bpm = (
        float(proposed_markers[-1].get("bpm") or target_bpm)
        if proposed_markers
        else target_bpm
    )
    bpm_delta = abs(existing_grid_bpm - target_bpm)
    marker_anchor_shifted = False
    if (
        classification == "constant"
        and len(existing_markers) == 1
        and len(proposed_markers) == 1
    ):
        marker_anchor_shifted = _marker_anchor_requires_shift(
            path,
            existing_markers,
            proposed_markers[0],
            serato_offset,
            target_bpm,
        )
    constant_marker_matches = False
    if (
        classification == "constant"
        and len(existing_markers) == 1
        and len(proposed_markers) == 1
        and bpm_delta <= 0.005
        and not marker_anchor_shifted
    ):
        marker_match = _constant_phase_alignment_metrics(
            existing_markers,
            proposed_markers[0],
            serato_offset,
            target_bpm,
        )
        marker_median = marker_match.get("median_abs_ms")
        constant_marker_matches = bool(
            marker_match.get("ok")
            and marker_median is not None
            and float(marker_median) <= 5.0
        )
    reasons: list[str] = []
    existing_median = (
        9999.0
        if existing_metrics.get("median_abs_ms") is None
        else float(existing_metrics["median_abs_ms"])
    )
    existing_p90 = (
        9999.0
        if existing_metrics.get("p90_abs_ms") is None
        else float(existing_metrics["p90_abs_ms"])
    )
    proposed_median = (
        9999.0
        if proposed_metrics.get("median_abs_ms") is None
        else float(proposed_metrics["median_abs_ms"])
    )
    proposed_p90 = (
        9999.0
        if proposed_metrics.get("p90_abs_ms") is None
        else float(proposed_metrics["p90_abs_ms"])
    )
    if (
        classification == "constant"
        and len(existing_markers) > 1
        and len(proposed_markers) == 1
    ):
        reasons.append("marker_jitter")
    if marker_anchor_shifted:
        reasons.append("marker_anchor")
    if (
        not constant_marker_matches
        and existing_median > REPAIR_PHASE_MEDIAN_MS
        and existing_median
        >= proposed_median + REPAIR_PHASE_IMPROVEMENT_MS
    ):
        reasons.append("grid_phase")
    if (
        not constant_marker_matches
        and existing_p90 > REPAIR_PHASE_P90_MS
        and existing_p90
        >= proposed_p90 + REPAIR_PHASE_P90_IMPROVEMENT_MS
    ):
        reasons.append("grid_drift")
    if bpm_delta > EXISTING_OK_BPM_DELTA:
        reasons.append("bpm_mismatch")
    if (
        classification == "constant"
        and existing_grid_bpm > 0.0
        and _is_half_step(target_bpm)
        and not _is_half_step(existing_grid_bpm)
        and abs(existing_grid_bpm - target_bpm) > 0.005
    ):
        reasons.append("bpm_precision")
    if classification == "variable" and len(existing_markers) <= 1:
        reasons.append("variable_grid_missing")
    proposed_good = bool(
        proposed_metrics.get("ok")
        and proposed_metrics.get("good")
        and len(proposed_markers) <= beatgrid.MAX_MARKERS
    )
    if not proposed_good:
        reasons.append("proposed_not_verified")
    return {
        "ok": True,
        "path": str(path),
        "suffix": path.suffix.lower(),
        "serato_bpm": round(tbpm, 2),
        "existing_bpm": round(existing_grid_bpm, 2),
        "target_bpm": round(target_bpm, 2),
        "dominant_bpm": round(float(profile["dominant_bpm"]), 2),
        "bpm_label": bpm_label,
        "classification": classification,
        "tempo_confidence": tempo_confidence,
        "tempo_runs": [
            {
                "start_s": round(float(run["start_s"]), 2),
                "end_s": round(float(run["end_s"]), 2),
                "duration": round(float(run["duration"]), 2),
                "bpm": round(float(run["bpm"]), 2),
                "grid_multiplier": float(
                    run.get("grid_multiplier") or 1.0
                ),
            }
            for run in tempo_runs
        ],
        "unstable_sections": [
            {
                "start_s": round(float(run["start_s"]), 2),
                "end_s": round(float(run["end_s"]), 2),
                "duration": round(float(run["duration"]), 2),
                "bpm": round(float(run["bpm"]), 2),
            }
            for run in profile.get("unstable_sections") or []
        ],
        "existing_marker_count": len(existing_markers),
        "existing_alignment": existing_metrics,
        "proposed_marker_count": len(proposed_markers),
        "proposed_alignment": proposed_metrics,
        "needs_repair": bool(reasons) or not proposed_good,
        "repair_reasons": reasons,
        "footer": int(existing.get("footer") or 0),
        "serato_offset_ms": round(serato_offset * 1000.0, 2),
        "proposed_good": proposed_good,
        "verification_mode": verification_mode,
        "_proposed_markers": proposed_markers,
        "_target_beats": target_beats,
        "_serato_offset_s": serato_offset,
        "_expected_marker_bpm": expected_marker_bpm,
        "_constant_plan": constant_plan,
    }


def _public_result(result: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in result.items()
        if not key.startswith("_")
    }


def _backup_mp3(path: Path, backup_dir: Path) -> Path:
    target_dir = backup_dir / "mp3"
    target_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:10]
    target = target_dir / f"{path.stem}.{digest}{path.suffix}"
    shutil.copy2(path, target)
    return target


def _markers_match(
    expected: list[dict[str, Any]],
    actual: list[dict[str, Any]],
) -> bool:
    if len(expected) != len(actual):
        return False
    for wanted, found in zip(expected, actual):
        if (
            abs(
                float(wanted.get("position_s") or 0.0)
                - float(found.get("position_s") or 0.0)
            )
            > 0.003
        ):
            return False
        if "bpm" in wanted:
            if (
                abs(
                    float(wanted.get("bpm") or 0.0)
                    - float(found.get("bpm") or 0.0)
                )
                > 0.02
            ):
                return False
        elif int(wanted.get("beats_till_next") or 0) != int(
            found.get("beats_till_next") or 0
        ):
            return False
    return True


def _apply_track_grid(
    result: dict[str, Any],
    backup_dir: Path | None,
    force: bool = False,
) -> dict[str, Any]:
    if not result.get("ok"):
        return result
    if not force and not result.get("needs_repair"):
        result["status"] = "already_ok"
        result["written"] = False
        result["rolled_back"] = False
        return result
    path = Path(str(result["path"]))
    markers = list(result.get("_proposed_markers") or [])
    if not markers:
        result["status"] = "error"
        result["error"] = "missing_proposed_markers"
        return result
    encoded = beatgrid.serialize_beatgrid(
        markers,
        footer=int(result.get("footer") or 0),
    )
    backup_path: Path | None = None
    if backup_dir is not None:
        backup_path = _backup_mp3(path, backup_dir)
    id3.replace_geob(path, beatgrid.BEATGRID_GEOB, encoded)
    expected_marker_bpm = float(
        result.get("_expected_marker_bpm")
        or result.get("target_bpm")
        or 0.0
    )
    try:
        bpm_tags.update_embedded_bpm(
            path,
            expected_marker_bpm,
        )
    except Exception as exc:
        if backup_path is not None:
            shutil.copy2(backup_path, path)
        result["status"] = "error"
        result["error"] = f"bpm_tag_write_failed: {exc}"
        result["backup_path"] = str(backup_path) if backup_path else ""
        return result
    neural_grid.refresh_cached_signature(path)

    new_raw = id3.read_geob(path, beatgrid.BEATGRID_GEOB)
    verification: dict[str, Any] = {
        "ok": False,
        "reason": "readback_failed",
    }
    if new_raw is not None:
        new_markers = beatgrid.parse_beatgrid(new_raw)["markers"]
        verification_mode = str(
            result.get("verification_mode") or ""
        )
        if verification_mode in {
            "constant_flux",
            "constant_red_peak",
            "constant_spectral",
        }:
            verification = dict(
                result.get("proposed_alignment") or {}
            )
            verification["mode"] = verification_mode.removeprefix(
                "constant_"
            )
        else:
            verification = _alignment_metrics(
                new_markers,
                list(result.get("_target_beats") or []),
                float(result.get("_serato_offset_s") or 0.0),
            )
            if verification.get("ok"):
                median_value = verification.get("median_abs_ms")
                p90_value = verification.get("p90_abs_ms")
                verification["good"] = bool(
                    median_value is not None
                    and p90_value is not None
                    and float(median_value) <= 35.0
                    and float(p90_value) <= 85.0
                )
        readback_bpm = (
            float(new_markers[-1].get("bpm") or 0.0)
            if new_markers
            else 0.0
        )
        verification["grid_bpm"] = round(readback_bpm, 2)
        verification["target_bpm"] = round(
            expected_marker_bpm,
            2,
        )
        verification["bpm_matches"] = bool(
            abs(
                readback_bpm
                - expected_marker_bpm
            )
            <= 0.05
        )
        verification["markers_match"] = _markers_match(
            markers,
            new_markers,
        )
    verified = bool(
        verification.get("ok")
        and verification.get("good")
        and verification.get("bpm_matches")
        and verification.get("markers_match")
        and bool(result.get("proposed_good"))
    )
    result["verification"] = verification
    result["backup_path"] = str(backup_path) if backup_path else ""
    if not verified:
        if backup_path is not None:
            shutil.copy2(backup_path, path)
            neural_grid.refresh_cached_signature(path)
        result["status"] = "rolled_back"
        result["written"] = False
        result["rolled_back"] = True
        return result
    result["status"] = "rewritten"
    result["written"] = True
    result["rolled_back"] = False
    return result


def _resolve_master_assets(
    conn: sqlite3.Connection,
) -> dict[str, list[tuple[int, str, float]]]:
    locations = recommendations._resolve_locations(conn)
    rows = conn.execute(
        """
        SELECT id, portable_id, location_id, bpm
        FROM asset
        WHERE is_missing = 0
          AND portable_id NOT LIKE 'streaming://%'
        """
    ).fetchall()
    by_path: dict[str, list[tuple[int, str, float]]] = {}
    for asset_id, portable_id, location_id, bpm in rows:
        raw_portable = str(portable_id or "")
        file_path = recommendations._resolve_track_path(
            raw_portable,
            int(location_id or 0),
            locations,
        )
        if not file_path:
            continue
        try:
            resolved = str(Path(file_path).expanduser().resolve())
        except OSError:
            resolved = str(file_path)
        by_path.setdefault(resolved, []).append(
            (
                int(asset_id),
                raw_portable,
                float(bpm or 0.0),
            )
        )
    return by_path


def _update_database_bpms(
    updates: dict[str, float],
) -> dict[str, Any]:
    if not updates:
        return {
            "ok": True,
            "updated": 0,
            "assets": 0,
            "backups": [],
        }
    if serato_sync.is_serato_running():
        return {
            "ok": False,
            "reason": "serato_running",
            "updated": 0,
            "assets": 0,
            "backups": [],
        }
    with serato_sync.serato_write_lock():
        backups = [
            str(path)
            for path in serato_sync.backup_databases()
        ]
        master_conn = sqlite3.connect(
            config.SERATO_MASTER_DB,
            timeout=10,
        )
        root_conn = sqlite3.connect(
            config.SERATO_ROOT_DB,
            timeout=10,
        )
        try:
            serato_sync._register_master_functions(master_conn)
            serato_sync._register_master_functions(root_conn)
            assets_by_path = _resolve_master_assets(master_conn)
            root_revision = serato_sync._root_revision(root_conn)
            master_conn.execute("BEGIN IMMEDIATE")
            root_conn.execute("BEGIN IMMEDIATE")
            updated_paths = 0
            updated_assets = 0
            for raw_path, new_bpm in updates.items():
                assets = assets_by_path.get(raw_path, [])
                if not assets:
                    continue
                updated_paths += 1
                for asset_id, portable_id, _old_bpm in assets:
                    master_conn.execute(
                        "UPDATE asset SET bpm = ? WHERE id = ?",
                        (new_bpm, asset_id),
                    )
                    root_conn.execute(
                        """
                        UPDATE asset
                        SET bpm = ?, revision = ?
                        WHERE portable_id = ?
                        """,
                        (new_bpm, root_revision, portable_id),
                    )
                    if portable_id:
                        master_conn.execute(
                            """
                            UPDATE history_entry
                            SET bpm = ?
                            WHERE portable_id = ?
                            """,
                            (new_bpm, portable_id),
                        )
                    updated_assets += 1
            if updated_assets:
                serato_sync._bump_location_revision(master_conn)
                serato_sync._sync_root_revision(root_conn, master_conn)
            root_conn.commit()
            master_conn.commit()
            return {
                "ok": True,
                "updated": updated_paths,
                "assets": updated_assets,
                "backups": backups,
            }
        except Exception:
            root_conn.rollback()
            master_conn.rollback()
            raise
        finally:
            root_conn.close()
            master_conn.close()


def _update_variable_index(
    results: list[dict[str, Any]],
) -> dict[str, Any]:
    path = config.VARIABLE_TRACKS_FILE
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
    else:
        payload = {}
    tracks = (
        dict(payload.get("tracks") or {})
        if isinstance(payload, dict)
        else {}
    )
    changed = False
    for result in results:
        if result.get("status") not in {"rewritten", "already_ok"}:
            continue
        raw_path = str(result.get("path") or "")
        if not raw_path:
            continue
        if (
            result.get("classification") == "variable"
            and result.get("tempo_confidence") == "high"
        ):
            runs = [
                run
                for run in result.get("tempo_runs") or []
                if float(run.get("duration") or 0.0) >= 5.0
            ]
            bpms = [
                float(run.get("bpm") or 0.0)
                for run in runs
                if float(run.get("bpm") or 0.0) > 0
            ]
            if bpms:
                label = str(result.get("bpm_label") or "")
                track_meta = result.get("track") or {}
                tracks[raw_path] = {
                    "path": raw_path,
                    "title": str(
                        track_meta.get("title")
                        or Path(raw_path).stem
                    ),
                    "artist": str(track_meta.get("artist") or ""),
                    "album": str(track_meta.get("album") or ""),
                    "serato_bpm": float(
                        result.get("existing_bpm") or 0.0
                    ),
                    "bpm_min": float(min(bpms)),
                    "bpm_max": float(max(bpms)),
                    "bpm_before": float(bpms[0]),
                    "bpm_after": float(bpms[-1]),
                    "bpm_label": label,
                    "bpm_path": label,
                    "confidence": str(
                        result.get("tempo_confidence") or "high"
                    ),
                    "segments": runs,
                }
                changed = True
        elif (
            result.get("classification") == "constant"
            and result.get("tempo_confidence") == "high"
        ):
            if raw_path in tracks:
                tracks.pop(raw_path, None)
                changed = True
    if not changed:
        return {
            "updated": False,
            "count": len(tracks),
        }
    revision = int(payload.get("revision") or 0) + 1
    output = {
        "revision": revision,
        "updated_at": time.time(),
        "min_span_bpm": float(beatgrid.MIN_DYNAMIC_SPAN_BPM),
        "count": len(tracks),
        "tracks": tracks,
    }
    _write_json_atomic(config.VARIABLE_TRACKS_FILE, output)
    lines = [
        f"变速歌曲清单（共 {len(tracks)} 首）",
        f"判定阈值：稳定阶段 BPM 跨度 ≥ {beatgrid.MIN_DYNAMIC_SPAN_BPM:g}",
        "",
    ]
    ordered = sorted(
        tracks.values(),
        key=lambda item: (
            str(item.get("artist") or "").casefold(),
            str(item.get("title") or "").casefold(),
            str(item.get("path") or "").casefold(),
        ),
    )
    for index, item in enumerate(ordered, 1):
        artist = str(item.get("artist") or "")
        title = str(item.get("title") or Path(str(item["path"])).stem)
        name = f"{artist} - {title}" if artist else title
        lines.append(
            f"{index}. {name} [{item.get('bpm_label') or '--'} BPM]"
        )
        lines.append(f"   {item['path']}")
    config.VARIABLE_TRACKS_REPORT_FILE.parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    config.VARIABLE_TRACKS_REPORT_FILE.write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8",
    )
    return {
        "updated": True,
        "count": len(tracks),
    }


def diagnose_paths(
    paths: list[Path],
    metadata_by_path: dict[str, dict[str, Any]] | None = None,
    bpm_overrides: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    metadata_by_path = metadata_by_path or {}
    bpm_overrides = bpm_overrides or {}
    folded_overrides = {
        str(key).strip().casefold(): float(value)
        for key, value in bpm_overrides.items()
        if float(value or 0.0) > 0
    }
    results: list[dict[str, Any]] = []
    for raw_path in paths:
        path = raw_path.expanduser().resolve()
        track = metadata_by_path.get(str(path))
        override = None
        keys = [
            str(path),
            path.name,
            path.stem,
            str((track or {}).get("title") or ""),
        ]
        for key in keys:
            if not key:
                continue
            if key in bpm_overrides:
                override = float(bpm_overrides[key])
                break
            folded = folded_overrides.get(key.strip().casefold())
            if folded is not None:
                override = folded
                break
        result = _track_diagnostics(path, bpm_override=override)
        if track:
            result["track"] = track
        results.append(result)
    return results


def repair_paths(
    paths: list[Path],
    apply: bool = False,
    force: bool = False,
    backup_dir: Path | None = None,
    metadata_by_path: dict[str, dict[str, Any]] | None = None,
    bpm_overrides: dict[str, float] | None = None,
) -> dict[str, Any]:
    if apply and serato_sync.is_serato_running():
        return {
            "ok": False,
            "reason": "serato_running",
            "error": "请先完全退出 Serato，再写入 BeatGrid 和 BPM。",
            "results": [],
        }
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_root = (
        backup_dir
        if backup_dir is not None
        else config.BACKUP_DIR / f"beatgrid-doctor-{stamp}"
    )
    results = diagnose_paths(
        paths,
        metadata_by_path,
        bpm_overrides=bpm_overrides,
    )
    summary = {
        "rewritten": 0,
        "already_ok": 0,
        "rolled_back": 0,
        "constant": 0,
        "variable": 0,
        "bpm_updated_db": 0,
        "errors": 0,
    }
    db_updates: dict[str, float] = {}
    if apply:
        for result in results:
            updated = _apply_track_grid(
                result,
                backup_root,
                force=force,
            )
            if updated.get("status") in {"rewritten", "already_ok"}:
                db_updates[str(updated["path"])] = float(
                    updated["target_bpm"]
                )
    else:
        for result in results:
            if result.get("ok"):
                result["status"] = (
                    "needs_repair"
                    if result.get("needs_repair") or force
                    else "already_ok"
                )
                result["written"] = False
                result["rolled_back"] = False
    db_result: dict[str, Any] = {
        "ok": True,
        "updated": 0,
        "assets": 0,
        "backups": [],
    }
    if apply and db_updates:
        try:
            db_result = _update_database_bpms(db_updates)
        except Exception as exc:
            db_result = {
                "ok": False,
                "reason": "database_write_failed",
                "error": str(exc),
                "updated": 0,
                "assets": 0,
                "backups": [],
            }
    variable_update = (
        _update_variable_index(results)
        if apply
        else {"updated": False, "count": -1}
    )
    for result in results:
        status = result.get("status")
        if status == "rewritten":
            summary["rewritten"] += 1
        elif status == "already_ok":
            summary["already_ok"] += 1
        elif status == "rolled_back":
            summary["rolled_back"] += 1
        elif status == "error" or not result.get("ok"):
            summary["errors"] += 1
        if result.get("classification") == "variable":
            summary["variable"] += 1
        elif result.get("classification") == "constant":
            summary["constant"] += 1
    summary["bpm_updated_db"] = int(db_result.get("updated") or 0)
    output = {
        "ok": bool(
            summary["errors"] == 0
            and summary["rolled_back"] == 0
            and db_result.get("ok")
        ),
        "apply": bool(apply),
        "count": len(results),
        "backup_root": str(backup_root) if apply else "",
        "summary": summary,
        "database": db_result,
        "variable_index": variable_update,
        "results": [_public_result(result) for result in results],
    }
    if apply:
        backup_root.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(backup_root / "summary.json", output)
    return output


def _artist_tracks(artists: list[str]) -> list[dict[str, Any]]:
    import re

    conn = recommendations._connect_readonly(config.SERATO_MASTER_DB)
    try:
        locations = recommendations._resolve_locations(conn)
        rows = conn.execute(
            """
            SELECT portable_id, location_id, file_name, artist, name,
                   album, bpm, key, dj_play_count
            FROM asset
            WHERE is_missing = 0
              AND portable_id NOT LIKE 'streaming://%'
            """
        ).fetchall()
    finally:
        conn.close()
    patterns = [
        re.compile(rf"\b{re.escape(artist)}\b", re.IGNORECASE)
        for artist in artists
        if artist
    ]
    tracks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        artist = str(row[3] or "")
        if not any(pattern.search(artist) for pattern in patterns):
            continue
        file_path = recommendations._resolve_track_path(
            str(row[0] or ""),
            int(row[1] or 0),
            locations,
        )
        if not file_path:
            continue
        path = Path(file_path).expanduser()
        try:
            resolved = str(path.resolve())
            if not path.is_file() or resolved in seen:
                continue
        except OSError:
            continue
        seen.add(resolved)
        tracks.append(
            {
                "file_path": resolved,
                "file_name": str(row[2] or path.name),
                "title": str(row[4] or row[2] or path.stem),
                "artist": artist,
                "album": str(row[5] or ""),
                "bpm": float(row[6] or 0.0),
                "key": str(row[7] or ""),
                "play_count": int(row[8] or 0),
            }
        )
    tracks.sort(
        key=lambda item: (
            item["artist"].casefold(),
            item["title"].casefold(),
            item["file_path"].casefold(),
        )
    )
    return tracks


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Diagnose and repair Serato BeatGrid phase, BPM, and variable tempo."
        )
    )
    parser.add_argument("--artist")
    parser.add_argument("--paths", nargs="*", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--backup-dir", type=Path)
    parser.add_argument("--bpm-overrides", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    metadata_by_path: dict[str, dict[str, Any]] = {}
    if args.paths:
        paths = [path.expanduser().resolve() for path in args.paths]
    elif args.artist:
        artists = [
            value.strip()
            for value in args.artist.split(",")
            if value.strip()
        ]
        tracks = _artist_tracks(artists)
        paths = [
            Path(track["file_path"]).expanduser().resolve()
            for track in tracks
        ]
        metadata_by_path = {
            str(Path(track["file_path"]).expanduser().resolve()): track
            for track in tracks
        }
    else:
        parser.error("Specify --artist or --paths")
        return 2
    if not paths:
        output = {
            "ok": True,
            "apply": bool(args.apply),
            "count": 0,
            "summary": {},
            "results": [],
        }
    else:
        bpm_overrides: dict[str, float] = {}
        if args.bpm_overrides is not None:
            raw_overrides = json.loads(
                args.bpm_overrides.read_text(encoding="utf-8")
            )
            if isinstance(raw_overrides, dict):
                bpm_overrides = {
                    str(key): float(value)
                    for key, value in raw_overrides.items()
                    if float(value or 0.0) > 0
                }
        output = repair_paths(
            paths,
            apply=args.apply,
            force=args.force,
            backup_dir=args.backup_dir,
            metadata_by_path=metadata_by_path,
            bpm_overrides=bpm_overrides,
        )
    if args.json:
        print(json.dumps(output, ensure_ascii=False))
    else:
        mode = "APPLY" if output.get("apply") else "DIAGNOSE"
        print(
            f"[{mode}] count={output.get('count', 0)} "
            f"summary={output.get('summary', {})}"
        )
        for result in output.get("results") or []:
            existing = result.get("existing_alignment") or {}
            proposed = result.get("proposed_alignment") or {}
            print(
                f"{result.get('status', 'error'):11} "
                f"old={result.get('existing_bpm', 0):6.2f} "
                f"new={result.get('target_bpm', 0):6.2f} "
                f"old_ms={existing.get('median_abs_ms', 9999):6.1f}/"
                f"{existing.get('p90_abs_ms', 9999):6.1f} "
                f"new_ms={proposed.get('median_abs_ms', 9999):6.1f}/"
                f"{proposed.get('p90_abs_ms', 9999):6.1f} "
                f"{result.get('classification', '?'):8} "
                f"{Path(str(result.get('path') or '')).name}"
            )
    return 0 if output.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
