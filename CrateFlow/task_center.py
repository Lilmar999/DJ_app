from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

import config


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with temp.open("w", encoding="utf-8") as dst:
        json.dump(payload, dst, ensure_ascii=False, indent=2)
    temp.replace(path)


def energy_control() -> dict[str, Any]:
    value = _read_json(config.ENERGY_BACKFILL_CONTROL_FILE)
    return {"paused": bool(value.get("paused"))}


def set_energy_paused(paused: bool) -> dict[str, Any]:
    payload = {
        "paused": bool(paused),
        "updated_at": time.time(),
    }
    _write_json(config.ENERGY_BACKFILL_CONTROL_FILE, payload)
    return payload


def snapshot() -> dict[str, Any]:
    tasks: list[dict[str, Any]] = []
    background = _read_json(config.STATE_DIR / "background_status.json")
    if background:
        tasks.append(
            {
                "id": "new_song_pipeline",
                "group": "新歌处理",
                "title": str(background.get("title") or ""),
                "detail": str(background.get("detail") or ""),
                "busy": bool(background.get("busy")),
                "state": str(background.get("phase") or "idle"),
                "updated_at": float(background.get("updated_at") or 0.0),
            }
        )
    energy_status = _read_json(config.ENERGY_BACKFILL_FILE)
    control = energy_control()
    if energy_status or control["paused"]:
        total = int(energy_status.get("total") or 0)
        analyzed = int(energy_status.get("analyzed") or 0)
        remaining = int(
            energy_status.get("remaining")
            if energy_status.get("remaining") is not None
            else max(0, total - analyzed)
        )
        tasks.append(
            {
                "id": "energy_backfill",
                "group": "Essentia 能量分析",
                "title": "能量分析",
                "detail": (
                    f"已分析 {analyzed}/{total} 首，剩余 {remaining} 首"
                    if total > 0
                    else str(energy_status.get("detail") or "")
                ),
                "busy": bool(energy_status.get("running")) and not control["paused"],
                "paused": control["paused"],
                "state": "paused" if control["paused"] else str(energy_status.get("state") or "idle"),
                "current_file": str(energy_status.get("current_file") or ""),
                "total": total,
                "analyzed": analyzed,
                "remaining": remaining,
                "updated_at": float(energy_status.get("updated_at") or 0.0),
            }
        )
    usb = _read_json(config.STATE_DIR / "usb_export.json")
    if usb:
        total_bytes = int(usb.get("total_bytes") or 0)
        processed_bytes = int(usb.get("processed_bytes") or 0)
        tasks.append(
            {
                "id": "usb_export",
                "group": "U 盘导出",
                "title": str(usb.get("stage") or "U 盘导出"),
                "detail": str(usb.get("current_file") or usb.get("error") or ""),
                "busy": bool(usb.get("running")),
                "state": "done" if usb.get("ok") else ("error" if usb.get("error") else "running"),
                "total_bytes": total_bytes,
                "processed_bytes": processed_bytes,
                "updated_at": float(usb.get("updated_at") or 0.0),
            }
        )
    tempo = _read_json(config.STATE_DIR / "tempo_scan_progress.json")
    if tempo.get("running"):
        tasks.append(
            {
                "id": "tempo_scan",
                "group": "变速歌曲扫描",
                "title": "正在扫描变速歌曲",
                "detail": f"{int(tempo.get('processed') or 0)}/{int(tempo.get('total') or 0)}",
                "busy": True,
                "state": "running",
                "updated_at": float(tempo.get("updated_at") or 0.0),
            }
        )
    quality = _read_json(config.BEATGRID_QUALITY_FILE)
    recent = quality.get("recent") if isinstance(quality.get("recent"), list) else []
    if recent:
        last = recent[-1] if isinstance(recent[-1], dict) else {}
        tasks.append(
            {
                "id": "new_song_beatgrid_quality",
                "group": "新歌网格质检",
                "title": "最近新歌网格质检",
                "detail": (
                    f"{last.get('name') or ''} · "
                    f"{'已修复' if last.get('written') else '无需修复'}"
                ),
                "busy": False,
                "state": "complete",
                "updated_at": float(quality.get("updated_at") or 0.0),
            }
        )
    tasks.sort(key=lambda item: (not bool(item.get("busy")), -float(item.get("updated_at") or 0.0)))
    busy_count = sum(1 for item in tasks if item.get("busy"))
    payload = {
        "updated_at": time.time(),
        "busy_count": busy_count,
        "task_count": len(tasks),
        "energy_paused": control["paused"],
        "tasks": tasks,
    }
    _write_json(config.TASK_CENTER_FILE, payload)
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="CrateFlow unified task center.")
    parser.add_argument("action", choices=("snapshot", "pause-energy", "resume-energy"))
    args = parser.parse_args()
    if args.action == "pause-energy":
        control = set_energy_paused(True)
        payload = snapshot()
        payload.update({"ok": True, "control": control})
    elif args.action == "resume-energy":
        control = set_energy_paused(False)
        payload = snapshot()
        payload.update({"ok": True, "control": control})
    else:
        payload = snapshot()
        payload["ok"] = True
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
