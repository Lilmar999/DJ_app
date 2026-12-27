from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

import config


STATE_VERSION = 1
VALID_ACTIONS = {"good", "bad", "block"}


def _resolve_path(path: Path | str | None = None) -> Path:
    return Path(path) if path is not None else config.RECOMMENDATION_FEEDBACK_FILE


def _empty_payload() -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "revision": 0,
        "updated_at": 0.0,
        "pairs": {},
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
    pairs = result.get("pairs")
    if not isinstance(pairs, dict):
        pairs = {}
    cleaned: dict[str, dict[str, Any]] = {}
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
    result["pairs"] = cleaned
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


def _pair_key(from_identity: str, to_identity: str) -> str:
    return f"{from_identity.casefold()}=>{to_identity.casefold()}"


def record(
    from_identity: str,
    to_identity: str,
    action: str,
    *,
    from_title: str = "",
    to_title: str = "",
    path: Path | str | None = None,
) -> dict[str, Any]:
    normalized_action = str(action or "").strip().lower()
    if normalized_action not in VALID_ACTIONS:
        raise ValueError(f"unsupported feedback action: {action}")
    if not from_identity or not to_identity:
        raise ValueError("from_identity and to_identity are required")
    payload = _load(path)
    pairs = dict(payload.get("pairs") or {})
    key = _pair_key(from_identity, to_identity)
    item = dict(
        pairs.get(key)
        or {
            "from_identity": from_identity,
            "to_identity": to_identity,
            "from_title": from_title,
            "to_title": to_title,
            "good": 0,
            "bad": 0,
            "block": 0,
        }
    )
    item[normalized_action] = int(item.get(normalized_action) or 0) + 1
    if from_title:
        item["from_title"] = from_title
    if to_title:
        item["to_title"] = to_title
    item["updated_at"] = time.time()
    pairs[key] = item
    if len(pairs) > 2000:
        pairs = dict(
            sorted(
                pairs.items(),
                key=lambda pair: float(
                    (pair[1] or {}).get("updated_at") or 0.0
                ),
                reverse=True,
            )[:2000]
        )
    payload["pairs"] = pairs
    payload["revision"] = int(payload.get("revision") or 0) + 1
    payload["updated_at"] = time.time()
    _save(payload, path)
    return {
        "ok": True,
        "pair": item,
        "adjustment": adjustment(
            from_identity,
            to_identity,
            path=path,
        ),
    }


def pair_state(
    from_identity: str,
    to_identity: str,
    *,
    path: Path | str | None = None,
) -> dict[str, Any]:
    payload = _load(path)
    return dict(
        (payload.get("pairs") or {}).get(
            _pair_key(from_identity, to_identity)
        )
        or {}
    )


def adjustment(
    from_identity: str,
    to_identity: str,
    *,
    path: Path | str | None = None,
) -> dict[str, Any]:
    item = pair_state(from_identity, to_identity, path=path)
    good = int(item.get("good") or 0)
    bad = int(item.get("bad") or 0)
    block = int(item.get("block") or 0)
    value = (
        0.10 * min(2, good)
        - 0.18 * min(2, bad)
        - (0.55 if block > 0 else 0.0)
    )
    return {
        "value": max(-0.55, min(0.18, value)),
        "good": good,
        "bad": bad,
        "block": block,
    }


def explanation(
    from_identity: str,
    to_identity: str,
    *,
    path: Path | str | None = None,
) -> str:
    state = adjustment(from_identity, to_identity, path=path)
    if state["block"]:
        return "你曾标记不要接在这首歌后面"
    if state["bad"]:
        return f"你反馈过 {state['bad']} 次不太适合"
    if state["good"]:
        return f"你认可过 {state['good']} 次这个衔接"
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Record recommendation feedback.")
    sub = parser.add_subparsers(dest="command", required=True)
    record_parser = sub.add_parser("record")
    record_parser.add_argument("--from-identity", required=True)
    record_parser.add_argument("--to-identity", required=True)
    record_parser.add_argument("--action", required=True, choices=sorted(VALID_ACTIONS))
    record_parser.add_argument("--from-title", default="")
    record_parser.add_argument("--to-title", default="")
    sub.add_parser("status")
    args = parser.parse_args()
    if args.command == "record":
        payload = record(
            args.from_identity,
            args.to_identity,
            args.action,
            from_title=args.from_title,
            to_title=args.to_title,
        )
    else:
        data = _load()
        payload = {
            "ok": True,
            "pair_count": len(data.get("pairs") or {}),
            "revision": int(data.get("revision") or 0),
            "signature": signature(),
        }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
