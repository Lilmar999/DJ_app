from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import serato_sync


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--status", action="store_true")
    group.add_argument("--stage", action="store_true")
    group.add_argument("--finish", action="store_true")
    group.add_argument("--ui-status", action="store_true")
    group.add_argument("--ui-prepare-bpm-tags", action="store_true")
    group.add_argument("--ui-ack", metavar="JSON_FILE")
    args = parser.parse_args()

    try:
        if args.status:
            _emit(serato_sync.auto_pipeline_status())
        elif args.stage:
            _emit(serato_sync.auto_stage_pending())
        elif args.finish:
            _emit(serato_sync.auto_finish_pending())
        elif args.ui_status:
            _emit(serato_sync.ui_pipeline_snapshot())
        elif args.ui_prepare_bpm_tags:
            _emit(serato_sync.ui_prepare_bpm_tags())
        else:
            payload = json.loads(
                Path(args.ui_ack).read_text(encoding="utf-8")
            )
            result = serato_sync.acknowledge_ui_batch(
                payload.get("items", []),
                payload.get("unresolved", []),
                payload.get("unclassified", []),
            )
            result["snapshot"] = serato_sync.ui_pipeline_snapshot()
            _emit(result)
    except Exception as exc:
        _emit({"ok": False, "reason": "exception", "error": str(exc)})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
