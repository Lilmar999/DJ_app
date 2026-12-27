from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import config
import id3


HOME = Path.home()
NETEASE_STORAGE = (
    HOME / "Library" / "Application Support" / "com.netease.163music" / "Documents" / "storage"
)
NETEASE_CONTAINER_STORAGE = (
    HOME / "Library" / "Containers" / "com.netease.163music" / "Data" / "Documents" / "storage"
)
NETEASE_TRACK_DBS = (
    NETEASE_STORAGE / "sqlite_storage.sqlite3",
    NETEASE_CONTAINER_STORAGE / "sqlite_storage.sqlite3",
)
NETEASE_CACHE_DB = HOME / "Library" / "Caches" / "com.netease.163music" / "Cache.db"
NETEASE_FS_CACHE = NETEASE_CACHE_DB.parent / "fsCachedData"


@dataclass(frozen=True)
class TrackArtwork:
    title: str
    artist: str
    album: str
    pic_url: str
    track_id: str = ""


def _readonly_connection(path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(path))}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=1)
    connection.row_factory = sqlite3.Row
    return connection


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _audio_name_candidates(audio_path: Path) -> tuple[list[str], list[str]]:
    stem = audio_path.stem
    titles = [stem]
    artists: list[str] = []
    if " - " in stem:
        artist_part, title_part = stem.split(" - ", 1)
        artist_part = artist_part.strip()
        title_part = title_part.strip()
        if title_part and title_part not in titles:
            titles.append(title_part)
        if artist_part:
            artists.append(artist_part)
    return titles, artists


def _cover_url_from_detail(detail: dict[str, Any]) -> str:
    album = detail.get("album")
    if isinstance(album, dict):
        pic_url = str(album.get("picUrl") or "").strip()
        if pic_url:
            return pic_url
    for key in ("coverUrl", "picUrl"):
        pic_url = str(detail.get(key) or "").strip()
        if pic_url:
            return pic_url
    return ""


def _local_meta_cover(track_id: str) -> Path | None:
    if not track_id:
        return None
    for prefix in ("track", "voice"):
        candidate = config.META_DIR / f"{prefix}-{track_id}.jpg"
        if candidate.is_file():
            return candidate
    if config.META_DIR.is_dir():
        matches = sorted(config.META_DIR.glob(f"*{track_id}*.jpg"))
        if matches:
            return matches[0]
    return None


def find_netease_track(audio_path: Path) -> TrackArtwork | None:
    stem = audio_path.stem
    titles, artists = _audio_name_candidates(audio_path)
    path_pattern = f"%/{_like_escape(stem)}.%"
    stem_fold = stem.casefold()
    title_folds = {title.casefold() for title in titles}
    artist_folds = [artist.casefold() for artist in artists if artist]

    for db_path in NETEASE_TRACK_DBS:
        if not db_path.is_file():
            continue
        try:
            with _readonly_connection(db_path) as connection:
                title_filters = " OR ".join(
                    "trackName = ?" for _title in titles
                )
                rows = connection.execute(
                    f"""
                    SELECT trackName, artistName, albumName,
                           newRelativePath, completeTime, jsonStr
                    FROM offlineTrack
                    WHERE newRelativePath LIKE ? ESCAPE '\\'
                       OR {title_filters}
                    ORDER BY completeTime DESC
                    LIMIT 50
                    """,
                    (path_pattern, *titles),
                ).fetchall()
        except sqlite3.Error:
            continue

        ranked: list[tuple[int, float, sqlite3.Row]] = []
        for row in rows:
            row_path = str(row["newRelativePath"] or "").replace("\\", "/")
            row_stem = Path(row_path).stem.casefold()
            row_track = str(row["trackName"] or "").strip().casefold()
            row_artist = str(row["artistName"] or "").strip().casefold()
            score = 0
            if row_stem == stem_fold:
                score += 100
            if row_track == stem_fold:
                score += 80
            elif row_track in title_folds:
                score += 20
            if artist_folds and row_artist and any(
                artist in row_artist or row_artist in artist
                for artist in artist_folds
            ):
                score += 60
            if score >= 60:
                ranked.append((score, float(row["completeTime"] or 0), row))

        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for _score, _complete, row in ranked:
            try:
                data = json.loads(row["jsonStr"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            detail = data.get("detail")
            if not isinstance(detail, dict):
                detail = {}
            pic_url = _cover_url_from_detail(detail)
            track_id = str(detail.get("id") or data.get("trackId") or "")
            if not track_id:
                raw_id = str(data.get("id") or "")
                if "-" in raw_id:
                    track_id = raw_id.rsplit("-", 1)[1]
            if not pic_url and _local_meta_cover(track_id) is None:
                continue
            album_data = detail.get("album")
            album = (
                str(album_data.get("name") or "")
                if isinstance(album_data, dict)
                else ""
            ) or str(row["albumName"] or "")
            return TrackArtwork(
                title=str(row["trackName"] or detail.get("name") or ""),
                artist=str(row["artistName"] or ""),
                album=album,
                pic_url=pic_url,
                track_id=track_id,
            )
    return None


def _image_mime(image: bytes) -> str | None:
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def _convert_to_jpeg(image: bytes) -> tuple[bytes, str] | None:
    if not shutil.which("sips"):
        return None
    with tempfile.TemporaryDirectory(prefix="lilmar-cover-") as temp_dir:
        source = Path(temp_dir) / "source-image"
        target = Path(temp_dir) / "cover.jpg"
        source.write_bytes(image)
        result = subprocess.run(
            ["/usr/bin/sips", "-s", "format", "jpeg", str(source), "--out", str(target)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if result.returncode == 0 and target.is_file():
            converted = target.read_bytes()
            if _image_mime(converted):
                return converted, "image/jpeg"
    return None


def _normalize_image(image: bytes) -> tuple[bytes, str] | None:
    mime = _image_mime(image)
    if mime and len(image) >= 1024:
        return image, mime
    return _convert_to_jpeg(image)


def _cached_image_from_row(row: sqlite3.Row) -> tuple[bytes, str] | None:
    receiver_data = row["receiver_data"]
    is_on_fs = bool(row["isDataOnFS"])
    if is_on_fs:
        if isinstance(receiver_data, str):
            cache_name = receiver_data
        elif receiver_data is not None:
            cache_name = bytes(receiver_data).decode("ascii", errors="ignore")
        else:
            return None
        cache_path = NETEASE_FS_CACHE / cache_name
        if not cache_path.is_file():
            return None
        return _normalize_image(cache_path.read_bytes())

    if isinstance(receiver_data, str):
        image = receiver_data.encode("latin1")
    elif receiver_data is not None:
        image = bytes(receiver_data)
    else:
        return None
    return _normalize_image(image)


def _cached_cover(pic_url: str) -> tuple[bytes, str] | None:
    if not NETEASE_CACHE_DB.is_file():
        return None
    pic_id = Path(urlparse(pic_url).path).stem
    if not pic_id:
        return None

    try:
        with _readonly_connection(NETEASE_CACHE_DB) as connection:
            rows = connection.execute(
                """
                SELECT d.isDataOnFS, d.receiver_data, r.request_key
                FROM cfurl_cache_response r
                JOIN cfurl_cache_receiver_data d ON d.entry_ID = r.entry_ID
                WHERE r.request_key LIKE ?
                ORDER BY
                    CASE
                        WHEN r.request_key LIKE '%thumbnail=1138y1138%' THEN 0
                        WHEN r.request_key LIKE '%thumbnail=533y533%' THEN 1
                        WHEN r.request_key LIKE '%thumbnail=220y220%' THEN 2
                        ELSE 3
                    END,
                    r.time_stamp DESC
                LIMIT 20
                """,
                (f"%{pic_id}%",),
            ).fetchall()
    except sqlite3.Error:
        return None

    for row in rows:
        image = _cached_image_from_row(row)
        if image:
            return image
    return None


def _download_cover(pic_url: str) -> tuple[bytes, str] | None:
    url = pic_url.replace("http://", "https://", 1)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com/"},
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            image = response.read(8 * 1024 * 1024)
    except Exception:
        return None
    return _normalize_image(image)


def find_cover_bytes(pic_url: str, allow_network: bool = False) -> tuple[bytes, str] | None:
    cached = _cached_cover(pic_url)
    if cached:
        return cached
    if allow_network:
        return _download_cover(pic_url)
    return None


def _local_meta_cover_bytes(track_id: str) -> tuple[bytes, str] | None:
    cover_path = _local_meta_cover(track_id)
    if cover_path is None:
        return None
    return read_cover_image(cover_path)


def read_cover_image(path: Path) -> tuple[bytes, str] | None:
    try:
        return _normalize_image(path.read_bytes())
    except OSError:
        return None


def find_track_cover_bytes(
    track: TrackArtwork,
    allow_network: bool = False,
) -> tuple[bytes, str] | None:
    local = _local_meta_cover_bytes(track.track_id)
    if local:
        return local
    if track.pic_url:
        return find_cover_bytes(track.pic_url, allow_network=allow_network)
    return None


def find_cover_for_metadata(
    metadata: dict[str, Any],
    allow_network: bool = False,
) -> tuple[bytes, str] | None:
    for key in ("albumPic", "coverUrl", "picUrl"):
        pic_url = str(metadata.get(key) or "").strip()
        if not pic_url:
            continue
        image = find_cover_bytes(pic_url, allow_network=allow_network)
        if image:
            return image
    music_id = str(metadata.get("musicId") or "").strip()
    return _local_meta_cover_bytes(music_id)


def ensure_cover(audio_path: Path, allow_network: bool = False) -> bool:
    if audio_path.suffix.lower() != ".mp3" or id3.has_apic(audio_path):
        return False
    track = find_netease_track(audio_path)
    if track is None:
        return False
    image = find_track_cover_bytes(track, allow_network=allow_network)
    if image is None:
        return False
    return id3.embed_cover(audio_path, image[0], image[1])


def track_cover_info(audio_path: Path) -> dict[str, Any] | None:
    track = find_netease_track(audio_path)
    if track is None:
        return None
    image = find_track_cover_bytes(track)
    return {
        "title": track.title,
        "artist": track.artist,
        "album": track.album,
        "pic_url": track.pic_url,
        "track_id": track.track_id,
        "cached": image is not None,
        "image_bytes": len(image[0]) if image else 0,
        "mime": image[1] if image else "",
    }
