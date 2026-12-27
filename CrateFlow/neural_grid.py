from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import time
from pathlib import Path
from typing import Any

import beatgrid
import config
import id3


BEAT_THIS_MODEL = "final0"
BEAT_THIS_CACHE_VERSION = 2
BEAT_THIS_CACHE_FILE = config.STATE_DIR / "beat_this_cache.json"
BEAT_THIS_SAMPLE_RATE = 22050
BEAT_THIS_TORCH_HOME = config.TORCH_MODEL_DIR

_MODEL: Any = None


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as dst:
        json.dump(payload, dst, ensure_ascii=False, indent=2)
    temporary.replace(path)


def _file_signature(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return int(stat.st_size), int(stat.st_mtime_ns)


def mp3_serato_offset_info(path: Path) -> dict[str, Any]:
    """Compute Serato's MP3 decoder delay relative to a trimmed decoder.

    Adapted from Zerouone01/serato-neural-prep (MIT):
    https://github.com/Zerouone01/serato-neural-prep
    """
    if path.suffix.lower() != ".mp3":
        return {
            "offset_s": 0.0,
            "sample_rate": 0,
            "has_xing": False,
            "encoder_delay": 0,
        }
    with path.open("rb") as src:
        header = src.read(10)
        audio_offset = 0
        if header[:3] == b"ID3":
            audio_offset = 10 + (
                ((header[6] & 0x7F) << 21)
                | ((header[7] & 0x7F) << 14)
                | ((header[8] & 0x7F) << 7)
                | (header[9] & 0x7F)
            )
            if header[5] & 0x10:
                audio_offset += 10
        src.seek(audio_offset)
        chunk = src.read(4096)
    mp3_rate = 48000
    samples_per_frame = 1152
    for index in range(len(chunk) - 4):
        if (
            chunk[index] == 0xFF
            and (chunk[index + 1] & 0xE0) == 0xE0
        ):
            version = (chunk[index + 1] >> 3) & 3
            rate_index = (chunk[index + 2] >> 2) & 3
            if version in (0, 2, 3) and rate_index < 3:
                mp3_rate = {
                    3: [44100, 48000, 32000],
                    2: [22050, 24000, 16000],
                    0: [11025, 12000, 8000],
                }[version][rate_index]
                samples_per_frame = 1152 if version == 3 else 576
                break
    xing_index = chunk.find(b"Xing")
    if xing_index < 0:
        xing_index = chunk.find(b"Info")
    has_xing = xing_index >= 0
    encoder_delay = 576 if has_xing else 0
    if has_xing:
        for tag in (b"LAME", b"Lavf", b"Lavc"):
            position = chunk.find(tag, xing_index, xing_index + 200)
            if position >= 0 and position + 24 <= len(chunk):
                encoder_delay = (
                    (chunk[position + 21] << 4)
                    | (chunk[position + 22] >> 4)
                )
                break
    samples = (
        (samples_per_frame if has_xing else 0)
        + encoder_delay
        + 529
    )
    return {
        "offset_s": float(samples) / float(mp3_rate),
        "sample_rate": int(mp3_rate),
        "has_xing": bool(has_xing),
        "encoder_delay": int(encoder_delay),
    }


def _load_cache() -> dict[str, Any]:
    if not BEAT_THIS_CACHE_FILE.is_file():
        return {
            "version": BEAT_THIS_CACHE_VERSION,
            "model": BEAT_THIS_MODEL,
            "tracks": {},
        }
    try:
        payload = json.loads(BEAT_THIS_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {
            "version": BEAT_THIS_CACHE_VERSION,
            "model": BEAT_THIS_MODEL,
            "tracks": {},
        }
    # Migrate the legacy path -> {beats, downbeats} cache produced during
    # model validation so the 13 songs do not need an immediate re-inference.
    if (
        isinstance(payload, dict)
        and "tracks" not in payload
        and any(
            isinstance(value, dict)
            and "beats" in value
            and "downbeats" in value
            for value in payload.values()
        )
    ):
        migrated: dict[str, Any] = {}
        for raw_path, value in payload.items():
            if not (
                isinstance(value, dict)
                and "beats" in value
                and "downbeats" in value
            ):
                continue
            path = Path(str(raw_path))
            if not path.is_file():
                continue
            size, mtime_ns = _file_signature(path)
            migrated[str(path.resolve())] = {
                "size": size,
                "mtime_ns": mtime_ns,
                "model": BEAT_THIS_MODEL,
                "beats": [float(item) for item in value["beats"]],
                "downbeats": [float(item) for item in value["downbeats"]],
                "inferred_at": time.time(),
            }
        return {
            "version": BEAT_THIS_CACHE_VERSION,
            "model": BEAT_THIS_MODEL,
            "tracks": migrated,
        }
    if not isinstance(payload, dict):
        payload = {}
    payload["version"] = BEAT_THIS_CACHE_VERSION
    payload["model"] = BEAT_THIS_MODEL
    if not isinstance(payload.get("tracks"), dict):
        payload["tracks"] = {}
    return payload


def _get_model() -> Any:
    global _MODEL
    if _MODEL is not None:
        return _MODEL
    BEAT_THIS_TORCH_HOME.mkdir(parents=True, exist_ok=True)
    os.environ["TORCH_HOME"] = str(BEAT_THIS_TORCH_HOME)
    from beat_this.inference import Audio2Beats

    _MODEL = Audio2Beats(
        checkpoint_path=BEAT_THIS_MODEL,
        device="cpu",
        float16=False,
        dbn=False,
    )
    return _MODEL


def infer_beats(path: Path, force: bool = False) -> dict[str, Any]:
    path = path.expanduser().resolve()
    cache = _load_cache()
    tracks = cache.setdefault("tracks", {})
    size, mtime_ns = _file_signature(path)
    entry = tracks.get(str(path))
    if (
        not force
        and isinstance(entry, dict)
        and entry.get("model") == BEAT_THIS_MODEL
        and int(entry.get("size") or 0) == size
        and int(entry.get("mtime_ns") or 0) == mtime_ns
        and entry.get("beats")
        and entry.get("downbeats")
    ):
        return entry

    import librosa

    samples, sample_rate = librosa.load(
        str(path),
        sr=BEAT_THIS_SAMPLE_RATE,
        mono=True,
    )
    beats, downbeats = _get_model()(samples, sample_rate)
    beats_list = [
        float(value)
        for value in beats
        if math.isfinite(float(value))
    ]
    downbeat_list = [
        float(value)
        for value in downbeats
        if math.isfinite(float(value))
    ]
    if len(beats_list) < 8:
        raise ValueError("Beat This! found too few beats")
    entry = {
        "size": size,
        "mtime_ns": mtime_ns,
        "model": BEAT_THIS_MODEL,
        "beats": beats_list,
        "downbeats": downbeat_list,
        "inferred_at": time.time(),
    }
    tracks[str(path)] = entry
    cache["updated_at"] = time.time()
    _write_json_atomic(BEAT_THIS_CACHE_FILE, cache)
    return entry


def refresh_cached_signature(path: Path) -> None:
    """Keep neural results after only BeatGrid/title tag bytes are rewritten."""
    path = path.expanduser().resolve()
    cache = _load_cache()
    entry = cache.get("tracks", {}).get(str(path))
    if not isinstance(entry, dict) or not entry.get("beats"):
        return
    size, mtime_ns = _file_signature(path)
    entry["size"] = size
    entry["mtime_ns"] = mtime_ns
    cache["updated_at"] = time.time()
    _write_json_atomic(BEAT_THIS_CACHE_FILE, cache)


def _local_scale(raw_beats: Any, target_bpm: float) -> float:
    import numpy as np

    if len(raw_beats) < 3:
        return 1.0
    intervals = np.diff(np.asarray(raw_beats, dtype=float))
    intervals = intervals[intervals > 0.1]
    if not len(intervals):
        return 1.0
    raw_bpm = 60.0 / float(np.median(intervals))
    return min(
        (0.5, 1.0, 2.0),
        key=lambda scale: abs(
            math.log(max(1e-6, raw_bpm * scale / target_bpm))
        ),
    )


def _normalize_beats(raw_beats: Any, scale: float) -> Any:
    import numpy as np

    raw = np.asarray(raw_beats, dtype=float)
    if len(raw) < 2:
        return raw
    if scale == 2.0:
        return np.sort(
            np.concatenate([raw, 0.5 * (raw[:-1] + raw[1:])])
        )
    if scale == 0.5:
        return raw[::2]
    return raw


def _spectral_flux_curve(
    samples: Any,
    sample_rate: int,
) -> tuple[Any, float]:
    """Return a normalized ~1 ms transient-onset curve for BeatGrid timing."""
    import numpy as np
    from scipy.signal import stft

    hop_length = max(1, int(round(float(sample_rate) / 1002.2727)))
    nperseg = 256 if int(sample_rate) <= 22050 else 512
    freqs, _times, spectrum = stft(
        np.asarray(samples, dtype=float),
        fs=int(sample_rate),
        nperseg=nperseg,
        noverlap=nperseg - hop_length,
        window="hann",
        boundary="zeros",
        padded=True,
    )
    usable = (freqs >= 180.0) & (
        freqs <= min(12000.0, float(sample_rate) * 0.5 - 1e-6)
    )
    magnitude = np.power(np.abs(spectrum[usable, :]), 0.7)
    if magnitude.shape[1] < 3:
        return np.zeros(0, dtype=float), float(sample_rate) / hop_length
    flux = np.maximum(
        0.0,
        magnitude[:, 2:] - magnitude[:, :-2],
    ).mean(axis=0)
    flux = np.concatenate(
        [np.zeros(2, dtype=float), np.asarray(flux, dtype=float)]
    )
    frame_count = min(len(flux), len(samples) // hop_length)
    flux = flux[:frame_count]
    scale = float(np.percentile(flux, 98.0)) if len(flux) else 0.0
    if scale > 1e-9:
        flux = flux / scale
    return flux, float(sample_rate) / float(hop_length)


def _fold_flux_cycle(
    flux: Any,
    frames_per_second: float,
    reference_s: float,
    period_s: float,
    start_s: float,
    end_s: float,
) -> tuple[Any | None, int, int]:
    import numpy as np

    if period_s <= 0 or len(flux) == 0:
        return None, 0, 0
    bin_count = int(round(period_s * frames_per_second))
    if bin_count < 8:
        return None, 0, bin_count // 2
    half = bin_count // 2
    first = int(math.ceil((start_s - reference_s) / period_s))
    last = int(math.floor((end_s - reference_s) / period_s))
    if last < first + 4:
        return None, 0, half
    centers = np.round(
        (
            reference_s
            + np.arange(first, last + 1, dtype=float) * period_s
        )
        * frames_per_second
    ).astype(int)
    valid = (centers - half >= 0) & (
        centers - half + bin_count <= len(flux)
    )
    centers = centers[valid]
    if len(centers) < 6:
        return None, 0, half
    offsets = np.arange(bin_count, dtype=int)
    indices = centers[:, None] - half + offsets[None, :]
    curve = np.asarray(flux[indices].mean(axis=0), dtype=float)
    return curve, len(centers), half


def _flux_bpm_score(
    flux: Any,
    frames_per_second: float,
    reference_s: float,
    bpm: float,
    start_s: float,
    end_s: float,
) -> tuple[float, float]:
    import numpy as np

    period = 60.0 / float(bpm)
    midpoint = 0.5 * (start_s + end_s)
    first, _first_count, _half = _fold_flux_cycle(
        flux,
        frames_per_second,
        reference_s,
        period,
        start_s,
        midpoint,
    )
    second, _second_count, _half = _fold_flux_cycle(
        flux,
        frames_per_second,
        reference_s,
        period,
        midpoint,
        end_s,
    )
    if first is None or second is None or len(first) != len(second):
        return -1.0, 999.0
    combined = 0.5 * (first + second)
    size = len(combined)
    correlation = np.fft.irfft(
        np.fft.rfft(second) * np.conj(np.fft.rfft(first)),
        n=size,
    )
    shift = int(np.argmax(correlation))
    if shift > size // 2:
        shift -= size
    drift_ms = float(shift) * 1000.0 / frames_per_second
    sharpness = float(
        np.max(combined) / (float(np.median(combined)) + 1e-9)
    )
    score = sharpness * math.exp(-((drift_ms / 12.0) ** 2))
    return float(score), float(drift_ms)


def _flux_peak_shift(
    curve: Any,
    frames_per_second: float,
    half: int,
) -> tuple[float, float, float]:
    import numpy as np

    median = float(np.median(curve)) + 1e-9
    full_index = int(np.argmax(curve))
    full_shift = (full_index - half) / frames_per_second
    window = min(
        max(1, int(round(0.090 * frames_per_second))),
        max(1, half - 2),
    )
    local_start = max(0, half - window)
    local_end = min(len(curve), half + window + 1)
    local_index = local_start + int(
        np.argmax(curve[local_start:local_end])
    )
    local_shift = (local_index - half) / frames_per_second
    if (
        curve[full_index] > curve[local_index] * 1.35
        and abs(full_shift) > 0.090
    ):
        chosen = full_index
        shift = full_shift
    else:
        chosen = local_index
        shift = local_shift
    return (
        float(shift),
        float(curve[chosen] / median),
        float(curve[local_index] / median),
    )


def _robust_line_fit(
    x_values: Any,
    y_values: Any,
) -> tuple[float, float, Any, Any]:
    import numpy as np

    x = np.asarray(x_values, dtype=float)
    y = np.asarray(y_values, dtype=float)
    mask = np.ones(len(x), dtype=bool)
    intercept = float(y[0])
    slope = 0.0
    for threshold in (0.060, 0.035, 0.022, 0.014):
        if int(np.sum(mask)) < 4:
            break
        design = np.vstack([np.ones(int(np.sum(mask))), x[mask]]).T
        coefficients, _residuals, _rank, _singular = np.linalg.lstsq(
            design,
            y[mask],
            rcond=None,
        )
        intercept = float(coefficients[0])
        slope = float(coefficients[1])
        residuals = y - (intercept + slope * x)
        new_mask = np.abs(residuals) <= threshold
        if int(np.sum(new_mask)) >= max(4, int(len(x) * 0.60)):
            mask = new_mask
    design = np.vstack([np.ones(int(np.sum(mask))), x[mask]]).T
    coefficients, _residuals, _rank, _singular = np.linalg.lstsq(
        design,
        y[mask],
        rcond=None,
    )
    intercept = float(coefficients[0])
    slope = float(coefficients[1])
    residuals = y - (intercept + slope * x)
    return intercept, slope, mask, residuals


def _polish_segment_flux_windows(
    segment: dict[str, Any],
    flux: Any,
    frames_per_second: float,
    duration: float,
) -> dict[str, Any]:
    import numpy as np

    bpm = float(segment["bpm"])
    period = 60.0 / bpm
    phase = float(segment["phase"]) % period
    usable_start = max(float(segment["start_s"]) + 1.5, 0.25)
    usable_end = min(float(segment["end_s"]) - 1.5, duration - 0.25)
    window_seconds = 32.0 * period
    audit: dict[str, Any] = {
        "applied": False,
        "reason": "too_few_windows",
        "windows": 0,
        "inliers": 0,
        "bpm_before": bpm,
        "bpm_after": bpm,
        "phase_shift_ms": 0.0,
        "p90_before_ms": 0.0,
        "p90_after_ms": 0.0,
    }
    if usable_end - usable_start < 5.0 * window_seconds:
        return audit

    times: list[float] = []
    shifts: list[float] = []
    cursor = usable_start
    while cursor + window_seconds <= usable_end + 1e-6:
        curve, _count, half = _fold_flux_cycle(
            flux,
            frames_per_second,
            phase,
            period,
            cursor,
            cursor + window_seconds,
        )
        if curve is not None:
            shift_s, sharpness, _local = _flux_peak_shift(
                curve,
                frames_per_second,
                half,
            )
            if sharpness >= 1.75:
                times.append(cursor + 0.5 * window_seconds)
                shifts.append(shift_s)
        cursor += window_seconds
    if len(times) < 5:
        audit["windows"] = len(times)
        return audit

    time_values = np.asarray(times, dtype=float)
    shift_values = np.asarray(shifts, dtype=float)
    beat_indices = (time_values - phase) / period
    intercept, slope, mask, residuals = _robust_line_fit(
        beat_indices,
        shift_values,
    )
    p90_before = float(np.percentile(np.abs(shift_values), 90.0))
    p90_after = float(np.percentile(np.abs(residuals), 90.0))
    total_drift = abs(slope) * float(beat_indices[-1] - beat_indices[0])
    audit.update(
        {
            "windows": len(times),
            "inliers": int(np.sum(mask)),
            "p90_before_ms": p90_before * 1000.0,
            "p90_after_ms": p90_after * 1000.0,
        }
    )
    new_period = period + slope
    if (
        p90_before <= 0.010
        or p90_after > p90_before * 0.82
        or total_drift < 0.006
        or not (0.95 * period <= new_period <= 1.05 * period)
    ):
        audit["reason"] = "drift_below_threshold"
        return audit

    new_bpm = 60.0 / new_period
    new_phase = (phase + intercept) % new_period
    segment["bpm"] = float(new_bpm)
    segment["phase"] = float(new_phase)
    audit.update(
        {
            "applied": True,
            "reason": "window_drift_corrected",
            "bpm_before": bpm,
            "bpm_after": float(new_bpm),
            "phase_shift_ms": float(intercept * 1000.0),
            "total_drift_ms": float(total_drift * 1000.0),
        }
    )
    return audit


def _refine_segment_with_flux(
    segment: dict[str, Any],
    flux: Any,
    frames_per_second: float,
    duration: float,
) -> dict[str, Any]:
    import numpy as np

    initial_bpm = float(segment["bpm"])
    initial_phase = float(segment["phase"]) % (60.0 / initial_bpm)
    start_s = float(segment["start_s"])
    end_s = float(segment["end_s"])
    usable_start = max(start_s + 1.5, 0.25)
    usable_end = min(end_s - 1.5, duration - 0.25)
    audit: dict[str, Any] = {
        "applied": False,
        "reason": "short_segment",
        "bpm_before": initial_bpm,
        "bpm_after": initial_bpm,
        "phase_shift_ms": 0.0,
        "drift_ms": 0.0,
        "score": 0.0,
        "sharpness": 0.0,
    }
    if usable_end <= usable_start:
        return audit

    midpoint = 0.5 * (start_s + end_s)
    initial_period = 60.0 / initial_bpm
    reference_s = (
        initial_phase
        + round((midpoint - initial_phase) / initial_period) * initial_period
    )
    refine_bpm = (usable_end - usable_start) >= 8.0 * initial_period
    best_bpm = initial_bpm
    best_score = -1.0
    best_drift = 999.0

    if refine_bpm:
        for delta in np.arange(-0.25, 0.2501, 0.005):
            candidate = float(round(initial_bpm + float(delta), 4))
            score, drift = _flux_bpm_score(
                flux,
                frames_per_second,
                reference_s,
                candidate,
                usable_start,
                usable_end,
            )
            if score > best_score:
                best_bpm = candidate
                best_score = score
                best_drift = drift
        coarse_bpm = best_bpm
        for candidate in np.arange(
            coarse_bpm - 0.025,
            coarse_bpm + 0.0251,
            0.001,
        ):
            score, drift = _flux_bpm_score(
                flux,
                frames_per_second,
                reference_s,
                float(candidate),
                usable_start,
                usable_end,
            )
            if score > best_score:
                best_bpm = float(candidate)
                best_score = score
                best_drift = drift

        snap_candidates = [
            float(round(best_bpm)),
            float(round(best_bpm * 2.0) / 2.0),
        ]
        for snap_bpm in snap_candidates:
            if abs(best_bpm - snap_bpm) > 0.07:
                continue
            score, drift = _flux_bpm_score(
                flux,
                frames_per_second,
                reference_s,
                snap_bpm,
                usable_start,
                usable_end,
            )
            if abs(drift) <= 3.5 and score >= best_score * 0.94:
                best_bpm = snap_bpm
                best_score = score
                best_drift = drift
                break

    best_period = 60.0 / best_bpm
    curve, _count, half = _fold_flux_cycle(
        flux,
        frames_per_second,
        reference_s,
        best_period,
        usable_start,
        usable_end,
    )
    if curve is None:
        segment["bpm"] = best_bpm
        segment["flux_refine"] = audit
        return audit

    shift_s, sharpness, _local_sharpness = _flux_peak_shift(
        curve,
        frames_per_second,
        half,
    )
    audit.update(
        {
            "bpm_after": float(best_bpm),
            "drift_ms": float(best_drift),
            "score": float(best_score),
            "sharpness": float(sharpness),
        }
    )
    if sharpness >= 1.75:
        refined_phase = (reference_s + shift_s) % best_period
        segment["bpm"] = float(best_bpm)
        segment["phase"] = float(refined_phase)
        audit["applied"] = True
        audit["reason"] = "flux_aligned"
        audit["phase_shift_ms"] = float(shift_s * 1000.0)
        audit["window_refine"] = _polish_segment_flux_windows(
            segment,
            flux,
            frames_per_second,
            duration,
        )
    else:
        segment["bpm"] = float(best_bpm)
        segment["phase"] = float(initial_phase % best_period)
        audit["reason"] = "low_flux_sharpness"
    segment["flux_refine"] = audit
    return audit


def _refine_segment_phase(
    segment: dict[str, Any],
    raw_beats: Any,
) -> tuple[float, float, float, int]:
    import numpy as np

    bpm = float(segment["bpm"])
    period = 60.0 / bpm
    start_s = float(segment["start_s"])
    end_s = float(segment["end_s"])
    raw = np.asarray(raw_beats, dtype=float)
    local = raw[(raw >= start_s - 1.5) & (raw <= end_s + 1.5)]
    if len(local) < 3:
        local = raw
    scale = _local_scale(local, bpm)
    normalized = _normalize_beats(local, scale)
    core = normalized[
        (normalized >= start_s + 0.4)
        & (normalized <= end_s - 0.4)
    ]
    if len(core) < 6:
        core = normalized[
            (normalized >= start_s)
            & (normalized <= end_s)
        ]
    if len(core) < 2:
        return (
            float(segment["phase"]) % period,
            scale,
            0.0,
            0,
        )
    angles = 2.0 * np.pi * (core % period) / period
    coherence = float(abs(np.mean(np.exp(1j * angles))))
    initial = float(
        (np.angle(np.mean(np.exp(1j * angles))) / (2.0 * np.pi) * period)
        % period
    )
    indices = np.round((core - initial) / period)
    bases = core - indices * period
    residuals = (
        (bases - initial + period / 2.0) % period
    ) - period / 2.0
    inliers = np.abs(residuals) <= 0.06
    if int(np.sum(inliers)) >= 3:
        phase = float(np.median(bases[inliers]) % period)
        coherence = float(abs(np.mean(np.exp(1j * angles[inliers]))))
    else:
        phase = initial
    return phase, scale, coherence, len(core)


def _downbeat_residue(
    segment: dict[str, Any],
    raw_downbeats: Any,
    phase: float,
) -> dict[str, Any]:
    import numpy as np

    period = 60.0 / float(segment["bpm"])
    start_s = float(segment["start_s"])
    end_s = float(segment["end_s"])
    votes: dict[int, float] = {}
    residuals: list[float] = []
    for downbeat in np.asarray(raw_downbeats, dtype=float):
        if downbeat < start_s - 0.2 or downbeat > end_s + 0.2:
            continue
        index = int(round((downbeat - phase) / period))
        residual = float(downbeat - (phase + index * period))
        if abs(residual) > max(0.060, 0.14 * period):
            continue
        residue = index % 4
        weight = 1.0 / (1.0 + 8.0 * abs(residual) / period)
        votes[residue] = votes.get(residue, 0.0) + weight
        residuals.append(residual)
    if not votes:
        return {
            "residue": None,
            "consistency": 0.0,
            "count": 0,
            "median_residual_ms": 0.0,
        }
    residue, best_weight = max(votes.items(), key=lambda item: item[1])
    total_weight = sum(votes.values())
    return {
        "residue": int(residue),
        "consistency": float(best_weight / total_weight),
        "count": len(residuals),
        "median_residual_ms": float(np.median(residuals) * 1000.0),
    }


def _grid_beats(
    phase: float,
    bpm: float,
    start_s: float,
    end_s: float,
) -> Any:
    import numpy as np

    period = 60.0 / bpm
    first = int(math.ceil((start_s - phase) / period - 1e-9))
    last = int(math.floor((end_s - phase) / period + 1e-9))
    if last < first:
        return np.empty(0, dtype=float)
    return phase + np.arange(first, last + 1, dtype=float) * period


def _previous_old_beat(
    phase: float,
    bpm: float,
    time_s: float,
) -> tuple[float, float, float]:
    period = 60.0 / bpm
    # Treat a closely aligned old beat as the same musical beat. A fixed
    # 20 ms guard is too brittle after MP3-offset and transient calibration
    # move the old grid by ~10 ms; the preceding beat then looks like a
    # spurious 30 ms transition.
    same_beat_guard = min(0.055, 0.15 * period)
    index = int(math.floor((time_s - same_beat_guard - phase) / period))
    return (
        phase + index * period,
        float(index),
        period,
    )


def _transition_candidates(
    old_segment: dict[str, Any],
    new_segment: dict[str, Any],
    boundary_s: float,
    duration: float,
    old_offset: int,
    global_residue: int,
    new_residue: int | None,
    search_periods: float = 4.0,
) -> list[dict[str, Any]]:
    import numpy as np

    old_bpm = float(old_segment["bpm"])
    new_bpm = float(new_segment["bpm"])
    old_phase = float(old_segment["phase"])
    new_phase = float(new_segment["phase"])
    old_period = 60.0 / old_bpm
    new_period = 60.0 / new_bpm
    candidates = _grid_beats(
        new_phase,
        new_bpm,
        max(0.0, boundary_s - search_periods * new_period),
        min(duration, boundary_s + search_periods * new_period),
    )
    if not len(candidates):
        candidates = np.asarray(
            [
                beatgrid._first_beat_at_or_after(
                    new_phase,
                    new_bpm,
                    boundary_s,
                )
            ]
        )
    rows: list[dict[str, Any]] = []
    for candidate in candidates:
        candidate_s = float(candidate)
        previous_old, previous_old_index, _ = _previous_old_beat(
            old_phase,
            old_bpm,
            candidate_s,
        )
        new_index = int(round((candidate_s - new_phase) / new_period))
        new_offset = (
            int(previous_old_index)
            + old_offset
            + 1
            - new_index
        )
        stage_global_residue = (
            (new_residue + new_offset) % 4
            if new_residue is not None
            else global_residue
        )
        gap = candidate_s - previous_old
        gap_ok = (
            0.18 <= gap <= 0.70
            or abs(gap - old_period) <= 0.05
            or abs(gap - new_period) <= 0.05
        )
        rows.append(
            {
                "start_s": candidate_s,
                "previous_old_s": previous_old,
                "old_offset": new_offset,
                "gap_s": gap,
                "gap_ok": bool(gap_ok),
                "matches_bar_phase": bool(
                    stage_global_residue == global_residue
                ),
                "stage_global_residue": int(stage_global_residue),
            }
        )
    return rows


def _score_transition(
    row: dict[str, Any],
    old_segment: dict[str, Any],
    new_segment: dict[str, Any],
    boundary_s: float,
    envelope: Any,
    envelope_times: Any,
    duration: float,
) -> float:
    import numpy as np

    old_phase = float(old_segment["phase"])
    new_phase = float(new_segment["phase"])
    old_bpm = float(old_segment["bpm"])
    new_bpm = float(new_segment["bpm"])
    new_period = 60.0 / new_bpm
    candidate = float(row["start_s"])
    old_beats = _grid_beats(
        old_phase,
        old_bpm,
        max(0.0, boundary_s - 4.0),
        max(0.0, candidate - 1e-5),
    )
    new_beats = _grid_beats(
        new_phase,
        new_bpm,
        candidate,
        min(duration, boundary_s + 4.0),
    )
    combined = np.concatenate([old_beats, new_beats])
    if len(combined):
        alignment = float(
            np.mean(
                np.interp(
                    combined,
                    envelope_times,
                    envelope,
                    left=0.0,
                    right=0.0,
                )
            )
        )
    else:
        alignment = 0.0
    score = alignment - 0.18 * abs(candidate - boundary_s) / new_period
    gap = float(row["gap_s"])
    old_period = 60.0 / old_bpm
    natural_gap = (
        abs(gap - old_period) <= 0.05
        or abs(gap - new_period) <= 0.05
    )
    if not row["gap_ok"]:
        score -= 3.0
    elif not natural_gap and (gap < 0.26 or gap > 0.72):
        score -= 0.8
    return float(score)


def _nearest_grid_beat(
    phase: float,
    bpm: float,
    time_s: float,
) -> tuple[int, float, float]:
    period = 60.0 / bpm
    index = int(round((time_s - phase) / period))
    grid_time = phase + index * period
    return index, float(grid_time), float(time_s - grid_time)


def build_neural_grid_plan(
    path: Path,
    segments: list[dict[str, Any]],
    beat_data: dict[str, Any],
) -> dict[str, Any]:
    import numpy as np

    path = path.expanduser().resolve()
    plan_segments = [copy.deepcopy(segment) for segment in segments]
    raw_beats = np.asarray(beat_data.get("beats") or [], dtype=float)
    raw_downbeats = np.asarray(
        beat_data.get("downbeats") or [],
        dtype=float,
    )
    if not len(segments):
        raise ValueError("no tempo segments")

    for segment in plan_segments:
        phase, scale, coherence, beat_count = _refine_segment_phase(
            segment,
            raw_beats,
        )
        segment["phase"] = phase
        segment["neural_scale"] = scale
        segment["neural_coherence"] = coherence
        segment["neural_beat_count"] = beat_count
        segment["downbeat"] = _downbeat_residue(
            segment,
            raw_downbeats,
            phase,
        )

    stage0 = plan_segments[0]
    stage0_period = 60.0 / float(stage0["bpm"])
    stage0_residue = stage0["downbeat"]["residue"]
    if stage0_residue is None:
        stage0_residue = 0
    global_residue = int(stage0_residue)

    accepted_downbeats: list[tuple[float, int, float]] = []
    for downbeat in raw_downbeats:
        if downbeat < -0.05:
            continue
        index, grid_time, residual = _nearest_grid_beat(
            float(stage0["phase"]),
            float(stage0["bpm"]),
            float(downbeat),
        )
        if (
            grid_time >= -0.002
            and abs(residual) <= max(0.060, 0.14 * stage0_period)
            and index % 4 == global_residue
        ):
            accepted_downbeats.append(
                (float(grid_time), index, float(downbeat))
            )

    if accepted_downbeats:
        anchor0, anchor_index, _ = min(
            accepted_downbeats,
            key=lambda item: item[0],
        )
        # Anchor the entire track to the first real bar-1 downbeat. This makes
        # a sparse pickup beat before the drop land on a normal beat line, not
        # on a bar line.
        stage0["phase"] = float(anchor0 % stage0_period)
        stage0["downbeat"] = _downbeat_residue(
            stage0,
            raw_downbeats,
            float(stage0["phase"]),
        )
        new_residue = stage0["downbeat"]["residue"]
        if new_residue is not None:
            global_residue = int(new_residue)
        anchor0 = max(0.0, float(anchor0))
    else:
        first_index = int(
            math.ceil((0.0 - float(stage0["phase"])) / stage0_period - 1e-9)
        )
        while first_index % 4 != global_residue:
            first_index += 1
        anchor0 = max(
            0.0,
            float(stage0["phase"]) + first_index * stage0_period,
        )

    samples, sample_rate = beatgrid._load_analysis_samples(path, 22050)
    duration = float(len(samples) / sample_rate)
    flux, flux_fps = _spectral_flux_curve(samples, sample_rate)
    for segment in plan_segments:
        _refine_segment_with_flux(
            segment,
            flux,
            flux_fps,
            duration,
        )
        segment["downbeat"] = _downbeat_residue(
            segment,
            raw_downbeats,
            float(segment["phase"]),
        )

    stage0 = plan_segments[0]
    refined_period = 60.0 / float(stage0["bpm"])
    refined_residue = stage0["downbeat"]["residue"]
    if refined_residue is not None:
        global_residue = int(refined_residue)
    anchor_index = int(
        round((float(anchor0) - float(stage0["phase"])) / refined_period)
    )
    residue_adjustment = (global_residue - anchor_index) % 4
    if residue_adjustment > 2:
        residue_adjustment -= 4
    anchor_index += residue_adjustment
    anchor0 = float(stage0["phase"]) + anchor_index * refined_period
    if anchor0 < 0.004:
        anchor0 = 0.004

    envelope, frames_per_second = beatgrid._analysis_envelope(
        samples,
        sample_rate,
        beatgrid.ANALYSIS_HOP_LENGTH,
        2048,
        smooth_sigma=1.5,
    )
    envelope_times = np.arange(len(envelope), dtype=float) / frames_per_second

    transitions: list[dict[str, Any]] = []
    old_offset = 0
    for index in range(1, len(plan_segments)):
        old_segment = plan_segments[index - 1]
        new_segment = plan_segments[index]
        boundary_s = 0.5 * (
            float(old_segment["end_s"]) + float(new_segment["start_s"])
        )
        new_residue = new_segment["downbeat"]["residue"]
        rows = _transition_candidates(
            old_segment,
            new_segment,
            boundary_s,
            duration,
            old_offset,
            global_residue,
            new_residue,
        )
        if not any(
            row["matches_bar_phase"] and row["gap_ok"]
            for row in rows
        ):
            expanded = _transition_candidates(
                old_segment,
                new_segment,
                boundary_s,
                duration,
                old_offset,
                global_residue,
                new_residue,
                search_periods=13.0,
            )
            expanded_aligned = [
                row
                for row in expanded
                if row["matches_bar_phase"] and row["gap_ok"]
            ]
            if expanded_aligned:
                before_boundary = [
                    row
                    for row in expanded_aligned
                    if row["start_s"] <= boundary_s
                ]
                rows = before_boundary or expanded_aligned
        for row in rows:
            row["score"] = _score_transition(
                row,
                old_segment,
                new_segment,
                boundary_s,
                envelope,
                envelope_times,
                duration,
            )
        aligned = [
            row
            for row in rows
            if row["matches_bar_phase"] and row["gap_ok"]
        ]
        phase_ok = [
            row for row in rows if row["matches_bar_phase"]
        ]
        gap_ok_rows = [row for row in rows if row["gap_ok"]]
        pool = aligned or phase_ok or gap_ok_rows or rows
        chosen = max(pool, key=lambda row: row["score"])
        new_segment["start_s"] = float(chosen["start_s"])
        old_segment["end_s"] = float(chosen["start_s"])
        old_segment["last_beat_s"] = float(chosen["previous_old_s"])
        old_offset = int(chosen["old_offset"])
        new_segment["old_offset"] = old_offset
        transitions.append(
            {
                "to_stage": index,
                "boundary_s": boundary_s,
                "start_s": float(chosen["start_s"]),
                "previous_old_s": float(chosen["previous_old_s"]),
                "gap_s": float(chosen["gap_s"]),
                "stage_global_residue": int(
                    chosen["stage_global_residue"]
                ),
                "bar_phase_aligned": bool(
                    chosen["matches_bar_phase"] and chosen["gap_ok"]
                ),
            }
        )

    plan_segments[0]["marker_start_s"] = float(anchor0)
    for index in range(1, len(plan_segments)):
        plan_segments[index]["marker_start_s"] = float(
            plan_segments[index]["start_s"]
        )

    return {
        "path": str(path),
        "duration": duration,
        "global_bar_residue": int(global_residue),
        "anchor0_s": float(anchor0),
        "segments": plan_segments,
        "transitions": transitions,
    }


def build_markers_from_plan(
    plan: dict[str, Any],
    serato_offset_s: float,
) -> dict[str, Any]:
    markers: list[dict[str, Any]] = []
    tempo_segments: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []
    segments = plan["segments"]
    for index, segment in enumerate(segments):
        bpm = float(segment["bpm"])
        period = 60.0 / bpm
        start_ext = float(segment["marker_start_s"])
        position = start_ext + serato_offset_s
        if index == len(segments) - 1:
            markers.append(
                {
                    "position_s": float(position),
                    "bpm": float(bpm),
                }
            )
            tempo_segments.append(
                {
                    "start_s": float(position),
                    "end_s": float(plan["duration"] + serato_offset_s),
                    "bpm": float(bpm),
                }
            )
            continue

        next_start_ext = float(
            segments[index + 1]["marker_start_s"]
        )
        next_position = next_start_ext + serato_offset_s
        last_beat_ext = float(segment["last_beat_s"])
        intervals = int(round((last_beat_ext - start_ext) / period))
        gap = next_start_ext - last_beat_ext
        if intervals <= 0:
            total_beats = max(
                1,
                int(round((next_start_ext - start_ext) / period)),
            )
            actual_bpm = total_beats * 60.0 / (
                next_start_ext - start_ext
            )
            markers.append(
                {
                    "position_s": float(position),
                    "beats_till_next": int(total_beats),
                }
            )
            tempo_segments.append(
                {
                    "start_s": float(position),
                    "end_s": float(next_position),
                    "bpm": float(actual_bpm),
                }
            )
            continue

        aligned_next_beat = abs(gap - period) <= 0.008
        if aligned_next_beat:
            total_beats = intervals + 1
            actual_bpm = total_beats * 60.0 / (
                next_start_ext - start_ext
            )
            markers.append(
                {
                    "position_s": float(position),
                    "beats_till_next": int(total_beats),
                }
            )
            tempo_segments.append(
                {
                    "start_s": float(position),
                    "end_s": float(next_position),
                    "bpm": float(actual_bpm),
                }
            )
        else:
            bridge_position = last_beat_ext + serato_offset_s
            actual_bpm = intervals * 60.0 / (
                last_beat_ext - start_ext
            )
            markers.append(
                {
                    "position_s": float(position),
                    "beats_till_next": int(intervals),
                }
            )
            markers.append(
                {
                    "position_s": float(bridge_position),
                    "beats_till_next": 1,
                }
            )
            transitions.append(
                {
                    "from_s": float(bridge_position),
                    "to_s": float(next_position),
                    "bpm": float(60.0 / max(1e-6, gap)),
                }
            )
            tempo_segments.append(
                {
                    "start_s": float(position),
                    "end_s": float(bridge_position),
                    "bpm": float(actual_bpm),
                }
            )
    return {
        "markers": markers,
        "tempo_segments": tempo_segments,
        "transitions": transitions,
    }


def analyze_and_write_grid(
    path: Path,
    segments: list[dict[str, Any]] | None = None,
    dry_run: bool = False,
    backup_dir: Path | None = None,
    force_infer: bool = False,
    auto_only: bool = False,
) -> dict[str, Any]:
    import shutil

    path = path.expanduser().resolve()
    if not path.is_file():
        return {"ok": False, "reason": "file_missing", "path": str(path)}
    if path.suffix.lower() != ".mp3":
        return {
            "ok": False,
            "reason": "unsupported_format",
            "path": str(path),
        }
    existing_raw = id3.read_geob(path, beatgrid.BEATGRID_GEOB)
    if existing_raw is None:
        return {
            "ok": False,
            "reason": "not_analyzed_by_serato",
            "path": str(path),
        }
    existing = beatgrid.parse_beatgrid(existing_raw)
    footer = int(existing.get("footer") or 0)
    if auto_only and segments is None:
        serato_bpm = beatgrid._serato_bpm(path)
        quick = beatgrid._analyze_audio(
            path,
            serato_bpm,
            quick=True,
        )
        quick_bpms = [
            float(segment.get("bpm") or 0.0)
            for segment in quick.get("segments") or []
            if 45.0 <= float(segment.get("bpm") or 0.0) <= 220.0
        ]
        span = (
            max(quick_bpms) - min(quick_bpms)
            if len(quick_bpms) >= 2
            else 0.0
        )
        if len(quick_bpms) < 2 or span < beatgrid.MIN_DYNAMIC_SPAN_BPM:
            return {
                "ok": True,
                "path": str(path),
                "auto_only": True,
                "written": False,
                "reason": "constant_tempo",
                "bpm_avg": float(quick.get("tempo") or 0.0),
                "tempo_span": float(span),
                "marker_count": 0,
            }
    if segments is None:
        analyzed = beatgrid._analyze_audio(
            path,
            beatgrid._serato_bpm(path),
        )
        segments = list(analyzed.get("segments") or [])
    if not segments:
        return {
            "ok": False,
            "reason": "no_tempo_segments",
            "path": str(path),
        }

    beat_data = infer_beats(path, force=force_infer)
    plan = build_neural_grid_plan(path, segments, beat_data)
    offset_info = mp3_serato_offset_info(path)
    serato_offset = float(offset_info["offset_s"])
    built = build_markers_from_plan(plan, serato_offset)
    markers = built["markers"]
    if len(markers) > beatgrid.MAX_MARKERS:
        return {
            "ok": False,
            "reason": "too_many_markers",
            "path": str(path),
        }
    positions = [float(marker["position_s"]) for marker in markers]
    if any(
        positions[index] <= positions[index - 1]
        for index in range(1, len(positions))
    ):
        return {
            "ok": False,
            "reason": "markers_not_increasing",
            "path": str(path),
            "markers": markers,
        }
    encoded = beatgrid.serialize_beatgrid(markers, footer=footer)
    result = {
        "ok": True,
        "path": str(path),
        "dry_run": bool(dry_run),
        "written": False,
        "auto_only": bool(auto_only),
        "serato_offset_ms": serato_offset * 1000.0,
        "serato_offset_info": offset_info,
        "anchor0_s": float(plan["anchor0_s"] + serato_offset),
        "global_bar_residue": int(plan["global_bar_residue"]),
        "marker_count": len(markers),
        "markers": markers,
        "tempo_segments": built["tempo_segments"],
        "transitions": built["transitions"],
        "beat_this_delta": {
            "segments": [
                {
                    "start_s": float(segment["start_s"]),
                    "end_s": float(segment["end_s"]),
                    "bpm": float(segment["bpm"]),
                    "phase": float(segment["phase"]),
                    "scale": float(segment["neural_scale"]),
                    "coherence": float(segment["neural_coherence"]),
                    "downbeat": segment["downbeat"],
                    "flux_refine": segment.get("flux_refine", {}),
                }
                for segment in plan["segments"]
            ],
            "transitions": plan["transitions"],
        },
    }
    if dry_run:
        return result
    backup_path: Path | None = None
    if backup_dir is not None:
        backup_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:10]
        backup_path = backup_dir / f"{path.stem}.{digest}{path.suffix}"
        shutil.copy2(path, backup_path)
    id3.replace_geob(path, beatgrid.BEATGRID_GEOB, encoded)
    refresh_cached_signature(path)
    result["written"] = True
    result["backup_path"] = str(backup_path) if backup_path else ""
    return result


def verify_written_grid(
    path: Path,
    beat_data: dict[str, Any] | None = None,
    include_flux: bool = True,
) -> dict[str, Any]:
    path = path.expanduser().resolve()
    info = beatgrid.inspect_file(path)
    markers = info.get("markers") or []
    if not markers:
        return {
            "ok": False,
            "path": str(path),
            "reason": "no_markers",
        }
    offset = float(mp3_serato_offset_info(path)["offset_s"])
    samples, sample_rate = beatgrid._load_analysis_samples(path, 22050)
    duration = float(len(samples) / sample_rate)
    grid_times: list[float] = []
    grid_indices: list[int] = []
    cumulative = 0
    for index, marker in enumerate(markers):
        position = float(marker["position_s"])
        if index == len(markers) - 1:
            bpm = float(marker["bpm"])
            period = 60.0 / bpm
            while position <= duration + offset + 1e-6:
                grid_times.append(position)
                grid_indices.append(cumulative)
                position += period
                cumulative += 1
        else:
            next_position = float(markers[index + 1]["position_s"])
            beats = int(marker["beats_till_next"])
            period = (next_position - position) / beats
            for beat_index in range(beats):
                grid_times.append(position + beat_index * period)
                grid_indices.append(cumulative + beat_index)
            cumulative += beats
    if beat_data is None:
        beat_data = infer_beats(path)
    times = [float(value) + offset for value in beat_data.get("downbeats") or []]
    aligned = 0
    matched = 0
    residuals_ms: list[float] = []
    for downbeat in times:
        if downbeat < grid_times[0] - 0.06:
            continue
        nearest_index = min(
            range(len(grid_times)),
            key=lambda idx: abs(grid_times[idx] - downbeat),
        )
        residual = float(grid_times[nearest_index] - downbeat)
        if abs(residual) <= 0.080:
            matched += 1
            residuals_ms.append(residual * 1000.0)
            if grid_indices[nearest_index] % 4 == 0:
                aligned += 1
    result = {
        "ok": True,
        "path": str(path),
        "marker_count": len(markers),
        "downbeats_checked": matched,
        "bar_heads_aligned": aligned,
        "bar_head_ratio": (
            float(aligned) / float(matched) if matched else 0.0
        ),
        "median_residual_ms": (
            float(sorted(residuals_ms)[len(residuals_ms) // 2])
            if residuals_ms
            else 0.0
        ),
    }
    if include_flux:
        import numpy as np

        flux, flux_fps = _spectral_flux_curve(samples, sample_rate)
        runs: list[tuple[float, float, float]] = []
        marker_index = 0
        while marker_index < len(markers) - 1:
            marker = markers[marker_index]
            if (
                int(marker.get("beats_till_next") or 0) <= 2
                and marker_index + 2 < len(markers)
            ):
                marker_index += 1
                continue
            beats = int(marker["beats_till_next"])
            start_s = float(marker["position_s"]) - offset
            end_s = float(markers[marker_index + 1]["position_s"]) - offset
            if beats > 0 and end_s > start_s:
                runs.append((start_s, end_s, (end_s - start_s) / beats))
            next_marker = markers[marker_index + 1]
            next_is_bridge = (
                marker_index + 1 < len(markers) - 1
                and int(next_marker.get("beats_till_next") or 0) <= 2
            )
            marker_index += 2 if next_is_bridge else 1
        terminal = markers[-1]
        if terminal.get("bpm"):
            terminal_start = float(terminal["position_s"]) - offset
            if duration - terminal_start > 2.0:
                runs.append(
                    (
                        terminal_start,
                        duration,
                        60.0 / float(terminal["bpm"]),
                    )
                )
        flux_offsets_ms: list[float] = []
        flux_sharpness: list[float] = []
        for start_s, end_s, period_s in runs:
            usable_start = max(start_s + 1.5, 0.25)
            usable_end = min(end_s - 1.5, duration - 0.25)
            if usable_end - usable_start < max(4.0 * period_s, 2.0):
                continue
            curve, _count, half = _fold_flux_cycle(
                flux,
                flux_fps,
                start_s,
                period_s,
                usable_start,
                usable_end,
            )
            if curve is None:
                continue
            shift_s, sharpness, _local = _flux_peak_shift(
                curve,
                flux_fps,
                half,
            )
            if sharpness < 1.75:
                continue
            flux_offsets_ms.append(float(shift_s * 1000.0))
            flux_sharpness.append(float(sharpness))
        absolute = [abs(value) for value in flux_offsets_ms]
        result.update(
            {
                "flux_segments_checked": len(flux_offsets_ms),
                "flux_offsets_ms": [round(value, 2) for value in flux_offsets_ms],
                "flux_sharpness": [
                    round(value, 2) for value in flux_sharpness
                ],
                "flux_abs_median_ms": (
                    float(np.median(absolute)) if absolute else 0.0
                ),
                "flux_abs_p90_ms": (
                    float(np.percentile(absolute, 90)) if absolute else 0.0
                ),
            }
        )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Refine variable-tempo BeatGrids with Beat This! downbeats "
            "and exact Serato MP3 offsets."
        )
    )
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--force-infer", action="store_true")
    parser.add_argument("--allow-serato-open", action="store_true")
    parser.add_argument("--auto-only", action="store_true")
    parser.add_argument("--paths", nargs="*", type=Path)
    args = parser.parse_args()

    if args.apply and not args.allow_serato_open:
        import serato_sync

        if serato_sync.is_serato_running():
            print(
                json.dumps(
                    {
                        "ok": False,
                        "reason": "serato_running",
                        "error": "请先完全退出 Serato 再写入 BeatGrid。",
                    },
                    ensure_ascii=False,
                )
            )
            return 1

    if args.paths:
        paths = [path.expanduser().resolve() for path in args.paths]
    else:
        payload = json.loads(
            config.VARIABLE_TRACKS_FILE.read_text(encoding="utf-8")
        )
        paths = [
            Path(raw_path).expanduser().resolve()
            for raw_path in payload.get("tracks", {})
        ]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_root = (
        config.BACKUP_DIR / f"neural-beatgrid-{stamp}"
        if args.apply
        else None
    )
    results = []
    ok = True
    for index, path in enumerate(paths, 1):
        result = analyze_and_write_grid(
            path,
            dry_run=not args.apply,
            backup_dir=(backup_root / "mp3") if backup_root else None,
            force_infer=args.force_infer,
            auto_only=args.auto_only,
        )
        verification = (
            verify_written_grid(path)
            if args.apply and result.get("ok") and result.get("written")
            else {}
        )
        result["verification"] = verification
        results.append(result)
        ok = ok and bool(result.get("ok"))
        print(
            f"{index:02d}/{len(paths)} {path.name} "
            f"ok={result.get('ok')} markers={result.get('marker_count')} "
            f"bar={verification.get('bar_head_ratio')}",
            flush=True,
        )
    output = {
        "ok": ok,
        "apply": bool(args.apply),
        "backup_root": str(backup_root) if backup_root else "",
        "count": len(results),
        "results": results,
    }
    if backup_root is not None:
        backup_root.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(backup_root / "summary.json", output)
    print(json.dumps(output, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
