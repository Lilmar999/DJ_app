from __future__ import annotations

import argparse
from pathlib import Path

import artwork
import config
import id3


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Embed cached NetEase artwork into MP3 files missing APIC frames."
    )
    parser.add_argument("--apply", action="store_true", help="Write the artwork to matching files.")
    parser.add_argument(
        "--download",
        action="store_true",
        help="Download artwork when it is not present in the NetEase cache.",
    )
    parser.add_argument(
        "--include-processed",
        action="store_true",
        help="Also scan the NetEase processed folder.",
    )
    args = parser.parse_args()

    folders = [config.OUTPUT_DIR]
    if args.include_processed:
        folders.append(config.PROCESSED_DIR)

    candidates = sorted(
        path
        for folder in folders
        if folder.is_dir()
        for path in folder.glob("*.mp3")
    )
    repaired = 0
    already_covered = 0
    no_metadata = 0
    no_cached_image = 0

    for path in candidates:
        if id3.has_apic(path):
            already_covered += 1
            continue

        track = artwork.find_netease_track(path)
        if track is None:
            no_metadata += 1
            print(f"[NO_METADATA] {path}")
            continue

        image = artwork.find_track_cover_bytes(
            track,
            allow_network=args.download,
        )
        if image is None:
            no_cached_image += 1
            print(f"[NO_IMAGE] {path}")
            continue

        print(f"[READY] {path} <- {track.album}")
        if args.apply:
            if id3.embed_cover(path, image[0], image[1]):
                repaired += 1

    print(
        "Summary: "
        f"files={len(candidates)} "
        f"repaired={repaired} "
        f"already_covered={already_covered} "
        f"no_metadata={no_metadata} "
        f"no_cached_image={no_cached_image} "
        f"apply={args.apply}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
