from __future__ import annotations

import base64
import json
import struct
import subprocess
from pathlib import Path
from typing import Any

from config import META_DIR


CORE_KEY_HEX = "687A4852416D736F356B496E62617857"
META_KEY_HEX = "2331346C6A6B5F215C5D2630553C2728"
NCM_MAGIC = b"CTENFDAM"
CHUNK_SIZE = 0x8000


def _aes_ecb_decrypt(data: bytes, key_hex: str) -> bytes:
    proc = subprocess.run(
        [
            "/usr/bin/openssl",
            "enc",
            "-d",
            "-aes-128-ecb",
            "-K",
            key_hex,
            "-nopad",
            "-nosalt",
        ],
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", errors="replace"))
    return proc.stdout


def _unpad(data: bytes) -> bytes:
    if not data:
        return data
    pad_len = data[-1]
    if 0 < pad_len <= len(data):
        return data[:-pad_len]
    return data


def _decode_meta(encrypted_meta: bytes) -> dict[str, Any]:
    xor_meta = bytes(byte ^ 0x63 for byte in encrypted_meta)
    prefix = b"163 key(Don't modify):"
    if xor_meta.startswith(prefix):
        xor_meta = xor_meta[len(prefix) :]

    decoded = base64.b64decode(xor_meta)
    plain = _aes_ecb_decrypt(decoded, META_KEY_HEX)
    plain = _unpad(plain)
    text = plain.decode("utf-8", errors="replace")
    if text.startswith("music:"):
        text = text[len("music:") :]
    return json.loads(text)


def _find_local_cover(metadata: dict[str, Any]) -> Path | None:
    music_id = metadata.get("musicId")
    if music_id is None:
        return None

    candidates = [
        META_DIR / f"track-{music_id}.jpg",
        META_DIR / f"voice-{music_id}.jpg",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate

    matches = sorted(META_DIR.glob(f"*{music_id}*.jpg"))
    return matches[0] if matches else None


def read_metadata(path: Path) -> dict[str, Any]:
    with path.open("rb") as src:
        if src.read(8) != NCM_MAGIC:
            raise ValueError(f"Not an NCM file: {path}")

        src.seek(2, 1)
        key_len = struct.unpack("<I", src.read(4))[0]
        key_data = bytes(byte ^ 0x64 for byte in src.read(key_len))

        # The audio key is decrypted with a fixed AES key. Metadata uses a
        # separate fixed AES key and is Base64 wrapped after an XOR pass.
        meta_len = struct.unpack("<I", src.read(4))[0]
        encrypted_meta = src.read(meta_len)

    return _decode_meta(encrypted_meta)


def decode_ncm(path: Path, output_path: Path) -> dict[str, Any]:
    """Decrypt an NCM container and write the original audio payload.

    This is not a transcode. For current NetEase 320kbps MP3 sources, the
    written bytes are the original MP3 payload, so no quality is lost.
    """

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("rb") as src:
        if src.read(8) != NCM_MAGIC:
            raise ValueError(f"Not an NCM file: {path}")

        src.seek(2, 1)
        key_len = struct.unpack("<I", src.read(4))[0]
        encrypted_key = bytes(byte ^ 0x64 for byte in src.read(key_len))
        decrypted_key = _aes_ecb_decrypt(encrypted_key, CORE_KEY_HEX)
        audio_key = _unpad(decrypted_key)[17:]

        meta_len = struct.unpack("<I", src.read(4))[0]
        encrypted_meta = src.read(meta_len)
        metadata = _decode_meta(encrypted_meta)

        # Layout confirmed against current NetEase NCM files:
        # 5 bytes, image size, image data, 4 bytes, then encrypted audio.
        src.seek(5, 1)
        image_size = struct.unpack("<I", src.read(4))[0]
        src.seek(image_size, 1)
        src.seek(4, 1)

        key_box = bytearray(range(256))
        carry = 0
        last_byte = 0
        key_offset = 0
        key_len = len(audio_key)
        for index in range(256):
            swap = key_box[index]
            carry = (swap + last_byte + audio_key[key_offset]) & 0xFF
            key_offset += 1
            if key_offset >= key_len:
                key_offset = 0
            key_box[index] = key_box[carry]
            key_box[carry] = swap
            last_byte = carry

        with output_path.open("wb") as dst:
            while True:
                chunk = src.read(CHUNK_SIZE)
                if not chunk:
                    break
                decrypted = bytearray(chunk)
                for index in range(len(decrypted)):
                    j = (index + 1) & 0xFF
                    decrypted[index] ^= key_box[
                        (key_box[j] + key_box[(key_box[j] + j) & 0xFF]) & 0xFF
                    ]
                dst.write(decrypted)

    return metadata


def resolve_cover(metadata: dict[str, Any]) -> Path | None:
    return _find_local_cover(metadata)
