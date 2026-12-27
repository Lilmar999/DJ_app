from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import config
import energy
import energy_calibration


LOCAL_LOCATION_ID = 2
MASTER_LIBRARY_CONTAINER_ID = 5
CRATE_TYPE = 1
LOW_BPM_THRESHOLD = 90.0
MAX_EXAMPLES = 3


def _example_label(name: Any, artist: Any, file_name: Any) -> str:
    title = str(name or file_name or "").strip()
    artist_text = str(artist or "").strip()
    if artist_text:
        return f"{artist_text} - {title}"
    return title


def _item(
    item_id: str,
    level: str,
    title: str,
    detail: str,
    count: int = 0,
    examples: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": item_id,
        "level": level,
        "title": title,
        "detail": detail,
        "count": int(count),
        "examples": list(examples or [])[:MAX_EXAMPLES],
    }


def _load_library_rows(
    master_db: Path,
) -> list[dict[str, Any]]:
    conn = sqlite3.connect(
        master_db.as_uri() + "?mode=ro",
        uri=True,
        timeout=2,
    )
    try:
        rows = conn.execute(
            """
            SELECT portable_id, file_name, name, artist, bpm, is_missing
            FROM asset
            WHERE location_id = ?
            """,
            (LOCAL_LOCATION_ID,),
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "portable_id": str(portable_id or ""),
            "file_name": str(file_name or ""),
            "name": str(name or ""),
            "artist": str(artist or ""),
            "bpm": float(bpm or 0.0),
            "is_missing": int(is_missing or 0),
        }
        for portable_id, file_name, name, artist, bpm, is_missing in rows
    ]


def _new_crate_exists(master_db: Path, crate_name: str) -> bool:
    conn = sqlite3.connect(
        master_db.as_uri() + "?mode=ro",
        uri=True,
        timeout=2,
    )
    try:
        row = conn.execute(
            """
            SELECT id
            FROM container
            WHERE parent_id = ? AND name = ? AND type = ?
            LIMIT 1
            """,
            (MASTER_LIBRARY_CONTAINER_ID, crate_name, CRATE_TYPE),
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def _energy_missing(
    rows: list[dict[str, Any]],
    cache_path: Path | None,
) -> tuple[int, list[str]]:
    target = cache_path or config.ENERGY_CACHE_FILE
    if not target.is_file():
        examples = [
            _example_label(row["name"], row["artist"], row["file_name"])
            for row in rows[:MAX_EXAMPLES]
        ]
        return len(rows), examples
    cache = energy.EnergyCache(path=target)
    missing = 0
    examples: list[str] = []
    for row in rows:
        file_path = "/" + row["portable_id"].lstrip("/")
        if cache.is_profile_missing(file_path):
            missing += 1
            if len(examples) < MAX_EXAMPLES:
                examples.append(
                    _example_label(row["name"], row["artist"], row["file_name"])
                )
    return missing, examples


def _beatgrid_check(quality_path: Path | None) -> dict[str, Any]:
    target = quality_path or config.BEATGRID_QUALITY_FILE
    payload: dict[str, Any] = {}
    try:
        loaded = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            payload = loaded
    except (OSError, ValueError):
        payload = {}
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    recent = int(summary.get("recent_count") or 0)
    issues = int(summary.get("issues") or 0)
    repaired = int(summary.get("repaired") or 0)
    if recent <= 0:
        return _item(
            "beatgrid_quality",
            "ok",
            "BeatGrid 质检",
            "尚无新歌质检记录",
        )
    if issues > 0:
        return _item(
            "beatgrid_quality",
            "warn",
            "BeatGrid 质检",
            f"最近 {recent} 首中 {issues} 首需要关注（已修复 {repaired} 首）",
            issues,
        )
    return _item(
        "beatgrid_quality",
        "ok",
        "BeatGrid 质检",
        f"最近 {recent} 首全部通过（已修复 {repaired} 首）",
    )


def build_report(
    *,
    master_db: Path | None = None,
    crate_name: str | None = None,
    energy_cache_path: Path | None = None,
    calibration_path: Path | None = None,
    quality_path: Path | None = None,
    include_pipeline: bool = True,
) -> dict[str, Any]:
    db_path = master_db or config.SERATO_MASTER_DB
    crate = crate_name if crate_name is not None else config.SERATO_CRATE_NAME
    items: list[dict[str, Any]] = []
    summary: dict[str, int] = {
        "library_total": 0,
        "missing_files": 0,
        "no_bpm": 0,
        "low_bpm": 0,
        "energy_missing": 0,
        "beatgrid_issues": 0,
        "pending_imports": 0,
    }
    if not db_path.is_file():
        items.append(
            _item(
                "serato_library",
                "error",
                "Serato 曲库",
                "未找到 Serato 曲库数据库，请确认 Serato 已安装并至少使用过一次",
            )
        )
        return _finalize(items, summary)

    try:
        rows = _load_library_rows(db_path)
    except sqlite3.Error as exc:
        items.append(
            _item(
                "serato_library",
                "error",
                "Serato 曲库",
                f"无法读取 Serato 曲库数据库：{exc}",
            )
        )
        return _finalize(items, summary)

    present = [row for row in rows if not row["is_missing"]]
    missing = [row for row in rows if row["is_missing"]]
    no_bpm = [row for row in present if row["bpm"] <= 0.0]
    low_bpm = [
        row
        for row in present
        if 0.0 < row["bpm"] <= LOW_BPM_THRESHOLD
    ]
    summary["library_total"] = len(rows)
    summary["missing_files"] = len(missing)
    summary["no_bpm"] = len(no_bpm)
    summary["low_bpm"] = len(low_bpm)

    items.append(
        _item(
            "serato_library",
            "ok" if rows else "warn",
            "Serato 曲库",
            f"共 {len(rows)} 首歌曲" if rows else "Serato 曲库为空",
            len(rows),
        )
    )

    def labels(source: list[dict[str, Any]]) -> list[str]:
        return [
            _example_label(row["name"], row["artist"], row["file_name"])
            for row in source[:MAX_EXAMPLES]
        ]

    if missing:
        items.append(
            _item(
                "missing_files",
                "error",
                "缺失文件",
                f"{len(missing)} 首歌曲的文件已不在原位置",
                len(missing),
                labels(missing),
            )
        )
    else:
        items.append(_item("missing_files", "ok", "缺失文件", "没有缺失文件"))

    if no_bpm:
        items.append(
            _item(
                "no_bpm",
                "warn",
                "缺少 BPM",
                f"{len(no_bpm)} 首歌曲尚未分析出 BPM，请先在 Serato 中分析",
                len(no_bpm),
                labels(no_bpm),
            )
        )
    else:
        items.append(_item("no_bpm", "ok", "缺少 BPM", "所有歌曲都有 BPM"))

    if low_bpm:
        items.append(
            _item(
                "low_bpm",
                "warn",
                "低 BPM 歌曲",
                f"{len(low_bpm)} 首歌曲 BPM ≤ {int(LOW_BPM_THRESHOLD)}，混音时注意半速/倍速",
                len(low_bpm),
                labels(low_bpm),
            )
        )
    else:
        items.append(_item("low_bpm", "ok", "低 BPM 歌曲", "没有低 BPM 歌曲"))

    energy_missing, energy_examples = _energy_missing(
        present, energy_cache_path
    )
    summary["energy_missing"] = energy_missing
    if energy_missing > 0:
        items.append(
            _item(
                "energy_coverage",
                "warn",
                "能量分析",
                f"{energy_missing} 首歌曲尚未完成能量分析，关闭 Serato 后会自动补齐",
                energy_missing,
                energy_examples,
            )
        )
    else:
        items.append(_item("energy_coverage", "ok", "能量分析", "全部歌曲已分析"))

    quality = _beatgrid_check(quality_path)
    summary["beatgrid_issues"] = int(quality.get("count") or 0)
    items.append(quality)

    if not crate:
        items.append(
            _item("new_crate", "error", "新歌存放 Crate", "尚未设置新歌存放 Crate 名称")
        )
    else:
        try:
            exists = _new_crate_exists(db_path, crate)
        except sqlite3.Error:
            exists = False
        if exists:
            items.append(
                _item("new_crate", "ok", "新歌存放 Crate", f"已找到「{crate}」")
            )
        else:
            items.append(
                _item(
                    "new_crate",
                    "warn",
                    "新歌存放 Crate",
                    f"Serato 侧边栏中未找到「{crate}」Crate，自动导入前请先创建",
                )
            )

    try:
        calibration = energy_calibration.status(
            calibration_path or config.ENERGY_CALIBRATION_FILE
        )
        anchor_count = int(calibration.get("anchor_count") or 0)
        if calibration.get("active"):
            items.append(
                _item(
                    "energy_calibration",
                    "ok",
                    "能量自校准",
                    f"已启用（{anchor_count} 个锚点）",
                )
            )
        else:
            need = max(
                0,
                int(calibration.get("required") or 50) - anchor_count,
            )
            items.append(
                _item(
                    "energy_calibration",
                    "warn",
                    "能量自校准",
                    f"尚未启用（已有 {anchor_count} 个锚点，还差 {need} 个）",
                )
            )
    except Exception:
        pass

    if include_pipeline:
        try:
            import serato_sync

            status = serato_sync.auto_pipeline_status()
            pending = int(status.get("pending_sync") or 0) + int(
                status.get("pending_analysis") or 0
            )
            summary["pending_imports"] = pending
            if pending > 0:
                items.append(
                    _item(
                        "pending_imports",
                        "warn",
                        "待整理新歌",
                        f"{pending} 首新歌等待自动整理",
                        pending,
                    )
                )
            else:
                items.append(
                    _item("pending_imports", "ok", "待整理新歌", "没有积压的新歌")
                )
        except Exception:
            pass

    return _finalize(items, summary)


def _finalize(
    items: list[dict[str, Any]],
    summary: dict[str, int],
) -> dict[str, Any]:
    levels = {item["level"] for item in items}
    if "error" in levels:
        level = "error"
    elif "warn" in levels:
        level = "warn"
    else:
        level = "ok"
    return {
        "ok": True,
        "generated_at": int(time.time()),
        "level": level,
        "summary": summary,
        "items": items,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Pre-show health check for the CrateFlow DJ library."
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        report = build_report()
    except Exception as exc:
        print(
            json.dumps(
                {"ok": False, "error": f"体检失败：{exc}"},
                ensure_ascii=False,
            )
        )
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
