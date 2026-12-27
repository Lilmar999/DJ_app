from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import config
import dj_session
import energy_calibration
import recommendation_feedback


FORMAT_NAME = "crateflow-profile"
FORMAT_VERSION = 1
LOCAL_LOCATION_ID = 2


class ProfileImportError(ValueError):
    pass


def _norm(value: Any) -> str:
    return str(value or "").strip().casefold()


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as dst:
        json.dump(payload, dst, ensure_ascii=False, indent=2)
    temporary.replace(path)


def load_library_assets(master_db: Path | None = None) -> list[dict[str, str]]:
    db_path = master_db or config.SERATO_MASTER_DB
    if not db_path.is_file():
        return []
    try:
        conn = sqlite3.connect(
            db_path.as_uri() + "?mode=ro",
            uri=True,
            timeout=2,
        )
    except sqlite3.Error:
        return []
    try:
        rows = conn.execute(
            """
            SELECT portable_id, file_name, name, artist
            FROM asset
            WHERE location_id = ?
            """,
            (LOCAL_LOCATION_ID,),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    return [
        {
            "portable_id": str(portable_id or ""),
            "file_name": str(file_name or ""),
            "name": str(name or ""),
            "artist": str(artist or ""),
        }
        for portable_id, file_name, name, artist in rows
        if portable_id
    ]


class IdentityResolver:
    """Map identities recorded on an old Mac onto this Mac's Serato library."""

    def __init__(self, assets: list[dict[str, str]]) -> None:
        self.by_portable: dict[str, dict[str, str]] = {}
        self.by_title_artist: dict[tuple[str, str], list[dict[str, str]]] = {}
        self.by_title: dict[str, list[dict[str, str]]] = {}
        for asset in assets:
            portable = asset.get("portable_id") or ""
            if not portable:
                continue
            self.by_portable[portable.casefold()] = asset
            title = _norm(asset.get("name"))
            artist = _norm(asset.get("artist"))
            if title:
                self.by_title_artist.setdefault((title, artist), []).append(asset)
                self.by_title.setdefault(title, []).append(asset)

    @staticmethod
    def _file_name(asset: dict[str, str]) -> str:
        return _norm(
            asset.get("file_name") or Path(asset.get("portable_id") or "").name
        )

    def resolve(
        self,
        identity: str,
        *,
        title: str = "",
        artist: str = "",
    ) -> dict[str, str] | None:
        key = str(identity or "").strip().casefold().lstrip("/")
        if not key:
            return None
        direct = self.by_portable.get(key)
        if direct is not None:
            return direct
        clean_title = _norm(title)
        if not clean_title:
            return None
        clean_artist = _norm(artist)
        if clean_artist:
            candidates = self.by_title_artist.get((clean_title, clean_artist))
        else:
            candidates = self.by_title.get(clean_title)
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]
        base_name = _norm(Path(key).name)
        if base_name:
            same_file = [
                candidate
                for candidate in candidates
                if self._file_name(candidate) == base_name
            ]
            if len(same_file) == 1:
                return same_file[0]
        return None


def _resolve_identity(
    resolver: IdentityResolver,
    identity: str,
    *,
    title: str = "",
    artist: str = "",
    stats: dict[str, int] | None = None,
) -> str:
    if not identity:
        return identity
    asset = resolver.resolve(identity, title=title, artist=artist)
    if asset is None:
        if stats is not None:
            stats["identities_unmatched"] = (
                int(stats.get("identities_unmatched") or 0) + 1
            )
        return identity
    new_identity = str(asset.get("portable_id") or "").casefold()
    if new_identity != identity and stats is not None:
        stats["identities_remapped"] = (
            int(stats.get("identities_remapped") or 0) + 1
        )
    return new_identity


def _remap_session(
    session: dict[str, Any],
    resolver: IdentityResolver,
    stats: dict[str, int],
) -> dict[str, Any]:
    updated = copy.deepcopy(session)
    tracks = updated.get("tracks")
    if isinstance(tracks, list):
        for track in tracks:
            if not isinstance(track, dict):
                continue
            track["identity"] = _resolve_identity(
                resolver,
                str(track.get("identity") or ""),
                title=str(track.get("title") or ""),
                artist=str(track.get("artist") or ""),
                stats=stats,
            )
    transitions = updated.get("transitions")
    if isinstance(transitions, list):
        for transition in transitions:
            if not isinstance(transition, dict):
                continue
            transition["from_identity"] = _resolve_identity(
                resolver,
                str(transition.get("from_identity") or ""),
                title=str(transition.get("from_title") or ""),
                artist=str(transition.get("from_artist") or ""),
                stats=stats,
            )
            transition["to_identity"] = _resolve_identity(
                resolver,
                str(transition.get("to_identity") or ""),
                title=str(transition.get("to_title") or ""),
                artist=str(transition.get("to_artist") or ""),
                stats=stats,
            )
    return updated


def _session_key(session: dict[str, Any]) -> str:
    identifier = str(session.get("id") or "")
    if identifier:
        return identifier
    tracks = session.get("tracks") if isinstance(session.get("tracks"), list) else []
    return (
        f"{int(session.get('started_at') or 0)}-"
        f"{int(session.get('ended_at') or 0)}-"
        f"{len(tracks)}"
    )


def _merge_sessions(
    local_sessions: list[Any],
    imported_sessions: list[Any],
    resolver: IdentityResolver,
    stats: dict[str, int],
) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for session in local_sessions:
        if not isinstance(session, dict):
            continue
        merged[_session_key(session)] = copy.deepcopy(session)
    for session in imported_sessions:
        if not isinstance(session, dict):
            continue
        key = _session_key(session)
        remapped = _remap_session(session, resolver, stats)
        existing = merged.get(key)
        if existing is None:
            merged[key] = remapped
            stats["sessions_added"] += 1
            continue
        existing_tracks = existing.get("tracks")
        remapped_tracks = remapped.get("tracks")
        if len(remapped_tracks or []) > len(existing_tracks or []):
            merged[key] = remapped
            stats["sessions_updated"] += 1
            continue
        updated_meta = False
        for field in ("name", "date", "venue"):
            value = str(remapped.get(field) or "").strip()
            if value and not str(existing.get(field) or "").strip():
                existing[field] = value
                updated_meta = True
        if updated_meta:
            stats["sessions_updated"] += 1
    return sorted(
        merged.values(),
        key=lambda item: (
            int(item.get("started_at") or 0),
            _session_key(item),
        ),
    )


def rebuild_model_from_sessions(sessions: list[dict[str, Any]]) -> dict[str, Any]:
    model = dj_session._empty_model()
    for session in sessions:
        tracks = [
            track
            for track in (session.get("tracks") or [])
            if isinstance(track, dict)
        ]
        if not tracks:
            continue
        state = {
            "session_id": _session_key(session),
            "started_at": int(session.get("started_at") or 0),
            "tracks": tracks,
        }
        model, _ = dj_session._record_completed_session(
            model,
            state,
            int(session.get("ended_at") or 0),
            meta={
                "name": session.get("name"),
                "date": session.get("date"),
                "venue": session.get("venue"),
            },
        )
    return model


def _normalize_feedback_payload(value: Any) -> dict[str, Any]:
    base = recommendation_feedback._empty_payload()
    if not isinstance(value, dict):
        return base
    base.update(value)
    pairs = base.get("pairs")
    cleaned: dict[str, dict[str, Any]] = {}
    if isinstance(pairs, dict):
        for key, item in pairs.items():
            if not isinstance(item, dict):
                continue
            cleaned[str(key)] = {
                "from_identity": str(item.get("from_identity") or ""),
                "to_identity": str(item.get("to_identity") or ""),
                "from_title": str(item.get("from_title") or ""),
                "to_title": str(item.get("to_title") or ""),
                "good": int(item.get("good") or 0),
                "bad": int(item.get("bad") or 0),
                "block": int(item.get("block") or 0),
                "updated_at": float(item.get("updated_at") or 0.0),
            }
    base["pairs"] = cleaned
    return base


def _normalize_calibration_payload(value: Any) -> dict[str, Any]:
    base = energy_calibration._empty_payload()
    if not isinstance(value, dict):
        return base
    base.update(value)
    raw_anchors = base.get("anchors")
    cleaned: dict[str, dict[str, Any]] = {}
    if isinstance(raw_anchors, dict):
        for raw_key, item in raw_anchors.items():
            if not isinstance(item, dict):
                continue
            try:
                raw_energy = energy_calibration._clamp(
                    float(item.get("raw_energy"))
                )
                target_energy = energy_calibration._clamp(
                    float(item.get("target_energy"))
                )
            except (TypeError, ValueError):
                continue
            cleaned[str(raw_key)] = {
                "path": str(item.get("path") or raw_key),
                "title": str(item.get("title") or ""),
                "artist": str(item.get("artist") or ""),
                "raw_energy": raw_energy,
                "target_energy": target_energy,
                "band": energy_calibration._normalize_band(
                    item.get("band"), target_energy
                ),
                "model_backend": str(item.get("model_backend") or ""),
                "updated_at": float(item.get("updated_at") or 0.0),
            }
    base["anchors"] = cleaned
    return base


def _merge_feedback(
    local_payload: dict[str, Any],
    imported_payload: dict[str, Any],
    resolver: IdentityResolver,
    stats: dict[str, int],
) -> dict[str, Any]:
    merged = copy.deepcopy(local_payload)
    pairs = {
        str(key): copy.deepcopy(value)
        for key, value in (merged.get("pairs") or {}).items()
        if isinstance(value, dict)
    }
    merged["pairs"] = pairs
    for item in (imported_payload.get("pairs") or {}).values():
        if not isinstance(item, dict):
            continue
        from_identity = _resolve_identity(
            resolver,
            str(item.get("from_identity") or ""),
            title=str(item.get("from_title") or ""),
            stats=stats,
        )
        to_identity = _resolve_identity(
            resolver,
            str(item.get("to_identity") or ""),
            title=str(item.get("to_title") or ""),
            stats=stats,
        )
        new_key = recommendation_feedback._pair_key(
            from_identity, to_identity
        )
        existing = pairs.get(new_key)
        if existing is None:
            pairs[new_key] = {
                "from_identity": from_identity,
                "to_identity": to_identity,
                "from_title": str(item.get("from_title") or ""),
                "to_title": str(item.get("to_title") or ""),
                "good": int(item.get("good") or 0),
                "bad": int(item.get("bad") or 0),
                "block": int(item.get("block") or 0),
                "updated_at": float(item.get("updated_at") or 0.0),
            }
            stats["feedback_added"] += 1
            continue
        before = (
            int(existing.get("good") or 0),
            int(existing.get("bad") or 0),
            int(existing.get("block") or 0),
            float(existing.get("updated_at") or 0.0),
            str(existing.get("from_title") or ""),
            str(existing.get("to_title") or ""),
        )
        existing["good"] = max(before[0], int(item.get("good") or 0))
        existing["bad"] = max(before[1], int(item.get("bad") or 0))
        existing["block"] = max(before[2], int(item.get("block") or 0))
        existing["updated_at"] = max(
            before[3], float(item.get("updated_at") or 0.0)
        )
        for title_key in ("from_title", "to_title"):
            if not existing.get(title_key) and item.get(title_key):
                existing[title_key] = str(item.get(title_key))
        after = (
            existing["good"],
            existing["bad"],
            existing["block"],
            existing["updated_at"],
            str(existing.get("from_title") or ""),
            str(existing.get("to_title") or ""),
        )
        if after != before:
            stats["feedback_merged"] += 1
    if stats.get("feedback_added") or stats.get("feedback_merged"):
        merged["revision"] = int(merged.get("revision") or 0) + 1
        merged["updated_at"] = max(
            time.time(), float(merged.get("updated_at") or 0.0) + 0.000001
        )
    return merged


def _merge_calibration(
    local_payload: dict[str, Any],
    imported_payload: dict[str, Any],
    resolver: IdentityResolver,
    stats: dict[str, int],
) -> dict[str, Any]:
    merged = copy.deepcopy(local_payload)
    anchors = {
        str(key): copy.deepcopy(value)
        for key, value in (merged.get("anchors") or {}).items()
        if isinstance(value, dict)
    }
    merged["anchors"] = anchors
    for item in (imported_payload.get("anchors") or {}).values():
        if not isinstance(item, dict):
            continue
        old_path = str(item.get("path") or "")
        portable = old_path.lstrip("/").casefold()
        asset = resolver.resolve(
            portable,
            title=str(item.get("title") or ""),
            artist=str(item.get("artist") or ""),
        )
        if asset is not None:
            new_path = "/" + str(asset.get("portable_id") or "").lstrip("/")
            if new_path.casefold() != old_path.casefold():
                stats["identities_remapped"] += 1
        else:
            new_path = old_path
        anchor = copy.deepcopy(item)
        anchor["path"] = new_path
        existing = anchors.get(new_path)
        if existing is None:
            anchors[new_path] = anchor
            stats["anchors_added"] += 1
            continue
        if float(anchor.get("updated_at") or 0.0) > float(
            existing.get("updated_at") or 0.0
        ):
            anchors[new_path] = anchor
            stats["anchors_updated"] += 1
    if stats.get("anchors_added") or stats.get("anchors_updated"):
        merged["revision"] = int(merged.get("revision") or 0) + 1
        merged["updated_at"] = max(
            time.time(), float(merged.get("updated_at") or 0.0) + 0.000001
        )
    return merged


def _profile_summary(
    model: dict[str, Any],
    feedback: dict[str, Any],
    calibration: dict[str, Any],
) -> dict[str, int]:
    sessions = [
        item
        for item in (model.get("sessions") or [])
        if isinstance(item, dict)
    ]
    return {
        "sessions": len(sessions),
        "tracks": sum(
            int(item.get("played_count") or len(item.get("tracks") or []))
            for item in sessions
        ),
        "feedback_pairs": len(feedback.get("pairs") or {}),
        "calibration_anchors": len(calibration.get("anchors") or {}),
    }


def export_profile(
    output_path: Path | str,
    *,
    model_path: Path | str | None = None,
    feedback_path: Path | str | None = None,
    calibration_path: Path | str | None = None,
    app_version: str | None = None,
) -> dict[str, Any]:
    target = Path(output_path).expanduser()
    model = dj_session._normalize_model(
        dj_session.load_model(Path(model_path) if model_path else None)
    )
    feedback = recommendation_feedback._load(
        Path(feedback_path) if feedback_path else None
    )
    calibration = energy_calibration._load(
        Path(calibration_path) if calibration_path else None
    )
    payload = {
        "format": FORMAT_NAME,
        "format_version": FORMAT_VERSION,
        "exported_at": int(time.time()),
        "app_version": app_version or config.APP_VERSION,
        "summary": _profile_summary(model, feedback, calibration),
        "data": {
            "dj_set_model": model,
            "recommendation_feedback": feedback,
            "energy_calibration": calibration,
        },
    }
    _write_json_atomic(target, payload)
    return {
        "ok": True,
        "path": str(target),
        "summary": payload["summary"],
    }


def _parse_profile(input_path: Path | str) -> dict[str, Any]:
    source = Path(input_path).expanduser()
    try:
        raw = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProfileImportError(f"无法读取演出档案：{exc}") from exc
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ProfileImportError("文件不是有效的演出档案（JSON 解析失败）") from exc
    if not isinstance(payload, dict) or payload.get("format") != FORMAT_NAME:
        raise ProfileImportError("文件不是 CrateFlow 演出档案")
    version = payload.get("format_version")
    if not isinstance(version, int) or version < 1:
        raise ProfileImportError("演出档案缺少有效的格式版本")
    if version > FORMAT_VERSION:
        raise ProfileImportError(
            "演出档案来自更高版本的 CrateFlow，请先升级应用再导入"
        )
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ProfileImportError("演出档案内容不完整")
    return payload


def _merge_profile(
    imported: dict[str, Any],
    *,
    master_db: Path | None,
    model_path: Path | str | None,
    feedback_path: Path | str | None,
    calibration_path: Path | str | None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, int]]:
    data = imported.get("data") or {}
    imported_model = dj_session._normalize_model(data.get("dj_set_model"))
    local_model = dj_session._normalize_model(
        dj_session.load_model(Path(model_path) if model_path else None)
    )
    imported_feedback = _normalize_feedback_payload(
        data.get("recommendation_feedback")
    )
    local_feedback = recommendation_feedback._load(
        Path(feedback_path) if feedback_path else None
    )
    imported_calibration = _normalize_calibration_payload(
        data.get("energy_calibration")
    )
    local_calibration = energy_calibration._load(
        Path(calibration_path) if calibration_path else None
    )

    resolver = IdentityResolver(load_library_assets(master_db))
    stats = {
        "sessions_added": 0,
        "sessions_updated": 0,
        "feedback_added": 0,
        "feedback_merged": 0,
        "anchors_added": 0,
        "anchors_updated": 0,
        "identities_remapped": 0,
        "identities_unmatched": 0,
    }
    merged_sessions = _merge_sessions(
        list(local_model.get("sessions") or []),
        list(imported_model.get("sessions") or []),
        resolver,
        stats,
    )
    merged_model = rebuild_model_from_sessions(merged_sessions)
    merged_model["updated_at"] = max(
        int(local_model.get("updated_at") or 0),
        int(imported_model.get("updated_at") or 0),
    )
    merged_feedback = _merge_feedback(
        local_feedback, imported_feedback, resolver, stats
    )
    merged_calibration = _merge_calibration(
        local_calibration, imported_calibration, resolver, stats
    )
    stats["changed"] = bool(
        stats["sessions_added"]
        or stats["sessions_updated"]
        or stats["feedback_added"]
        or stats["feedback_merged"]
        or stats["anchors_added"]
        or stats["anchors_updated"]
    )
    return merged_model, merged_feedback, merged_calibration, stats


def preview_import(
    input_path: Path | str,
    *,
    master_db: Path | None = None,
    model_path: Path | str | None = None,
    feedback_path: Path | str | None = None,
    calibration_path: Path | str | None = None,
) -> dict[str, Any]:
    payload = _parse_profile(input_path)
    _model, _feedback, _calibration, stats = _merge_profile(
        payload,
        master_db=master_db,
        model_path=model_path,
        feedback_path=feedback_path,
        calibration_path=calibration_path,
    )
    data = payload.get("data") or {}
    return {
        "ok": True,
        "summary": _profile_summary(
            dj_session._normalize_model(data.get("dj_set_model")),
            _normalize_feedback_payload(data.get("recommendation_feedback")),
            _normalize_calibration_payload(data.get("energy_calibration")),
        ),
        "preview": stats,
    }


def apply_import(
    input_path: Path | str,
    *,
    master_db: Path | None = None,
    model_path: Path | str | None = None,
    feedback_path: Path | str | None = None,
    calibration_path: Path | str | None = None,
    backup_dir: Path | str | None = None,
) -> dict[str, Any]:
    payload = _parse_profile(input_path)
    model_target = Path(model_path) if model_path else config.DJ_SET_MODEL_FILE
    feedback_target = (
        Path(feedback_path)
        if feedback_path
        else config.RECOMMENDATION_FEEDBACK_FILE
    )
    calibration_target = (
        Path(calibration_path)
        if calibration_path
        else config.ENERGY_CALIBRATION_FILE
    )
    merged_model, merged_feedback, merged_calibration, stats = _merge_profile(
        payload,
        master_db=master_db,
        model_path=model_target,
        feedback_path=feedback_target,
        calibration_path=calibration_target,
    )
    backup_root: Path | None = None
    if stats.get("changed"):
        backup_root = Path(
            backup_dir
            or (
                config.BACKUP_DIR
                / f"profile-import-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            )
        )
        backup_root.mkdir(parents=True, exist_ok=True)
        for source in (model_target, feedback_target, calibration_target):
            if source.is_file():
                shutil.copy2(source, backup_root / source.name)
        dj_session._save_model(model_target, merged_model)
        recommendation_feedback._save(merged_feedback, feedback_target)
        energy_calibration._save(merged_calibration, calibration_target)
    return {
        "ok": True,
        "applied": bool(stats.get("changed")),
        "backup_dir": str(backup_root) if backup_root else "",
        "summary": _profile_summary(
            dj_session._normalize_model(merged_model),
            merged_feedback,
            merged_calibration,
        ),
        "preview": stats,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export or import a portable CrateFlow DJ profile."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--export", metavar="FILE")
    group.add_argument("--preview-import", metavar="FILE")
    group.add_argument("--import", dest="apply_path", metavar="FILE")
    args = parser.parse_args()
    try:
        if args.export:
            result = export_profile(args.export)
        elif args.preview_import:
            result = preview_import(args.preview_import)
        else:
            result = apply_import(args.apply_path)
    except ProfileImportError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    except Exception as exc:
        print(
            json.dumps(
                {"ok": False, "error": f"演出档案操作失败：{exc}"},
                ensure_ascii=False,
            )
        )
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
