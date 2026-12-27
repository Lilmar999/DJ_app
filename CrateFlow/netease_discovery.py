from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterator

import config
import id3


API_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
    ),
    "Referer": "https://music.163.com/",
    "Accept": "application/json, text/plain, */*",
}
SEARCH_URL = "https://music.163.com/api/search/get/web"
SIMILAR_URL = "https://music.163.com/api/v1/discovery/simiSong"
ARTIST_TOP_URL = "https://music.163.com/api/artist/top/song"
DETAIL_URL = "https://music.163.com/api/song/detail"
PLAYER_URL = "https://music.163.com/api/song/enhance/player/url"

SUGGESTION_COUNT = 3
RECOMMENDATION_COOLDOWN_SECONDS = 30 * 24 * 60 * 60
HISTORY_RETENTION_SECONDS = 180 * 24 * 60 * 60
MAX_DOWNLOAD_WAIT_SECONDS = 55.0

_LIBRARY_CACHE: tuple[tuple[Any, ...], dict[str, set[str]]] = ((), {})


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as dst:
        json.dump(payload, dst, ensure_ascii=False, indent=2)
    temporary.replace(path)


def _read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return value if isinstance(value, dict) else default


@contextlib.contextmanager
def _state_lock() -> Iterator[None]:
    path = config.NETEASE_DISCOVERY_LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _normalize_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(re.findall(r"[0-9a-z\u4e00-\u9fff]+", text))


def _artist_tokens(value: Any) -> list[str]:
    text = unicodedata.normalize("NFKC", str(value or ""))
    parts = re.split(r"[,/&;、，]+", text)
    tokens: list[str] = []
    for part in parts:
        normalized = _normalize_text(part)
        if normalized and normalized not in tokens:
            tokens.append(normalized)
    whole = _normalize_text(text)
    if whole and whole not in tokens:
        tokens.append(whole)
    return tokens


def _song_key(title: Any, artist: Any) -> str:
    return f"{_normalize_text(title)}::{_normalize_text(artist)}"


def _source_key(title: Any, artist: Any) -> str:
    return f"{_normalize_text(title)}|{_normalize_text(artist)}"


def _http_json(
    url: str,
    params: dict[str, Any] | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    target = url
    if params:
        target += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(target, headers=API_HEADERS)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _download_to_file(
    url: str,
    target: Path,
    timeout: float = 30.0,
) -> None:
    request = urllib.request.Request(url, headers=API_HEADERS)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".part")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            with temporary.open("wb") as dst:
                while True:
                    chunk = response.read(1024 * 128)
                    if not chunk:
                        break
                    dst.write(chunk)
    except Exception:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass
        raise
    temporary.replace(target)


def _download_bytes(url: str, timeout: float = 15.0) -> bytes:
    request = urllib.request.Request(url, headers=API_HEADERS)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read(5 * 1024 * 1024)
    except Exception:
        return b""


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    last_error: sqlite3.Error | None = None
    for use_uri, suffix in (
        (True, "?mode=ro"),
        (False, ""),
        (True, "?mode=ro&immutable=1"),
    ):
        conn: sqlite3.Connection | None = None
        try:
            if use_uri:
                conn = sqlite3.connect(
                    db_path.as_uri() + suffix,
                    uri=True,
                    timeout=1.5,
                )
            else:
                conn = sqlite3.connect(str(db_path), timeout=1.5)
                conn.execute("PRAGMA query_only = ON")
            conn.execute("SELECT 1").fetchone()
            return conn
        except sqlite3.Error as exc:
            last_error = exc
            if conn is not None:
                conn.close()
    assert last_error is not None
    raise last_error


def _db_signature(db_path: Path) -> tuple[Any, ...]:
    values: list[Any] = [str(db_path)]
    for suffix in ("", "-wal"):
        path = Path(str(db_path) + suffix)
        try:
            stat = path.stat()
        except OSError:
            continue
        values.extend((stat.st_size, stat.st_mtime_ns))
    return tuple(values)


def _library_index(
    db_path: Path | None = None,
) -> dict[str, set[str]]:
    global _LIBRARY_CACHE
    target = db_path or config.SERATO_MASTER_DB
    signature = _db_signature(target)
    if _LIBRARY_CACHE[0] == signature:
        return _LIBRARY_CACHE[1]
    index: dict[str, set[str]] = {}
    if target.is_file():
        try:
            conn = _connect_readonly(target)
            try:
                rows = conn.execute(
                    """
                    SELECT name, artist, file_name
                    FROM asset
                    WHERE is_missing = 0
                      AND portable_id NOT LIKE 'streaming://%'
                    """
                ).fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            rows = []
        for name, artist, file_name in rows:
            title = str(name or file_name or "")
            normalized_title = _normalize_text(title)
            if not normalized_title:
                continue
            artists = index.setdefault(normalized_title, set())
            artists.update(_artist_tokens(artist))
    _LIBRARY_CACHE = (signature, index)
    return index


def _in_library(
    candidate: dict[str, Any],
    index: dict[str, set[str]],
) -> bool:
    title = _normalize_text(candidate.get("title"))
    if not title or title not in index:
        return False
    stored_artists = index.get(title) or set()
    candidate_artists = set(
        _artist_tokens(candidate.get("artist"))
    )
    if not stored_artists or not candidate_artists:
        return True
    if stored_artists & candidate_artists:
        return True
    for stored in stored_artists:
        for wanted in candidate_artists:
            if stored in wanted or wanted in stored:
                return True
    return False


def read_d2_track(path: Path | None = None) -> dict[str, Any]:
    target = path or config.RECOMMENDATIONS_FILE
    payload = _read_json(target, {})
    decks = payload.get("decks")
    if not isinstance(decks, list):
        return {}
    for deck in decks:
        if not isinstance(deck, dict):
            continue
        try:
            number = int(deck.get("deck") or 0)
        except (TypeError, ValueError):
            continue
        if number != 2:
            continue
        track = deck.get("track")
        if not isinstance(track, dict):
            continue
        title = str(track.get("title") or "").strip()
        artist = str(track.get("artist") or "").strip()
        if not title:
            continue
        return {
            "source": "serato_d2",
            "title": title,
            "artist": artist,
            "key": _source_key(title, artist),
            "portable_id": str(track.get("portable_id") or ""),
            "file_path": str(track.get("file_path") or ""),
        }
    return {}


def _artists_from_song(song: dict[str, Any]) -> list[dict[str, Any]]:
    raw = song.get("artists")
    if not isinstance(raw, list):
        raw = song.get("ar")
    return [item for item in raw or [] if isinstance(item, dict)]


def _album_from_song(song: dict[str, Any]) -> dict[str, Any]:
    raw = song.get("album")
    if not isinstance(raw, dict):
        raw = song.get("al")
    return raw if isinstance(raw, dict) else {}


def _cover_url_from_song(song: dict[str, Any]) -> str:
    album = _album_from_song(song)
    url = str(album.get("picUrl") or album.get("blurPicUrl") or "")
    if url.startswith("http://"):
        url = "https://" + url[len("http://") :]
    return url


def _candidate_from_song(
    song: dict[str, Any],
    source: str,
) -> dict[str, Any] | None:
    song_id = str(song.get("id") or "").strip()
    title = str(song.get("name") or "").strip()
    if not song_id or not title:
        return None
    artists = _artists_from_song(song)
    artist_names = [
        str(item.get("name") or "").strip()
        for item in artists
        if str(item.get("name") or "").strip()
    ]
    artist_ids = [
        str(item.get("id") or "").strip()
        for item in artists
        if str(item.get("id") or "").strip()
    ]
    album = _album_from_song(song)
    return {
        "song_id": song_id,
        "title": title,
        "artist": ", ".join(artist_names),
        "artists": artist_names,
        "artist_ids": artist_ids,
        "album": str(album.get("name") or "").strip(),
        "cover_url": _cover_url_from_song(song),
        "duration_ms": int(
            song.get("duration") or song.get("dt") or 0
        ),
        "fee": int(song.get("fee") or 0),
        "source": source,
        "downloadable": False,
        "download_quality": 0,
        "status": "suggested",
        "local_path": "",
        "error": "",
    }


def _song_detail(song_id: str) -> dict[str, Any] | None:
    payload = _http_json(
        DETAIL_URL,
        {"ids": json.dumps([str(song_id)], separators=(",", ":"))},
    )
    songs = payload.get("songs")
    if not isinstance(songs, list) or not songs:
        return None
    song = songs[0]
    return _candidate_from_song(song, "detail") if isinstance(song, dict) else None


def _search_song(title: str, artist: str) -> dict[str, Any] | None:
    queries = []
    combined = " ".join(part for part in (title, artist) if part).strip()
    if combined:
        queries.append(combined)
    if title and title.strip() not in queries:
        queries.append(title.strip())
    wanted_title = _normalize_text(title)
    wanted_artists = set(_artist_tokens(artist))
    for query in queries:
        payload = _http_json(
            SEARCH_URL,
            {
                "s": query,
                "type": 1,
                "limit": 10,
                "offset": 0,
            },
        )
        result = payload.get("result")
        songs = result.get("songs") if isinstance(result, dict) else None
        if not isinstance(songs, list):
            continue
        scored: list[tuple[int, int, dict[str, Any]]] = []
        for index, raw in enumerate(songs):
            if not isinstance(raw, dict):
                continue
            candidate = _candidate_from_song(raw, "search")
            if candidate is None:
                continue
            candidate_title = _normalize_text(candidate["title"])
            title_score = 0
            if candidate_title == wanted_title:
                title_score = 100
            elif wanted_title and (
                wanted_title in candidate_title
                or candidate_title in wanted_title
            ):
                title_score = 55
            if title_score <= 0:
                continue
            candidate_artists = set(
                _artist_tokens(candidate["artist"])
            )
            artist_score = 35 if wanted_artists & candidate_artists else 0
            if not artist_score and wanted_artists:
                for wanted in wanted_artists:
                    for found in candidate_artists:
                        if wanted in found or found in wanted:
                            artist_score = 20
                            break
            rank_score = max(0, 10 - index)
            scored.append(
                (
                    title_score + artist_score + rank_score,
                    -index,
                    candidate,
                )
            )
        if scored:
            scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
            return scored[0][2]
    return None


def _download_info(song_id: str) -> dict[str, Any]:
    for quality in (320000, 192000, 128000):
        payload = _http_json(
            PLAYER_URL,
            {
                "id": str(song_id),
                "ids": json.dumps(
                    [str(song_id)],
                    separators=(",", ":"),
                ),
                "br": quality,
            },
        )
        rows = payload.get("data")
        if not isinstance(rows, list) or not rows:
            continue
        row = rows[0]
        if not isinstance(row, dict):
            continue
        url = str(row.get("url") or "")
        if url:
            return {
                "url": url,
                "quality": int(row.get("br") or quality),
                "size": int(row.get("size") or 0),
                "type": str(row.get("type") or "mp3"),
            }
    return {}


def _cache_cover(
    song_id: str,
    cover_url: str,
) -> str:
    if not cover_url:
        return ""
    folder = config.NETEASE_DISCOVERY_COVERS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    existing = folder / f"{song_id}.jpg"
    if existing.is_file() and existing.stat().st_size > 500:
        return str(existing)
    data = _download_bytes(cover_url)
    if len(data) < 500:
        return ""
    extension = ".png" if data.startswith(b"\x89PNG\r\n\x1a\n") else ".jpg"
    target = folder / f"{song_id}{extension}"
    temporary = target.with_suffix(target.suffix + f".{os.getpid()}.tmp")
    try:
        temporary.write_bytes(data)
        temporary.replace(target)
    except OSError:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass
        return ""
    return str(target)


def _load_history(path: Path | None = None) -> dict[str, Any]:
    target = path or config.NETEASE_DISCOVERY_HISTORY_FILE
    payload = _read_json(
        target,
        {"version": 1, "items": {}},
    )
    items = payload.get("items")
    if not isinstance(items, dict):
        items = {}
    cutoff = time.time() - HISTORY_RETENTION_SECONDS
    cleaned: dict[str, dict[str, Any]] = {}
    for song_id, item in items.items():
        if not isinstance(item, dict):
            continue
        last = float(item.get("last_recommended_at") or 0.0)
        downloaded = float(item.get("downloaded_at") or 0.0)
        if last < cutoff and downloaded < cutoff:
            continue
        cleaned[str(song_id)] = dict(item)
    return {"version": 1, "items": cleaned}


def _save_history(
    history: dict[str, Any],
    path: Path | None = None,
) -> None:
    target = path or config.NETEASE_DISCOVERY_HISTORY_FILE
    _write_json_atomic(target, history)


def _is_recent_history(
    item: dict[str, Any] | None,
    now: float,
) -> bool:
    if not isinstance(item, dict):
        return False
    last = float(item.get("last_recommended_at") or 0.0)
    return last > 0.0 and now - last < RECOMMENDATION_COOLDOWN_SECONDS


def _candidate_pool(source: dict[str, Any]) -> list[dict[str, Any]]:
    pool: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_keys: set[str] = set()

    def add_songs(songs: Any, source_name: str) -> None:
        if not isinstance(songs, list):
            return
        for raw in songs:
            if not isinstance(raw, dict):
                continue
            candidate = _candidate_from_song(raw, source_name)
            if candidate is None:
                continue
            candidate_id = candidate["song_id"]
            candidate_key = _song_key(
                candidate["title"],
                candidate["artist"],
            )
            if (
                candidate_id == source["song_id"]
                or candidate_id in seen_ids
                or candidate_key in seen_keys
                or candidate_key
                == _song_key(source["title"], source["artist"])
            ):
                continue
            seen_ids.add(candidate_id)
            seen_keys.add(candidate_key)
            pool.append(candidate)

    similar = _http_json(
        SIMILAR_URL,
        {
            "limit": 50,
            "offset": 0,
            "songid": source["song_id"],
        },
    )
    add_songs(similar.get("songs"), "similar")
    for artist_id in list(source.get("artist_ids") or [])[:2]:
        top = _http_json(
            ARTIST_TOP_URL,
            {"id": artist_id, "limit": 50},
        )
        add_songs(top.get("songs"), "artist")
    return pool


def generate_suggestions(
    title: str,
    artist: str,
    source_song_id: str | None = None,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    current_time = float(now if now is not None else time.time())
    source = (
        _song_detail(source_song_id)
        if source_song_id
        else None
    )
    if source is None:
        source = _search_song(title, artist)
    if source is None:
        return {
            "version": 1,
            "updated_at": current_time,
            "status": "error",
            "message": "没有在网易云曲库找到当前歌曲",
            "source": {
                "key": _source_key(title, artist),
                "song_id": "",
                "title": title,
                "artist": artist,
                "album": "",
                "cover_url": "",
                "cover_path": "",
            },
            "suggestions": [],
        }
    source_detail = _song_detail(source["song_id"]) or source
    source_cover_path = _cache_cover(
        source["song_id"],
        source_detail.get("cover_url") or "",
    )
    pool = _candidate_pool(source_detail)
    library = _library_index()
    history = _load_history()
    selected: list[dict[str, Any]] = []
    selected_ids: set[str] = set()
    checked = 0

    for ignore_cooldown in (False, True):
        for candidate in pool:
            if len(selected) >= SUGGESTION_COUNT:
                break
            candidate_id = candidate["song_id"]
            if candidate_id in selected_ids:
                continue
            if _in_library(candidate, library):
                continue
            existing_history = (history.get("items") or {}).get(
                candidate_id
            )
            if not ignore_cooldown and _is_recent_history(
                existing_history,
                current_time,
            ):
                continue
            checked += 1
            if checked > 30:
                break
            download = _download_info(candidate_id)
            if not download.get("url"):
                continue
            item = dict(candidate)
            item["downloadable"] = True
            item["download_quality"] = int(
                download.get("quality") or 0
            )
            item["cover_path"] = _cache_cover(
                candidate_id,
                item.get("cover_url") or "",
            )
            item["status"] = "suggested"
            item["local_path"] = ""
            item["error"] = ""
            selected.append(item)
            selected_ids.add(candidate_id)
        if checked > 30:
            break

    items = history.setdefault("items", {})
    for item in selected:
        song_id = item["song_id"]
        history_item = items.setdefault(song_id, {})
        history_item["last_recommended_at"] = current_time
        history_item["title"] = item.get("title") or ""
        history_item["artist"] = item.get("artist") or ""
    _save_history(history)
    return {
        "version": 1,
        "updated_at": current_time,
        "status": "ready" if selected else "empty",
        "message": (
            ""
            if selected
            else "暂时没有找到可下载的新歌"
        ),
        "source": {
            "key": _source_key(title, artist),
            "song_id": source_detail["song_id"],
            "title": source_detail.get("title") or title,
            "artist": source_detail.get("artist") or artist,
            "album": source_detail.get("album") or "",
            "cover_url": source_detail.get("cover_url") or "",
            "cover_path": source_cover_path,
        },
        "suggestions": selected,
    }


def load_suggestions(path: Path | None = None) -> dict[str, Any]:
    target = path or config.NETEASE_SUGGESTIONS_FILE
    payload = _read_json(
        target,
        {
            "version": 1,
            "updated_at": 0,
            "status": "waiting",
            "message": "",
            "source": {},
            "suggestions": [],
        },
    )
    if not isinstance(payload.get("suggestions"), list):
        payload["suggestions"] = []
    if not isinstance(payload.get("source"), dict):
        payload["source"] = {}
    return payload


def save_suggestions(
    payload: dict[str, Any],
    path: Path | None = None,
) -> None:
    target = path or config.NETEASE_SUGGESTIONS_FILE
    _write_json_atomic(target, payload)


def _safe_component(text: str, limit: int = 100) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', " ", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned[:limit] or "untitled"


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as src:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_manifest() -> dict[str, Any]:
    payload = _read_json(config.MANIFEST_FILE, {})
    return payload


def _wait_for_converted(
    source_hash: str,
    timeout: float = MAX_DOWNLOAD_WAIT_SECONDS,
) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        manifest = _load_manifest()
        entry = manifest.get(source_hash)
        if isinstance(entry, dict):
            output = str(entry.get("output") or "")
            if output and Path(output).is_file():
                return output
        time.sleep(0.5)
    return ""


def _reconcile_payload(payload: dict[str, Any]) -> bool:
    changed = False
    manifest = _load_manifest()
    for item in payload.get("suggestions") or []:
        if not isinstance(item, dict):
            continue
        if item.get("status") not in {"downloading", "converting"}:
            continue
        source_hash = str(item.get("source_hash") or "")
        if not source_hash:
            continue
        entry = manifest.get(source_hash)
        if not isinstance(entry, dict):
            continue
        output = str(entry.get("output") or "")
        if output and Path(output).is_file():
            item["status"] = "ready"
            item["local_path"] = output
            item["error"] = ""
            changed = True
    if changed:
        payload["updated_at"] = time.time()
    return changed


def _update_item_status(
    song_id: str,
    status: str,
    **fields: Any,
) -> dict[str, Any]:
    with _state_lock():
        payload = load_suggestions()
        for item in payload.get("suggestions") or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("song_id") or "") != str(song_id):
                continue
            item["status"] = status
            item.update(fields)
            payload["updated_at"] = time.time()
            save_suggestions(payload)
            break
        return payload


def download_song(
    song_id: str,
    *,
    wait: bool = True,
) -> dict[str, Any]:
    song_id = str(song_id)
    payload = load_suggestions()
    item: dict[str, Any] | None = None
    for candidate in payload.get("suggestions") or []:
        if str(candidate.get("song_id") or "") == song_id:
            item = dict(candidate)
            break
    if item is None:
        item = _song_detail(song_id)
    if item is None:
        return {
            "ok": False,
            "error": "找不到这首候选歌曲",
        }
    existing_path = str(item.get("local_path") or "")
    if existing_path and Path(existing_path).is_file():
        _update_item_status(
            song_id,
            "ready",
            local_path=existing_path,
            error="",
        )
        return {
            "ok": True,
            "song_id": song_id,
            "status": "ready",
            "local_path": existing_path,
        }
    _update_item_status(song_id, "downloading", error="")
    download = _download_info(song_id)
    if not download.get("url"):
        message = "网易云没有提供可下载地址，可能需要会员或版权受限"
        _update_item_status(song_id, "error", error=message)
        return {
            "ok": False,
            "song_id": song_id,
            "error": message,
        }
    config.NETEASE_DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    raw_path = config.NETEASE_DOWNLOAD_DIR / f"{song_id}.raw.mp3"
    try:
        _download_to_file(str(download["url"]), raw_path)
        raw_header = raw_path.read_bytes()[:4096]
    except Exception as exc:
        if raw_path.exists():
            try:
                raw_path.unlink()
            except OSError:
                pass
        message = f"下载失败：{exc}"
        _update_item_status(song_id, "error", error=message)
        return {
            "ok": False,
            "song_id": song_id,
            "error": message,
        }
    if (
        len(raw_header) < 128
        or (
            not raw_header.startswith(b"ID3")
            and not any(
                raw_header[index] == 0xFF
                and (raw_header[index + 1] & 0xE0) == 0xE0
                for index in range(len(raw_header) - 1)
            )
        )
    ):
        message = "下载到的文件不是有效 MP3"
        try:
            raw_path.unlink()
        except OSError:
            pass
        _update_item_status(song_id, "error", error=message)
        return {
            "ok": False,
            "song_id": song_id,
            "error": message,
        }

    cover_path = str(item.get("cover_path") or "")
    cover_image: tuple[bytes, str] | None = None
    if cover_path and Path(cover_path).is_file():
        try:
            cover_data = Path(cover_path).read_bytes()
            cover_image = (
                cover_data,
                "image/png"
                if cover_data.startswith(b"\x89PNG\r\n\x1a\n")
                else "image/jpeg",
            )
        except OSError:
            cover_image = None
    if cover_image is None and item.get("cover_url"):
        cover_data = _download_bytes(str(item["cover_url"]))
        if len(cover_data) >= 500:
            cover_image = (
                cover_data,
                "image/png"
                if cover_data.startswith(b"\x89PNG\r\n\x1a\n")
                else "image/jpeg",
            )

    artist_names = [
        str(value)
        for value in item.get("artists") or []
        if str(value).strip()
    ]
    if not artist_names and item.get("artist"):
        artist_names = [
            value.strip()
            for value in str(item["artist"]).split(",")
            if value.strip()
        ]
    safe_artist = _safe_component(", ".join(artist_names), 90)
    safe_title = _safe_component(str(item.get("title") or "song"), 110)
    filename = (
        f"{safe_artist} - {safe_title}.mp3"
        if safe_artist
        else f"{safe_title}.mp3"
    )
    config.NCM_DIR.mkdir(parents=True, exist_ok=True)
    final_source = config.NCM_DIR / filename
    if final_source.exists():
        stem = final_source.stem
        for index in range(2, 1000):
            candidate = final_source.with_name(f"{stem} ({index}).mp3")
            if not candidate.exists():
                final_source = candidate
                break
    temporary_source = config.NCM_DIR / (
        f".netease-{song_id}-{os.getpid()}.tmp"
    )
    metadata = {
        "musicName": str(item.get("title") or ""),
        "artist": artist_names,
        "album": str(item.get("album") or ""),
        "format": "mp3",
    }
    try:
        id3.write_tagged_mp3(
            raw_path,
            temporary_source,
            metadata,
            None,
            cover_image,
        )
        temporary_source.replace(final_source)
    except Exception as exc:
        message = f"写入下载歌曲失败：{exc}"
        if temporary_source.exists():
            temporary_source.unlink()
        if raw_path.exists():
            try:
                raw_path.unlink()
            except OSError:
                pass
        _update_item_status(song_id, "error", error=message)
        return {
            "ok": False,
            "song_id": song_id,
            "error": message,
        }
    try:
        raw_path.unlink()
    except OSError:
        pass
    source_hash = _file_hash(final_source)
    _update_item_status(
        song_id,
        "converting",
        source_hash=source_hash,
        source_path=str(final_source),
        error="",
    )
    local_path = _wait_for_converted(source_hash) if wait else ""
    if local_path:
        _update_item_status(
            song_id,
            "ready",
            local_path=local_path,
            downloaded_at=time.time(),
            error="",
        )
        history = _load_history()
        history_item = (history.setdefault("items", {})).setdefault(
            song_id,
            {},
        )
        history_item.update(
            {
                "downloaded_at": time.time(),
                "local_path": local_path,
            }
        )
        _save_history(history)
        return {
            "ok": True,
            "song_id": song_id,
            "status": "ready",
            "local_path": local_path,
            "source_path": str(final_source),
        }
    return {
        "ok": True,
        "song_id": song_id,
        "status": "converting",
        "local_path": "",
        "source_path": str(final_source),
    }


def run_once(
    title: str | None = None,
    artist: str | None = None,
    song_id: str | None = None,
) -> dict[str, Any]:
    if song_id:
        source = {
            "title": title or "",
            "artist": artist or "",
            "song_id": song_id,
        }
    else:
        current = read_d2_track()
        if not current:
            title = title or ""
            artist = artist or ""
            source = {
                "title": title,
                "artist": artist,
                "song_id": "",
            }
        else:
            title = str(current.get("title") or "")
            artist = str(current.get("artist") or "")
            source = {
                "title": title,
                "artist": artist,
                "song_id": "",
            }
    if not source["title"] and not source["song_id"]:
        payload = load_suggestions()
        payload["ok"] = True
        payload["waiting"] = True
        return payload
    payload = generate_suggestions(
        str(source["title"] or ""),
        str(source["artist"] or ""),
        str(source["song_id"] or "") or None,
    )
    save_suggestions(payload)
    result = dict(payload)
    result["ok"] = True
    return result


def watch(interval: float = 2.0, parent_pid: int = 0) -> int:
    last_failed_key = ""
    retry_after = 0.0
    wrote_waiting = False
    while True:
        if parent_pid > 0:
            try:
                os.kill(parent_pid, 0)
            except OSError:
                break
        payload = load_suggestions()
        if _reconcile_payload(payload):
            save_suggestions(payload)
        current = read_d2_track()
        key = str(current.get("key") or "")
        existing_key = str((payload.get("source") or {}).get("key") or "")
        if key and key != existing_key:
            if key != last_failed_key or time.monotonic() >= retry_after:
                generated = generate_suggestions(
                    str(current.get("title") or ""),
                    str(current.get("artist") or ""),
                )
                save_suggestions(generated)
                if generated.get("status") == "error":
                    last_failed_key = key
                    retry_after = time.monotonic() + 60.0
                else:
                    last_failed_key = ""
        elif not key and not payload.get("source") and not wrote_waiting:
            payload["updated_at"] = time.time()
            payload["status"] = "waiting"
            payload["message"] = "等待 Serato D2 歌曲"
            save_suggestions(payload)
            wrote_waiting = True
        time.sleep(interval)
    return 0


def _status_payload() -> dict[str, Any]:
    payload = load_suggestions()
    payload["ok"] = True
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Discover similar songs from NetEase Cloud Music."
    )
    parser.add_argument(
        "action",
        nargs="?",
        choices=("watch", "once", "download", "status"),
        default="status",
    )
    parser.add_argument("--song-id")
    parser.add_argument("--title")
    parser.add_argument("--artist")
    parser.add_argument("--parent-pid", type=int, default=0)
    arguments = parser.parse_args()
    if (
        arguments.action in {"watch", "once", "download"}
        and not config.NETEASE_DISCOVERY_ENABLED
    ):
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "网易云新歌发现已在设置中关闭",
                },
                ensure_ascii=False,
            )
        )
        return 3
    if arguments.action == "watch":
        return watch(parent_pid=arguments.parent_pid)
    if arguments.action == "download":
        if not arguments.song_id:
            print(json.dumps({"ok": False, "error": "missing song id"}))
            return 2
        payload = download_song(arguments.song_id)
    elif arguments.action == "once":
        payload = run_once(
            title=arguments.title,
            artist=arguments.artist,
            song_id=arguments.song_id,
        )
    else:
        payload = _status_payload()
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
