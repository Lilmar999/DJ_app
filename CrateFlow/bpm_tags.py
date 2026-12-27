from __future__ import annotations

import base64
import os
import struct
from pathlib import Path


def _synchsafe(value: int) -> bytes:
    return bytes(
        (
            (value >> 21) & 0x7F,
            (value >> 14) & 0x7F,
            (value >> 7) & 0x7F,
            value & 0x7F,
        )
    )


def _read_synchsafe(value: bytes) -> int:
    return (
        (value[0] << 21)
        | (value[1] << 14)
        | (value[2] << 7)
        | value[3]
    )


def _frame_size_bytes(value: int, version: int) -> bytes:
    if version == 4:
        return _synchsafe(value)
    return struct.pack(">I", value)


def _read_frame_size(value: bytes, version: int) -> int:
    if version == 4:
        return _read_synchsafe(value)
    return int.from_bytes(value, "big")


def _geob_parts(payload: bytes) -> tuple[bytes, bytes, bytes, bytes]:
    rest = payload[1:]
    mime_end = rest.index(b"\x00")
    mime = rest[:mime_end]
    rest = rest[mime_end + 1 :]
    filename_end = rest.index(b"\x00")
    filename = rest[:filename_end]
    rest = rest[filename_end + 1 :]
    description_end = rest.index(b"\x00")
    description = rest[:description_end]
    data = rest[description_end + 1 :]
    return mime, filename, description, data


def _build_geob(
    mime: bytes,
    filename: bytes,
    description: bytes,
    data: bytes,
) -> bytes:
    return b"\x00" + mime + b"\x00" + filename + b"\x00" + description + b"\x00" + data


def _read_flac_blocks(data: bytes) -> tuple[list[tuple[int, bytes]], int]:
    if data[:4] != b"fLaC":
        raise ValueError("Not a FLAC file")

    blocks: list[tuple[int, bytes]] = []
    offset = 4
    while offset + 4 <= len(data):
        header = data[offset]
        block_type = header & 0x7F
        size = int.from_bytes(data[offset + 1 : offset + 4], "big")
        payload = data[offset + 4 : offset + 4 + size]
        blocks.append((block_type, payload))
        offset += 4 + size
        if header & 0x80:
            return blocks, offset
    raise ValueError("Invalid FLAC metadata")


def _build_flac(blocks: list[tuple[int, bytes]], audio: bytes) -> bytes:
    output = bytearray(b"fLaC")
    last = len(blocks) - 1
    for index, (block_type, payload) in enumerate(blocks):
        output.append((0x80 if index == last else 0) | block_type)
        output.extend(len(payload).to_bytes(3, "big"))
        output.extend(payload)
    output.extend(audio)
    return bytes(output)


def _read_vorbis_comments(payload: bytes) -> tuple[bytes, list[str]]:
    offset = 0
    vendor_length = int.from_bytes(payload[offset : offset + 4], "little")
    offset += 4
    vendor = payload[offset : offset + vendor_length]
    offset += vendor_length
    count = int.from_bytes(payload[offset : offset + 4], "little")
    offset += 4
    comments: list[str] = []
    for _ in range(count):
        length = int.from_bytes(payload[offset : offset + 4], "little")
        offset += 4
        comments.append(payload[offset : offset + length].decode("utf-8", errors="replace"))
        offset += length
    return vendor, comments


def _build_vorbis_comments(vendor: bytes, comments: list[str]) -> bytes:
    output = bytearray()
    output.extend(len(vendor).to_bytes(4, "little"))
    output.extend(vendor)
    output.extend(len(comments).to_bytes(4, "little"))
    for comment in comments:
        encoded = comment.encode("utf-8")
        output.extend(len(encoded).to_bytes(4, "little"))
        output.extend(encoded)
    return bytes(output)


def _update_geob_bpm(payload: bytes, new_bpm: float) -> tuple[bytes, bool]:
    try:
        mime, filename, description, data = _geob_parts(payload)
    except Exception:
        return payload, False

    if description == b"Serato Autotags" and len(data) >= 3:
        first_null = data.index(b"\x00", 2)
        new_data = data[:2] + f"{new_bpm:.2f}".encode("ascii") + data[first_null:]
        return _build_geob(mime, filename, description, new_data), True

    if description == b"Serato BeatGrid" and len(data) >= 4:
        new_data = _replace_beatgrid_bpm(data, new_bpm)
        return _build_geob(mime, filename, description, new_data), True

    return payload, False


def _replace_beatgrid_bpm(data: bytes, new_bpm: float) -> bytes:
    if len(data) >= 6:
        marker_count = struct.unpack(">I", data[2:6])[0]
        expected = 6 + marker_count * 8
        if marker_count > 0 and len(data) >= expected:
            return (
                data[: expected - 4]
                + struct.pack(">f", new_bpm)
                + data[expected:]
            )
    return data[:-4] + struct.pack(">f", new_bpm)


def _read_beatgrid_bpm(data: bytes) -> float | None:
    if len(data) < 6:
        return None
    marker_count = struct.unpack(">I", data[2:6])[0]
    expected = 6 + marker_count * 8
    if marker_count <= 0 or len(data) < expected:
        return None
    return float(struct.unpack(">f", data[expected - 4 : expected])[0])


def _read_geob_bpm(payload: bytes) -> float | None:
    try:
        _mime, _filename, description, data = _geob_parts(payload)
    except Exception:
        return None

    if description == b"Serato Autotags" and len(data) >= 3:
        text = data[2:].split(b"\x00", 1)[0].decode("ascii", errors="ignore")
        return float(text)
    if description == b"Serato BeatGrid" and len(data) >= 4:
        return _read_beatgrid_bpm(data)
    return None


def _update_flac_bpm(path: Path, data: bytes, new_bpm: float) -> Path:
    blocks, audio_offset = _read_flac_blocks(data)
    audio = data[audio_offset:]
    changed = False
    new_blocks: list[tuple[int, bytes]] = []

    for block_type, payload in blocks:
        if block_type != 4:
            new_blocks.append((block_type, payload))
            continue

        vendor, comments = _read_vorbis_comments(payload)
        new_comments: list[str] = []
        for comment in comments:
            upper = comment.upper()
            if upper.startswith("BPM="):
                new_comments.append(f"BPM={new_bpm:.6f}")
                changed = True
            elif upper.startswith("SERATO_AUTOGAIN="):
                value = comment.split("=", 1)[1]
                try:
                    raw = base64.b64decode(value)
                    updated, did_change = _update_geob_bpm(raw, new_bpm)
                    if did_change:
                        changed = True
                        new_comments.append(
                            "SERATO_AUTOGAIN="
                            + base64.b64encode(updated).decode("ascii")
                        )
                    else:
                        new_comments.append(comment)
                except Exception:
                    new_comments.append(comment)
            elif upper.startswith("SERATO_BEATGRID="):
                value = comment.split("=", 1)[1]
                try:
                    raw = base64.b64decode(value)
                    updated, did_change = _update_geob_bpm(raw, new_bpm)
                    if did_change:
                        changed = True
                        new_comments.append(
                            "SERATO_BEATGRID="
                            + base64.b64encode(updated).decode("ascii")
                        )
                    else:
                        new_comments.append(comment)
                except Exception:
                    new_comments.append(comment)
            else:
                new_comments.append(comment)
        new_blocks.append((block_type, _build_vorbis_comments(vendor, new_comments)))

    if not changed:
        return path

    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_bytes(_build_flac(new_blocks, audio))
    os.replace(temp_path, path)
    return path


def read_embedded_bpms(path: Path) -> list[float]:
    data = path.read_bytes()
    if data[:4] == b"fLaC":
        try:
            blocks, _audio_offset = _read_flac_blocks(data)
        except Exception:
            return []
        values: list[float] = []
        for block_type, payload in blocks:
            if block_type != 4:
                continue
            try:
                _vendor, comments = _read_vorbis_comments(payload)
            except Exception:
                continue
            for comment in comments:
                upper = comment.upper()
                if upper.startswith("BPM="):
                    try:
                        values.append(float(comment.split("=", 1)[1]))
                    except Exception:
                        pass
                elif upper.startswith("SERATO_AUTOGAIN=") or upper.startswith("SERATO_BEATGRID="):
                    try:
                        raw = base64.b64decode(comment.split("=", 1)[1])
                        value = _read_geob_bpm(raw)
                        if value is not None and value > 0:
                            values.append(value)
                    except Exception:
                        pass
        return values

    if data[:3] != b"ID3" or len(data) < 10:
        return []

    tag_size = _read_synchsafe(data[6:10])
    version = data[3]
    tag_end = 10 + tag_size
    if tag_end > len(data):
        return []

    values: list[float] = []
    offset = 10
    while offset + 10 <= tag_end:
        frame_id = data[offset : offset + 4]
        if frame_id == b"\x00\x00\x00\x00":
            break

        frame_size = _read_frame_size(data[offset + 4 : offset + 8], version)
        frame_end = offset + 10 + frame_size
        if frame_end > tag_end:
            break
        payload = data[offset + 10 : frame_end]

        if frame_id == b"TBPM":
            try:
                if payload[:3] == b"\x01\xff\xfe":
                    text = payload[3:].decode("utf-16-le", errors="ignore")
                elif payload and payload[0] == 1:
                    text = payload[1:].decode("utf-16", errors="ignore")
                else:
                    text = payload[1:].decode("utf-8", errors="ignore")
                values.append(float(text.split("\x00", 1)[0]))
            except Exception:
                pass
        elif frame_id == b"GEOB":
            try:
                _mime, _filename, description, geo_data = _geob_parts(payload)
                if description == b"Serato Autotags" and len(geo_data) >= 3:
                    text = geo_data[2:].split(b"\x00", 1)[0].decode(
                        "ascii", errors="ignore"
                    )
                    values.append(float(text))
                elif description == b"Serato BeatGrid" and len(geo_data) >= 4:
                    value = _read_beatgrid_bpm(geo_data)
                    if value is not None:
                        values.append(value)
            except Exception:
                pass

        offset = frame_end

    return [value for value in values if value > 0]


def _updated_frame_payload(frame_id: bytes, payload: bytes, new_bpm: float) -> bytes:
    if frame_id == b"TBPM":
        text = f"{new_bpm:.6f}"
        return b"\x01\xff\xfe" + text.encode("utf-16-le")

    if frame_id != b"GEOB":
        return payload

    mime, filename, description, data = _geob_parts(payload)
    if description == b"Serato Autotags" and len(data) >= 3:
        first_null = data.index(b"\x00", 2)
        new_data = data[:2] + f"{new_bpm:.2f}".encode("ascii") + data[first_null:]
        return _build_geob(mime, filename, description, new_data)

    if description == b"Serato BeatGrid" and len(data) >= 4:
        new_data = _replace_beatgrid_bpm(data, new_bpm)
        return _build_geob(mime, filename, description, new_data)

    return payload


def update_embedded_bpm(path: Path, new_bpm: float) -> Path:
    data = path.read_bytes()
    if data[:4] == b"fLaC":
        return _update_flac_bpm(path, data, new_bpm)

    if data[:3] != b"ID3" or len(data) < 10:
        raise ValueError(f"ID3 tag not found: {path}")

    tag_size = _read_synchsafe(data[6:10])
    version = data[3]
    tag_end = 10 + tag_size
    if tag_end > len(data):
        raise ValueError(f"Invalid ID3 tag size: {path}")

    frames: list[bytes] = []
    offset = 10
    padding = b""
    changed = False

    while offset + 10 <= tag_end:
        frame_id = data[offset : offset + 4]
        if frame_id == b"\x00\x00\x00\x00":
            padding = data[offset:tag_end]
            break

        frame_size = _read_frame_size(data[offset + 4 : offset + 8], version)
        frame_end = offset + 10 + frame_size
        if frame_end > tag_end:
            raise ValueError(f"Invalid ID3 frame: {frame_id!r}")

        flags = data[offset + 8 : offset + 10]
        payload = data[offset + 10 : frame_end]
        updated_payload = _updated_frame_payload(frame_id, payload, new_bpm)
        if updated_payload != payload:
            changed = True
            frames.append(
                frame_id
                + _frame_size_bytes(len(updated_payload), version)
                + flags
                + updated_payload
            )
        else:
            frames.append(data[offset:frame_end])
        offset = frame_end
    else:
        padding = data[offset:tag_end]

    if not changed:
        return path

    new_tag_size = sum(len(frame) for frame in frames) + len(padding)
    new_header = b"ID3" + data[3:6] + _synchsafe(new_tag_size)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("wb") as dst:
        dst.write(new_header)
        for frame in frames:
            dst.write(frame)
        dst.write(padding)
        dst.write(data[tag_end:])
    os.replace(temp_path, path)
    return path
