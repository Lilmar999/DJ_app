from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import id3


BEATGRID_GEOB = "Serato BeatGrid"
BEATGRID_VERSION = b"\x01\x00"
MAX_MARKERS = 128
ANALYSIS_SAMPLE_RATE = 22050
ANALYSIS_HOP_LENGTH = 128
ANALYSIS_N_FFT = 512
TEMPO_BLOCK_WINDOW_S = 8.0
TEMPO_BLOCK_HOP_S = 2.0
TEMPO_CANDIDATE_STEP_BPM = 0.5
TEMPO_SWITCH_PENALTY = 0.65
MIN_STAGE_SECONDS = 12.0
STAGE_BOUNDARY_WINDOW_S = 4.0
STAGE_BOUNDARY_HOP_S = 0.5
SEGMENT_MIN_BEATS = 24
SEGMENT_STABLE_BEATS = 48
SEGMENT_EDGE_BEATS = 32
SEGMENT_PENALTY = 0.05
SEGMENT_MERGE_BPM = 5.5
MIN_DYNAMIC_SPAN_BPM = 8.0
GRID_SEARCH_BPM_RADIUS = 2.5
GRID_SEARCH_PHASE_RADIUS = 0.08
GRID_SEARCH_BPM_STEP = 0.02
GRID_SEARCH_PHASE_STEP = 0.004
SERATO_DEFAULT_OFFSET_S = 0.024
BRIDGE_MISMATCH_THRESHOLD_S = 0.012
BRIDGE_MIN_GAP_S = 0.12
BRIDGE_MAX_GAP_S = 0.80

# Serato BeatGrid binary layout adapted from bvandrc/serato-tools (MIT):
# https://github.com/bvandrc/serato-tools


def parse_beatgrid(data: bytes) -> dict[str, Any]:
    if len(data) < 6:
        raise ValueError("beatgrid data is too short")
    version = data[:2]
    if version != BEATGRID_VERSION:
        raise ValueError(f"unsupported Serato BeatGrid version: {version!r}")
    marker_count = struct.unpack(">I", data[2:6])[0]
    if marker_count <= 0 or marker_count > 4096:
        raise ValueError(f"invalid beatgrid marker count: {marker_count}")
    expected = 6 + marker_count * 8
    if len(data) < expected:
        raise ValueError("beatgrid data is truncated")

    markers: list[dict[str, Any]] = []
    offset = 6
    for index in range(marker_count):
        position_s = struct.unpack(">f", data[offset : offset + 4])[0]
        raw = data[offset + 4 : offset + 8]
        offset += 8
        if index == marker_count - 1:
            markers.append(
                {
                    "position_s": float(position_s),
                    "bpm": float(struct.unpack(">f", raw)[0]),
                }
            )
        else:
            markers.append(
                {
                    "position_s": float(position_s),
                    "beats_till_next": int(struct.unpack(">I", raw)[0]),
                }
            )
    footer = data[offset] if offset < len(data) else 0
    return {
        "version": version.hex(),
        "markers": markers,
        "footer": int(footer),
    }


def serialize_beatgrid(
    markers: list[dict[str, Any]],
    footer: int = 0,
) -> bytes:
    if not markers:
        raise ValueError("beatgrid requires at least one marker")
    parts = [BEATGRID_VERSION, struct.pack(">I", len(markers))]
    for index, marker in enumerate(markers):
        position_s = float(marker["position_s"])
        if not math.isfinite(position_s):
            raise ValueError("beatgrid marker position must be finite")
        if index == len(markers) - 1:
            bpm = float(marker.get("bpm") or 0)
            if not math.isfinite(bpm) or bpm <= 0:
                raise ValueError("terminal beatgrid marker requires a positive BPM")
            parts.append(struct.pack(">ff", position_s, bpm))
        else:
            beats = int(marker.get("beats_till_next") or 0)
            if beats <= 0:
                raise ValueError("non-terminal marker requires beats_till_next")
            parts.append(struct.pack(">fI", position_s, beats))
    parts.append(bytes((max(0, min(int(footer), 255)),)))
    return b"".join(parts)


def inspect_file(path: Path) -> dict[str, Any]:
    raw = id3.read_geob(path, BEATGRID_GEOB)
    if raw is None:
        return {
            "ok": True,
            "path": str(path),
            "has_beatgrid": False,
            "serato_bpm": _serato_bpm(path),
        }
    parsed = parse_beatgrid(raw)
    return {
        "ok": True,
        "path": str(path),
        "has_beatgrid": True,
        "serato_bpm": _serato_bpm(path),
        **parsed,
    }


def _serato_bpm(path: Path) -> float | None:
    try:
        value = id3.read_text_frame(path, b"TBPM")
        return float(value) if value else None
    except (OSError, TypeError, ValueError):
        return None


def _fit_segment_bpm(
    beats: list[float],
    start: int,
    end: int,
) -> float:
    count = end - start
    if count < 2:
        return 0.0
    x_values = [float(index) for index in range(start, end)]
    y_values = beats[start:end]
    x_mean = sum(x_values) / count
    y_mean = sum(y_values) / count
    denominator = sum((value - x_mean) ** 2 for value in x_values)
    if denominator <= 0:
        return 0.0
    slope = (
        sum(
            (x_values[index] - x_mean) * (y_values[index] - y_mean)
            for index in range(count)
        )
        / denominator
    )
    if not math.isfinite(slope) or slope <= 0:
        return 0.0
    return 60.0 / slope


def _merge_close_segments(
    beats: list[float],
    segments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for segment in segments:
        if (
            merged
            and abs(segment["bpm"] - merged[-1]["bpm"])
            <= SEGMENT_MERGE_BPM
        ):
            start = int(merged[-1]["start_beat"])
            end = int(segment["end_beat"])
            merged[-1] = {
                "start_beat": start,
                "end_beat": end,
                "bpm": _fit_segment_bpm(beats, start, end),
            }
        else:
            merged.append(dict(segment))
    return merged


def _detect_tempo_segments(
    beats: list[float],
    bpm_helper: float | None = None,
) -> list[dict[str, Any]]:
    count = len(beats)
    if count < SEGMENT_MIN_BEATS * 2:
        return [
            {
                "start_beat": 0,
                "end_beat": count,
                "bpm": _fit_segment_bpm(beats, 0, count),
            }
        ]

    prefix_k = [0.0] * (count + 1)
    prefix_k2 = [0.0] * (count + 1)
    prefix_t = [0.0] * (count + 1)
    prefix_t2 = [0.0] * (count + 1)
    prefix_kt = [0.0] * (count + 1)
    for index, time_value in enumerate(beats):
        k = float(index)
        prefix_k[index + 1] = prefix_k[index] + k
        prefix_k2[index + 1] = prefix_k2[index] + k * k
        prefix_t[index + 1] = prefix_t[index] + time_value
        prefix_t2[index + 1] = prefix_t2[index] + time_value * time_value
        prefix_kt[index + 1] = prefix_kt[index] + k * time_value

    costs: dict[tuple[int, int], float] = {}
    for start in range(count):
        for end in range(start + SEGMENT_MIN_BEATS, count + 1):
            length = end - start
            sum_k = prefix_k[end] - prefix_k[start]
            sum_k2 = prefix_k2[end] - prefix_k2[start]
            sum_t = prefix_t[end] - prefix_t[start]
            sum_t2 = prefix_t2[end] - prefix_t2[start]
            sum_kt = prefix_kt[end] - prefix_kt[start]
            denominator = sum_k2 - (sum_k * sum_k / length)
            if denominator <= 0:
                continue
            slope = (
                sum_kt - sum_k * sum_t / length
            ) / denominator
            if not math.isfinite(slope) or slope <= 0:
                continue
            bpm = 60.0 / slope
            if not 45.0 <= bpm <= 220.0:
                continue
            intercept = (sum_t - slope * sum_k) / length
            sse = (
                sum_t2
                - 2.0 * intercept * sum_t
                - 2.0 * slope * sum_kt
                + length * intercept * intercept
                + 2.0 * intercept * slope * sum_k
                + slope * slope * sum_k2
            )
            costs[(start, end)] = max(0.0, sse)

    inf = 1e18
    best = [inf] * (count + 1)
    previous = [-1] * (count + 1)
    best[0] = -SEGMENT_PENALTY
    for end in range(SEGMENT_MIN_BEATS, count + 1):
        for start in range(0, end - SEGMENT_MIN_BEATS + 1):
            segment_cost = costs.get((start, end))
            if segment_cost is None:
                continue
            candidate = best[start] + segment_cost + SEGMENT_PENALTY
            if candidate < best[end]:
                best[end] = candidate
                previous[end] = start

    if previous[-1] < 0:
        return [
            {
                "start_beat": 0,
                "end_beat": count,
                "bpm": _fit_segment_bpm(beats, 0, count),
            }
        ]

    segments: list[dict[str, Any]] = []
    end = count
    while end > 0:
        start = previous[end]
        if start < 0:
            return [
                {
                    "start_beat": 0,
                    "end_beat": count,
                    "bpm": _fit_segment_bpm(beats, 0, count),
                }
            ]
        segments.append(
            {
                "start_beat": start,
                "end_beat": end,
                "bpm": _fit_segment_bpm(beats, start, end),
            }
        )
        end = start
    segments.reverse()
    segments = _merge_close_segments(beats, segments)

    while len(segments) > 1:
        merged_short = False
        for index, segment in enumerate(segments):
            start = int(segment["start_beat"])
            end = int(segment["end_beat"])
            edge = index in (0, len(segments) - 1)
            minimum = SEGMENT_EDGE_BEATS if edge else SEGMENT_STABLE_BEATS
            if end - start >= minimum:
                continue
            if (
                edge
                and end - start >= SEGMENT_MIN_BEATS
                and abs(
                    segment["bpm"]
                    - segments[1 if index == 0 else index - 1]["bpm"]
                )
                >= MIN_DYNAMIC_SPAN_BPM
            ):
                continue
            neighbours: list[tuple[float, int]] = []
            if index > 0:
                neighbours.append(
                    (abs(segment["bpm"] - segments[index - 1]["bpm"]), index - 1)
                )
            if index + 1 < len(segments):
                neighbours.append(
                    (abs(segment["bpm"] - segments[index + 1]["bpm"]), index + 1)
                )
            if not neighbours:
                continue
            _distance, other_index = min(neighbours)
            combined_start = min(start, int(segments[other_index]["start_beat"]))
            combined_end = max(end, int(segments[other_index]["end_beat"]))
            remaining = [
                item
                for item_index, item in enumerate(segments)
                if item_index not in (index, other_index)
            ]
            remaining.append(
                {
                    "start_beat": combined_start,
                    "end_beat": combined_end,
                    "bpm": _fit_segment_bpm(
                        beats,
                        combined_start,
                        combined_end,
                    ),
                }
            )
            remaining.sort(key=lambda item: item["start_beat"])
            segments = _merge_close_segments(beats, remaining)
            merged_short = True
            break
        if not merged_short:
            break
    return segments


def _smooth_onset_envelope(onset: Any, np: Any) -> Any:
    try:
        from scipy.ndimage import gaussian_filter1d

        return gaussian_filter1d(onset, sigma=2.0)
    except Exception:
        kernel = np.asarray([1.0, 2.0, 3.0, 2.0, 1.0], dtype=float)
        kernel /= kernel.sum()
        return np.convolve(onset, kernel, mode="same")


def _mean_envelope_at(
    envelope: Any,
    positions: Any,
    np: Any,
    frames_per_second: float,
) -> float:
    frame_positions = positions * frames_per_second
    lower = np.floor(frame_positions).astype(int)
    fraction = frame_positions - lower
    valid = (lower >= 0) & (lower < len(envelope) - 1)
    if not bool(np.any(valid)):
        return 0.0
    lower = lower[valid]
    fraction = fraction[valid]
    values = (
        envelope[lower] * (1.0 - fraction)
        + envelope[lower + 1] * fraction
    )
    return float(np.mean(values))


def _refine_segment_grid(
    envelope: Any,
    frames_per_second: float,
    start_s: float,
    end_s: float,
    estimate_bpm: float,
    anchor_s: float,
    np: Any,
) -> dict[str, Any]:
    if estimate_bpm <= 0:
        estimate_bpm = 120.0
    best_score = -1.0
    best_bpm = float(estimate_bpm)
    best_phase = float(anchor_s % (60.0 / estimate_bpm))
    low_bpm = max(45.0, estimate_bpm - GRID_SEARCH_BPM_RADIUS)
    high_bpm = min(220.0, estimate_bpm + GRID_SEARCH_BPM_RADIUS)
    delta_values = np.arange(
        -GRID_SEARCH_PHASE_RADIUS,
        GRID_SEARCH_PHASE_RADIUS + 0.0001,
        GRID_SEARCH_PHASE_STEP,
    )
    for bpm in np.arange(
        low_bpm,
        high_bpm + 0.0001,
        GRID_SEARCH_BPM_STEP,
    ):
        period = 60.0 / bpm
        anchor_index = round(anchor_s / period)
        for delta in delta_values:
            phase = anchor_s + float(delta) - anchor_index * period
            first_index = int(math.ceil((start_s - phase) / period))
            last_index = int(math.floor((end_s - phase) / period))
            if last_index <= first_index:
                continue
            grid = phase + np.arange(
                first_index,
                last_index + 1,
                dtype=float,
            ) * period
            score = _mean_envelope_at(
                envelope,
                grid,
                np,
                frames_per_second,
            )
            if score > best_score:
                best_score = score
                best_bpm = float(bpm)
                best_phase = float(phase)
    return {
        "bpm": best_bpm,
        "phase": best_phase,
        "score": best_score,
    }


def _nearest_grid_time(time_value: float, phase: float, bpm: float) -> float:
    period = 60.0 / bpm
    return phase + round((time_value - phase) / period) * period


def _choose_segment_boundaries(
    beats: list[float],
    segments: list[dict[str, Any]],
    grids: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if len(segments) <= 1:
        return segments
    cuts = [int(segment["start_beat"]) for segment in segments]
    for index in range(1, len(segments)):
        original = int(segments[index]["start_beat"])
        current_period = 60.0 / grids[index]["bpm"]
        lower = max(
            int(segments[index - 1]["start_beat"]) + 2,
            original - 2,
        )
        upper = min(
            int(segments[index]["end_beat"]) - 1,
            len(beats) - 1,
        )
        chosen = original
        if original + 1 < len(beats):
            best_error = abs(
                (beats[original + 1] - beats[original])
                - current_period
            )
        else:
            best_error = float("inf")
        for candidate in range(lower, min(original, upper) + 1):
            interval = beats[candidate + 1] - beats[candidate]
            error = abs(interval - current_period)
            if (
                error < best_error - 0.002
                or (
                    abs(error - best_error) <= 0.002
                    and candidate < chosen
                )
            ):
                chosen = candidate
                best_error = error
        cuts[index] = chosen
    for index, segment in enumerate(segments):
        start = cuts[index]
        end = (
            cuts[index + 1]
            if index + 1 < len(segments)
            else int(segment["end_beat"])
        )
        if end <= start:
            end = min(len(beats), start + 1)
        segment["start_beat"] = start
        segment["end_beat"] = end
    return segments


def _wrap_period_delta(delta: float, period: float) -> float:
    if period <= 0:
        return delta
    return ((delta + period * 0.5) % period) - period * 0.5


def _load_analysis_samples(
    path: Path,
    sample_rate: int,
) -> tuple[Any, int]:
    import librosa

    try:
        samples, actual_rate = librosa.load(
            str(path),
            sr=sample_rate,
            mono=True,
        )
        return samples, int(actual_rate)
    except Exception:
        afconvert = Path("/usr/bin/afconvert")
        if not afconvert.is_file():
            raise
        with tempfile.TemporaryDirectory(prefix="lilmar-bpm-") as temp:
            wav_path = Path(temp) / "decoded.wav"
            proc = subprocess.run(
                [
                    str(afconvert),
                    "-f",
                    "WAVE",
                    "-d",
                    "LEI16",
                    str(path),
                    str(wav_path),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if proc.returncode != 0 or not wav_path.is_file():
                raise
            samples, actual_rate = librosa.load(
                str(wav_path),
                sr=sample_rate,
                mono=True,
            )
            return samples, int(actual_rate)


def _analysis_envelope(
    samples: Any,
    sample_rate: int,
    hop_length: int,
    n_fft: int,
    smooth_sigma: float = 0.8,
    mel_fmin: float | None = None,
    mel_fmax: float | None = None,
    n_mels: int = 40,
) -> tuple[Any, float]:
    import librosa
    import numpy as np
    from scipy.ndimage import gaussian_filter1d

    if mel_fmin is not None and mel_fmax is not None:
        spectrum = librosa.feature.melspectrogram(
            y=samples,
            sr=sample_rate,
            hop_length=hop_length,
            n_fft=n_fft,
            n_mels=n_mels,
            fmin=mel_fmin,
            fmax=mel_fmax,
            power=2.0,
        )
        log_spectrum = librosa.power_to_db(spectrum, ref=np.max)
        onset = librosa.onset.onset_strength(
            S=log_spectrum,
            sr=sample_rate,
            hop_length=hop_length,
            n_fft=n_fft,
            aggregate=np.mean,
        )
    else:
        onset = librosa.onset.onset_strength(
            y=samples,
            sr=sample_rate,
            hop_length=hop_length,
            n_fft=n_fft,
            aggregate=np.mean,
        )
    envelope = np.maximum(np.asarray(onset, dtype=float), 0.0)
    envelope = gaussian_filter1d(envelope, sigma=smooth_sigma)
    return envelope, float(sample_rate) / float(hop_length)


def _block_autocorrelation(
    envelope: Any,
    frames_per_second: float,
    start_s: float,
    window_s: float,
) -> Any | None:
    import numpy as np
    from numpy.fft import irfft, rfft

    start = max(0, int(round(start_s * frames_per_second)))
    end = min(
        len(envelope),
        int(round((start_s + window_s) * frames_per_second)),
    )
    block = np.asarray(envelope[start:end], dtype=float)
    if len(block) < frames_per_second * 4.0:
        return None
    block = block - float(np.mean(block))
    n_fft = 1 << (2 * len(block) - 1).bit_length()
    correlation = irfft(np.abs(rfft(block, n=n_fft)) ** 2, n=n_fft)[:len(block)]
    correlation /= np.arange(len(block), 0, -1, dtype=float)
    if correlation[0] <= 1e-9:
        return None
    return correlation / correlation[0]


def _autocorr_comb_score(
    correlation: Any,
    frames_per_second: float,
    bpm: float,
) -> float:
    import numpy as np

    period_lag = 60.0 * frames_per_second / bpm
    if period_lag <= 0 or period_lag >= len(correlation) - 1:
        return 0.0
    indices = np.arange(len(correlation), dtype=float)
    score = 0.0
    for multiple, weight in ((1, 1.0), (2, 0.55), (4, 0.25)):
        lag = multiple * period_lag
        if lag < len(correlation) - 1:
            score += weight * float(
                np.interp(lag, indices, correlation)
            )
    return score


def _tempo_candidate_scores(
    envelope: Any,
    frames_per_second: float,
    block_starts: Any,
    duration: float,
    bpm_reference: float,
) -> tuple[Any, Any]:
    import numpy as np
    from scipy.ndimage import gaussian_filter1d

    reference = bpm_reference if bpm_reference > 0 else 120.0
    low = max(60.0, reference * 0.75)
    high = min(190.0, reference * 1.28)
    candidates = np.arange(
        low,
        high + 0.001,
        TEMPO_CANDIDATE_STEP_BPM,
    )
    scores = np.zeros((len(block_starts), len(candidates)), dtype=float)
    for index, start_s in enumerate(block_starts):
        window = min(TEMPO_BLOCK_WINDOW_S, duration - float(start_s))
        correlation = _block_autocorrelation(
            envelope,
            frames_per_second,
            float(start_s),
            window,
        )
        if correlation is None:
            continue
        for candidate_index, candidate in enumerate(candidates):
            scores[index, candidate_index] = max(
                _autocorr_comb_score(
                    correlation,
                    frames_per_second,
                    float(candidate) * factor,
                )
                for factor in (0.5, 1.0, 2.0)
                if 45.0 <= float(candidate) * factor <= 220.0
            )
    if len(block_starts) >= 3:
        scores = gaussian_filter1d(
            scores,
            sigma=0.6,
            axis=0,
            mode="nearest",
        )
    return candidates, scores


def _weighted_bpm(bpms: list[float], scores: list[float]) -> float:
    import numpy as np

    return float(
        np.average(
            bpms,
            weights=[max(0.05, value) for value in scores],
        )
    )


def _viterbi_tempo_runs(
    candidates: Any,
    scores: Any,
    block_starts: Any,
    duration: float,
) -> list[dict[str, Any]]:
    import numpy as np

    count, states = scores.shape
    if count == 0 or states == 0:
        return [{"bpm": 120.0, "indices": [], "bpms": [], "scores": []}]
    totals = np.zeros((count, states), dtype=float)
    back = np.zeros((count, states), dtype=np.int32)
    totals[0] = scores[0]
    for time_index in range(1, count):
        previous = totals[time_index - 1]
        order = np.argsort(previous)[::-1]
        best_index = int(order[0])
        second_index = int(order[1]) if states > 1 else best_index
        for state_index in range(states):
            switched = (
                previous[best_index]
                if best_index != state_index
                else previous[second_index]
            ) - TEMPO_SWITCH_PENALTY
            if previous[state_index] >= switched:
                totals[time_index, state_index] = (
                    scores[time_index, state_index]
                    + previous[state_index]
                )
                back[time_index, state_index] = state_index
            else:
                totals[time_index, state_index] = (
                    scores[time_index, state_index] + switched
                )
                back[time_index, state_index] = (
                    best_index
                    if best_index != state_index
                    else second_index
                )
    path = np.zeros(count, dtype=np.int32)
    path[-1] = int(np.argmax(totals[-1]))
    for time_index in range(count - 1, 0, -1):
        path[time_index - 1] = back[time_index, path[time_index]]

    runs: list[dict[str, Any]] = []
    for time_index, state_index in enumerate(path):
        bpm = float(candidates[state_index])
        score = float(scores[time_index, state_index])
        if runs and abs(bpm - runs[-1]["bpm"]) <= 2.0:
            run = runs[-1]
            run["indices"].append(time_index)
            run["bpms"].append(bpm)
            run["scores"].append(score)
            run["bpm"] = _weighted_bpm(run["bpms"], run["scores"])
        else:
            runs.append(
                {
                    "bpm": bpm,
                    "indices": [time_index],
                    "bpms": [bpm],
                    "scores": [score],
                }
            )

    def coverage(run: dict[str, Any]) -> float:
        indices = run["indices"]
        if not indices:
            return 0.0
        first = float(block_starts[indices[0]])
        last = min(
            duration,
            float(block_starts[indices[-1]]) + TEMPO_BLOCK_WINDOW_S,
        )
        return max(0.0, last - first)

    while len(runs) > 1:
        short_index = next(
            (
                index
                for index, run in enumerate(runs)
                if coverage(run) < MIN_STAGE_SECONDS
            ),
            None,
        )
        if short_index is None:
            break
        neighbours: list[tuple[float, int]] = []
        if short_index > 0:
            neighbours.append(
                (
                    abs(runs[short_index]["bpm"] - runs[short_index - 1]["bpm"]),
                    short_index - 1,
                )
            )
        if short_index + 1 < len(runs):
            neighbours.append(
                (
                    abs(runs[short_index]["bpm"] - runs[short_index + 1]["bpm"]),
                    short_index + 1,
                )
            )
        if not neighbours:
            break
        other_index = min(neighbours)[1]
        left = min(short_index, other_index)
        right = max(short_index, other_index)
        for key in ("indices", "bpms", "scores"):
            runs[left][key].extend(runs[right][key])
        runs[left]["bpm"] = _weighted_bpm(
            runs[left]["bpms"],
            runs[left]["scores"],
        )
        del runs[right]
    return runs


def _intervals_from_blocks(
    block_starts: Any,
    duration: float,
    indices: list[int],
) -> list[tuple[float, float]]:
    if not indices:
        return [(0.0, duration)]
    raw = sorted(
        (
            float(block_starts[index]),
            min(duration, float(block_starts[index]) + TEMPO_BLOCK_WINDOW_S),
        )
        for index in indices
    )
    merged: list[tuple[float, float]] = []
    for start_s, end_s in raw:
        if merged and start_s <= merged[-1][1] + TEMPO_BLOCK_HOP_S:
            merged[-1] = (
                merged[-1][0],
                max(merged[-1][1], end_s),
            )
        else:
            merged.append((start_s, end_s))
    return merged


def _grid_phase_scores(
    envelope: Any,
    frames_per_second: float,
    intervals: list[tuple[float, float]],
    bpm: float,
    phases: Any,
) -> Any:
    import numpy as np

    period = 60.0 / bpm
    times = np.arange(len(envelope), dtype=float) / frames_per_second
    total = np.zeros(len(phases), dtype=float)
    counts = np.zeros(len(phases), dtype=float)
    for start_s, end_s in intervals:
        first = int(math.floor(start_s / period)) - 1
        last = int(math.ceil(end_s / period)) + 1
        base = np.arange(first, last + 1, dtype=float) * period
        candidates = base[:, None] + np.asarray(phases)[None, :]
        valid = (candidates >= start_s - 1e-4) & (
            candidates <= end_s + 1e-4
        )
        values = np.interp(
            candidates,
            times,
            envelope,
            left=0.0,
            right=0.0,
        )
        total += np.sum(values * valid, axis=0)
        counts += np.sum(valid, axis=0)
    return total / np.maximum(counts, 1.0)


def _refine_grid_over_intervals(
    envelope: Any,
    frames_per_second: float,
    intervals: list[tuple[float, float]],
    estimate_bpm: float,
    bpm_radius: float = 2.2,
    quick: bool = False,
) -> dict[str, float]:
    import numpy as np

    estimate = max(45.0, float(estimate_bpm or 120.0))
    coarse_bpm_step = 0.10 if quick else 0.05
    coarse_phase_step = 0.012 if quick else 0.008
    fine_bpm_step = 0.025 if quick else 0.01
    fine_phase_step = 0.005 if quick else 0.002
    best_score = -1.0
    best_bpm = estimate
    best_phase = 0.0
    low = max(45.0, estimate - bpm_radius)
    high = min(220.0, estimate + bpm_radius)
    for bpm in np.arange(low, high + 0.0001, coarse_bpm_step):
        period = 60.0 / bpm
        phases = np.arange(0.0, period, coarse_phase_step)
        scores = _grid_phase_scores(
            envelope,
            frames_per_second,
            intervals,
            float(bpm),
            phases,
        )
        if not len(scores):
            continue
        index = int(np.argmax(scores))
        if float(scores[index]) > best_score:
            best_score = float(scores[index])
            best_bpm = float(bpm)
            best_phase = float(phases[index])
    if not quick:
        coarse = best_bpm
        for bpm in np.arange(
            max(45.0, coarse - 0.12),
            min(220.0, coarse + 0.12) + 0.0001,
            fine_bpm_step,
        ):
            period = 60.0 / bpm
            phases = np.arange(0.0, period, fine_phase_step)
            scores = _grid_phase_scores(
                envelope,
                frames_per_second,
                intervals,
                float(bpm),
                phases,
            )
            if not len(scores):
                continue
            index = int(np.argmax(scores))
            if float(scores[index]) > best_score:
                best_score = float(scores[index])
                best_bpm = float(bpm)
                best_phase = float(phases[index])
    return {
        "bpm": float(best_bpm),
        "phase": float(best_phase),
        "score": float(max(0.0, best_score)),
    }


def _grid_score_on_intervals(
    envelope: Any,
    frames_per_second: float,
    grid: dict[str, Any],
    intervals: list[tuple[float, float]],
) -> float:
    period = 60.0 / float(grid["bpm"])
    phase = float(grid["phase"])
    score = _grid_phase_scores(
        envelope,
        frames_per_second,
        intervals,
        float(grid["bpm"]),
        [phase],
    )
    return float(score[0]) if len(score) else 0.0


def _assign_stage_boundaries(
    grids: list[dict[str, Any]],
    envelope: Any,
    frames_per_second: float,
    duration: float,
) -> list[tuple[float, float]]:
    import numpy as np

    if len(grids) == 1:
        return [(0.0, duration)]
    centers = np.arange(
        0.0,
        duration + 1e-6,
        STAGE_BOUNDARY_HOP_S,
    )
    if len(centers) == 0:
        return [(0.0, duration)]
    scores = np.zeros((len(centers), len(grids)), dtype=float)
    half_window = STAGE_BOUNDARY_WINDOW_S / 2.0
    for index, center in enumerate(centers):
        start_s = max(0.0, float(center) - half_window)
        end_s = min(duration, float(center) + half_window)
        interval = [(start_s, end_s)]
        for stage_index, grid in enumerate(grids):
            scores[index, stage_index] = _grid_score_on_intervals(
                envelope,
                frames_per_second,
                grid,
                interval,
            )
    stage_count = len(grids)
    point_count = len(centers)
    minimum_points = max(
        1,
        int(round(MIN_STAGE_SECONDS / STAGE_BOUNDARY_HOP_S)),
    )
    if point_count < stage_count * minimum_points:
        return [
            (
                duration * index / stage_count,
                duration * (index + 1) / stage_count,
            )
            for index in range(stage_count)
        ]
    prefix = np.vstack(
        [np.zeros(stage_count), np.cumsum(scores, axis=0)]
    )
    negative = -1e18
    dp = np.full((stage_count + 1, point_count + 1), negative)
    back = np.full((stage_count + 1, point_count + 1), -1, dtype=int)
    dp[0, 0] = 0.0
    for stage_index in range(1, stage_count + 1):
        for end_index in range(
            stage_index * minimum_points,
            point_count + 1,
        ):
            if stage_index == stage_count and end_index != point_count:
                continue
            best = negative
            best_start = -1
            for start_index in range(
                (stage_index - 1) * minimum_points,
                end_index - minimum_points + 1,
            ):
                if dp[stage_index - 1, start_index] <= negative / 2:
                    continue
                value = (
                    dp[stage_index - 1, start_index]
                    + prefix[end_index, stage_index - 1]
                    - prefix[start_index, stage_index - 1]
                )
                if value > best:
                    best = value
                    best_start = start_index
            dp[stage_index, end_index] = best
            back[stage_index, end_index] = best_start
    if dp[stage_count, point_count] <= negative / 2:
        return [
            (
                duration * index / stage_count,
                duration * (index + 1) / stage_count,
            )
            for index in range(stage_count)
        ]
    cuts: list[int] = []
    end_index = point_count
    for stage_index in range(stage_count, 0, -1):
        start_index = int(back[stage_index, end_index])
        cuts.append(start_index)
        end_index = start_index
    cuts = list(reversed(cuts[:-1]))
    boundaries: list[tuple[float, float]] = []
    for index in range(stage_count):
        start_s = 0.0 if index == 0 else float(centers[cuts[index - 1]])
        end_s = duration if index == stage_count - 1 else float(centers[cuts[index]])
        boundaries.append((start_s, end_s))
    return boundaries


def _detect_tempo_segments_from_audio(
    envelope: Any,
    frames_per_second: float,
    duration: float,
    bpm_reference: float,
    quick: bool = False,
) -> list[dict[str, Any]]:
    import numpy as np

    starts = np.arange(
        0.0,
        max(0.01, duration - TEMPO_BLOCK_WINDOW_S + 0.001),
        TEMPO_BLOCK_HOP_S,
    )
    if (
        not len(starts)
        or starts[-1] + TEMPO_BLOCK_WINDOW_S < duration - 0.5
    ):
        starts = np.append(
            starts,
            max(0.0, duration - TEMPO_BLOCK_WINDOW_S),
        )
    candidates, score_matrix = _tempo_candidate_scores(
        envelope,
        frames_per_second,
        starts,
        duration,
        bpm_reference,
    )
    runs = _viterbi_tempo_runs(candidates, score_matrix, starts, duration)
    grids: list[dict[str, Any]] = []
    for run in runs:
        if run["indices"]:
            state_index = int(
                np.argmin(np.abs(candidates - float(run["bpm"])))
            )
            core = [
                block_index
                for block_index in run["indices"]
                if float(score_matrix[block_index, state_index])
                >= max(
                    0.35,
                    float(np.max(score_matrix[block_index])) * 0.65,
                )
            ]
        else:
            core = []
        if len(core) < 2:
            core = list(run["indices"])
        intervals = _intervals_from_blocks(starts, duration, core)
        grids.append(
            _refine_grid_over_intervals(
                envelope,
                frames_per_second,
                intervals,
                float(run["bpm"]),
                bpm_radius=2.2,
                quick=quick,
            )
        )
    bounds = _assign_stage_boundaries(
        grids,
        envelope,
        frames_per_second,
        duration,
    )

    while len(grids) > 1:
        changed = False
        for index in range(len(grids)):
            own_score = _grid_score_on_intervals(
                envelope,
                frames_per_second,
                grids[index],
                [bounds[index]],
            )
            neighbours: list[tuple[float, int]] = []
            if index > 0:
                neighbours.append(
                    (
                        _grid_score_on_intervals(
                            envelope,
                            frames_per_second,
                            grids[index - 1],
                            [bounds[index]],
                        ),
                        index - 1,
                    )
                )
            if index + 1 < len(grids):
                neighbours.append(
                    (
                        _grid_score_on_intervals(
                            envelope,
                            frames_per_second,
                            grids[index + 1],
                            [bounds[index]],
                        ),
                        index + 1,
                    )
                )
            if not neighbours:
                continue
            neighbour_score, neighbour_index = max(
                neighbours,
                key=lambda item: item[0],
            )
            if own_score >= neighbour_score + 0.08:
                continue
            left = min(index, neighbour_index)
            right = max(index, neighbour_index)
            keep = grids[neighbour_index]
            grids[left:right + 1] = [keep]
            bounds[left:right + 1] = [
                (
                    bounds[left][0],
                    bounds[right][1],
                )
            ]
            changed = True
            break
        if not changed:
            break

    for index, (start_s, end_s) in enumerate(bounds):
        refine_start = start_s if index == 0 else start_s + 1.5
        refine_end = end_s if index == len(bounds) - 1 else end_s - 1.5
        if refine_end - refine_start < 6.0:
            refine_start, refine_end = start_s, end_s
        grids[index] = _refine_grid_over_intervals(
            envelope,
            frames_per_second,
            [(refine_start, refine_end)],
            float(grids[index]["bpm"]),
            bpm_radius=1.2,
            quick=quick,
        )
    bounds = _assign_stage_boundaries(
        grids,
        envelope,
        frames_per_second,
        duration,
    )
    for index, grid in enumerate(grids):
        grid["score"] = _grid_score_on_intervals(
            envelope,
            frames_per_second,
            grid,
            [bounds[index]],
        )

    segment_bpms = [float(grid["bpm"]) for grid in grids]
    if (
        len(grids) == 1
        or max(segment_bpms) - min(segment_bpms)
        < MIN_DYNAMIC_SPAN_BPM
    ):
        dominant_index = max(
            range(len(grids)),
            key=lambda index: bounds[index][1] - bounds[index][0],
        )
        overall = _refine_grid_over_intervals(
            envelope,
            frames_per_second,
            [(0.0, duration)],
            float(grids[dominant_index]["bpm"]),
            bpm_radius=6.0,
            quick=quick,
        )
        return [
            {
                "start_s": 0.0,
                "end_s": duration,
                **overall,
            }
        ]
    return [
        {
            "start_s": float(bounds[index][0]),
            "end_s": float(bounds[index][1]),
            **grids[index],
        }
        for index in range(len(grids))
    ]


def _first_beat_at_or_after(
    phase: float,
    bpm: float,
    time_s: float,
) -> float:
    period = 60.0 / bpm
    index = int(math.ceil((time_s - phase) / period - 1e-9))
    return float(phase + index * period)


def _ideal_transition_beat(
    old_bpm: float,
    old_phase: float,
    new_bpm: float,
    new_phase: float,
    boundary_s: float,
    envelope: Any,
    frames_per_second: float,
    duration: float,
) -> float:
    import numpy as np

    old_period = 60.0 / old_bpm
    new_period = 60.0 / new_bpm
    first = _first_beat_at_or_after(
        new_phase,
        new_bpm,
        max(0.0, boundary_s - 6.0 * new_period),
    )
    candidates: list[float] = []
    beat = first
    limit = min(duration, boundary_s + 6.0 * new_period)
    while beat <= limit + 1e-6:
        if beat >= 0.0:
            candidates.append(float(beat))
        beat += new_period
    if not candidates:
        return _first_beat_at_or_after(
            new_phase,
            new_bpm,
            boundary_s,
        )

    times = np.arange(len(envelope), dtype=float) / frames_per_second
    scored_candidates: list[tuple[float, float, float]] = []
    for candidate_beat in candidates:
        nearest_old_index = int(
            round((candidate_beat - old_phase) / old_period)
        )
        nearest_old = old_phase + nearest_old_index * old_period
        if abs(nearest_old - candidate_beat) <= BRIDGE_MISMATCH_THRESHOLD_S:
            last_old = nearest_old
        else:
            last_old_index = int(
                math.ceil(
                    (candidate_beat - old_phase) / old_period - 1e-9
                )
                - 1
            )
            last_old = old_phase + last_old_index * old_period
        gap = candidate_beat - last_old

        window_start = max(0.0, boundary_s - 4.0)
        window_end = min(duration, boundary_s + 4.0)
        old_first = _first_beat_at_or_after(
            old_phase,
            old_bpm,
            window_start,
        )
        old_beats: list[float] = []
        beat_time = old_first
        while beat_time < candidate_beat - 1e-5:
            old_beats.append(beat_time)
            beat_time += old_period
        new_beats: list[float] = []
        beat_time = candidate_beat
        while beat_time <= window_end + 1e-5:
            new_beats.append(beat_time)
            beat_time += new_period
        local_beats = old_beats + new_beats
        if local_beats:
            alignment = float(
                np.mean(
                    np.interp(
                        local_beats,
                        times,
                        envelope,
                        left=0.0,
                        right=0.0,
                    )
                )
            )
        else:
            alignment = 0.0
        score = alignment - 0.15 * abs(candidate_beat - boundary_s) / new_period
        aligned_same = gap <= BRIDGE_MISMATCH_THRESHOLD_S
        aligned_next = abs(gap - old_period) <= 0.045
        if not aligned_same and not aligned_next:
            if gap < 0.16 or gap > 0.75:
                score -= 3.0
            elif gap < 0.22 or gap > 0.62:
                score -= 0.8
        if aligned_same:
            score += 0.30
        elif aligned_next:
            score += 0.05
        if abs(gap - new_period) <= 0.035:
            score += 0.05
        scored_candidates.append((score, candidate_beat, gap))
    feasible = [
        item
        for item in scored_candidates
        if (
            item[2] <= BRIDGE_MISMATCH_THRESHOLD_S
            or 0.18 <= item[2] <= 0.70
            or abs(item[2] - old_period) <= 0.045
        )
    ]
    pool = feasible or scored_candidates
    return float(max(pool, key=lambda item: item[0])[1])


def _snap_transitions_to_grids(
    segments: list[dict[str, Any]],
    envelope: Any,
    frames_per_second: float,
    duration: float,
) -> None:
    for index in range(1, len(segments)):
        old = segments[index - 1]
        new = segments[index]
        new["start_s"] = _ideal_transition_beat(
            float(old["bpm"]),
            float(old["phase"]),
            float(new["bpm"]),
            float(new["phase"]),
            float(new["start_s"]),
            envelope,
            frames_per_second,
            duration,
        )


def _estimate_serato_offset(
    existing: dict[str, Any] | None,
    segments: list[dict[str, Any]],
) -> float:
    if not existing or not segments:
        return SERATO_DEFAULT_OFFSET_S
    markers = existing.get("markers") or []
    if len(markers) != 1:
        # Never let an old generated dynamic grid become the phase reference.
        return SERATO_DEFAULT_OFFSET_S
    marker = markers[0]
    native_bpm = float(marker.get("bpm") or 0.0)
    if native_bpm <= 0:
        return SERATO_DEFAULT_OFFSET_S
    best_segment = min(
        segments,
        key=lambda item: abs(float(item["bpm"]) - native_bpm),
    )
    if abs(float(best_segment["bpm"]) - native_bpm) > 1.5:
        return SERATO_DEFAULT_OFFSET_S
    period = 60.0 / float(best_segment["bpm"])
    native_phase = float(marker.get("position_s") or 0.0) % period
    offset = _wrap_period_delta(
        native_phase - float(best_segment["phase"]),
        period,
    )
    # Keep Serato's native phase when it is close to the audio estimate.
    # Half-beat or larger differences mean Serato's native grid is itself
    # off-phase on a variable-tempo track, so fall back to the decoder offset.
    if -0.025 <= offset <= 0.06:
        return float(offset)
    return SERATO_DEFAULT_OFFSET_S


def _analyze_audio(
    path: Path,
    bpm_helper: float | None,
    quick: bool = False,
) -> dict[str, Any]:
    try:
        import librosa  # noqa: F401
        import numpy as np
    except Exception as exc:
        raise RuntimeError(
            "missing_librosa: 动态 Beatgrid 分析环境未安装 librosa/numpy"
        ) from exc

    sample_rate = 11025 if quick else ANALYSIS_SAMPLE_RATE
    hop_length = ANALYSIS_HOP_LENGTH
    samples, actual_rate = _load_analysis_samples(path, sample_rate)
    if actual_rate <= 0:
        raise ValueError("invalid analysis sample rate")
    duration = float(len(samples) / actual_rate)
    tempo_envelope, frames_per_second = _analysis_envelope(
        samples,
        actual_rate,
        hop_length,
        1024 if quick else 2048,
        smooth_sigma=1.2 if quick else 1.5,
    )
    reference_bpm = float(bpm_helper or 0.0)
    if reference_bpm <= 0:
        reference_bpm = 120.0
    segments = _detect_tempo_segments_from_audio(
        tempo_envelope,
        frames_per_second,
        duration,
        reference_bpm,
        quick=quick,
    )
    _snap_transitions_to_grids(
        segments,
        tempo_envelope,
        frames_per_second,
        duration,
    )

    beats: list[float] = []
    normalized_segments: list[dict[str, Any]] = []
    previous_start = 0.0
    for index, segment in enumerate(segments):
        bpm = float(segment["bpm"])
        phase = float(segment["phase"]) % (60.0 / bpm)
        if index == 0:
            start_s = _first_beat_at_or_after(phase, bpm, 0.0)
        else:
            start_s = float(segment["start_s"])
            if start_s <= previous_start + 0.02:
                start_s += 60.0 / bpm
        previous_start = start_s
        normalized_segments.append(
            {
                **segment,
                "start_s": float(start_s),
                "bpm": bpm,
                "phase": phase,
            }
        )

    total_beats = 0
    for index, segment in enumerate(normalized_segments):
        bpm = float(segment["bpm"])
        phase = float(segment["phase"])
        period = 60.0 / bpm
        start_s = float(segment["start_s"])
        end_s = (
            float(normalized_segments[index + 1]["start_s"])
            if index + 1 < len(normalized_segments)
            else duration
        )
        first_index = int(
            math.ceil((start_s - phase) / period - 1e-6)
        )
        last_index = int(
            math.floor((end_s - 1e-5 - phase) / period)
        )
        start_beat = len(beats)
        for beat_index in range(first_index, last_index + 1):
            beat_time = phase + beat_index * period
            if start_s - 1e-4 <= beat_time < end_s - 1e-4:
                beats.append(float(beat_time))
        end_beat = len(beats)
        total_beats += max(0, end_beat - start_beat)
        segment["start_s"] = float(start_s)
        segment["end_s"] = float(end_s)
        segment["start_beat"] = int(start_beat)
        segment["end_beat"] = int(end_beat)
        segment["last_beat_s"] = float(
            beats[-1] if end_beat > start_beat else start_s
        )
    if total_beats < 8:
        raise ValueError("beat tracker found too few beats")

    segment_bpms = [
        float(segment["bpm"]) for segment in normalized_segments
    ]
    average_bpm = float(statistics.median(segment_bpms))
    interval_diffs = [
        beats[index + 1] - beats[index]
        for index in range(len(beats) - 1)
        if beats[index + 1] > beats[index]
    ]
    mean_interval = (
        sum(interval_diffs) / len(interval_diffs)
        if interval_diffs
        else 0.0
    )
    variance = (
        sum(
            (value - mean_interval) ** 2
            for value in interval_diffs
        )
        / len(interval_diffs)
        if interval_diffs
        else 0.0
    )
    interval_cv = (
        math.sqrt(variance) / mean_interval
        if mean_interval > 0
        else 0.0
    )
    average_score = float(
        statistics.mean(
            float(segment.get("score") or 0.0)
            for segment in normalized_segments
        )
    )
    return {
        "tempo": average_bpm,
        "bpm_avg": average_bpm,
        "beats": beats,
        "duration": duration,
        "segments": normalized_segments,
        "marker_bpms": segment_bpms,
        "window_bpms": segment_bpms,
        "long_tempo_span": max(segment_bpms) - min(segment_bpms),
        "interval_cv": interval_cv,
        "consistency": min(1.0, average_score / 2.0),
    }


def analyze_and_write(
    path: Path,
    force: bool = False,
    dry_run: bool = False,
    backup_dir: Path | None = None,
    reference_beatgrid: bytes | None = None,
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

    existing_raw = id3.read_geob(path, BEATGRID_GEOB)
    existing: dict[str, Any] | None = None
    footer = 0
    if existing_raw is not None:
        try:
            existing = parse_beatgrid(existing_raw)
            footer = int(existing.get("footer") or 0)
        except ValueError as exc:
            return {
                "ok": False,
                "reason": "invalid_existing_beatgrid",
                "error": str(exc),
                "path": str(path),
            }
    else:
        return {
            "ok": False,
            "reason": "not_analyzed_by_serato",
            "path": str(path),
        }
    reference_existing = existing
    if reference_beatgrid is not None:
        try:
            reference_existing = parse_beatgrid(reference_beatgrid)
        except ValueError:
            reference_existing = existing

    serato_bpm = _serato_bpm(path)
    try:
        analyzed = _analyze_audio(path, serato_bpm)
    except Exception as exc:
        return {
            "ok": False,
            "reason": "analysis_failed",
            "error": str(exc),
            "path": str(path),
        }

    beats = [
        float(value)
        for value in analyzed.get("beats") or []
        if math.isfinite(float(value))
    ]
    if not beats:
        return {
            "ok": False,
            "reason": "too_few_beats",
            "path": str(path),
        }
    duration = float(
        analyzed.get("duration") or (beats[-1] + 1.0)
    )
    segments: list[dict[str, Any]] = []
    for raw_segment in analyzed.get("segments") or []:
        bpm = float(raw_segment.get("bpm") or 0.0)
        if not math.isfinite(bpm) or bpm <= 0:
            continue
        start_beat = max(
            0,
            min(
                len(beats) - 1,
                int(raw_segment.get("start_beat") or 0),
            ),
        )
        end_beat = max(
            start_beat + 1,
            min(
                len(beats),
                int(raw_segment.get("end_beat") or len(beats)),
            ),
        )
        if "start_s" in raw_segment and "end_s" in raw_segment:
            start_s = max(
                0.0,
                min(duration, float(raw_segment["start_s"])),
            )
            end_s = max(
                start_s,
                min(duration, float(raw_segment["end_s"])),
            )
        else:
            start_s = max(
                0.0,
                min(duration, float(beats[start_beat])),
            )
            end_s = (
                duration
                if end_beat >= len(beats)
                else max(start_s, float(beats[end_beat]))
            )
        phase = float(
            raw_segment.get(
                "phase",
                beats[start_beat] % (60.0 / bpm),
            )
        ) % (60.0 / bpm)
        segments.append(
            {
                **raw_segment,
                "start_beat": start_beat,
                "end_beat": end_beat,
                "bpm": bpm,
                "start_s": float(start_s),
                "end_s": float(end_s),
                "phase": phase,
                "last_beat_s": float(
                    raw_segment.get(
                        "last_beat_s",
                        beats[end_beat - 1]
                        if end_beat > start_beat
                        else beats[start_beat],
                    )
                ),
            }
        )
    if not segments:
        fallback_bpm = float(
            analyzed.get("bpm_avg")
            or analyzed.get("tempo")
            or 0.0
        )
        if fallback_bpm <= 0:
            return {
                "ok": False,
                "reason": "too_few_beats",
                "path": str(path),
            }
        segments = [
            {
                "start_beat": 0,
                "end_beat": len(beats),
                "bpm": fallback_bpm,
                "start_s": max(0.0, float(beats[0])),
                "end_s": duration,
                "phase": beats[0] % (60.0 / fallback_bpm),
                "last_beat_s": float(beats[-1]),
                "score": 0.0,
            }
        ]

    segment_bpms = [float(segment["bpm"]) for segment in segments]
    bpm_min = min(segment_bpms)
    bpm_max = max(segment_bpms)
    bpm_avg = float(statistics.median(segment_bpms))
    bpm_span = bpm_max - bpm_min
    consistency = float(analyzed.get("consistency") or 0.0)
    long_tempo_span = float(
        analyzed.get("long_tempo_span", bpm_span)
    )
    interval_cv = float(analyzed.get("interval_cv") or 0.0)
    dynamic = (
        len(segments) >= 2
        and bpm_span >= MIN_DYNAMIC_SPAN_BPM
    )

    result: dict[str, Any] = {
        "ok": True,
        "path": str(path),
        "serato_bpm": serato_bpm,
        "detected_bpm": float(analyzed.get("tempo") or bpm_avg),
        "bpm_min": float(bpm_min),
        "bpm_max": float(bpm_max),
        "bpm_avg": float(bpm_avg),
        "bpm_span": float(bpm_span),
        "long_tempo_span": float(long_tempo_span),
        "interval_cv": float(interval_cv),
        "grid_consistency": consistency,
        "beat_count": len(beats),
        "phase_shift_ms": 0.0,
        "intro_marker": False,
        "dynamic": bool(dynamic),
        "written": False,
        "force": bool(force),
    }
    if not dynamic and not force:
        result["reason"] = "constant_tempo"
        return result

    grids = [
        {
            "bpm": float(segment["bpm"]),
            "phase": float(segment["phase"]),
            "score": float(segment.get("score") or 0.0),
        }
        for segment in segments
    ]
    serato_offset = _estimate_serato_offset(
        reference_existing,
        segments,
    )
    markers: list[dict[str, Any]] = []
    tempo_segments: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []
    if len(segments) == 1:
        bpm = float(grids[0]["bpm"])
        position = float(segments[0]["start_s"]) + serato_offset
        markers.append({"position_s": float(position), "bpm": bpm})
        tempo_segments.append(
            {
                "start_s": float(position),
                "end_s": float(duration),
                "bpm": bpm,
            }
        )
    else:
        actual_bpms: list[float] = []
        for index, segment in enumerate(segments):
            bpm = float(grids[index]["bpm"])
            period = 60.0 / bpm
            start_ext = float(segment["start_s"])
            position = start_ext + serato_offset
            if index == len(segments) - 1:
                actual_bpms.append(bpm)
                markers.append(
                    {
                        "position_s": float(position),
                        "bpm": bpm,
                    }
                )
                tempo_segments.append(
                    {
                        "start_s": float(position),
                        "end_s": float(duration),
                        "bpm": bpm,
                    }
                )
                continue

            next_ext = float(segments[index + 1]["start_s"])
            next_position = next_ext + serato_offset
            last_old_time = float(segment["last_beat_s"])
            gap_last = next_ext - last_old_time
            aligned_at_last = (
                abs(gap_last) <= BRIDGE_MISMATCH_THRESHOLD_S
            )
            aligned_at_next = (
                abs(gap_last - period)
                <= BRIDGE_MISMATCH_THRESHOLD_S
            )
            if aligned_at_last or aligned_at_next or last_old_time <= start_ext + 0.02:
                beat_count = max(
                    1,
                    int(round((next_ext - start_ext) / period)),
                )
                actual_bpm = beat_count * 60.0 / (next_ext - start_ext)
                actual_bpms.append(actual_bpm)
                markers.append(
                    {
                        "position_s": float(position),
                        "beats_till_next": int(beat_count),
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
                bridge_beats = max(
                    1,
                    int(round((last_old_time - start_ext) / period)),
                )
                bridge_position = last_old_time + serato_offset
                bridge_gap = next_ext - last_old_time
                actual_bpm = bridge_beats * 60.0 / (
                    last_old_time - start_ext
                )
                actual_bpms.append(actual_bpm)
                markers.append(
                    {
                        "position_s": float(position),
                        "beats_till_next": int(bridge_beats),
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
                        "bpm": float(60.0 / max(1e-6, bridge_gap)),
                    }
                )
                tempo_segments.append(
                    {
                        "start_s": float(position),
                        "end_s": float(bridge_position),
                        "bpm": float(actual_bpm),
                    }
                )
        result["bpm_min"] = float(min(actual_bpms))
        result["bpm_max"] = float(max(actual_bpms))
        result["bpm_avg"] = float(statistics.median(actual_bpms))
        result["bpm_span"] = float(
            result["bpm_max"] - result["bpm_min"]
        )
        result["transitions"] = transitions

    if len(markers) > MAX_MARKERS:
        return {
            "ok": False,
            "reason": "too_many_markers",
            "path": str(path),
        }
    encoded = serialize_beatgrid(markers, footer=footer)
    result["markers"] = len(markers)
    result["tempo_segments"] = tempo_segments
    result["phase_shift_ms"] = serato_offset * 1000.0
    result["intro_marker"] = bool(
        markers and float(markers[0]["position_s"]) < 0.0
    )
    if dry_run:
        result["reason"] = "dry_run"
        return result

    backup_path: Path | None = None
    if backup_dir is not None:
        backup_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:10]
        backup_path = backup_dir / f"{path.stem}.{digest}{path.suffix}"
        shutil.copy2(path, backup_path)
    id3.replace_geob(path, BEATGRID_GEOB, encoded)
    result["written"] = True
    result["reason"] = "written"
    result["backup_path"] = str(backup_path) if backup_path else ""
    return result


def analyze_with_neural_grid(
    path: Path,
    dry_run: bool = False,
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
    if id3.read_geob(path, BEATGRID_GEOB) is None:
        return {
            "ok": False,
            "reason": "not_analyzed_by_serato",
            "path": str(path),
        }
    serato_bpm = _serato_bpm(path)
    quick = _analyze_audio(path, serato_bpm, quick=True)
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
    if len(quick_bpms) < 2 or span < MIN_DYNAMIC_SPAN_BPM:
        avg_bpm = float(quick.get("tempo") or 0.0)
        return {
            "ok": True,
            "path": str(path),
            "dynamic": False,
            "written": False,
            "reason": "constant_tempo",
            "bpm_avg": avg_bpm,
            "bpm_min": avg_bpm,
            "bpm_max": avg_bpm,
            "markers": 0,
            "tempo_span": float(span),
        }

    import neural_grid

    result = neural_grid.analyze_and_write_grid(
        path,
        dry_run=dry_run,
    )
    if not result.get("ok"):
        return result
    beatgrid_markers = list(result.get("markers") or [])
    bpms = [
        float(segment["bpm"])
        for segment in result.get("tempo_segments") or []
        if float(segment.get("bpm") or 0.0) > 0
    ]
    upgraded = dict(result)
    upgraded["beatgrid_markers"] = beatgrid_markers
    upgraded["markers"] = len(beatgrid_markers)
    upgraded["dynamic"] = True
    upgraded["bpm_min"] = min(bpms) if bpms else 0.0
    upgraded["bpm_max"] = max(bpms) if bpms else 0.0
    upgraded["bpm_avg"] = (
        float(statistics.median(bpms)) if bpms else 0.0
    )
    return upgraded


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Analyze and write a dynamic Serato BeatGrid."
    )
    parser.add_argument("file", type=Path)
    parser.add_argument("--analyze", action="store_true")
    parser.add_argument("--inspect", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    try:
        if args.analyze:
            result = analyze_with_neural_grid(
                args.file,
                dry_run=args.dry_run,
            )
        else:
            result = inspect_file(args.file.expanduser().resolve())
    except Exception as exc:
        result = {
            "ok": False,
            "reason": "exception",
            "error": str(exc),
            "path": str(args.file),
        }
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
