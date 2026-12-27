from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


APP_NAME = "CrateFlow"


def _home() -> Path:
    return Path.home()


def _music_dir() -> Path:
    return _home() / "Music"


def _expand(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


LEGACY_PROJECT_DIR = _music_dir() / "ncm-auto"
PROJECT_DIR = _expand(os.environ.get("CRATEFLOW_APP_ROOT") or Path(__file__).resolve().parent)
APP_SUPPORT_DIR = _home() / "Library" / "Application Support" / APP_NAME
CONFIG_FILE = _expand(
    os.environ.get("CRATEFLOW_CONFIG_FILE")
    or (APP_SUPPORT_DIR / "config.json")
)


def _read_user_config() -> dict[str, Any]:
    try:
        payload = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


USER_CONFIG = _read_user_config()


def _config_string(key: str, default: str) -> str:
    value = USER_CONFIG.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else default


def _config_path(key: str, default: Path) -> Path:
    value = USER_CONFIG.get(key)
    return _expand(value) if isinstance(value, str) and value.strip() else default


def _config_bool(key: str, default: bool = False) -> bool:
    value = USER_CONFIG.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return default


def _select_data_root() -> Path:
    override = os.environ.get("CRATEFLOW_DATA_DIR")
    if override:
        return _expand(override)
    # Keep the existing developer checkout working, while fresh packaged
    # installs keep state, logs and backups outside the application bundle.
    if PROJECT_DIR == LEGACY_PROJECT_DIR and (LEGACY_PROJECT_DIR / "state").is_dir():
        return LEGACY_PROJECT_DIR
    return APP_SUPPORT_DIR / "data"


def _select_model_dir() -> Path:
    candidates = (
        PROJECT_DIR / "models",
        PROJECT_DIR.parent / "models",
        PROJECT_DIR / ".cache" / "models",
    )
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[-1]


def _detect_serato_app_path(
    home: Path | None = None,
    *,
    include_system: bool = True,
) -> Path:
    user_home = home or _home()
    candidates = []
    if include_system:
        candidates.append(Path("/Applications/Serato DJ Pro.app"))
    candidates.append(user_home / "Applications" / "Serato DJ Pro.app")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return Path("/Applications/Serato DJ Pro.app")


def _detect_serato_data_dir(home: Path | None = None) -> Path:
    user_home = home or _home()
    application_support = user_home / "Library" / "Application Support"
    candidates = (
        application_support / "Serato",
        application_support / "Serato DJ",
        application_support / "Serato DJ Pro",
    )
    for candidate in candidates:
        if (candidate / "Library" / "master.sqlite").is_file():
            return candidate
    for candidate in candidates:
        if (candidate / "Library" / "root.sqlite").is_file():
            return candidate
    for candidate in candidates:
        if (candidate / "Library").is_dir():
            return candidate
    return candidates[0]


MUSIC_DIR = _music_dir()

# User-configurable workflow locations.
NCM_DIR = _config_path(
    "netease_download_dir",
    MUSIC_DIR / "\u7f51\u6613\u4e91\u97f3\u4e50",
)
META_DIR = NCM_DIR / "meta"
OUTPUT_DIR = _config_path(
    "output_dir",
    MUSIC_DIR / "PioneerDJ" / "\u65b0\u6b4c\u5b58\u653e",
)
PROCESSED_DIR = NCM_DIR / "\u5df2\u5904\u7406"
FAILED_DIR = NCM_DIR / "\u65e0\u6cd5\u8f6c\u6362"
RADIO_DIR = NCM_DIR / "\u7535\u53f0\u8282\u76ee"

# Application resources and per-user data are deliberately separate.
DATA_ROOT = _select_data_root()
STATE_DIR = DATA_ROOT / "state"
BACKUP_DIR = DATA_ROOT / "backups"
LOG_DIR = DATA_ROOT / "logs"
MODEL_DIR = _select_model_dir()
TORCH_MODEL_DIR = next(
    (
        candidate
        for candidate in (
            PROJECT_DIR / "models" / "torch",
            PROJECT_DIR / ".cache" / "torch",
        )
        if candidate.is_dir()
    ),
    PROJECT_DIR / ".cache" / "torch",
)
SOTA_MUSIC_MODEL_FILE = (
    MODEL_DIR / "sota_music_tagging" / "msd_short_res.pt"
)
SOTA_MUSIC_TAGS_FILE = (
    MODEL_DIR / "sota_music_tagging" / "msd_50tags.txt"
)
ESSENTIA_MODEL_DIR = MODEL_DIR / "essentia"

MANIFEST_FILE = STATE_DIR / "processed.json"
PENDING_SERATO_FILE = STATE_DIR / "pending_serato.json"
RECOMMENDATIONS_FILE = STATE_DIR / "recommendations.json"
RECOMMENDATION_VIEW_FILE = STATE_DIR / "recommendation_view.json"
RECOMMENDATION_REFRESH_FILE = STATE_DIR / "recommendation_refresh.json"
LIVE_DECK_BPM_FILE = STATE_DIR / "live_deck_bpm.json"
DJ_SET_STATE_FILE = STATE_DIR / "dj_set_state.json"
DJ_SET_MODEL_FILE = STATE_DIR / "dj_set_model.json"
NETEASE_SUGGESTIONS_FILE = STATE_DIR / "netease_suggestions.json"
NETEASE_DISCOVERY_HISTORY_FILE = STATE_DIR / "netease_discovery_history.json"
NETEASE_DISCOVERY_LOCK_FILE = STATE_DIR / "netease_discovery.lock"
NETEASE_DISCOVERY_COVERS_DIR = STATE_DIR / "discovery_covers"
NETEASE_DOWNLOAD_DIR = STATE_DIR / "netease_downloads"
ENERGY_CACHE_FILE = STATE_DIR / "energy_cache.json"
ENERGY_BACKFILL_FILE = STATE_DIR / "energy_backfill.json"
ENERGY_BACKFILL_CONTROL_FILE = STATE_DIR / "energy_backfill_control.json"
ENERGY_CALIBRATION_FILE = STATE_DIR / "energy_calibration.json"
RECOMMENDATION_FEEDBACK_FILE = STATE_DIR / "recommendation_feedback.json"
TASK_CENTER_FILE = STATE_DIR / "task_center.json"
BEATGRID_QUALITY_FILE = STATE_DIR / "beatgrid_quality.json"
TEMPO_SCAN_CACHE_FILE = STATE_DIR / "tempo_scan_cache.json"
VARIABLE_TRACKS_FILE = STATE_DIR / "variable_tracks.json"
VARIABLE_TRACKS_REPORT_FILE = STATE_DIR / "variable_tracks.txt"
TEMPO_SCAN_PROGRESS_FILE = STATE_DIR / "tempo_scan_progress.json"
RECOMMENDER_LOCK_FILE = STATE_DIR / "recommender.lock"
BEATGRID_STATUS_FILE = STATE_DIR / "beatgrid_status.json"
LOG_FILE = LOG_DIR / "ncm-auto.log"

_bundled_python = PROJECT_DIR / "python" / "bin" / "python3"
_legacy_python = PROJECT_DIR / ".venv-analysis" / "bin" / "python3"
ANALYSIS_PYTHON = (
    _bundled_python if _bundled_python.is_file() else _legacy_python
)

# Serato keeps its library database under the current macOS user, independently
# of where the app bundle is installed. Respect explicit overrides, otherwise
# locate the standard library automatically.
SERATO_DATA_DIR = _expand(
    os.environ.get("CRATEFLOW_SERATO_DATA_DIR")
    or str(_config_path("serato_data_dir", _detect_serato_data_dir()))
)
SERATO_MASTER_DB = SERATO_DATA_DIR / "Library" / "master.sqlite"
SERATO_ROOT_DB = SERATO_DATA_DIR / "Library" / "root.sqlite"
SERATO_APP_PATH = _expand(
    os.environ.get("CRATEFLOW_SERATO_APP_PATH")
    or str(_config_path("serato_app_path", _detect_serato_app_path()))
)

SERATO_CRATE_NAME = (
    os.environ.get("CRATEFLOW_SERATO_CRATE_NAME")
    or _config_string(
        "serato_crate_name",
        "\u65b0\u6b4c\u5b58\u653e",
    )
)
ANALYSIS_STAGING_CRATE_NAME = f"{SERATO_CRATE_NAME}\uff08\u5f85\u5206\u6790\uff09"
NETEASE_DISCOVERY_ENABLED = _config_bool(
    "netease_discovery_enabled",
    False,
)

APP_VERSION = (PROJECT_DIR / "VERSION").read_text(
    encoding="utf-8"
).strip()
SOURCE_FILE_EXTENSIONS = {".ncm", ".mp3", ".flac", ".lrc", ".m4a", ".wav", ".aiff", ".aif"}

# A newly downloaded NCM is only processed after its size and mtime have been
# stable for this many seconds. This avoids decoding a partially written file.
STABLE_SECONDS = 3.0
POLL_INTERVAL_SECONDS = 2.0

# When Serato is closed, wait until the whole NetEase download batch has
# settled before launching one background Serato analysis session.
SERATO_BATCH_QUIET_SECONDS = 12.0
