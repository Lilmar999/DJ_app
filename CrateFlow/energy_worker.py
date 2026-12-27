from __future__ import annotations

import json
import sys
from pathlib import Path

import energy


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else []
        items = payload.get("items") if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            raise ValueError("expected a list of analysis items")
        results = []
        for item in items:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "")
            try:
                analysis = energy.analyze_audio_energy(
                    Path(path),
                    float(item.get("bpm") or 0.0),
                    allow_essentia=True,
                )
            except Exception:
                analysis = None
            results.append(
                {
                    "path": path,
                    "analysis": analysis,
                }
            )
        print(json.dumps({"ok": True, "results": results}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": str(exc),
                    "results": [],
                },
                ensure_ascii=False,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
