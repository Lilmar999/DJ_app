from __future__ import annotations

import json
import math
import os
import re
import statistics
import threading
import time
import importlib.util
import warnings
from pathlib import Path
from typing import Any

import config
import energy_calibration


# Avoid OpenBLAS worker threads in this long-running helper process.
for _thread_env in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
):
    os.environ.setdefault(_thread_env, "1")
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
os.environ.setdefault("TF_NUM_INTRAOP_THREADS", "1")
os.environ.setdefault("TF_NUM_INTEROP_THREADS", "1")


SAMPLE_RATE = 8000
SAMPLE_SECONDS = 45.0
START_FRACTION = 0.35
RMS_MIN_DB = -35.0
RMS_SPAN_DB = 25.0
ONSET_SCALE = 4.0
CENTROID_SCALE = 3000.0
PROFILE_VERSION = 3
MODEL_SAMPLE_RATE = 16000
MODEL_INPUT_SAMPLES = 59049
ACOUSTIC_WINDOW_SECONDS = 6.0
ANALYSIS_FRACTIONS = (0.20, 0.50, 0.80)
MAX_STYLE_ENERGY_OFFSET = 0.06

ESSENTIA_BACKEND = "essentia_effnet_discogs400"
ESSENTIA_EMBEDDING_FILE = "discogs-effnet-bs64-1.pb"
ESSENTIA_EMBEDDING_METADATA = "discogs-effnet-bs64-1.json"
ESSENTIA_HEADS = {
    "genre": {
        "weights": "genre_discogs400-discogs-effnet-1.pb",
        "metadata": "genre_discogs400-discogs-effnet-1.json",
        "input": "serving_default_model_Placeholder",
        "output": "PartitionedCall:0",
    },
    "mood_theme": {
        "weights": "mtg_jamendo_moodtheme-discogs-effnet-1.pb",
        "metadata": "mtg_jamendo_moodtheme-discogs-effnet-1.json",
        "input": "model/Placeholder",
        "output": "model/Sigmoid",
    },
    "aggressive": {
        "weights": "mood_aggressive-discogs-effnet-1.pb",
        "metadata": "mood_aggressive-discogs-effnet-1.json",
        "input": "model/Placeholder",
        "output": "model/Softmax",
    },
    "happy": {
        "weights": "mood_happy-discogs-effnet-1.pb",
        "metadata": "mood_happy-discogs-effnet-1.json",
        "input": "model/Placeholder",
        "output": "model/Softmax",
    },
    "party": {
        "weights": "mood_party-discogs-effnet-1.pb",
        "metadata": "mood_party-discogs-effnet-1.json",
        "input": "model/Placeholder",
        "output": "model/Softmax",
    },
    "relaxed": {
        "weights": "mood_relaxed-discogs-effnet-1.pb",
        "metadata": "mood_relaxed-discogs-effnet-1.json",
        "input": "model/Placeholder",
        "output": "model/Softmax",
    },
    "sad": {
        "weights": "mood_sad-discogs-effnet-1.pb",
        "metadata": "mood_sad-discogs-effnet-1.json",
        "input": "model/Placeholder",
        "output": "model/Softmax",
    },
    "danceability": {
        "weights": "danceability-discogs-effnet-1.pb",
        "metadata": "danceability-discogs-effnet-1.json",
        "input": "model/Placeholder",
        "output": "model/Softmax",
    },
    "engagement": {
        "weights": "engagement_regression-discogs-effnet-1.pb",
        "metadata": "engagement_regression-discogs-effnet-1.json",
        "input": "model/Placeholder",
        "output": "model/Identity",
    },
}

STYLE_ALIASES = {
    "arfo": "afro",
    "afrobeat": "afro",
    "afrobeats": "afro",
    "afro house": "afro",
    "plug": "plug",
    "pluggnb": "pluggnb",
    "plug gnb": "pluggnb",
    "hip hop": "hiphop",
    "hip-hop": "hiphop",
    "hiphop": "hiphop",
    "rap": "hiphop",
    "cloud rap": "cloud rap",
    "grime": "grime",
    "r&b": "rnb",
    "rn b": "rnb",
    "rnb": "rnb",
    "rhythm & blues": "rnb",
    "contemporary r&b": "rnb",
    "neo soul": "rnb",
    "uk garage": "ukg",
    "ukg": "ukg",
    "speed ukg": "ukg",
    "uk bass": "ukbass",
    "bass uk": "ukbass",
    "jersey club": "jersey club",
    "jerseyclub": "jersey club",
    "tech house": "tech house",
    "deep house": "house",
    "bass house": "house",
    "acid techno": "techno",
    "phily drill": "drill",
    "philly drill": "drill",
    "sexy drill": "drill",
    "dance/pop": "pop",
    "dance pop": "pop",
    "k-pop": "kpop",
    "kpop": "kpop",
    "baile funk": "baile funk",
    "amapiano": "amapiano",
    "latin": "latin",
    "latin music": "latin",
    "dancehall": "dancehall",
    "reggae": "reggae",
    "loop samples": "other",
}

STYLE_FAMILIES = {
    "trap": "hiphop",
    "plug": "hiphop",
    "pluggnb": "hiphop",
    "rage": "hiphop",
    "melody": "hiphop",
    "glo": "hiphop",
    "memphis": "hiphop",
    "detroit": "hiphop",
    "drill": "hiphop",
    "hiphop": "hiphop",
    "cloud rap": "hiphop",
    "grime": "hiphop",
    "pop rap": "hiphop",
    "new school": "hiphop",
    "new jazz": "hiphop",
    "old school": "hiphop",
    "boombap": "hiphop",
    "jazz rap": "hiphop",
    "jerk": "hiphop",
    "house": "electronic",
    "tech house": "electronic",
    "techno": "electronic",
    "rave": "electronic",
    "dnb": "electronic",
    "dubstep": "electronic",
    "hardcore": "electronic",
    "hyperpop": "electronic",
    "ukg": "uk",
    "ukbass": "uk",
    "jersey club": "uk",
    "afro": "global",
    "amapiano": "global",
    "baile funk": "global",
    "latin": "global",
    "dancehall": "global",
    "reggae": "global",
    "jazz": "jazz",
    "rock": "rock",
    "classical": "classical",
    "blues": "blues",
    "country": "country",
    "rnb": "rnb",
    "pop": "pop",
    "kpop": "pop",
    "intro": "other",
    "transition": "other",
    "other": "other",
}

STYLE_DISPLAY = {
    "trap": "Trap",
    "plug": "Plug",
    "pluggnb": "Pluggnb",
    "rage": "Rage",
    "melody": "Melody",
    "glo": "Glo",
    "memphis": "Memphis",
    "detroit": "Detroit",
    "drill": "Drill",
    "hiphop": "Hip-Hop",
    "cloud rap": "Cloud Rap",
    "grime": "Grime",
    "pop rap": "Pop Rap",
    "afro": "Afro",
    "amapiano": "Amapiano",
    "baile funk": "Baile Funk",
    "ukg": "UKG",
    "ukbass": "UK Bass",
    "jersey club": "Jersey Club",
    "house": "House",
    "tech house": "Tech House",
    "techno": "Techno",
    "rave": "Rave",
    "dnb": "DnB",
    "dubstep": "Dubstep",
    "rnb": "R&B",
    "pop": "Pop",
    "kpop": "K-Pop",
    "latin": "Latin",
    "dancehall": "Dancehall",
    "reggae": "Reggae",
    "jazz": "Jazz",
    "rock": "Rock",
    "classical": "Classical",
    "blues": "Blues",
    "country": "Country",
    "electronic": "Electronic",
    "other": "Other",
    "unknown": "Unknown",
}

_MUSIC_MODEL: tuple[Any, list[str]] | None = None
_ESSENTIA_RUNTIME: dict[str, Any] | None = None
_ESSENTIA_LOCK = threading.Lock()


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def resolve_track_path(file_path: str | Path) -> str:
    if not file_path:
        return ""
    path = Path(file_path).expanduser()
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


def bpm_level(bpm: float) -> float:
    if bpm <= 0:
        return 0.5
    return _clamp((float(bpm) - 70.0) / 110.0)


def bpm_proxy_energy(bpm: float) -> float:
    return _clamp(0.45 + 0.30 * bpm_level(bpm))


def energy_from_audio_part(audio_part: float, bpm: float) -> float:
    return _clamp(float(audio_part) + 0.15 * bpm_level(bpm))


def transition_score(
    current_energy: float | None,
    candidate_energy: float | None,
) -> float:
    if current_energy is None or candidate_energy is None:
        return 0.5
    current = _clamp(current_energy)
    candidate = _clamp(candidate_energy)
    delta = candidate - current
    distance = abs(delta)
    if distance >= 0.25:
        return 0.0
    score = max(0.0, 1.0 - (distance / 0.22) ** 1.4)
    if delta < -0.12:
        score *= 0.85
    return _clamp(score)


def analysis_available() -> bool:
    return all(
        importlib.util.find_spec(name) is not None
        for name in ("librosa", "numpy", "soundfile")
    )


def normalize_style(value: Any) -> str:
    text = str(value or "").strip().casefold().replace("\r", " ").replace(
        "\n", " "
    )
    if not text:
        return ""
    text = re.sub(r"\s+", " ", text)
    if text in STYLE_ALIASES:
        return STYLE_ALIASES[text]
    compact = text.replace("_", " ").replace("-", " ")
    compact = re.sub(r"\s+", " ", compact).strip()
    if compact in STYLE_ALIASES:
        return STYLE_ALIASES[compact]
    for token in re.split(r"[/,;|]+", compact):
        token = token.strip()
        if token in STYLE_ALIASES:
            return STYLE_ALIASES[token]
    return compact.split(" ")[0] if compact else ""


def style_family(style: Any) -> str:
    normalized = normalize_style(style)
    if not normalized:
        return "other"
    return STYLE_FAMILIES.get(normalized, "other")


def style_display(style: Any) -> str:
    normalized = normalize_style(style)
    if not normalized:
        return ""
    return STYLE_DISPLAY.get(normalized, normalized.title())


def style_compatibility(current: Any, candidate: Any) -> float:
    left = normalize_style(current)
    right = normalize_style(candidate)
    if not left or not right or "unknown" in {left, right}:
        return 0.42
    if left == right:
        return 1.0
    left_family = style_family(left)
    right_family = style_family(right)
    if left_family == right_family and left_family != "other":
        return 0.78
    pair = frozenset((left_family, right_family))
    if pair in {
        frozenset(("hiphop", "rnb")),
        frozenset(("hiphop", "pop")),
        frozenset(("global", "rnb")),
        frozenset(("global", "pop")),
        frozenset(("electronic", "uk")),
        frozenset(("electronic", "pop")),
    }:
        return 0.56
    return 0.25


def embedding_similarity(left: Any, right: Any) -> float | None:
    if not left or not right or len(left) != len(right):
        return None
    dot = 0.0
    left_norm = 0.0
    right_norm = 0.0
    for a, b in zip(left, right):
        try:
            av = float(a)
            bv = float(b)
        except (TypeError, ValueError):
            return None
        dot += av * bv
        left_norm += av * av
        right_norm += bv * bv
    if left_norm <= 1e-12 or right_norm <= 1e-12:
        return None
    cosine = dot / math.sqrt(left_norm * right_norm)
    if len(left) == 1280:
        # Discogs-EffNet produces a wider cosine band; typical related tracks
        # land around 0.55..0.85 rather than the tighter MSD range.
        return _clamp((cosine - 0.35) / 0.55)
    # The MSD tagger produces a compact, mostly-positive embedding space.
    # Map the meaningful 0.68..1.00 band onto a useful 0..1 score.
    return _clamp((cosine - 0.68) / 0.32)


def _band_score(value: float, center: float, width: float) -> float:
    if value <= 0 or width <= 0:
        return 0.0
    return math.exp(-0.5 * ((value - center) / width) ** 2)


def infer_style(
    features: dict[str, Any],
    tags: dict[str, float],
    bpm: float,
    filename_hint: str = "",
) -> tuple[str, float, dict[str, float]]:
    hint = re.sub(
        r"[_\-.]+",
        " ",
        str(filename_hint or "").casefold(),
    )
    hint = re.sub(r"\s+", " ", hint)
    if re.search(r"\bplug\s*gnb\b|\bpluggnb\b", hint):
        return "pluggnb", 0.96, {"pluggnb": 0.96}
    if "jersey club" in hint:
        return "jersey club", 0.95, {"jersey club": 0.95}
    if "amapiano" in hint:
        return "amapiano", 0.94, {"amapiano": 0.94}
    if "afrobeat" in hint or re.search(r"\bafro\b", hint):
        return "afro", 0.92, {"afro": 0.92}
    if "uk garage" in hint or re.search(r"\bukg\b", hint):
        return "ukg", 0.92, {"ukg": 0.92}

    hiphop = _clamp(float(tags.get("Hip-Hop") or 0.0))
    rnb = _clamp(
        float(tags.get("rnb") or 0.0)
        + 0.35 * float(tags.get("soul") or 0.0)
        + 0.20 * float(tags.get("sexy") or 0.0)
    )
    pop = _clamp(
        float(tags.get("pop") or 0.0)
        + 0.25 * float(tags.get("indie pop") or 0.0)
    )
    dance = _clamp(float(tags.get("dance") or 0.0))
    electronic = _clamp(
        max(
            float(tags.get("electronic") or 0.0),
            float(tags.get("electronica") or 0.0),
            float(tags.get("House") or 0.0),
            float(tags.get("electro") or 0.0),
            float(tags.get("techno") or 0.0),
        )
    )
    sub_bass = _clamp(float(features.get("sub_bass") or 0.0) / 0.80)
    percussive = _clamp(float(features.get("percussive") or 0.0))
    onset = _clamp(float(features.get("onset_mean") or 0.0) / 2.0)
    bpm_value = float(bpm or features.get("bpm") or 0.0)
    if bpm_value <= 0:
        bpm_value = float(features.get("bpm") or 0.0)

    scores: dict[str, float] = {}
    if bpm_value > 0:
        scores["afro"] = (
            0.35 * (1.0 - sub_bass)
            + 0.24 * dance
            + 0.20 * pop
            + 0.18 * rnb
            + 0.14 * onset
            + 0.22 * _band_score(bpm_value, 105.0, 20.0)
        )
        scores["trap"] = (
            0.72 * hiphop
            + 0.18 * sub_bass
            + 0.12 * onset
            - 0.28 * rnb
            + 0.15 * _band_score(bpm_value, 145.0, 30.0)
        )
        scores["electronic"] = (
            0.58 * electronic
            + 0.18 * dance
            + 0.18 * _band_score(bpm_value, 126.0, 22.0)
        )
        scores["ukg"] = (
            0.42 * electronic
            + 0.22 * (1.0 - sub_bass)
            + 0.18 * percussive
            + 0.22 * _band_score(bpm_value, 134.0, 11.0)
        )
    else:
        scores["trap"] = 0.72 * hiphop + 0.18 * sub_bass + 0.12 * onset - 0.28 * rnb
        scores["afro"] = 0.24 * dance + 0.20 * pop + 0.18 * rnb + 0.25 * (1.0 - sub_bass)
        scores["electronic"] = 0.58 * electronic + 0.18 * dance
        scores["ukg"] = 0.42 * electronic + 0.22 * (1.0 - sub_bass)
    scores["rnb"] = rnb
    scores["pop"] = pop

    best_style, best_score = max(scores.items(), key=lambda item: item[1])
    if best_score >= 0.34:
        return best_style, float(_clamp(best_score)), scores
    if hiphop >= 0.32:
        return "hiphop", float(_clamp(hiphop)), scores
    if electronic >= 0.38:
        return "electronic", float(_clamp(electronic)), scores
    if rnb >= 0.38:
        return "rnb", float(_clamp(rnb)), scores
    return "unknown", 0.0, scores


def _build_tag_energy(tags: dict[str, float]) -> tuple[float, float, float]:
    def tag(name: str) -> float:
        return max(0.0, float(tags.get(name) or 0.0))

    drive = (
        0.55 * tag("party")
        + 0.45 * tag("dance")
        + 0.45 * tag("electronic")
        + 0.35 * tag("electronica")
        + 0.45 * tag("House")
        + 0.40 * tag("electro")
        + 0.35 * tag("Hip-Hop")
        + 0.45 * tag("heavy metal")
        + 0.28 * tag("punk")
        + 0.20 * tag("rock")
        + 0.18 * tag("sexy")
        + 0.18 * tag("catchy")
    )
    calm = (
        0.55 * tag("chill")
        + 0.60 * tag("chillout")
        + 0.50 * tag("Mellow")
        + 0.55 * tag("ambient")
        + 0.38 * tag("acoustic")
        + 0.45 * tag("easy listening")
        + 0.22 * tag("sad")
        + 0.16 * tag("beautiful")
    )
    drive_norm = _clamp(drive / 1.45)
    calm_norm = _clamp(calm / 1.25)
    return _clamp(0.5 + 0.55 * drive_norm - 0.55 * calm_norm), drive_norm, calm_norm


def _empty_profile(
    *,
    source: str = "bpm",
    energy: float = 0.5,
    style: str = "",
    style_source: str = "unknown",
) -> dict[str, Any]:
    return {
        "profile_version": PROFILE_VERSION,
        "energy": float(_clamp(energy)),
        "content_energy": float(_clamp(energy)),
        "raw_energy": float(_clamp(energy)),
        "calibration": {"applied": False, "anchor_count": 0},
        "source": source,
        "style": normalize_style(style),
        "style_display": style_display(style),
        "style_source": style_source,
        "style_confidence": 0.0,
        "style_scores": {},
        "sound_tags": {},
        "embedding": [],
        "features": {},
    }


def _load_music_model() -> tuple[Any, list[str]] | None:
    global _MUSIC_MODEL
    if _MUSIC_MODEL is not None:
        return _MUSIC_MODEL
    if (
        not config.SOTA_MUSIC_MODEL_FILE.is_file()
        or not config.SOTA_MUSIC_TAGS_FILE.is_file()
    ):
        return None
    try:
        import torch
        import torch.nn as nn
        import torchaudio
    except Exception:
        return None

    class _Res2d(nn.Module):
        def __init__(
            self,
            input_channels: int,
            output_channels: int,
            shape: int = 3,
            stride: int = 2,
        ) -> None:
            super().__init__()
            self.conv_1 = nn.Conv2d(
                input_channels,
                output_channels,
                shape,
                stride=stride,
                padding=shape // 2,
            )
            self.bn_1 = nn.BatchNorm2d(output_channels)
            self.conv_2 = nn.Conv2d(
                output_channels,
                output_channels,
                shape,
                padding=shape // 2,
            )
            self.bn_2 = nn.BatchNorm2d(output_channels)
            self.diff = stride != 1 or input_channels != output_channels
            if self.diff:
                self.conv_3 = nn.Conv2d(
                    input_channels,
                    output_channels,
                    shape,
                    stride=stride,
                    padding=shape // 2,
                )
                self.bn_3 = nn.BatchNorm2d(output_channels)
            self.relu = nn.ReLU()

        def forward(self, value: Any) -> Any:
            output = self.bn_2(
                self.conv_2(self.relu(self.bn_1(self.conv_1(value))))
            )
            if self.diff:
                value = self.bn_3(self.conv_3(value))
            return self.relu(value + output)

    class _ShortChunkCNNRes(nn.Module):
        def __init__(self, n_channels: int = 128, classes: int = 50) -> None:
            super().__init__()
            self.spec = torchaudio.transforms.MelSpectrogram(
                sample_rate=MODEL_SAMPLE_RATE,
                n_fft=512,
                f_min=0.0,
                f_max=8000.0,
                n_mels=128,
            )
            self.to_db = torchaudio.transforms.AmplitudeToDB()
            self.spec_bn = nn.BatchNorm2d(1)
            self.layer1 = _Res2d(1, n_channels, stride=2)
            self.layer2 = _Res2d(n_channels, n_channels, stride=2)
            self.layer3 = _Res2d(n_channels, n_channels * 2, stride=2)
            self.layer4 = _Res2d(n_channels * 2, n_channels * 2, stride=2)
            self.layer5 = _Res2d(n_channels * 2, n_channels * 2, stride=2)
            self.layer6 = _Res2d(n_channels * 2, n_channels * 2, stride=2)
            self.layer7 = _Res2d(n_channels * 2, n_channels * 4, stride=2)
            self.dense1 = nn.Linear(n_channels * 4, n_channels * 4)
            self.bn = nn.BatchNorm1d(n_channels * 4)
            self.dense2 = nn.Linear(n_channels * 4, classes)
            self.dropout = nn.Dropout(0.5)
            self.relu = nn.ReLU()

        def forward(self, value: Any) -> tuple[Any, Any]:
            value = self.spec(value)
            value = self.to_db(value)
            value = self.spec_bn(value.unsqueeze(1))
            for layer in (
                self.layer1,
                self.layer2,
                self.layer3,
                self.layer4,
                self.layer5,
                self.layer6,
                self.layer7,
            ):
                value = layer(value)
            value = value.squeeze(2)
            if value.size(-1) != 1:
                value = nn.MaxPool1d(value.size(-1))(value)
            value = value.squeeze(2)
            embedding = self.relu(self.bn(self.dense1(value)))
            logits = self.dense2(self.dropout(embedding))
            return nn.Sigmoid()(logits), embedding

    try:
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message="At least one mel filterbank has all zero values.*",
            )
            model = _ShortChunkCNNRes()
        checkpoint = torch.load(
            str(config.SOTA_MUSIC_MODEL_FILE),
            map_location="cpu",
            weights_only=False,
        )
        state = checkpoint.get("state_dict") if isinstance(checkpoint, dict) else None
        if state is None:
            state = checkpoint
        model.load_state_dict(state)
        model.eval()
        try:
            torch.set_num_threads(1)
        except Exception:
            pass
        tags = [
            line.strip()
            for line in config.SOTA_MUSIC_TAGS_FILE.read_text(
                encoding="utf-8"
            ).splitlines()
            if line.strip()
        ]
        _MUSIC_MODEL = (model, tags)
        return _MUSIC_MODEL
    except Exception:
        return None


def _load_sample(path: Path, np, librosa, soundfile) -> tuple[Any, int]:
    try:
        with soundfile.SoundFile(str(path)) as handle:
            sample_rate = int(handle.samplerate)
            total_frames = int(handle.frames)
            if sample_rate <= 0 or total_frames <= 0:
                raise ValueError("empty audio")
            wanted = min(total_frames, int(sample_rate * SAMPLE_SECONDS))
            start = int(total_frames * START_FRACTION)
            start = min(start, max(0, total_frames - wanted))
            try:
                handle.seek(start)
            except Exception:
                try:
                    handle.seek(0)
                except Exception:
                    pass
            data = handle.read(
                wanted,
                dtype="float32",
                always_2d=True,
            )
            if data.shape[0] == 0:
                raise ValueError("no audio frames")
            samples = data[:, 0]
    except Exception:
        samples, sample_rate = librosa.load(
            str(path),
            sr=SAMPLE_RATE,
            mono=True,
        )
        limit = int(SAMPLE_RATE * SAMPLE_SECONDS)
        if len(samples) > limit:
            start = max(0, int(len(samples) * START_FRACTION))
            start = min(start, len(samples) - limit)
            samples = samples[start : start + limit]
        sample_rate = SAMPLE_RATE

    if sample_rate != SAMPLE_RATE:
        samples = librosa.resample(
            samples,
            orig_sr=sample_rate,
            target_sr=SAMPLE_RATE,
        )
        sample_rate = SAMPLE_RATE
    if len(samples) < 1024:
        raise ValueError("audio sample too short")
    return samples, sample_rate


def _analysis_windows(samples: Any, sample_rate: int, np: Any) -> list[Any]:
    total = len(samples)
    if total <= 0:
        return []
    wanted = max(1024, int(round(sample_rate * ACOUSTIC_WINDOW_SECONDS)))
    if total <= wanted:
        return [samples]
    windows: list[Any] = []
    for fraction in ANALYSIS_FRACTIONS:
        center = int(round(total * fraction))
        start = max(0, min(total - wanted, center - wanted // 2))
        segment = samples[start : start + wanted]
        if len(segment) >= 1024:
            windows.append(segment)
    return windows or [samples[:wanted]]


def _window_features(
    window: Any,
    sample_rate: int,
    np: Any,
    librosa: Any,
) -> dict[str, float]:
    samples = np.asarray(window, dtype=np.float32)
    rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))
    rms_db = 20.0 * math.log10(max(rms, 1e-9))
    spectrum = librosa.stft(
        samples,
        n_fft=1024,
        hop_length=256,
    )
    magnitude = np.abs(spectrum)
    power = magnitude ** 2
    freqs = librosa.fft_frequencies(sr=sample_rate, n_fft=1024)
    total_power = float(np.sum(power)) + 1e-9
    sub_bass = float(np.sum(power[(freqs >= 25.0) & (freqs < 90.0)])) / total_power
    bass = float(np.sum(power[(freqs >= 90.0) & (freqs < 250.0)])) / total_power
    centroid_frames = librosa.feature.spectral_centroid(
        S=magnitude,
        sr=sample_rate,
    )[0]
    centroid = (
        float(np.mean(centroid_frames)) if len(centroid_frames) else 0.0
    )
    onset_env = librosa.onset.onset_strength(
        y=samples,
        sr=sample_rate,
        hop_length=256,
    )
    onset_env = np.maximum(np.asarray(onset_env, dtype=np.float64), 0.0)
    onset_mean = float(np.mean(onset_env)) if len(onset_env) else 0.0
    duration = max(0.1, len(samples) / float(sample_rate))
    if len(onset_env):
        onset_times = librosa.onset.onset_detect(
            onset_envelope=onset_env,
            sr=sample_rate,
            hop_length=256,
            units="time",
            normalize=True,
        )
        onset_rate = float(len(onset_times)) / duration
    else:
        onset_rate = 0.0
    pulse_clarity = 0.0
    if len(onset_env) >= 16 and float(np.std(onset_env)) > 1e-9:
        centered = onset_env - float(np.mean(onset_env))
        correlation = np.correlate(centered, centered, mode="full")[
            len(centered) - 1 :
        ]
        if len(correlation) > 2 and correlation[0] > 1e-9:
            correlation = correlation / correlation[0]
            onset_fps = float(sample_rate) / 256.0
            lag_low = max(1, int(round(onset_fps * 60.0 / 200.0)))
            lag_high = min(
                len(correlation) - 1,
                int(round(onset_fps * 60.0 / 65.0)),
            )
            if lag_high > lag_low:
                pulse_clarity = float(
                    np.max(correlation[lag_low : lag_high + 1])
                )
    try:
        harmonic, percussive = librosa.decompose.hpss(spectrum)
        percussive_ratio = float(
            np.sum(np.abs(percussive))
            / (np.sum(np.abs(harmonic)) + np.sum(np.abs(percussive)) + 1e-9)
        )
    except Exception:
        percussive_ratio = 0.45
    try:
        rms_frames = librosa.feature.rms(
            y=samples,
            frame_length=4096,
            hop_length=2048,
        )[0]
        rms_frames = np.maximum(np.asarray(rms_frames, dtype=np.float64), 1e-9)
        rms_frame_db = 20.0 * np.log10(rms_frames)
        dynamics_db = float(
            np.percentile(rms_frame_db, 90.0)
            - np.percentile(rms_frame_db, 10.0)
        )
    except Exception:
        dynamics_db = 0.0
    return {
        "rms_db": float(rms_db),
        "sub_bass": float(_clamp(sub_bass)),
        "bass": float(_clamp(bass)),
        "centroid": float(centroid),
        "onset_mean": float(onset_mean),
        "onset_rate": float(onset_rate),
        "pulse_clarity": float(_clamp(pulse_clarity)),
        "percussive": float(_clamp(percussive_ratio)),
        "dynamics_db": float(max(0.0, dynamics_db)),
    }


def _music_tag_features(
    windows: list[Any],
    np: Any,
) -> tuple[dict[str, float], list[float]]:
    loaded = _load_music_model()
    if loaded is None or not windows:
        return {}, []
    model, tag_names = loaded
    try:
        import torch
    except Exception:
        return {}, []
    chunks: list[Any] = []
    for window in windows:
        values = np.asarray(window, dtype=np.float32)
        if len(values) < MODEL_INPUT_SAMPLES:
            values = np.pad(
                values,
                (0, MODEL_INPUT_SAMPLES - len(values)),
                mode="constant",
            )
        start = max(0, (len(values) - MODEL_INPUT_SAMPLES) // 2)
        chunks.append(values[start : start + MODEL_INPUT_SAMPLES])
    if not chunks:
        return {}, []
    tensor = torch.from_numpy(np.stack(chunks))
    try:
        with torch.inference_mode():
            tag_tensor, embedding_tensor = model(tensor)
        tag_values = tag_tensor.detach().cpu().numpy().astype(np.float64)
        embedding_values = (
            embedding_tensor.detach().cpu().numpy().astype(np.float64)
        )
        tags = {
            name: float(np.mean(tag_values[:, index]))
            for index, name in enumerate(tag_names)
            if index < tag_values.shape[1]
        }
        norms = np.linalg.norm(embedding_values, axis=1, keepdims=True)
        normalized = embedding_values / np.maximum(norms, 1e-9)
        mean_embedding = np.mean(normalized, axis=0)
        mean_embedding /= max(float(np.linalg.norm(mean_embedding)), 1e-9)
        return tags, [float(value) for value in mean_embedding]
    except Exception:
        return {}, []


def essentia_available() -> bool:
    if importlib.util.find_spec("essentia") is None:
        return False
    model_dir = Path(config.ESSENTIA_MODEL_DIR)
    required = [
        model_dir / ESSENTIA_EMBEDDING_FILE,
        model_dir / ESSENTIA_EMBEDDING_METADATA,
    ]
    for spec in ESSENTIA_HEADS.values():
        required.append(model_dir / str(spec["weights"]))
        required.append(model_dir / str(spec["metadata"]))
    return all(path.is_file() for path in required)


def _load_essentia_runtime() -> dict[str, Any] | None:
    global _ESSENTIA_RUNTIME
    if isinstance(_ESSENTIA_RUNTIME, dict):
        return _ESSENTIA_RUNTIME or None
    if not essentia_available():
        _ESSENTIA_RUNTIME = {}
        return None
    try:
        import essentia as essentia_module
        from essentia import _essentia, common as essentia_common
        essentia_module.log.infoActive = False
        essentia_module.log.warningActive = False

        model_dir = Path(config.ESSENTIA_MODEL_DIR)
        classes = {
            "embedding": list(
                json.loads(
                    (model_dir / ESSENTIA_EMBEDDING_METADATA).read_text(
                        encoding="utf-8"
                    )
                ).get("classes")
                or []
            )
        }
        for key, spec in ESSENTIA_HEADS.items():
            payload = json.loads(
                (model_dir / str(spec["metadata"])).read_text(
                    encoding="utf-8"
                )
            )
            label_list = [
                str(label) for label in (payload.get("classes") or [])
            ]
            if not label_list:
                raise ValueError(f"missing Essentia classes for {key}")
            classes[key] = label_list
    except Exception:
        _ESSENTIA_RUNTIME = {}
        return None
    _ESSENTIA_RUNTIME = {
        "Algorithm": _essentia.Algorithm,
        "convertData": essentia_common.convertData,
        "Edt": essentia_common.Edt,
        "classes": classes,
    }
    return _ESSENTIA_RUNTIME


def _central_prediction_slice(values: Any, np: Any) -> Any:
    array = np.asarray(values, dtype=np.float64)
    if array.ndim == 0:
        return array
    frames = int(array.shape[0])
    if frames >= 5:
        trim = max(1, int(frames * 0.10))
        if frames - (2 * trim) >= 3:
            array = array[trim:-trim]
    return array


def _essentia_algorithm(
    runtime: dict[str, Any],
    name: str,
    **kwargs: Any,
) -> Any:
    algorithm = runtime["Algorithm"](name)
    converted: dict[str, Any] = {}
    for key, value in kwargs.items():
        goal_type = algorithm.paramType(key)
        converted[key] = runtime["convertData"](value, goal_type)
    algorithm.__configure__(**converted)
    return algorithm


def _essentia_compute(
    runtime: dict[str, Any],
    algorithm: Any,
    value: Any,
    np: Any,
) -> Any:
    input_names = algorithm.inputNames()
    if not input_names:
        raise ValueError("Essentia algorithm has no input")
    input_type = algorithm.inputType(input_names[0])
    goal_type = runtime["Edt"](input_type)
    array = np.ascontiguousarray(value, dtype=np.float32)
    converted = runtime["convertData"](array, goal_type)
    return np.asarray(algorithm.__compute__(converted), dtype=np.float64)


def _essentia_head_mean(
    runtime: dict[str, Any],
    key: str,
    embeddings: Any,
    np: Any,
) -> Any:
    spec = ESSENTIA_HEADS[key]
    model_dir = Path(config.ESSENTIA_MODEL_DIR)
    model = _essentia_algorithm(
        runtime,
        "TensorflowPredict2D",
        graphFilename=str(model_dir / str(spec["weights"])),
        input=str(spec["input"]),
        output=str(spec["output"]),
    )
    try:
        values = _essentia_compute(runtime, model, embeddings, np)
    finally:
        del model
    values = np.atleast_2d(values)
    values = _central_prediction_slice(values, np)
    return np.mean(values, axis=0)


def _weighted_semantic_labels(
    values: dict[str, float],
    weights: dict[str, float],
) -> float:
    return sum(
        _clamp(values.get(name, 0.0)) * weight
        for name, weight in weights.items()
    )


def _essentia_semantic_energy(
    runtime: dict[str, Any],
    head_vectors: dict[str, Any],
) -> tuple[float, float, dict[str, float]]:
    mood_classes = runtime["classes"]["mood_theme"]
    mood_values = dict(
        zip(
            mood_classes,
            [float(value) for value in head_vectors["mood_theme"]],
        )
    )

    def binary_probability(key: str, positive_label: str) -> float:
        labels = runtime["classes"][key]
        values = head_vectors[key]
        try:
            return _clamp(float(values[labels.index(positive_label)]))
        except (ValueError, IndexError, TypeError):
            return 0.0

    aggressive = binary_probability("aggressive", "aggressive")
    happy = binary_probability("happy", "happy")
    party = binary_probability("party", "party")
    relaxed = binary_probability("relaxed", "relaxed")
    sad = binary_probability("sad", "sad")
    danceable = binary_probability("danceability", "danceable")
    try:
        engagement = _clamp(float(head_vectors["engagement"][0]))
    except (IndexError, TypeError, ValueError):
        engagement = 0.0

    mood_drive = _clamp(
        _weighted_semantic_labels(
            mood_values,
            {
                "energetic": 0.30,
                "party": 0.18,
                "powerful": 0.14,
                "heavy": 0.10,
                "upbeat": 0.10,
                "uplifting": 0.08,
                "sport": 0.05,
                "fast": 0.05,
            },
        )
        / 0.22
    )
    mood_calm = _clamp(
        _weighted_semantic_labels(
            mood_values,
            {
                "calm": 0.28,
                "relaxing": 0.24,
                "soft": 0.18,
                "meditative": 0.12,
                "sad": 0.10,
                "melancholic": 0.08,
                "slow": 0.05,
            },
        )
        / 0.05
    )
    head_drive = _clamp(
        0.36 * party
        + 0.24 * aggressive
        + 0.16 * happy
        + 0.24 * engagement
    )
    head_calm = _clamp(0.58 * relaxed + 0.42 * sad)
    semantic = _clamp(
        0.70 * head_drive
        + 0.12 * danceable
        + 0.18 * mood_drive
        - 0.48 * head_calm
        - 0.18 * mood_calm
    )
    energy = _clamp(0.18 + 0.78 * semantic)
    return (
        energy,
        semantic,
        {
            "mood_drive": round(mood_drive, 5),
            "mood_calm": round(mood_calm, 5),
            "head_drive": round(head_drive, 5),
            "head_calm": round(head_calm, 5),
            "aggressive": round(aggressive, 5),
            "happy": round(happy, 5),
            "party": round(party, 5),
            "relaxed": round(relaxed, 5),
            "sad": round(sad, 5),
            "danceable": round(danceable, 5),
            "engagement": round(engagement, 5),
        },
    )


def _discogs_style_mapping(label: Any) -> str:
    text = str(label or "").strip()
    top, separator, sub = text.partition("---")
    if not separator:
        return "other"
    top_name = top.casefold().strip()
    sub_name = sub.casefold().strip()

    if top_name == "hip hop":
        if sub_name == "trap":
            return "trap"
        if sub_name == "grime":
            return "grime"
        if sub_name == "cloud rap":
            return "cloud rap"
        return "hiphop"
    if top_name == "electronic":
        if sub_name in {"hip hop", "trip hop"}:
            return "hiphop"
        if sub_name == "grime":
            return "grime"
        if sub_name in {"drum n bass", "jungle"}:
            return "dnb"
        if sub_name in {"dubstep", "halftime"}:
            return "dubstep"
        if "garage" in sub_name:
            return "ukg"
        if "house" in sub_name:
            return "house"
        if "techno" in sub_name:
            return "techno"
        if sub_name in {"dance-pop", "synth-pop", "electropop"}:
            return "pop"
        return "electronic"
    if top_name == "funk / soul":
        if sub_name == "afrobeat":
            return "afro"
        if sub_name == "disco":
            return "electronic"
        return "rnb"
    if top_name == "folk, world, & country":
        if sub_name in {"african", "highlife", "soukous", "séga", "zouk"}:
            return "afro"
        return "other"
    if top_name == "latin":
        return "latin"
    if top_name == "pop":
        if sub_name == "k-pop":
            return "kpop"
        return "pop"
    if top_name == "reggae":
        if sub_name in {"dancehall", "ragga", "soca"}:
            return "dancehall"
        return "other"
    if top_name == "rock":
        return "rock"
    if top_name == "jazz":
        return "jazz"
    if top_name == "classical":
        return "classical"
    if top_name == "blues":
        return "blues"
    if top_name == "country":
        return "country"
    return "other"


def _essentia_style(
    runtime: dict[str, Any],
    genre_values: Any,
    np: Any,
) -> tuple[str, float, dict[str, float], dict[str, float]]:
    classes = runtime["classes"]["genre"]
    values = np.asarray(genre_values, dtype=np.float64)
    mapped_scores: dict[str, float] = {}
    hiphop_total = 0.0
    for label, raw_value in zip(classes, values):
        score = _clamp(float(raw_value))
        mapped = _discogs_style_mapping(label)
        mapped_scores[mapped] = mapped_scores.get(mapped, 0.0) + score
        if style_family(mapped) == "hiphop":
            hiphop_total += score

    if len(values) == 0:
        return "unknown", 0.0, {}, {}

    top_indices = np.argsort(values)[-8:][::-1]
    discogs_top = {
        str(classes[int(index)]): round(
            _clamp(float(values[int(index)])),
            5,
        )
        for index in top_indices
    }
    top_index = int(top_indices[0])
    top_raw = _clamp(float(values[top_index]))
    top_label = str(classes[top_index])
    top_style = _discogs_style_mapping(top_label)

    if top_style in {"trap", "cloud rap", "grime"}:
        inferred = top_style
        confidence = max(top_raw, mapped_scores.get(top_style, 0.0))
    elif style_family(top_style) == "hiphop":
        inferred = "hiphop"
        confidence = hiphop_total
    elif hiphop_total >= 0.38 and top_raw < 0.62:
        inferred = "hiphop"
        confidence = hiphop_total
    else:
        inferred = top_style
        confidence = top_raw

    ranked = sorted(
        mapped_scores.items(),
        key=lambda item: item[1],
        reverse=True,
    )[:12]
    style_scores = {
        style: round(_clamp(score), 5)
        for style, score in ranked
        if style and style != "other"
    }
    return (
        inferred,
        _clamp(confidence),
        style_scores,
        discogs_top,
    )


def _essentia_audio_features(
    samples: Any,
    np: Any,
) -> dict[str, Any] | None:
    with _ESSENTIA_LOCK:
        runtime = _load_essentia_runtime()
        if runtime is None:
            return None
        try:
            model_dir = Path(config.ESSENTIA_MODEL_DIR)
            embedding_model = _essentia_algorithm(
                runtime,
                "TensorflowPredictEffnetDiscogs",
                graphFilename=str(model_dir / ESSENTIA_EMBEDDING_FILE),
                output="PartitionedCall:1",
            )
            try:
                raw_embeddings = _essentia_compute(
                    runtime,
                    embedding_model,
                    samples,
                    np,
                )
            finally:
                del embedding_model
            if raw_embeddings.ndim == 1:
                raw_embeddings = raw_embeddings.reshape(1, -1)
            if raw_embeddings.ndim != 2 or raw_embeddings.shape[0] < 1:
                return None
            raw_embeddings = _central_prediction_slice(
                raw_embeddings,
                np,
            )
            norms = np.linalg.norm(
                raw_embeddings,
                axis=1,
                keepdims=True,
            )
            normalized_embeddings = raw_embeddings / np.maximum(norms, 1e-9)
            mean_embedding = np.mean(normalized_embeddings, axis=0)
            mean_embedding = mean_embedding / max(
                float(np.linalg.norm(mean_embedding)),
                1e-9,
            )

            head_vectors = {
                key: _essentia_head_mean(
                    runtime,
                    key,
                    raw_embeddings,
                    np,
                )
                for key in ESSENTIA_HEADS
            }
            energy, semantic, components = _essentia_semantic_energy(
                runtime,
                head_vectors,
            )
            (
                inferred_style,
                style_confidence,
                style_scores,
                discogs_styles,
            ) = _essentia_style(
                runtime,
                head_vectors["genre"],
                np,
            )
            mood_classes = runtime["classes"]["mood_theme"]
            music_tags = {
                str(label): round(_clamp(float(value)), 5)
                for label, value in zip(
                    mood_classes,
                    head_vectors["mood_theme"],
                )
            }
            for key in (
                "aggressive",
                "happy",
                "party",
                "relaxed",
                "sad",
                "danceability",
            ):
                labels = runtime["classes"][key]
                values = head_vectors[key]
                for index, label in enumerate(labels):
                    if index < len(values):
                        music_tags[f"essentia_{label}"] = round(
                            _clamp(float(values[index])),
                            5,
                        )
            try:
                music_tags["essentia_engagement"] = round(
                    _clamp(float(head_vectors["engagement"][0])),
                    5,
                )
            except (IndexError, TypeError, ValueError):
                music_tags["essentia_engagement"] = 0.0
            return {
                "essentia_energy": float(energy),
                "semantic_energy": float(semantic),
                "style": inferred_style,
                "style_confidence": float(style_confidence),
                "style_scores": style_scores,
                "discogs_styles": discogs_styles,
                "music_tags": music_tags,
                "embedding": [
                    float(value) for value in mean_embedding
                ],
                "frames": int(raw_embeddings.shape[0]),
                "components": components,
            }
        except Exception:
            return None


def analyze_audio_energy(
    path: Path,
    bpm: float = 0.0,
    *,
    allow_essentia: bool = True,
) -> dict[str, Any] | None:
    try:
        import librosa
        import numpy as np
    except Exception:
        return None
    path = Path(path)
    try:
        samples, sample_rate = librosa.load(
            str(path),
            sr=MODEL_SAMPLE_RATE,
            mono=True,
        )
        if len(samples) < 1024:
            raise ValueError("audio sample too short")
        windows = _analysis_windows(samples, sample_rate, np)
        rows = [
            _window_features(window, sample_rate, np, librosa)
            for window in windows
        ]
        if not rows:
            raise ValueError("no analysis windows")
        feature_names = tuple(rows[0].keys())
        features = {
            name: float(np.mean([row[name] for row in rows]))
            for name in feature_names
        }
        features["rms_peak_db"] = float(max(row["rms_db"] for row in rows))
        features["window_count"] = float(len(rows))
        features["bpm"] = float(bpm or 0.0)

        rms_norm = _clamp((features["rms_db"] + 18.0) / 14.0)
        peak_norm = _clamp((features["rms_peak_db"] + 16.0) / 12.0)
        sub_norm = _clamp(features["sub_bass"] / 0.80)
        onset_norm = _clamp(features["onset_mean"] / 2.2)
        onset_rate_norm = _clamp(features["onset_rate"] / 4.0)
        percussive_norm = _clamp((features["percussive"] - 0.25) / 0.35)
        pulse_norm = _clamp(features["pulse_clarity"] / 0.55)
        centroid_norm = _clamp((features["centroid"] - 700.0) / 2500.0)
        dynamics_norm = _clamp(features["dynamics_db"] / 8.0)
        acoustic_energy = _clamp(
            0.25 * rms_norm
            + 0.14 * peak_norm
            + 0.18 * sub_norm
            + 0.11 * onset_norm
            + 0.06 * onset_rate_norm
            + 0.08 * percussive_norm
            + 0.10 * pulse_norm
            + 0.05 * centroid_norm
            + 0.03 * dynamics_norm
        )

        essentia = (
            _essentia_audio_features(samples, np)
            if allow_essentia
            else None
        )
        if essentia is not None:
            semantic_energy = float(
                essentia.get("essentia_energy") or 0.0
            )
            content_energy = _clamp(
                0.80 * semantic_energy + 0.20 * acoustic_energy
            )
            feature_payload = dict(features)
            feature_payload["essentia_frames"] = float(
                essentia.get("frames") or 0.0
            )
            components = (
                dict(essentia.get("components") or {})
                if isinstance(essentia.get("components"), dict)
                else {}
            )
            return {
                "profile_version": PROFILE_VERSION,
                "audio_part": float(content_energy),
                "content_energy": float(content_energy),
                "acoustic_energy": float(acoustic_energy),
                "essentia_energy": float(semantic_energy),
                "semantic_energy": float(
                    essentia.get("semantic_energy") or 0.0
                ),
                "tag_energy": float(semantic_energy),
                "drive_tags": float(components.get("head_drive") or 0.0),
                "calm_tags": float(components.get("head_calm") or 0.0),
                "rms_db": float(features["rms_db"]),
                "onset": float(features["onset_mean"]),
                "centroid": float(features["centroid"]),
                "sample_seconds": float(
                    len(rows) * ACOUSTIC_WINDOW_SECONDS
                ),
                "style": str(essentia.get("style") or "unknown"),
                "style_confidence": float(
                    essentia.get("style_confidence") or 0.0
                ),
                "style_scores": dict(
                    essentia.get("style_scores") or {}
                ),
                "discogs_styles": dict(
                    essentia.get("discogs_styles") or {}
                ),
                "inferred_style": str(
                    essentia.get("style") or "unknown"
                ),
                "music_tags": dict(essentia.get("music_tags") or {}),
                "embedding": list(essentia.get("embedding") or []),
                "features": feature_payload,
                "semantic_components": components,
                "model_used": True,
                "model_backend": ESSENTIA_BACKEND,
                "model_version": "discogs-effnet-bs64-1",
            }

        tags, embedding = _music_tag_features(windows, np)
        tag_energy, drive_tags, calm_tags = _build_tag_energy(tags)
        content_energy = (
            0.74 * acoustic_energy + 0.26 * tag_energy
            if tags
            else acoustic_energy
        )
        inferred_style, style_confidence, style_scores = infer_style(
            features,
            tags,
            float(bpm or 0.0),
            path.stem,
        )
        return {
            "profile_version": PROFILE_VERSION,
            "audio_part": float(content_energy),
            "content_energy": float(content_energy),
            "acoustic_energy": float(acoustic_energy),
            "essentia_energy": 0.0,
            "semantic_energy": 0.0,
            "tag_energy": float(tag_energy),
            "drive_tags": float(drive_tags),
            "calm_tags": float(calm_tags),
            "rms_db": float(features["rms_db"]),
            "onset": float(features["onset_mean"]),
            "centroid": float(features["centroid"]),
            "sample_seconds": float(
                len(rows) * ACOUSTIC_WINDOW_SECONDS
            ),
            "style": inferred_style,
            "style_confidence": float(style_confidence),
            "style_scores": style_scores,
            "inferred_style": inferred_style,
            "music_tags": tags,
            "embedding": embedding,
            "features": features,
            "model_used": bool(tags),
            "model_backend": "sota_msd" if tags else "acoustic",
            "model_version": "shortchunkcnn-res-v1" if tags else "acoustic-v1",
        }
    except Exception:
        return None


class EnergyCache:
    def __init__(
        self,
        path: Path | None = None,
        calibration_file: Path | str | None = None,
    ) -> None:
        self.path = path or config.ENERGY_CACHE_FILE
        self.calibration_file: Path | None = None
        if calibration_file is not None:
            self.calibration_file = Path(calibration_file)
        elif path is None:
            self.calibration_file = config.ENERGY_CALIBRATION_FILE
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        self._style_offsets: dict[str, float] = {}
        self._revision = 0
        self._dirty = False
        self._load()

    @property
    def version(self) -> int:
        with self._lock:
            return self._revision

    @property
    def calibration_signature(self) -> str:
        if self.calibration_file is None:
            return "0"
        return energy_calibration.signature(self.calibration_file)

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            with self.path.open("r", encoding="utf-8") as src:
                payload = json.load(src)
        except Exception:
            return
        if not isinstance(payload, dict):
            return
        tracks = payload.get("tracks")
        if isinstance(tracks, dict):
            self._entries = {
                str(key): dict(value)
                for key, value in tracks.items()
                if isinstance(value, dict)
            }
        try:
            self._revision = int(payload.get("revision") or 0)
        except (TypeError, ValueError):
            self._revision = 0
        self._style_offsets = self._compute_style_offsets(self._entries)

    @staticmethod
    def _compute_style_offsets(
        entries: dict[str, dict[str, Any]],
    ) -> dict[str, float]:
        grouped: dict[str, list[float]] = {}
        all_values: list[float] = []
        for entry in entries.values():
            if not isinstance(entry, dict):
                continue
            if int(entry.get("profile_version") or 0) < PROFILE_VERSION:
                continue
            if str(entry.get("model_backend") or "") == ESSENTIA_BACKEND:
                continue
            raw = entry.get("content_energy")
            if not isinstance(raw, (int, float)):
                continue
            value = _clamp(float(raw))
            all_values.append(value)
            family = style_family(entry.get("style") or "")
            if family and family != "other":
                grouped.setdefault(family, []).append(value)
        if len(all_values) < 8:
            return {}
        global_median = float(statistics.median(all_values))
        offsets: dict[str, float] = {}
        for family, values in grouped.items():
            if len(values) < 8:
                continue
            median = float(statistics.median(values))
            offsets[family] = max(
                -MAX_STYLE_ENERGY_OFFSET,
                min(
                    MAX_STYLE_ENERGY_OFFSET,
                    median - global_median,
                ),
            )
        return offsets

    def is_missing(self, file_path: str | Path) -> bool:
        resolved = resolve_track_path(file_path)
        if not resolved:
            return False
        with self._lock:
            return resolved not in self._entries

    def is_profile_missing(self, file_path: str | Path) -> bool:
        resolved = resolve_track_path(file_path)
        if not resolved:
            return False
        with self._lock:
            entry = self._entries.get(resolved)
        if entry is None:
            return True
        if entry.get("unavailable"):
            return False
        return (
            int(entry.get("profile_version") or 0) < PROFILE_VERSION
            or not isinstance(entry.get("content_energy"), (int, float))
        )

    def get_profile(
        self,
        file_path: str | Path,
        bpm: float,
        genre: str = "",
        include_embedding: bool = False,
        already_resolved: bool = False,
    ) -> dict[str, Any]:
        resolved = (
            str(file_path)
            if already_resolved
            else resolve_track_path(file_path)
        )
        metadata_style = normalize_style(genre)
        entry: dict[str, Any] | None = None
        style_offsets: dict[str, float] = {}
        if resolved:
            with self._lock:
                entry = self._entries.get(resolved)
                style_offsets = dict(self._style_offsets)
        if entry is not None and int(entry.get("profile_version") or 0) >= PROFILE_VERSION:
            raw = entry.get("content_energy")
            if isinstance(raw, (int, float)):
                inferred = normalize_style(
                    entry.get("inferred_style")
                    or entry.get("style")
                    or ""
                )
                style = inferred or metadata_style or "unknown"
                style_source = (
                    "audio"
                    if inferred
                    else ("metadata" if metadata_style else "unknown")
                )
                family = style_family(style)
                offset = (
                    0.0
                    if str(entry.get("model_backend") or "")
                    == ESSENTIA_BACKEND
                    else style_offsets.get(family, 0.0)
                )
                raw_energy_value = _clamp(float(raw) + offset)
                if self.calibration_file is not None:
                    energy_value, calibration = energy_calibration.apply(
                        raw_energy_value,
                        self.calibration_file,
                    )
                else:
                    energy_value = raw_energy_value
                    calibration = {
                        "applied": False,
                        "anchor_count": 0,
                    }
                source = "model" if entry.get("model_used") else "audio"
                profile = {
                    "profile_version": PROFILE_VERSION,
                    "energy": float(energy_value),
                    "content_energy": float(raw),
                    "raw_energy": float(raw_energy_value),
                    "calibration": calibration,
                    "source": source,
                    "style": style,
                    "style_display": style_display(style),
                    "style_source": style_source,
                    "style_confidence": float(
                        entry.get("style_confidence") or 0.0
                    ),
                    "style_scores": dict(entry.get("style_scores") or {}),
                    "discogs_styles": dict(
                        entry.get("discogs_styles") or {}
                    ),
                    "sound_tags": dict(entry.get("sound_tags") or {}),
                    "features": dict(entry.get("features") or {}),
                    "semantic_energy": float(
                        entry.get("semantic_energy") or 0.0
                    ),
                    "essentia_energy": float(
                        entry.get("essentia_energy") or 0.0
                    ),
                    "model_backend": str(
                        entry.get("model_backend") or ""
                    ),
                    "embedding": (
                        list(entry.get("embedding") or [])
                        if include_embedding
                        else []
                    ),
                }
                return profile
        if entry is not None and isinstance(
            entry.get("audio_part"),
            (int, float),
        ):
            legacy_raw = energy_from_audio_part(
                float(entry["audio_part"]),
                bpm,
            )
            legacy_value = legacy_raw
            if self.calibration_file is not None:
                legacy_value, calibration = energy_calibration.apply(
                    legacy_raw,
                    self.calibration_file,
                )
            else:
                calibration = {
                    "applied": False,
                    "anchor_count": 0,
                }
            style = metadata_style or normalize_style(
                entry.get("inferred_style") or ""
            )
            return {
                "profile_version": 0,
                "energy": float(legacy_value),
                "content_energy": float(entry["audio_part"]),
                "raw_energy": float(legacy_raw),
                "calibration": calibration,
                "source": "audio",
                "style": style,
                "style_display": style_display(style),
                "style_source": "metadata" if metadata_style else "unknown",
                "style_confidence": 0.0,
                "style_scores": {},
                "sound_tags": {},
                "features": {
                    "rms_db": float(entry.get("rms_db") or 0.0),
                    "onset_mean": float(entry.get("onset") or 0.0),
                    "centroid": float(entry.get("centroid") or 0.0),
                },
                "embedding": [],
            }
        return _empty_profile(
            source="bpm",
            energy=bpm_proxy_energy(bpm),
            style=metadata_style,
            style_source="metadata" if metadata_style else "unknown",
        )

    def get_or_proxy(
        self,
        file_path: str | Path,
        bpm: float,
        already_resolved: bool = False,
    ) -> tuple[float, str]:
        profile = self.get_profile(
            file_path,
            bpm,
            already_resolved=already_resolved,
        )
        return float(profile["energy"]), str(profile["source"])

    def update(
        self,
        file_path: str | Path,
        bpm: float,
        analysis: dict[str, Any] | None,
        genre: str = "",
    ) -> bool:
        resolved = resolve_track_path(file_path)
        if not resolved:
            return False
        try:
            stat = Path(resolved).stat()
        except OSError:
            return False
        entry: dict[str, Any] = {
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "analyzed_bpm": float(bpm or 0),
            "updated_at": time.time(),
        }
        if analysis is None:
            entry["unavailable"] = True
        else:
            profile_version = int(
                analysis.get("profile_version") or 0
            )
            entry["audio_part"] = float(analysis.get("audio_part") or 0.0)
            entry["rms_db"] = float(analysis.get("rms_db") or 0.0)
            entry["onset"] = float(analysis.get("onset") or 0.0)
            entry["centroid"] = float(analysis.get("centroid") or 0.0)
            entry["sample_seconds"] = float(
                analysis.get("sample_seconds") or SAMPLE_SECONDS
            )
            if (
                profile_version >= PROFILE_VERSION
                and isinstance(analysis.get("content_energy"), (int, float))
            ):
                metadata_style = normalize_style(genre)
                inferred_style = normalize_style(
                    analysis.get("inferred_style")
                    or analysis.get("style")
                    or ""
                )
                entry.update(
                    {
                        "profile_version": profile_version,
                        "content_energy": float(
                            _clamp(analysis["content_energy"])
                        ),
                        "acoustic_energy": float(
                            analysis.get("acoustic_energy") or 0.0
                        ),
                        "tag_energy": float(
                            analysis.get("tag_energy") or 0.0
                        ),
                        "semantic_energy": float(
                            analysis.get("semantic_energy") or 0.0
                        ),
                        "essentia_energy": float(
                            analysis.get("essentia_energy") or 0.0
                        ),
                        "style": inferred_style or metadata_style,
                        "metadata_style": metadata_style,
                        "inferred_style": inferred_style,
                        "style_confidence": float(
                            analysis.get("style_confidence") or 0.0
                        ),
                        "style_scores": dict(
                            analysis.get("style_scores") or {}
                        ),
                        "discogs_styles": dict(
                            analysis.get("discogs_styles") or {}
                        ),
                        "sound_tags": dict(
                            analysis.get("music_tags") or {}
                        ),
                        "embedding": [
                            float(value)
                            for value in (
                                analysis.get("embedding") or []
                            )
                        ],
                        "features": dict(
                            analysis.get("features") or {}
                        ),
                        "model_used": bool(
                            analysis.get("model_used")
                        ),
                        "model_backend": str(
                            analysis.get("model_backend") or ""
                        ),
                        "model_version": str(
                            analysis.get("model_version") or ""
                        ),
                    }
                )
        with self._lock:
            self._entries[resolved] = entry
            self._style_offsets = self._compute_style_offsets(
                self._entries
            )
            self._dirty = True
        return True

    def flush(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            revision = self._revision + 1
            tracks = {
                key: dict(value)
                for key, value in self._entries.items()
            }
        payload = {
            "algorithm_version": PROFILE_VERSION,
            "revision": revision,
            "tracks": tracks,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(
            self.path.suffix + f".{os.getpid()}.tmp"
        )
        try:
            with temporary.open("w", encoding="utf-8") as dst:
                json.dump(payload, dst, ensure_ascii=False, indent=2)
            temporary.replace(self.path)
            with self._lock:
                self._revision = max(self._revision, revision)
                self._dirty = False
        except OSError:
            if temporary.exists():
                try:
                    temporary.unlink()
                except OSError:
                    pass
