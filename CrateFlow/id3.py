from __future__ import annotations

import base64
import os
import struct
from pathlib import Path
from typing import Any


def _synchsafe(value: int) -> bytes:
    return bytes(
        (
            (value >> 21) & 0x7F,
            (value >> 14) & 0x7F,
            (value >> 7) & 0x7F,
            value & 0x7F,
        )
    )


def _frame(frame_id: bytes, payload: bytes) -> bytes:
    if not frame_id or len(frame_id) != 4:
        raise ValueError("ID3 frame id must be four bytes")
    return frame_id + struct.pack(">I", len(payload)) + b"\x00\x00" + payload


def _text_frame(frame_id: bytes, value: str) -> bytes | None:
    text = value.strip()
    if not text:
        return None
    payload = b"\x03" + text.encode("utf-8")
    return _frame(frame_id, payload)


def _image_mime(image: bytes) -> str:
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return "image/jpeg"


def _apic_frame_from_bytes(image: bytes, mime: str | None = None) -> bytes:
    content_type = (mime or _image_mime(image)).encode("ascii", errors="ignore")
    payload = b"\x00" + content_type + b"\x00" + b"\x03\x00" + image
    return _frame(b"APIC", payload)


def _apic_frame(cover_path: Path) -> bytes | None:
    if not cover_path.is_file():
        return None
    image = cover_path.read_bytes()
    return _apic_frame_from_bytes(image)


def _geob_frame(description: str, data: bytes) -> bytes:
    payload = (
        b"\x00"
        + b"application/octet-stream\x00"
        + b"\x00"
        + description.encode("latin1")
        + b"\x00"
        + data
    )
    return _frame(b"GEOB", payload)


def _parse_geob_frame(frame: bytes) -> tuple[str, bytes] | None:
    body = frame[10:]
    if not body:
        return None
    pos = 1
    mime_end = body.find(b"\x00", pos)
    if mime_end < 0:
        return None
    pos = mime_end + 1
    filename_end = body.find(b"\x00", pos)
    if filename_end < 0:
        return None
    pos = filename_end + 1
    description_end = body.find(b"\x00", pos)
    if description_end < 0:
        return None
    description = body[pos:description_end].decode("latin1", errors="ignore")
    return description, body[description_end + 1 :]


def _decode_text_frame(frame: bytes) -> str:
    body = frame[10:]
    if not body:
        return ""
    encoding = body[0]
    raw = body[1:]
    if encoding == 0:
        text = raw.decode("latin1", errors="ignore")
    elif encoding == 1:
        text = raw.decode("utf-16", errors="ignore")
    elif encoding == 2:
        text = raw.decode("utf-16-be", errors="ignore")
    else:
        text = raw.decode("utf-8", errors="ignore")
    return text.split("\x00", 1)[0].strip()


def _artist_text(metadata: dict[str, Any]) -> str:
    artist = metadata.get("artist")
    if not artist:
        return ""

    names: list[str] = []
    for item in artist:
        if isinstance(item, list) and item:
            names.append(str(item[0]))
        elif isinstance(item, str):
            names.append(item)
    return ", ".join(name for name in names if name)


def _strip_existing_mp3_tags(data: bytes) -> bytes:
    # Remove ID3v2 at the front.
    if data[:3] == b"ID3" and len(data) >= 10:
        tag_size = (
            (data[6] << 21)
            | (data[7] << 14)
            | (data[8] << 7)
            | data[9]
        )
        header_size = 10
        if len(data) >= 10 and data[5] & 0x10:
            header_size += 10
        data = data[header_size + tag_size :]

    # Remove ID3v1 at the back.
    if len(data) >= 128 and data[-128:-125] == b"TAG":
        data = data[:-128]

    return data


def _tag_size(data: bytes) -> int:
    return (
        (data[6] << 21)
        | (data[7] << 14)
        | (data[8] << 7)
        | data[9]
    )


def _frame_body_size(frame: bytes, major_version: int) -> int:
    if major_version >= 4:
        return (
            (frame[4] << 21)
            | (frame[5] << 14)
            | (frame[6] << 7)
            | frame[7]
        )
    return int.from_bytes(frame[4:8], "big")


def _frames_from_tag(data: bytes) -> tuple[int, list[bytes], bytes]:
    if len(data) < 10 or data[:3] != b"ID3":
        return 3, [], data

    major_version = data[3]
    tag_length = _tag_size(data)
    tag_end = min(len(data), 10 + tag_length)
    tag = data[10:tag_end]
    audio = data[tag_end:]
    frames: list[bytes] = []
    offset = 0

    while offset + 10 <= len(tag):
        if tag[offset] == 0:
            break
        frame_id = tag[offset : offset + 4]
        if not all(65 <= byte <= 90 or 48 <= byte <= 57 for byte in frame_id):
            break
        body_size = _frame_body_size(tag[offset:], major_version)
        frame_end = offset + 10 + body_size
        if body_size < 0 or frame_end > len(tag):
            break
        frames.append(tag[offset:frame_end])
        offset = frame_end

    return major_version, frames, audio


def _read_tag_frames(path: Path) -> tuple[int, list[bytes]]:
    with path.open("rb") as src:
        header = src.read(10)
        if len(header) < 10 or header[:3] != b"ID3":
            return 3, []
        tag_size = _tag_size(header)
        if tag_size <= 0 or tag_size > 64 * 1024 * 1024:
            return int(header[3]), []
        tag = src.read(tag_size)
    major_version, frames, _audio = _frames_from_tag(header + tag)
    return major_version, frames


def has_apic(path: Path) -> bool:
    _major, frames = _read_tag_frames(path)
    return any(
        frame[:4] == b"APIC"
        for frame in frames
    )


def read_text_frame(path: Path, frame_id: bytes) -> str | None:
    _major, frames = _read_tag_frames(path)
    for frame in frames:
        if frame[:4] == frame_id:
            text = _decode_text_frame(frame)
            return text or None
    return None


def read_geob(path: Path, description: str) -> bytes | None:
    _major, frames = _read_tag_frames(path)
    for frame in frames:
        if frame[:4] != b"GEOB":
            continue
        parsed = _parse_geob_frame(frame)
        if parsed and parsed[0] == description:
            return parsed[1]
    return None


def _serato_markers2_cues(data: bytes) -> list[float]:
    if len(data) < 2 or data[:2] != b"\x01\x01":
        return []
    encoded = data[2:]
    if b"\x00" in encoded:
        encoded = encoded.split(b"\x00", 1)[0]
    encoded = encoded.replace(b"\n", b"").replace(b"\r", b"")
    if not encoded:
        return []
    padding = b"A==" if len(encoded) % 4 == 1 else b"=" * (-len(encoded) % 4)
    try:
        payload = base64.b64decode(encoded + padding, validate=False)
    except (ValueError, TypeError):
        return []
    if len(payload) < 2 or payload[:2] != b"\x01\x01":
        return []

    cues: list[float] = []
    offset = 2
    for _ in range(100):
        name_end = payload.find(b"\x00", offset)
        if name_end < 0:
            break
        name = payload[offset:name_end]
        offset = name_end + 1
        if not name:
            break
        if offset + 4 > len(payload):
            break
        length = int.from_bytes(payload[offset : offset + 4], "big")
        offset += 4
        if length <= 0 or offset + length > len(payload):
            break
        entry = payload[offset : offset + length]
        offset += length
        if name != b"CUE" or len(entry) < 13:
            continue
        index = entry[1]
        if index > 7:
            continue
        position_ms = int.from_bytes(entry[2:6], "big")
        cues.append(position_ms / 1000.0)
    return sorted(set(cues))


def _decode_serato_position(data: bytes) -> int:
    if len(data) != 4:
        return 0
    w, x, y, z = data
    c = (z & 0x7F) | ((y & 0x01) << 7)
    b = ((y & 0x7F) >> 1) | ((x & 0x03) << 6)
    a = ((x & 0x7F) >> 2) | ((w & 0x07) << 5)
    return (a << 16) | (b << 8) | c


def _serato_markers1_cues(data: bytes) -> list[float]:
    if len(data) < 6 or data[:2] != b"\x02\x05":
        return []
    count = int.from_bytes(data[2:6], "big")
    offset = 6
    cues: list[float] = []
    for _ in range(min(count, 64)):
        if offset + 22 > len(data):
            break
        entry = data[offset : offset + 22]
        offset += 22
        start_set = entry[0]
        entry_type = entry[20]
        if start_set != 0x00 or entry_type != 1:
            continue
        position_ms = _decode_serato_position(entry[1:5])
        cues.append(position_ms / 1000.0)
    return sorted(set(cues))


def read_serato_hot_cues(path: Path) -> list[float]:
    """Return sorted Hot Cue positions in seconds from Serato Markers2/Markers_."""

    markers2 = read_geob(path, "Serato Markers2")
    cues = _serato_markers2_cues(markers2) if markers2 else []
    if len(cues) >= 2:
        return cues
    markers1 = read_geob(path, "Serato Markers_")
    legacy_cues = _serato_markers1_cues(markers1) if markers1 else []
    return legacy_cues if len(legacy_cues) >= 2 else cues


def read_apic(path: Path) -> tuple[bytes, str] | None:
    _major, frames = _read_tag_frames(path)
    for frame in frames:
        if frame[:4] != b"APIC":
            continue
        body = frame[10:]
        if not body:
            continue
        encoding = body[0]
        pos = 1
        mime_end = body.find(b"\x00", pos)
        if mime_end < 0:
            continue
        mime = body[pos:mime_end].decode("ascii", errors="ignore")
        pos = mime_end + 1
        if pos >= len(body):
            continue
        pos += 1  # picture type
        if encoding in (1, 2):
            description_end = body.find(b"\x00\x00", pos)
            if description_end >= 0:
                pos = description_end + 2
        else:
            description_end = body.find(b"\x00", pos)
            if description_end >= 0:
                pos = description_end + 1
        image = body[pos:]
        if not image:
            continue
        detected = _image_mime(image)
        if not mime.startswith("image/"):
            mime = detected
        return image, mime
    return None


def _write_id3_frames(
    path: Path,
    major_version: int,
    frames: list[bytes],
    audio: bytes,
) -> None:
    padding = b"\x00" * 1024
    tag_size = sum(len(frame) for frame in frames) + len(padding)
    header = b"ID3" + bytes((major_version, 0, 0)) + _synchsafe(tag_size)
    temporary = path.with_name(f".{path.name}.id3-tmp")
    try:
        with temporary.open("wb") as dst:
            dst.write(header)
            for frame in frames:
                dst.write(frame)
            dst.write(padding)
            dst.write(audio)
            dst.flush()
            os.fsync(dst.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def replace_geob(path: Path, description: str, data: bytes) -> bool:
    raw = path.read_bytes()
    major_version, frames, audio = _frames_from_tag(raw)
    replacement = _geob_frame(description, data)
    updated: list[bytes] = []
    replaced = False
    for frame in frames:
        if frame[:4] == b"GEOB":
            parsed = _parse_geob_frame(frame)
            if parsed and parsed[0] == description:
                if not replaced:
                    updated.append(replacement)
                    replaced = True
                continue
        updated.append(frame)
    if not replaced:
        updated.append(replacement)
    _write_id3_frames(path, major_version, updated, audio)
    return True


def replace_text_frame(
    path: Path,
    frame_id: bytes,
    value: str,
) -> bool:
    replacement = _text_frame(frame_id, value)
    if replacement is None:
        return False
    raw = path.read_bytes()
    major_version, frames, audio = _frames_from_tag(raw)
    updated: list[bytes] = []
    replaced = False
    for frame in frames:
        if frame[:4] == frame_id:
            if not replaced:
                updated.append(replacement)
                replaced = True
            continue
        updated.append(frame)
    if not replaced:
        updated.append(replacement)
    _write_id3_frames(path, major_version, updated, audio)
    return True


def embed_cover(path: Path, image: bytes, mime: str | None = None) -> bool:
    """Add APIC while preserving existing ID3 frames, including Serato data."""

    if not image:
        return False

    data = path.read_bytes()
    major_version, frames, audio = _frames_from_tag(data)
    preserved = [frame for frame in frames if frame[:4] != b"APIC"]
    apic = _apic_frame_from_bytes(image, mime)
    preserved.append(apic)
    _write_id3_frames(path, major_version, preserved, audio)
    return True


def write_tagged_mp3(
    raw_path: Path,
    final_path: Path,
    metadata: dict[str, Any],
    cover_path: Path | None,
    cover_image: tuple[bytes, str] | None = None,
) -> None:
    frames = bytearray()

    for frame in (
        _text_frame(b"TIT2", str(metadata.get("musicName", ""))),
        _text_frame(b"TPE1", _artist_text(metadata)),
        _text_frame(b"TALB", str(metadata.get("album", ""))),
    ):
        if frame:
            frames.extend(frame)

    cover_frame: bytes | None = None
    if cover_image:
        cover_frame = _apic_frame_from_bytes(cover_image[0], cover_image[1])
    elif cover_path is not None:
        cover_frame = _apic_frame(cover_path)
    if cover_frame:
        frames.extend(cover_frame)

    # Padding gives common tag editors a little room without rewriting audio.
    padding = b"\x00" * 1024
    tag_size = len(frames) + len(padding)
    header = b"ID3\x03\x00\x00" + _synchsafe(tag_size)

    audio = _strip_existing_mp3_tags(raw_path.read_bytes())
    final_path.parent.mkdir(parents=True, exist_ok=True)
    with final_path.open("wb") as dst:
        dst.write(header)
        dst.write(frames)
        dst.write(padding)
        dst.write(audio)
