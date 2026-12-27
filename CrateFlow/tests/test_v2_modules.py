from __future__ import annotations

import base64
import importlib.util
import io
import json
import shutil
import sqlite3
import struct
import sys
import tempfile
import time as real_time
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

import artwork
import beatgrid
import beatgrid_doctor
import bpm_tags
import config
import dj_session
import energy
import energy_calibration
import id3
import ncm_decoder
import netease_discovery
import preflight_check
import profile_transfer
import neural_grid
import recommendations
import recommendation_feedback
import serato_sync
import session_history
import storage_report
import task_center
import usb_export
import watcher

HAS_AUDIO_DEPS = all(
    importlib.util.find_spec(name) is not None
    for name in ("librosa", "numpy", "soundfile")
)


def _decode_entries(data: bytes):
    entries = []
    offset = 0
    while offset < len(data):
        tag = data[offset : offset + 4].decode("ascii")
        length = struct.unpack(">I", data[offset + 4 : offset + 8])[0]
        payload = data[offset + 8 : offset + 8 + length]
        offset += 8 + length
        type_id = "t" if tag == "vrsn" else tag[0]
        if type_id in {"o", "r"}:
            value = _decode_entries(payload)
        elif type_id in {"p", "t"}:
            value = payload.decode("utf-16-be")
        elif type_id == "b":
            value = payload == b"\x01"
        elif type_id == "u":
            value = struct.unpack(">I", payload)[0]
        elif type_id == "s":
            value = struct.unpack(">H", payload)[0]
        else:
            raise AssertionError(tag)
        entries.append((tag, value))
    return entries


def _create_usb_fixture(root: Path, source_dir: Path) -> Path:
    source_dir.mkdir(parents=True, exist_ok=True)
    first = source_dir / "one.mp3"
    second = source_dir / "two.mp3"
    first.write_bytes(b"ID3" + b"a" * 1000)
    second.write_bytes(b"ID3" + b"b" * 2000)

    db_path = root / "master.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE asset (
            id INTEGER PRIMARY KEY,
            location_id INTEGER,
            portable_id TEXT,
            file_name TEXT,
            file_size INTEGER,
            file_bit_rate REAL,
            file_sample_rate REAL,
            format TEXT,
            artist TEXT,
            color INTEGER,
            comments TEXT,
            grouping TEXT,
            remixer TEXT,
            name TEXT,
            album TEXT,
            composer TEXT,
            year TEXT,
            genre TEXT,
            key TEXT,
            label TEXT,
            bpm REAL,
            length_sec INTEGER,
            length_ms INTEGER,
            time_added INTEGER,
            time_modified INTEGER,
            dj_play_count INTEGER,
            analysis_flags INTEGER,
            is_beatgrid_locked INTEGER,
            is_missing INTEGER
        );
        CREATE TABLE container (
            id INTEGER PRIMARY KEY,
            parent_id INTEGER,
            name TEXT,
            type INTEGER,
            space_id INTEGER
        );
        CREATE TABLE location_container (
            id INTEGER PRIMARY KEY,
            container_id INTEGER,
            location_id INTEGER
        );
        CREATE TABLE container_asset (
            location_container_id INTEGER,
            asset_id INTEGER
        );
        """
    )
    for index, source in enumerate((first, second), 1):
        portable_id = str(source.resolve()).lstrip("/")
        conn.execute(
            """
            INSERT INTO asset VALUES (
                ?, 2, ?, ?, ?, 320000, 44100, 'mp3', 'Artist', 16777215,
                '', '', '', ?, '', '', '2025', '', '8A', '', 128.0, 180,
                180000, ?, ?, 2, 31, 0, 0
            )
            """,
            (
                index,
                portable_id,
                source.name,
                source.stat().st_size,
                source.stem,
                1700000000 + index,
                1700000000 + index,
            ),
        )
    conn.execute(
        "INSERT INTO container VALUES (100, 5, ?, 1, 5)",
        ("hiphop\u4e2d\u6587",),
    )
    conn.execute(
        "INSERT INTO container VALUES (101, 100, ?, 1, 5)",
        ("hiphop(ch 70-100)",),
    )
    conn.execute("INSERT INTO location_container VALUES (500, 101, 2)")
    conn.executemany(
        "INSERT INTO container_asset VALUES (500, ?)",
        [(1,), (2,)],
    )
    conn.commit()
    conn.close()
    return db_path


class SeratoDetectionTests(unittest.TestCase):
    def test_detects_user_installed_serato_app(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-serato-detect-") as temp:
            home = Path(temp)
            app = home / "Applications" / "Serato DJ Pro.app"
            app.mkdir(parents=True)

            detected = config._detect_serato_app_path(
                home,
                include_system=False,
            )

            self.assertEqual(detected, app)

    def test_detects_standard_serato_library_database(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-serato-detect-") as temp:
            home = Path(temp)
            data_dir = (
                home
                / "Library"
                / "Application Support"
                / "Serato"
            )
            database = data_dir / "Library" / "master.sqlite"
            database.parent.mkdir(parents=True)
            database.write_bytes(b"SQLite format 3\x00")

            detected = config._detect_serato_data_dir(home)

            self.assertEqual(detected, data_dir)

    def test_library_detection_uses_existing_empty_library_folder(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-serato-detect-") as temp:
            home = Path(temp)
            data_dir = (
                home
                / "Library"
                / "Application Support"
                / "Serato"
            )
            (data_dir / "Library").mkdir(parents=True)

            detected = config._detect_serato_data_dir(home)

            self.assertEqual(detected, data_dir)


class USBExportTests(unittest.TestCase):
    def test_export_creates_portable_serato_library_and_skips_unchanged(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-usb-test-") as temp:
            root = Path(temp)
            source_dir = root / "source"
            drive = root / "drive"
            drive.mkdir()
            db_path = _create_usb_fixture(root, source_dir)
            progress_file = root / "progress.json"

            first = usb_export.export_library_to_usb(
                drive,
                progress_file=progress_file,
                master_db=db_path,
            )
            self.assertTrue(first["ok"])
            self.assertEqual(first["total_tracks"], 2)
            self.assertEqual(first["crates"], 1)
            self.assertTrue(first["verification"]["ok"])
            self.assertTrue(first["verification"]["database_ok"])
            self.assertTrue(first["verification"]["crates_ok"])
            self.assertEqual(
                (drive / "Tracks/one.mp3").read_bytes(),
                (source_dir / "one.mp3").read_bytes(),
            )

            crate_file = (
                drive
                / "_Serato_/Subcrates/hiphop\u4e2d\u6587%%hiphop(ch 70-100).crate"
            )
            self.assertTrue(crate_file.is_file())
            crate_bytes = crate_file.read_bytes()
            self.assertIn("Tracks/one.mp3".encode("utf-16-be"), crate_bytes)
            self.assertIn("Tracks/two.mp3".encode("utf-16-be"), crate_bytes)
            crate_entries = _decode_entries(crate_bytes)
            self.assertEqual(
                crate_entries[0],
                ("vrsn", "1.0/Serato ScratchLive Crate"),
            )
            self.assertEqual(sum(1 for tag, _ in crate_entries if tag == "otrk"), 2)

            database_v2 = (drive / "_Serato_/database V2").read_bytes()
            self.assertIn(
                "2.0/Serato Scratch LIVE Database".encode("utf-16-be"),
                database_v2,
            )
            self.assertIn("Tracks/one.mp3".encode("utf-16-be"), database_v2)
            db_entries = _decode_entries(database_v2)
            self.assertEqual(
                db_entries[0],
                ("vrsn", "2.0/Serato Scratch LIVE Database"),
            )
            tracks = [value for tag, value in db_entries if tag == "otrk"]
            self.assertEqual(len(tracks), 2)
            self.assertIn(("pfil", "Tracks/one.mp3"), tracks[0])
            self.assertIn(("tbpm", "128.00"), tracks[0])

            second = usb_export.export_library_to_usb(
                drive,
                progress_file=progress_file,
                master_db=db_path,
            )
            self.assertEqual(second["copied_tracks"], 0)
            self.assertEqual(second["skipped_tracks"], 2)


class StorageReportTests(unittest.TestCase):
    def test_report_and_safe_delete_scope(self) -> None:
        names = (
            "NCM_DIR",
            "PROCESSED_DIR",
            "RADIO_DIR",
            "FAILED_DIR",
            "OUTPUT_DIR",
            "SERATO_MASTER_DB",
            "SERATO_ROOT_DB",
            "MANIFEST_FILE",
        )
        original = {name: getattr(config, name) for name in names}
        try:
            with tempfile.TemporaryDirectory(prefix="ncm-storage-test-") as temp:
                root = Path(temp)
                ncm = root / "netease"
                processed = ncm / "\u5df2\u5904\u7406"
                radio = ncm / "\u7535\u53f0\u8282\u76ee"
                failed = ncm / "\u65e0\u6cd5\u8f6c\u6362"
                output = root / "PioneerDJ" / "\u65b0\u6b4c\u5b58\u653e"
                for folder in (ncm, processed, radio, failed, output, root / "state"):
                    folder.mkdir(parents=True, exist_ok=True)

                source_ncm = processed / "a.ncm"
                source_ncm.write_bytes(b"n" * 100)
                source_lrc = radio / "a.lrc"
                source_lrc.write_bytes(b"l" * 20)
                direct_mp3 = ncm / "b.mp3"
                direct_mp3.write_bytes(b"b" * 50)
                failed_file = failed / "failed.ncm"
                failed_file.write_bytes(b"f" * 10)
                serato_song = output / "song.mp3"
                serato_song.write_bytes(b"s" * 300)

                db_path = root / "master.sqlite"
                conn = sqlite3.connect(db_path)
                conn.executescript(
                    """
                    CREATE TABLE asset (
                        location_id INTEGER,
                        portable_id TEXT,
                        is_missing INTEGER
                    );
                    """
                )
                conn.execute(
                    "INSERT INTO asset VALUES (2, ?, 0)",
                    (str(serato_song.resolve()).lstrip("/"),),
                )
                conn.commit()
                conn.close()

                config.NCM_DIR = ncm
                config.PROCESSED_DIR = processed
                config.RADIO_DIR = radio
                config.FAILED_DIR = failed
                config.OUTPUT_DIR = output
                config.SERATO_MASTER_DB = db_path
                config.SERATO_ROOT_DB = root / "root.sqlite"
                config.MANIFEST_FILE = root / "state/processed.json"

                report = storage_report.build_report()
                self.assertEqual(report["serato"]["total_tracks"], 1)
                self.assertEqual(report["serato"]["total_bytes"], 300)
                self.assertEqual(report["netease"]["source_count"], 3)
                self.assertEqual(report["netease"]["source_bytes"], 170)

                deleted = storage_report.delete_netease_sources()
                self.assertEqual(deleted["deleted_count"], 3)
                self.assertEqual(deleted["freed_bytes"], 170)
                self.assertFalse(source_ncm.exists())
                self.assertFalse(source_lrc.exists())
                self.assertFalse(direct_mp3.exists())
                self.assertTrue(failed_file.exists())
                self.assertTrue(serato_song.exists())
        finally:
            for name, value in original.items():
                setattr(config, name, value)


class ArtistCrateTests(unittest.TestCase):
    def test_create_artist_crate_is_idempotent_and_backs_up(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-artist-crate-") as temp:
            root = Path(temp).resolve()
            master = root / "master.sqlite"
            root_db = root / "root.sqlite"
            files = {}
            for name in ("one.mp3", "two.mp3", "other.mp3"):
                path = root / name
                path.write_bytes(b"ID3" + b"a" * 32)
                files[name] = path

            master_conn = sqlite3.connect(master)
            master_conn.executescript(
                """
                CREATE TABLE asset (
                    id INTEGER PRIMARY KEY,
                    location_id INTEGER,
                    portable_id TEXT,
                    name TEXT,
                    artist TEXT,
                    bpm REAL,
                    is_missing INTEGER
                );
                CREATE TABLE container (
                    id INTEGER PRIMARY KEY,
                    parent_id INTEGER,
                    name TEXT,
                    type INTEGER,
                    list_order INTEGER,
                    space_id INTEGER,
                    time_added INTEGER,
                    expanded INTEGER,
                    portable_id TEXT
                );
                CREATE TABLE location_container (
                    id INTEGER PRIMARY KEY,
                    container_id INTEGER,
                    location_id INTEGER,
                    external_container_id INTEGER
                );
                CREATE TABLE container_asset (
                    id INTEGER PRIMARY KEY,
                    asset_id INTEGER,
                    location_container_id INTEGER,
                    space_asset_id INTEGER,
                    external_container_asset_id INTEGER,
                    list_order INTEGER,
                    time_added INTEGER
                );
                CREATE TABLE space_asset (
                    id INTEGER PRIMARY KEY,
                    asset_id INTEGER,
                    space_id INTEGER
                );
                CREATE TABLE location (
                    id INTEGER PRIMARY KEY,
                    revision INTEGER
                );
                CREATE TABLE serato (
                    database_name TEXT,
                    time_created INTEGER,
                    time_last_connected INTEGER,
                    last_host_id INTEGER
                );
                """
            )
            master_conn.execute("INSERT INTO location VALUES (2, 0)")
            master_conn.execute(
                """
                INSERT INTO container
                VALUES (5, 0, '', 0, 0, 5, 0, 0, '')
                """
            )
            for index, (name, title, artist) in enumerate(
                (
                    ("one.mp3", "One", "Kanye West"),
                    ("two.mp3", "Two", "Ye, Kanye West"),
                    ("other.mp3", "Other", "Drake"),
                ),
                1,
            ):
                master_conn.execute(
                    """
                    INSERT INTO asset VALUES (?, 2, ?, ?, ?, 120.0, 0)
                    """,
                    (
                        index,
                        str(files[name]).lstrip("/"),
                        title,
                        artist,
                    ),
                )
            master_conn.commit()
            master_conn.close()

            root_conn = sqlite3.connect(root_db)
            root_conn.executescript(
                """
                CREATE TABLE asset (
                    id INTEGER PRIMARY KEY,
                    revision INTEGER,
                    portable_id TEXT
                );
                CREATE TABLE container (
                    id INTEGER PRIMARY KEY,
                    revision INTEGER,
                    parent_id INTEGER,
                    name TEXT,
                    type INTEGER,
                    list_order INTEGER,
                    space_id INTEGER,
                    time_added INTEGER,
                    expanded INTEGER,
                    portable_id TEXT
                );
                CREATE TABLE container_asset (
                    id INTEGER PRIMARY KEY,
                    revision INTEGER,
                    container_id INTEGER,
                    space_asset_id INTEGER,
                    list_order INTEGER,
                    time_added INTEGER
                );
                CREATE TABLE space_asset (
                    id INTEGER PRIMARY KEY,
                    asset_id INTEGER,
                    space_id INTEGER
                );
                CREATE TABLE serato (
                    database_name TEXT,
                    time_created INTEGER,
                    time_last_connected INTEGER,
                    last_master_uuid TEXT,
                    revision INTEGER
                );
                """
            )
            root_conn.execute(
                "INSERT INTO serato VALUES ('s', 0, 0, '', 0)"
            )
            root_conn.execute(
                """
                INSERT INTO container
                VALUES (3, 0, 0, '', 0, 0, 2, 0, 0, '')
                """
            )
            for index, name in enumerate(
                ("one.mp3", "two.mp3", "other.mp3"),
                1,
            ):
                root_conn.execute(
                    "INSERT INTO asset VALUES (?, 0, ?)",
                    (index, str(files[name]).lstrip("/")),
                )
            root_conn.commit()
            root_conn.close()

            with patch.multiple(
                config,
                SERATO_MASTER_DB=master,
                SERATO_ROOT_DB=root_db,
                BACKUP_DIR=root / "backups",
                STATE_DIR=root / "state",
            ), patch.object(
                serato_sync,
                "SERATO_WRITE_LOCK_FILE",
                root / "state" / "write.lock",
            ), patch.object(
                serato_sync,
                "is_serato_running",
                return_value=False,
            ):
                first = serato_sync.create_artist_crate(
                    ["Kanye West"],
                    "Kanye West",
                    apply=True,
                )
                second = serato_sync.create_artist_crate(
                    ["Kanye West"],
                    "Kanye West",
                    apply=True,
                )

            self.assertTrue(first["ok"])
            self.assertEqual(first["matched"], 2)
            self.assertEqual(first["added"], 2)
            self.assertEqual(len(first["backups"]), 2)
            self.assertTrue(second["ok"])
            self.assertEqual(second["added"], 0)
            self.assertEqual(second["existing"], 2)

            master_conn = sqlite3.connect(master)
            root_conn = sqlite3.connect(root_db)
            try:
                crate = master_conn.execute(
                    "SELECT id FROM container WHERE name = ?",
                    ("Kanye West",),
                ).fetchone()
                self.assertIsNotNone(crate)
                master_links = master_conn.execute(
                    "SELECT COUNT(*) FROM container_asset"
                ).fetchone()[0]
                root_links = root_conn.execute(
                    "SELECT COUNT(*) FROM container_asset"
                ).fetchone()[0]
                self.assertEqual(master_links, 2)
                self.assertEqual(root_links, 2)
                self.assertGreater(
                    master_conn.execute(
                        "SELECT revision FROM location WHERE id = 2"
                    ).fetchone()[0],
                    0,
                )
            finally:
                root_conn.close()
                master_conn.close()


class ArtworkWorkflowTests(unittest.TestCase):
    @staticmethod
    def _create_netease_db(path: Path, rows: list[tuple]) -> None:
        conn = sqlite3.connect(path)
        conn.execute(
            """
            CREATE TABLE offlineTrack (
                trackName TEXT,
                artistName TEXT,
                albumName TEXT,
                newRelativePath TEXT,
                completeTime REAL,
                jsonStr TEXT
            )
            """
        )
        for row in rows:
            track_name, artist, album, rel_path, complete, payload = row
            conn.execute(
                "INSERT INTO offlineTrack VALUES (?, ?, ?, ?, ?, ?)",
                (
                    track_name,
                    artist,
                    album,
                    rel_path,
                    complete,
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
        conn.commit()
        conn.close()

    @staticmethod
    def _write_analyzed_mp3(path: Path) -> None:
        frames = b"".join(
            (
                id3._frame(b"TBPM", b"\x00130"),
                id3._frame(b"TKEY", b"\x008A"),
                id3._frame(b"GEOB", b"serato-beatgrid-data"),
            )
        )
        tag_body = frames + b"\x00" * 128
        path.write_bytes(
            b"ID3\x03\x00\x00"
            + id3._synchsafe(len(tag_body))
            + tag_body
            + b"\xff\xfb\x90\x00"
            + b"a" * 2048
        )

    def test_bandit_style_ncm_cover_is_restored_without_losing_serato_tags(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-artwork-bandit-") as temp:
            root = Path(temp).resolve()
            meta = root / "meta"
            output = root / "output"
            meta.mkdir()
            output.mkdir()
            cover = meta / "track-2602186856.jpg"
            cover_bytes = b"\xff\xd8\xff\xe0" + b"x" * 4096 + b"\xff\xd9"
            cover.write_bytes(cover_bytes)
            db_path = root / "netease.sqlite3"
            self._create_netease_db(
                db_path,
                [
                    (
                        "BANDIT",
                        "Don Toliver",
                        "HARDSTONE PSYCHO",
                        "/\u5df2\u5904\u7406/Don Toliver - BANDIT.ncm",
                        1797273018998.64,
                        {
                            "id": "track-2602186856",
                            "trackId": "2602186856",
                            "detail": {
                                "id": "2602186856",
                                "name": "BANDIT",
                                "album": {
                                    "name": "HARDSTONE PSYCHO",
                                    "picUrl": "https://p3.music.126.net/x/109951169722867453.jpg",
                                },
                            },
                        },
                    )
                ],
            )
            mp3 = output / "Don Toliver - BANDIT.mp3"
            self._write_analyzed_mp3(mp3)

            with patch.object(artwork, "NETEASE_TRACK_DBS", (db_path,)), \
                    patch.object(config, "META_DIR", meta), \
                    patch.object(
                        artwork,
                        "NETEASE_CACHE_DB",
                        root / "missing-cache.db",
                    ):
                track = artwork.find_netease_track(mp3)
                self.assertIsNotNone(track)
                assert track is not None
                self.assertEqual(track.title, "BANDIT")
                self.assertEqual(track.album, "HARDSTONE PSYCHO")
                self.assertEqual(track.track_id, "2602186856")

                self.assertTrue(artwork.ensure_cover(mp3, allow_network=False))
                self.assertTrue(id3.has_apic(mp3))
                _version, frames, _audio = id3._frames_from_tag(mp3.read_bytes())
                frame_ids = [frame[:4] for frame in frames]
                self.assertIn(b"APIC", frame_ids)
                self.assertIn(b"TBPM", frame_ids)
                self.assertIn(b"TKEY", frame_ids)
                self.assertIn(b"GEOB", frame_ids)
                apic = next(frame for frame in frames if frame[:4] == b"APIC")
                self.assertIn(cover_bytes, apic)

    def test_voice_mp3_cover_uses_cover_url_and_local_meta_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-artwork-voice-") as temp:
            root = Path(temp).resolve()
            meta = root / "meta"
            output = root / "output"
            meta.mkdir()
            output.mkdir()
            cover = meta / "voice-2520440478.jpg"
            cover_bytes = b"\xff\xd8\xff\xe0" + b"y" * 4096 + b"\xff\xd9"
            cover.write_bytes(cover_bytes)
            db_path = root / "netease.sqlite3"
            self._create_netease_db(
                db_path,
                [
                    (
                        "Kenrobb demo \u6211\u4f1a\u4e00\u4e2a\u4eba\u79bb\u5f00\u6d3b\u8be5\u602a\u6211\u6ca1\u4eba\u7231",
                        "DROWSYCRASH",
                        "kenrobb uzzy diji",
                        "/\u5df2\u5904\u7406/Kenrobb demo \u6211\u4f1a\u4e00\u4e2a\u4eba\u79bb\u5f00\u6d3b\u8be5\u602a\u6211\u6ca1\u4eba\u7231 - DROWSYCRASH.mp3",
                        1789209861613.42,
                        {
                            "id": "voice-2520440478",
                            "trackId": "2520440478",
                            "detail": {
                                "id": "2520440478",
                                "name": "Kenrobb demo",
                                "coverUrl": "http://p4.music.126.net/x/109951169348945788.jpg",
                            },
                        },
                    )
                ],
            )
            mp3 = (
                output
                / "Kenrobb demo \u6211\u4f1a\u4e00\u4e2a\u4eba\u79bb\u5f00\u6d3b\u8be5\u602a\u6211\u6ca1\u4eba\u7231 - DROWSYCRASH.mp3"
            )
            mp3.write_bytes(b"\xff\xfb\x90\x00" + b"b" * 2048)

            with patch.object(artwork, "NETEASE_TRACK_DBS", (db_path,)), \
                    patch.object(config, "META_DIR", meta), \
                    patch.object(
                        artwork,
                        "NETEASE_CACHE_DB",
                        root / "missing-cache.db",
                    ):
                track = artwork.find_netease_track(mp3)
                self.assertIsNotNone(track)
                assert track is not None
                self.assertEqual(track.track_id, "2520440478")
                self.assertIn("p4.music.126.net", track.pic_url)
                self.assertTrue(
                    artwork.ensure_cover(mp3, allow_network=False)
                )
                self.assertTrue(id3.has_apic(mp3))

    def test_ncm_conversion_uses_album_pic_when_local_cover_is_not_ready(self) -> None:
        metadata = {
            "musicId": "2602186856",
            "albumPic": "https://p3.music.126.net/x/109951169722867453.jpg",
        }
        fallback = MagicMock(return_value=(b"\xff\xd8\xff\xe0jpg", "image/jpeg"))
        with patch.object(
            ncm_decoder,
            "resolve_cover",
            return_value=None,
        ), patch.object(
            artwork,
            "find_cover_for_metadata",
            fallback,
        ):
            cover_path, cover_image = watcher._resolve_ncm_cover(metadata)
            self.assertIsNone(cover_path)
            self.assertEqual(cover_image, (b"\xff\xd8\xff\xe0jpg", "image/jpeg"))
            fallback.assert_called_once_with(metadata, allow_network=True)

        with tempfile.TemporaryDirectory(prefix="ncm-local-cover-") as temp:
            local_cover = Path(temp) / "local-cover.jpg"
            local_cover.write_bytes(
                b"\xff\xd8\xff\xe0" + b"x" * 2048 + b"\xff\xd9"
            )
            fallback = MagicMock()
            with patch.object(
                ncm_decoder,
                "resolve_cover",
                return_value=local_cover,
            ), patch.object(
                artwork,
                "find_cover_for_metadata",
                fallback,
            ):
                cover_path, cover_image = watcher._resolve_ncm_cover(metadata)
                self.assertEqual(cover_path, local_cover)
                self.assertIsNone(cover_image)
                fallback.assert_not_called()

    def test_write_tagged_mp3_accepts_cover_image_bytes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-artwork-write-") as temp:
            root = Path(temp)
            raw = root / "raw.mp3"
            final = root / "final.mp3"
            raw.write_bytes(b"\xff\xfb\x90\x00" + b"a" * 2048)
            cover_bytes = b"\xff\xd8\xff\xe0" + b"z" * 4096 + b"\xff\xd9"
            id3.write_tagged_mp3(
                raw,
                final,
                {
                    "musicName": "BANDIT",
                    "artist": [["Don Toliver", "14253161"]],
                    "album": "HARDSTONE PSYCHO",
                },
                None,
                (cover_bytes, "image/jpeg"),
            )
            self.assertTrue(id3.has_apic(final))
            _version, frames, _audio = id3._frames_from_tag(final.read_bytes())
            apic = next(frame for frame in frames if frame[:4] == b"APIC")
            self.assertIn(cover_bytes, apic)

    def test_startup_cover_repair_only_rewrites_missing_art(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-artwork-repair-") as temp:
            root = Path(temp)
            output = root / "output"
            work = root / "work"
            output.mkdir()
            work.mkdir()
            missing = output / "missing.mp3"
            covered = output / "covered.mp3"
            raw = work / "raw.mp3"
            missing.write_bytes(b"\xff\xfb\x90\x00" + b"a" * 1024)
            raw.write_bytes(b"\xff\xfb\x90\x00" + b"b" * 1024)
            id3.write_tagged_mp3(
                raw,
                covered,
                {"musicName": "Covered"},
                None,
                (b"\xff\xd8\xff\xe0" + b"c" * 4096, "image/jpeg"),
            )
            ensure = MagicMock(return_value=True)
            with patch.object(config, "OUTPUT_DIR", output), patch.object(
                artwork,
                "ensure_cover",
                ensure,
            ):
                repaired = watcher._repair_missing_output_covers(
                    allow_network=False
                )
            self.assertEqual(repaired, 1)
            ensure.assert_called_once_with(missing, allow_network=False)


class RecommendationTests(unittest.TestCase):
    def setUp(self) -> None:
        live_patch = patch.object(
            config,
            "LIVE_DECK_BPM_FILE",
            Path("/nonexistent/crateflow-live-deck-bpm.json"),
        )
        live_patch.start()
        self.addCleanup(live_patch.stop)

    @staticmethod
    def _write_serato_cues(path: Path, positions_s: list[float]) -> None:
        entries = bytearray(b"\x01\x01")
        for index, position_s in enumerate(positions_s):
            cue = (
                struct.pack(
                    ">cBIc3s2s",
                    b"\x00",
                    index,
                    int(round(position_s * 1000)),
                    b"\x00",
                    b"\xcc\x88\x00",
                    b"\x00\x00",
                )
                + b"\x00"
            )
            entries.extend(b"CUE\x00")
            entries.extend(struct.pack(">I", len(cue)))
            entries.extend(cue)
        entries.extend(b"\x00")
        encoded = base64.b64encode(bytes(entries))
        raw_markers = b"\x01\x01" + encoded + b"\x00"
        frame = id3._geob_frame("Serato Markers2", raw_markers)
        tag_body = frame + b"\x00" * 32
        path.write_bytes(
            b"ID3\x03\x00\x00"
            + id3._synchsafe(len(tag_body))
            + tag_body
            + b"\xff\xfb\x90\x00"
        )

    def test_connect_readonly_reads_uncheckpointed_wal_updates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-live-wal-") as temp:
            db_path = Path(temp).resolve() / "master.sqlite"
            writer = sqlite3.connect(db_path)
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("CREATE TABLE deck (title TEXT)")
            writer.execute("INSERT INTO deck VALUES ('D1')")
            writer.commit()

            original_connect = sqlite3.connect

            def fail_readonly_uri(database, *args, **kwargs):
                if kwargs.get("uri") and "mode=ro" in str(database):
                    raise sqlite3.OperationalError("simulated ro lock")
                return original_connect(database, *args, **kwargs)

            with patch.object(
                recommendations.sqlite3,
                "connect",
                side_effect=fail_readonly_uri,
            ):
                reader = recommendations._connect_readonly(db_path)
            try:
                self.assertEqual(
                    reader.execute("SELECT title FROM deck").fetchone()[0],
                    "D1",
                )
                writer.execute("UPDATE deck SET title = 'D2'")
                writer.commit()
                self.assertEqual(
                    reader.execute("SELECT title FROM deck").fetchone()[0],
                    "D2",
                )
                self.assertEqual(
                    reader.execute("PRAGMA query_only").fetchone()[0],
                    1,
                )
            finally:
                reader.close()
                writer.close()

    def test_refresh_request_token_reads_new_request(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-refresh-") as temp:
            path = Path(temp).resolve() / "refresh.json"
            self.assertEqual(
                recommendations._refresh_request_token(path),
                0.0,
            )
            path.write_text(
                json.dumps({"requested_at": 1234.5}),
                encoding="utf-8",
            )
            self.assertEqual(
                recommendations._refresh_request_token(path),
                1234.5,
            )

    def test_camelot_and_standard_key_normalization(self) -> None:
        cases = {
            "9A": (9, "A"),
            "8b": (8, "B"),
            "Abm": (1, "A"),
            "Ebm": (2, "A"),
            "Am": (8, "A"),
            "C": (8, "B"),
            "F#m": (11, "A"),
            "1m": (1, "A"),
            "8d": (8, "B"),
        }
        for text, expected in cases.items():
            key = recommendations.parse_camelot_key(text)
            self.assertIsNotNone(key, text)
            assert key is not None
            self.assertEqual((key.number, key.letter), expected, text)

    def test_key_and_half_double_bpm_compatibility(self) -> None:
        current = recommendations.CamelotKey(8, "A")
        self.assertEqual(
            recommendations.key_compatibility(
                current,
                recommendations.CamelotKey(8, "A"),
            )[:2],
            (1.0, "同调"),
        )
        self.assertEqual(
            recommendations.key_compatibility(
                current,
                recommendations.CamelotKey(9, "A"),
            )[:2],
            (0.90, "升 1"),
        )
        self.assertEqual(
            recommendations.key_compatibility(
                current,
                recommendations.CamelotKey(8, "B"),
            )[:2],
            (0.86, "关系调"),
        )
        score, label, effective, diff, allowed = (
            recommendations.bpm_compatibility(
                130.0,
                65.0,
            )
        )
        self.assertTrue(allowed)
        self.assertEqual(label, "倍速")
        self.assertAlmostEqual(effective, 130.0)
        self.assertLess(diff, 0.01)
        self.assertGreater(score, 0.99)

        score, label, effective, diff, allowed = (
            recommendations.bpm_compatibility(
                90.0,
                176.0,
            )
        )
        self.assertTrue(allowed)
        self.assertEqual(label, "半速")
        self.assertAlmostEqual(effective, 88.0)
        self.assertAlmostEqual(diff, 4.0)
        self.assertGreater(score, 0.10)

        score, _label, _effective, diff, allowed = (
            recommendations.bpm_compatibility(
                90.0,
                174.0,
            )
        )
        self.assertFalse(allowed)
        self.assertEqual(score, 0.0)
        self.assertAlmostEqual(diff, 6.0)

        _score, _label, _effective, _diff, allowed = (
            recommendations.bpm_compatibility(
                90.0,
                96.0,
            )
        )
        self.assertFalse(allowed)

    def test_ramp_bpm_match_builds_ten_bpm_window(self) -> None:
        self.assertIsNone(
            recommendations.ramp_bpm_match(120.0, 120.0)
        )
        self.assertIsNone(
            recommendations.ramp_bpm_match(120.0, 132.0)
        )
        direct = recommendations.ramp_bpm_match(120.0, 128.0)
        self.assertIsNotNone(direct)
        assert direct is not None
        _step_score, label, effective, delta, factor = direct
        self.assertEqual(label, "直混")
        self.assertAlmostEqual(effective, 128.0)
        self.assertAlmostEqual(delta, 8.0)
        self.assertAlmostEqual(factor, 1.0)

        half_time = recommendations.ramp_bpm_match(120.0, 250.0)
        self.assertIsNotNone(half_time)
        assert half_time is not None
        self.assertEqual(half_time[1], "半速")
        self.assertAlmostEqual(half_time[2], 125.0)
        self.assertAlmostEqual(half_time[3], 5.0)

    def test_same_key_does_not_bypass_five_bpm_limit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-bpm-limit-") as temp:
            root = Path(temp)
            current = root / "current.mp3"
            current.write_bytes(b"mp3")
            names = ("ok-176", "bad-174", "ok-94", "bad-96")
            files = {}
            for name in names:
                path = root / f"{name}.mp3"
                path.write_bytes(b"mp3")
                files[name] = path

            class FakeEnergyCache:
                version = 1

                def get_or_proxy(self, _file_path, _bpm):
                    return 0.50, "audio"

            current_track = {
                "portable_id": "current",
                "file_path": str(current),
                "title": "Current",
                "artist": "Artist",
                "bpm": 90.0,
                "key": "8A",
                "genre": "rap",
                "play_count": 0,
            }
            candidates = [
                ("ok-176", 176.0),
                ("bad-174", 174.0),
                ("ok-94", 94.0),
                ("bad-96", 96.0),
            ]
            library = [
                {
                    "portable_id": name,
                    "file_path": str(files[name]),
                    "title": name,
                    "artist": "Artist",
                    "bpm": bpm,
                    "key": "8A",
                    "genre": "rap",
                    "play_count": 0,
                }
                for name, bpm in candidates
            ]
            recommendations._SCORE_CACHE.clear()
            results, _warm = recommendations._score_candidates(
                current_track,
                library,
                set(),
                tuple(),
                0,
                FakeEnergyCache(),
                0.50,
                1,
                limit=10,
            )
            titles = {item["title"] for item in results}
            self.assertEqual(titles, {"ok-176", "ok-94"})
            self.assertTrue(
                all(item["bpm_diff_bpm"] <= 5.0 for item in results)
            )

    def test_current_set_excludes_played_identity_and_song_key(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-set-exclude-") as temp:
            root = Path(temp)
            current = root / "current.mp3"
            played = root / "played.mp3"
            duplicate = root / "duplicate.mp3"
            allowed = root / "allowed.mp3"
            for path in (current, played, duplicate, allowed):
                path.write_bytes(b"mp3")

            class FakeEnergyCache:
                version = 1

                def get_or_proxy(self, _file_path, _bpm):
                    return 0.60, "audio"

            current_track = {
                "portable_id": "current",
                "file_path": str(current),
                "title": "Current",
                "artist": "Artist",
                "bpm": 120.0,
                "key": "8A",
                "genre": "rap",
                "play_count": 0,
                "length_ms": 180000,
            }
            library = [
                {
                    "portable_id": "played",
                    "file_path": str(played),
                    "title": "Played",
                    "artist": "Artist",
                    "bpm": 124.0,
                    "key": "8A",
                    "genre": "rap",
                    "play_count": 0,
                    "length_ms": 180000,
                },
                {
                    "portable_id": "duplicate",
                    "file_path": str(duplicate),
                    "title": "Duplicate Song",
                    "artist": "Artist",
                    "bpm": 124.0,
                    "key": "8A",
                    "genre": "rap",
                    "play_count": 0,
                    "length_ms": 180000,
                },
                {
                    "portable_id": "allowed",
                    "file_path": str(allowed),
                    "title": "Allowed",
                    "artist": "Artist",
                    "bpm": 125.0,
                    "key": "8A",
                    "genre": "rap",
                    "play_count": 0,
                    "length_ms": 180000,
                },
            ]
            excluded_song_key = recommendations._normalized_song_key(
                library[1]
            )
            recommendations._SCORE_CACHE.clear()
            results, _warm = recommendations._score_candidates(
                current_track,
                library,
                set(),
                tuple(),
                0,
                FakeEnergyCache(),
                0.60,
                1,
                limit=10,
                excluded_identities={"played"},
                excluded_song_keys={excluded_song_key},
            )
            self.assertEqual(
                [item["title"] for item in results],
                ["Allowed"],
            )

            recommendations._RAMP_CACHE.clear()
            ramp, _warm = recommendations._score_ramp_candidates(
                current_track,
                library,
                set(),
                tuple(),
                0,
                FakeEnergyCache(),
                0.60,
                1,
                limit=5,
                excluded_identities={"played"},
                excluded_song_keys={excluded_song_key},
            )
            self.assertEqual(
                [item["title"] for item in ramp],
                ["Allowed"],
            )

    def test_build_snapshot_reads_decks_and_ranks_next_tracks(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-recommend-") as temp:
            root = Path(temp).resolve()
            master = root / "master.sqlite"
            conn = sqlite3.connect(master)
            conn.executescript(
                """
                CREATE TABLE connection (
                    location_id INTEGER PRIMARY KEY,
                    database_uri TEXT
                );
                CREATE TABLE asset (
                    portable_id TEXT,
                    location_id INTEGER,
                    file_name TEXT,
                    artist TEXT,
                    name TEXT,
                    album TEXT,
                    genre TEXT,
                    bpm REAL,
                    key TEXT,
                    length_ms INTEGER,
                    dj_play_count INTEGER,
                    time_added INTEGER,
                    is_missing INTEGER
                );
                CREATE TABLE history_session (
                    id INTEGER PRIMARY KEY,
                    start_time INTEGER
                );
                CREATE TABLE history_entry (
                    id INTEGER PRIMARY KEY,
                    session_id INTEGER,
                    deck INTEGER,
                    name TEXT,
                    artist TEXT,
                    bpm REAL,
                    key TEXT,
                    file_name TEXT,
                    portable_id TEXT,
                    location_id INTEGER,
                    start_time INTEGER,
                    end_time INTEGER,
                    played INTEGER
                );
                """
            )
            conn.execute(
                "INSERT INTO connection VALUES (2, ?)",
                (str(root / "root.sqlite"),),
            )
            files = {}
            for name in (
                "current.mp3",
                "same-key.mp3",
                "favorite.mp3",
                "up-one.mp3",
                "half-time.mp3",
                "bad-key.mp3",
                "played.mp3",
            ):
                path = root / name
                path.write_bytes(b"mp3")
                files[name] = path

            def portable(name: str) -> str:
                return str(files[name]).lstrip("/")

            rows = [
                (portable("current.mp3"), "current", "Artist", "Current", "Album", "rap", 130.0, "8A", 12),
                (portable("same-key.mp3"), "same-key", "Artist B", "Same Key", "Album", "rap", 130.5, "8A", 0),
                (portable("favorite.mp3"), "favorite", "Artist B", "Favorite", "Album", "rap", 130.5, "8A", 100),
                (portable("up-one.mp3"), "up-one", "Artist C", "Up One", "Album", "rap", 130.0, "9A", 0),
                (portable("half-time.mp3"), "half-time", "Artist D", "Half Time", "Album", "rap", 65.0, "8A", 0),
                (portable("bad-key.mp3"), "bad-key", "Artist E", "Bad Key", "Album", "classical", 90.0, "3B", 0),
                (portable("played.mp3"), "played", "Artist F", "Played", "Album", "rap", 130.0, "8A", 0),
            ]
            conn.executemany(
                """
                INSERT INTO asset VALUES
                (?, 2, ?, ?, ?, ?, ?, ?, ?, 180000, ?, 1700000000, 0)
                """,
                rows,
            )
            conn.execute("INSERT INTO history_session VALUES (1, 1700000000)")
            conn.execute(
                """
                INSERT INTO history_entry
                (session_id, deck, name, artist, bpm, key, file_name,
                 portable_id, location_id, start_time, end_time, played)
                VALUES
                (1, 2, 'Current', 'Artist', 130.5, '8A', 'current.mp3',
                 ?, 2, 1700000120, -1, 1)
                """,
                (portable("current.mp3"),),
            )
            conn.execute(
                """
                INSERT INTO history_entry
                (session_id, deck, name, artist, bpm, key, file_name,
                 portable_id, location_id, start_time, end_time, played)
                VALUES
                (1, 1, 'Played', 'Artist F', 130.0, '8A', 'played.mp3',
                 ?, 2, 1700000060, 1700000100, 1)
                """,
                (portable("played.mp3"),),
            )
            conn.commit()
            conn.close()

            recommendations._SCORE_CACHE.clear()
            cache = recommendations.LibraryCache(master)
            energy_cache = energy.EnergyCache(root / "energy_cache.json")
            snapshot = recommendations.build_snapshot(
                master_db=master,
                cache=cache,
                serato_running=False,
                energy_cache=energy_cache,
            )
            snapshot_again = recommendations.build_snapshot(
                master_db=master,
                cache=cache,
                serato_running=False,
                energy_cache=energy_cache,
            )
            self.assertEqual(
                snapshot["decks"][0]["recommendations"],
                snapshot_again["decks"][0]["recommendations"],
            )
            self.assertEqual(len(recommendations._SCORE_CACHE), 2)
            self.assertIsNone(snapshot["error"])
            self.assertEqual(snapshot["active_deck"], 2)
            deck = next(item for item in snapshot["decks"] if item["deck"] == 2)
            self.assertEqual(deck["track"]["title"], "Current")
            self.assertEqual(deck["track"]["bpm"], 130.0)
            self.assertEqual(deck["track"]["camelot"], "8A")
            self.assertEqual(deck["track"]["play_count"], 12)
            self.assertIn("ramp_recommendations", deck)
            self.assertEqual(deck["ramp_bpm_min"], 130.0)
            self.assertEqual(deck["ramp_bpm_max"], 140.0)
            titles = [item["title"] for item in deck["recommendations"]]
            self.assertIn("Same Key", titles)
            self.assertIn("Favorite", titles)
            self.assertIn("Up One", titles)
            self.assertNotIn("Current", titles)
            self.assertNotIn("Bad Key", titles)
            played_item = next(
                item for item in deck["recommendations"] if item["title"] == "Played"
            )
            self.assertTrue(played_item["already_played"])
            favorite_item = next(
                item for item in deck["recommendations"] if item["title"] == "Favorite"
            )
            same_key_item = next(
                item for item in deck["recommendations"] if item["title"] == "Same Key"
            )
            self.assertEqual(favorite_item["play_count"], 100)
            self.assertGreater(favorite_item["score"], same_key_item["score"])
            self.assertLess(titles.index("Favorite"), titles.index("Same Key"))
            top = deck["recommendations"][0]
            self.assertEqual(top["key_label"], "同调")

            ramp_only = recommendations.build_snapshot(
                master_db=master,
                cache=cache,
                serato_running=False,
                energy_cache=energy_cache,
                recommendation_mode="ramp",
            )
            ramp_deck = next(
                item for item in ramp_only["decks"] if item["deck"] == 2
            )
            self.assertEqual(ramp_only["recommendation_mode"], "ramp")
            self.assertEqual(ramp_deck["recommendations"], [])
            self.assertTrue(ramp_deck["ramp_recommendations"])

            same_only = recommendations.build_snapshot(
                master_db=master,
                cache=cache,
                serato_running=False,
                energy_cache=energy_cache,
                recommendation_mode="same",
            )
            same_deck = next(
                item for item in same_only["decks"] if item["deck"] == 2
            )
            self.assertEqual(same_only["recommendation_mode"], "same")
            self.assertEqual(same_deck["ramp_recommendations"], [])
            self.assertTrue(same_deck["recommendations"])

            with sqlite3.connect(master) as conn:
                conn.execute(
                    "ALTER TABLE history_session ADD COLUMN end_time INTEGER"
                )
                conn.execute(
                    "UPDATE history_session SET end_time = 1700000200"
                )
            closed_snapshot = recommendations.build_snapshot(
                master_db=master,
                cache=cache,
                serato_running=True,
                energy_cache=energy_cache,
            )
            self.assertEqual(closed_snapshot["decks"], [])
            self.assertIsNone(closed_snapshot["active_deck"])
            self.assertEqual(closed_snapshot["session_id"], 1)

    def test_snapshot_sees_live_wal_deck_change_without_refresh(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-live-deck-") as temp:
            root = Path(temp).resolve()
            master = root / "master.sqlite"
            first = root / "first.mp3"
            second = root / "second.mp3"
            first.write_bytes(b"mp3")
            second.write_bytes(b"mp3")
            conn = sqlite3.connect(master)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA wal_autocheckpoint=0")
            conn.executescript(
                """
                CREATE TABLE connection (
                    location_id INTEGER PRIMARY KEY,
                    database_uri TEXT
                );
                CREATE TABLE asset (
                    portable_id TEXT,
                    location_id INTEGER,
                    file_name TEXT,
                    artist TEXT,
                    name TEXT,
                    album TEXT,
                    genre TEXT,
                    bpm REAL,
                    key TEXT,
                    length_ms INTEGER,
                    dj_play_count INTEGER,
                    time_added INTEGER,
                    is_missing INTEGER
                );
                CREATE TABLE history_session (
                    id INTEGER PRIMARY KEY,
                    start_time INTEGER
                );
                CREATE TABLE history_entry (
                    id INTEGER PRIMARY KEY,
                    session_id INTEGER,
                    deck INTEGER,
                    name TEXT,
                    artist TEXT,
                    bpm REAL,
                    key TEXT,
                    file_name TEXT,
                    portable_id TEXT,
                    location_id INTEGER,
                    start_time INTEGER,
                    end_time INTEGER,
                    played INTEGER
                );
                """
            )
            conn.execute(
                "INSERT INTO connection VALUES (2, ?)",
                (str(root / "root.sqlite"),),
            )
            for file_path, title, bpm in (
                (first, "First", 120.0),
                (second, "Second", 128.0),
            ):
                conn.execute(
                    """
                    INSERT INTO asset VALUES
                    (?, 2, ?, 'Artist', ?, 'Album', 'rap', ?, '8A',
                     180000, 0, 1700000000, 0)
                    """,
                    (
                        str(file_path).lstrip("/"),
                        file_path.name,
                        title,
                        bpm,
                    ),
                )
            conn.execute("INSERT INTO history_session VALUES (1, 1700000000)")
            conn.execute(
                """
                INSERT INTO history_entry
                (session_id, deck, name, artist, bpm, key, file_name,
                 portable_id, location_id, start_time, end_time, played)
                VALUES
                (1, 1, 'First', 'Artist', 120.0, '8A', 'first.mp3',
                 ?, 2, 1700000001, -1, 0)
                """,
                (str(first).lstrip("/"),),
            )
            conn.commit()
            cache = recommendations.LibraryCache(master)
            energy_cache = energy.EnergyCache(root / "energy_cache.json")
            initial = recommendations.build_snapshot(
                master_db=master,
                cache=cache,
                serato_running=True,
                energy_cache=energy_cache,
            )
            self.assertEqual(
                initial["decks"][0]["track"]["title"],
                "First",
            )
            cached_tracks = cache.tracks

            conn.execute(
                """
                INSERT INTO history_entry
                (session_id, deck, name, artist, bpm, key, file_name,
                 portable_id, location_id, start_time, end_time, played)
                VALUES
                (1, 1, 'Second', 'Artist', 127.5, '8A', 'second.mp3',
                 ?, 2, 1700000010, -1, 0)
                """,
                (str(second).lstrip("/"),),
            )
            conn.commit()
            updated = recommendations.build_snapshot(
                master_db=master,
                cache=cache,
                serato_running=True,
                energy_cache=energy_cache,
            )
            self.assertEqual(
                updated["decks"][0]["track"]["title"],
                "Second",
            )
            self.assertEqual(updated["decks"][0]["track"]["bpm"], 128.0)
            # History/deck writes share Serato's WAL with the asset table.
            # They must not force a full library reload on every transition.
            self.assertIs(cache.tracks, cached_tracks)
            range_cache_before = recommendations._ENERGY_RANGE_CACHE

            conn.execute(
                """
                UPDATE asset
                SET dj_play_count = 5
                WHERE name = 'Second'
                """
            )
            conn.commit()
            played = recommendations.build_snapshot(
                master_db=master,
                cache=cache,
                serato_running=True,
                energy_cache=energy_cache,
            )
            self.assertIs(cache.tracks, cached_tracks)
            self.assertEqual(
                recommendations._ENERGY_RANGE_CACHE,
                range_cache_before,
            )
            self.assertEqual(
                played["decks"][0]["track"]["play_count"],
                5,
            )

            conn.execute(
                "UPDATE asset SET bpm = 133.0 WHERE name = 'Second'"
            )
            conn.commit()
            refreshed = recommendations.build_snapshot(
                master_db=master,
                cache=cache,
                serato_running=True,
                energy_cache=energy_cache,
            )
            self.assertIsNot(cache.tracks, cached_tracks)
            self.assertEqual(
                refreshed["decks"][0]["track"]["bpm"],
                133.0,
            )
            conn.close()

    def test_load_recommendation_mode_defaults_and_reads_view(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-view-") as temp:
            view = Path(temp) / "recommendation_view.json"
            self.assertEqual(
                recommendations.load_recommendation_mode(view),
                "ramp",
            )
            view.write_text('{"mode":"same"}', encoding="utf-8")
            self.assertEqual(
                recommendations.load_recommendation_mode(view),
                "same",
            )
            view.write_text('{"mode":"invalid"}', encoding="utf-8")
            self.assertEqual(
                recommendations.load_recommendation_mode(view),
                "ramp",
            )

    def test_unplayed_loaded_track_is_used_as_recommendation_target(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-loaded-recommend-") as temp:
            root = Path(temp).resolve()
            master = root / "master.sqlite"
            conn = sqlite3.connect(master)
            conn.executescript(
                """
                CREATE TABLE connection (
                    location_id INTEGER PRIMARY KEY,
                    database_uri TEXT
                );
                CREATE TABLE asset (
                    portable_id TEXT,
                    location_id INTEGER,
                    file_name TEXT,
                    artist TEXT,
                    name TEXT,
                    album TEXT,
                    genre TEXT,
                    bpm REAL,
                    key TEXT,
                    length_ms INTEGER,
                    dj_play_count INTEGER,
                    time_added INTEGER,
                    is_missing INTEGER
                );
                CREATE TABLE history_session (
                    id INTEGER PRIMARY KEY,
                    start_time INTEGER
                );
                CREATE TABLE history_entry (
                    id INTEGER PRIMARY KEY,
                    session_id INTEGER,
                    deck INTEGER,
                    name TEXT,
                    artist TEXT,
                    bpm REAL,
                    key TEXT,
                    file_name TEXT,
                    portable_id TEXT,
                    location_id INTEGER,
                    start_time INTEGER,
                    end_time INTEGER,
                    played INTEGER
                );
                """
            )
            conn.execute(
                "INSERT INTO connection VALUES (2, ?)",
                (str(root / "root.sqlite"),),
            )
            loaded = root / "loaded.mp3"
            candidate = root / "candidate.mp3"
            loaded.write_bytes(b"mp3")
            candidate.write_bytes(b"mp3")
            portable_loaded = str(loaded).lstrip("/")
            portable_candidate = str(candidate).lstrip("/")
            conn.executemany(
                """
                INSERT INTO asset VALUES
                (?, 2, ?, ?, ?, 'Album', 'rap', ?, '8A',
                 180000, 0, 1700000000, 0)
                """,
                [
                    (
                        portable_loaded,
                        loaded.name,
                        "Artist",
                        "Loaded",
                        120.0,
                    ),
                    (
                        portable_candidate,
                        candidate.name,
                        "Artist",
                        "Candidate",
                        120.0,
                    ),
                ],
            )
            conn.execute("INSERT INTO history_session VALUES (1, 1700000000)")
            conn.execute(
                """
                INSERT INTO history_entry
                (session_id, deck, name, artist, bpm, key, file_name,
                 portable_id, location_id, start_time, end_time, played)
                VALUES
                (1, 1, 'Loaded', 'Artist', 120.0, '8A', 'loaded.mp3',
                 ?, 2, 1700000200, -1, 0)
                """,
                (portable_loaded,),
            )
            conn.commit()
            conn.close()

            recommendations._SCORE_CACHE.clear()
            snapshot = recommendations.build_snapshot(
                master_db=master,
                cache=recommendations.LibraryCache(master),
                serato_running=False,
                energy_cache=energy.EnergyCache(root / "energy_cache.json"),
            )
            self.assertEqual(snapshot["active_deck"], 1)
            self.assertEqual(snapshot["decks"][0]["track"]["title"], "Loaded")
            items = snapshot["decks"][0]["recommendations"]
            self.assertEqual([item["title"] for item in items], ["Candidate"])
            self.assertFalse(items[0]["already_played"])

    def test_variable_tracks_use_first_bpm_and_annotated_title(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-variable-recommend-") as temp:
            root = Path(temp).resolve()
            master = root / "master.sqlite"
            current = root / "current.mp3"
            straight = root / "straight.mp3"
            variable_candidate = root / "variable.mp3"
            old_bpm = root / "old.mp3"
            for path in (current, straight, variable_candidate, old_bpm):
                path.write_bytes(b"mp3")
            variable_file = root / "variable_tracks.json"
            variable_file.write_text(
                json.dumps(
                    {
                        "revision": 1,
                        "count": 2,
                        "tracks": {
                            str(current.resolve()): {
                                "path": str(current.resolve()),
                                "title": "Current",
                                "artist": "Artist",
                                "bpm_before": 145.0,
                                "bpm_after": 166.0,
                                "bpm_min": 145.0,
                                "bpm_max": 166.0,
                                "bpm_label": "145→166",
                                "bpm_path": "145→156→166",
                                "segments": [],
                            },
                            str(variable_candidate.resolve()): {
                                "path": str(variable_candidate.resolve()),
                                "title": "Variable Candidate",
                                "artist": "Artist",
                                "bpm_before": 145.0,
                                "bpm_after": 166.0,
                                "bpm_min": 145.0,
                                "bpm_max": 166.0,
                                "bpm_label": "145→166",
                                "bpm_path": "145→156→166",
                                "segments": [],
                            },
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            conn = sqlite3.connect(master)
            conn.executescript(
                """
                CREATE TABLE connection (
                    location_id INTEGER PRIMARY KEY,
                    database_uri TEXT
                );
                CREATE TABLE asset (
                    portable_id TEXT,
                    location_id INTEGER,
                    file_name TEXT,
                    artist TEXT,
                    name TEXT,
                    album TEXT,
                    genre TEXT,
                    bpm REAL,
                    key TEXT,
                    length_ms INTEGER,
                    dj_play_count INTEGER,
                    time_added INTEGER,
                    is_missing INTEGER
                );
                CREATE TABLE history_session (
                    id INTEGER PRIMARY KEY,
                    start_time INTEGER
                );
                CREATE TABLE history_entry (
                    id INTEGER PRIMARY KEY,
                    session_id INTEGER,
                    deck INTEGER,
                    name TEXT,
                    artist TEXT,
                    bpm REAL,
                    key TEXT,
                    file_name TEXT,
                    portable_id TEXT,
                    location_id INTEGER,
                    start_time INTEGER,
                    end_time INTEGER,
                    played INTEGER
                );
                """
            )
            conn.execute(
                "INSERT INTO connection VALUES (2, ?)",
                (str(root / "root.sqlite"),),
            )
            rows = [
                (current, "Current", 156.0),
                (straight, "Straight 146", 146.0),
                (
                    variable_candidate,
                    "Variable Candidate [145→166 BPM]",
                    156.0,
                ),
                (old_bpm, "Late 166", 166.0),
            ]
            for path, title, bpm in rows:
                conn.execute(
                    """
                    INSERT INTO asset VALUES
                    (?, 2, ?, 'Artist', ?, 'Album', 'rap', ?, '8A',
                     180000, 0, 1700000000, 0)
                    """,
                    (str(path).lstrip("/"), path.name, title, bpm),
                )
            conn.execute("INSERT INTO history_session VALUES (1, 1700000000)")
            conn.execute(
                """
                INSERT INTO history_entry
                (session_id, deck, name, artist, bpm, key, file_name,
                 portable_id, location_id, start_time, end_time, played)
                VALUES
                (1, 1, 'Current', 'Artist', 156.0, '8A', 'current.mp3',
                 ?, 2, 1700000100, -1, 1)
                """,
                (str(current).lstrip("/"),),
            )
            conn.commit()
            conn.close()

            recommendations._SCORE_CACHE.clear()
            with patch.object(config, "VARIABLE_TRACKS_FILE", variable_file):
                snapshot = recommendations.build_snapshot(
                    master_db=master,
                    cache=recommendations.LibraryCache(master),
                    serato_running=False,
                    energy_cache=energy.EnergyCache(
                        root / "energy_cache.json"
                    ),
                )
            deck = snapshot["decks"][0]
            self.assertEqual(
                deck["track"]["display_title"],
                "Current [145→166]",
            )
            self.assertAlmostEqual(deck["track"]["bpm"], 145.0)
            self.assertTrue(deck["track"]["variable_tempo"])
            items = deck["recommendations"]
            titles = [item["title"] for item in items]
            self.assertIn("Straight 146", titles)
            self.assertNotIn("Late 166", titles)
            variable_item = next(
                item
                for item in items
                if item["display_title"].startswith("Variable Candidate")
            )
            self.assertEqual(
                variable_item["display_title"],
                "Variable Candidate [145→166]",
            )
            self.assertAlmostEqual(variable_item["bpm"], 145.0)

    def test_first_variable_bpm_uses_earliest_segment(self) -> None:
        variable = {
            "bpm_before": 166.0,
            "bpm_path": "166→145→156",
            "segments": [
                {"start_s": 40.0, "end_s": 90.0, "bpm": 156.0},
                {"start_s": 0.0, "end_s": 20.0, "bpm": 145.0},
                {"start_s": 20.0, "end_s": 40.0, "bpm": 166.0},
            ],
        }
        self.assertAlmostEqual(
            recommendations._first_variable_bpm(variable),
            145.0,
        )

    def test_hot_cues_use_bpm_between_earliest_two_markers(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-variable-cues-") as temp:
            root = Path(temp)
            path = root / "jimmy-cooks.mp3"
            single_cue_path = root / "one-cue.mp3"
            self._write_serato_cues(path, [13.256, 25.564, 120.0])
            self._write_serato_cues(single_cue_path, [20.0])
            self.assertEqual(
                id3.read_serato_hot_cues(path),
                [13.256, 25.564, 120.0],
            )

            variable = {
                "title": "Jimmy Cooks",
                "bpm_before": 145.57,
                "bpm_after": 166.12,
                "bpm_path": "145.6→156→166",
                "segments": [
                    {
                        "start_s": 0.052,
                        "end_s": 13.240084866354671,
                        "bpm": 145.57,
                    },
                    {
                        "start_s": 13.240084866354671,
                        "end_s": 99.29860390079426,
                        "bpm": 156.01,
                    },
                    {
                        "start_s": 99.29860390079426,
                        "end_s": 218.36467120181405,
                        "bpm": 166.12,
                    },
                ],
            }
            with_cues = recommendations._apply_variable_tempo(
                {
                    "file_path": str(path),
                    "title": "Jimmy Cooks",
                    "bpm": 145.57,
                },
                variable,
            )
            self.assertAlmostEqual(with_cues["recommendation_bpm"], 156.01)
            self.assertEqual(
                with_cues["recommendation_bpm_source"],
                "hot_cues",
            )

            one_cue = recommendations._apply_variable_tempo(
                {
                    "file_path": str(single_cue_path),
                    "title": "Jimmy Cooks",
                    "bpm": 145.57,
                },
                variable,
            )
            self.assertAlmostEqual(one_cue["recommendation_bpm"], 145.57)
            self.assertEqual(
                one_cue["recommendation_bpm_source"],
                "first_segment",
            )

    def test_live_deck_pitch_override_uses_stable_visible_bpm(self) -> None:
        decks = [
            {
                "deck": 1,
                "is_active": True,
                "start_time": 10,
                "bpm": 90.01,
                "recommendation_bpm": 90.01,
                "variable_tempo": False,
            },
            {
                "deck": 2,
                "is_active": True,
                "start_time": 11,
                "bpm": 142.0,
                "recommendation_bpm": 163.4,
                "variable_tempo": True,
            },
        ]
        recommendations._apply_live_deck_bpm_overrides(
            decks,
            {
                "left": {
                    "bpm": 87.4,
                    "pitch_percent": -2.9,
                    "pitch_available": True,
                },
                "right": {
                    "bpm": 142.0,
                    "pitch_percent": 0.0,
                    "pitch_available": True,
                },
            },
        )
        self.assertAlmostEqual(decks[0]["recommendation_bpm"], 87.4)
        self.assertEqual(
            decks[0]["recommendation_bpm_source"],
            "live_deck",
        )
        self.assertAlmostEqual(decks[1]["recommendation_bpm"], 163.4)
        self.assertAlmostEqual(decks[1]["live_bpm"], 142.0)

        recommendations._apply_live_deck_bpm_overrides(
            decks,
            {
                "right": {
                    "bpm": 145.2,
                    "pitch_percent": 2.3,
                    "pitch_available": True,
                },
            },
        )
        self.assertAlmostEqual(decks[1]["recommendation_bpm"], 145.2)
        self.assertEqual(
            decks[1]["recommendation_bpm_source"],
            "live_deck",
        )

    def test_cover_cache_reads_apic_and_reuses_cache(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-cover-cache-") as temp:
            root = Path(temp)
            raw = root / "raw.mp3"
            mp3 = root / "track.mp3"
            raw.write_bytes(b"\xff\xfb\x90\x00" + b"a" * 2048)
            cover = b"\xff\xd8\xff\xe0" + b"cover" * 800 + b"\xff\xd9"
            id3.write_tagged_mp3(
                raw,
                mp3,
                {"musicName": "Cover Test", "album": "Album"},
                None,
                (cover, "image/jpeg"),
            )
            self.assertEqual(id3.read_apic(mp3), (cover, "image/jpeg"))
            state_dir = root / "state"
            with patch.object(config, "STATE_DIR", state_dir):
                first = recommendations.cover_path_for_track(str(mp3))
                second = recommendations.cover_path_for_track(str(mp3))
            self.assertTrue(first)
            self.assertEqual(first, second)
            self.assertEqual(Path(first).read_bytes(), cover)


class EnergyTests(unittest.TestCase):
    def test_transition_score_prefers_close_energy_and_penalizes_drop(self) -> None:
        self.assertEqual(energy.transition_score(0.60, 0.60), 1.0)
        self.assertGreater(energy.transition_score(0.60, 0.65), 0.80)
        self.assertLess(energy.transition_score(0.60, 0.75), 0.50)
        self.assertLess(energy.transition_score(0.60, 0.85), 0.10)
        self.assertEqual(energy.transition_score(0.60, 0.90), 0.0)
        self.assertLess(
            energy.transition_score(0.70, 0.55),
            energy.transition_score(0.55, 0.70),
        )

    def test_energy_trend_labels_show_direction_and_difference(self) -> None:
        self.assertEqual(
            recommendations.energy_trend(0.08),
            ("up", "能量上升8%"),
        )
        self.assertEqual(
            recommendations.energy_trend(-0.105),
            ("down", "能量下降11%"),
        )
        self.assertEqual(
            recommendations.energy_trend(0.02),
            ("steady", "能量维持2%"),
        )
        self.assertEqual(
            recommendations.energy_trend(-0.02),
            ("steady", "能量维持2%"),
        )
        energy_range = {"min": 0.18, "max": 0.791}
        self.assertEqual(
            recommendations.energy_trend(0.05, energy_range),
            ("up", "能量上升8%"),
        )
        self.assertEqual(
            recommendations.energy_trend(0.15, energy_range),
            ("up", "能量上升25%"),
        )
        self.assertEqual(
            recommendations.energy_trend(-0.06, energy_range),
            ("down", "能量下降10%"),
        )
        self.assertEqual(
            recommendations.energy_trend(0.02, energy_range),
            ("steady", "能量维持3%"),
        )

    def test_style_aliases_family_and_embedding_similarity(self) -> None:
        self.assertEqual(energy.normalize_style("arfo"), "afro")
        self.assertEqual(energy.normalize_style("Pluggnb"), "pluggnb")
        self.assertEqual(energy.normalize_style("R&B"), "rnb")
        self.assertEqual(energy.style_family("rage"), "hiphop")
        self.assertEqual(energy.style_family("afro"), "global")
        self.assertGreater(
            energy.style_compatibility("trap", "rage"),
            energy.style_compatibility("trap", "afro"),
        )
        self.assertAlmostEqual(
            float(energy.embedding_similarity([1.0, 0.0], [1.0, 0.0]) or 0.0),
            1.0,
            places=4,
        )
        self.assertLess(
            float(energy.embedding_similarity([1.0, 0.0], [0.0, 1.0]) or 0.0),
            0.05,
        )
        wide_left = [0.8, 0.6] + [0.0] * 1278
        wide_right = [1.0, 0.0] + [0.0] * 1278
        self.assertGreater(
            float(
                energy.embedding_similarity(wide_left, wide_right)
                or 0.0
            ),
            0.75,
        )

    def test_essentia_semantic_energy_separates_peak_and_calm_tracks(
        self,
    ) -> None:
        mood_labels = [
            "energetic",
            "party",
            "powerful",
            "heavy",
            "upbeat",
            "uplifting",
            "sport",
            "fast",
            "calm",
            "relaxing",
            "soft",
            "meditative",
            "sad",
            "melancholic",
            "slow",
        ]
        runtime = {
            "classes": {
                "mood_theme": mood_labels,
                "aggressive": ["aggressive", "not_aggressive"],
                "happy": ["happy", "non_happy"],
                "party": ["non_party", "party"],
                "relaxed": ["non_relaxed", "relaxed"],
                "sad": ["non_sad", "sad"],
                "danceability": ["danceable", "not_danceable"],
                "engagement": ["engagement"],
            }
        }

        def sample(
            mood: dict[str, float],
            aggressive: float,
            happy: float,
            party: float,
            relaxed: float,
            sad: float,
            danceable: float,
            engagement: float,
        ) -> dict[str, list[float]]:
            return {
                "mood_theme": [mood.get(name, 0.0) for name in mood_labels],
                "aggressive": [aggressive, 1.0 - aggressive],
                "happy": [happy, 1.0 - happy],
                "party": [1.0 - party, party],
                "relaxed": [1.0 - relaxed, relaxed],
                "sad": [1.0 - sad, sad],
                "danceability": [danceable, 1.0 - danceable],
                "engagement": [engagement],
            }

        peak = sample(
            {
                "energetic": 0.40,
                "party": 0.08,
                "heavy": 0.02,
                "upbeat": 0.05,
                "uplifting": 0.02,
                "sport": 0.03,
            },
            aggressive=0.45,
            happy=0.81,
            party=0.99,
            relaxed=0.30,
            sad=0.04,
            danceable=0.99,
            engagement=0.78,
        )
        calm = sample(
            {
                "energetic": 0.13,
                "party": 0.02,
                "calm": 0.02,
                "relaxing": 0.02,
                "soft": 0.02,
                "meditative": 0.01,
                "sad": 0.04,
                "melancholic": 0.02,
                "slow": 0.03,
            },
            aggressive=0.13,
            happy=0.71,
            party=0.48,
            relaxed=0.35,
            sad=0.13,
            danceable=0.96,
            engagement=0.64,
        )
        peak_energy, peak_semantic, _ = energy._essentia_semantic_energy(
            runtime,
            peak,
        )
        calm_energy, calm_semantic, _ = energy._essentia_semantic_energy(
            runtime,
            calm,
        )
        self.assertGreater(peak_energy - calm_energy, 0.20)
        self.assertGreater(peak_semantic, calm_semantic)

    def test_essentia_style_mapping_keeps_unsupported_subgenres_generic(
        self,
    ) -> None:
        self.assertEqual(
            energy._discogs_style_mapping("Hip Hop---Trap"),
            "trap",
        )
        self.assertEqual(
            energy._discogs_style_mapping("Hip Hop---Cloud Rap"),
            "cloud rap",
        )
        self.assertEqual(
            energy._discogs_style_mapping("Pop---K-pop"),
            "kpop",
        )
        self.assertEqual(
            energy._discogs_style_mapping("Hip Hop---Pluggnb"),
            "hiphop",
        )
        self.assertEqual(
            energy._discogs_style_mapping("Hip Hop---Drill"),
            "hiphop",
        )
        self.assertEqual(
            energy._discogs_style_mapping("Hip Hop---Murder"),
            "hiphop",
        )

    def test_essentia_style_prefers_supported_hiphop_evidence(self) -> None:
        import numpy as np

        runtime = {
            "classes": {
                "genre": [
                    "Pop---K-pop",
                    "Hip Hop---Pop Rap",
                    "Hip Hop---Trap",
                    "Hip Hop---Conscious",
                    "Electronic---House",
                    "Rock---Indie Rock",
                ]
            }
        }
        mixed = np.array([0.50, 0.28, 0.14, 0.13, 0.04, 0.02])
        inferred, confidence, scores, discogs = energy._essentia_style(
            runtime,
            mixed,
            np,
        )
        self.assertEqual(inferred, "hiphop")
        self.assertGreater(confidence, 0.38)
        self.assertGreater(
            scores["hiphop"] + scores.get("trap", 0.0),
            scores["kpop"],
        )
        self.assertIn("Pop---K-pop", discogs)

        pop_dominant = np.array([0.70, 0.08, 0.04, 0.02, 0.02, 0.02])
        inferred, confidence, _, _ = energy._essentia_style(
            runtime,
            pop_dominant,
            np,
        )
        self.assertEqual(inferred, "kpop")
        self.assertGreater(confidence, 0.65)

    def test_energy_cache_proxy_audio_and_reload(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-energy-cache-") as temp:
            root = Path(temp)
            track = root / "track.mp3"
            track.write_bytes(b"audio")
            cache_path = root / "energy_cache.json"
            cache = energy.EnergyCache(cache_path)
            proxy, source = cache.get_or_proxy(track, 128.0)
            self.assertEqual(source, "bpm")
            self.assertAlmostEqual(proxy, energy.bpm_proxy_energy(128.0))
            self.assertTrue(cache.is_missing(track))

            self.assertTrue(
                cache.update(
                    track,
                    128.0,
                    {
                        "audio_part": 0.5,
                        "rms_db": -10.0,
                        "onset": 2.0,
                        "centroid": 1000.0,
                    },
                )
            )
            audio_value, source = cache.get_or_proxy(track, 128.0)
            self.assertEqual(source, "audio")
            self.assertAlmostEqual(
                audio_value,
                energy.energy_from_audio_part(0.5, 128.0),
            )
            self.assertFalse(cache.is_missing(track))
            cache.flush()

            reloaded = energy.EnergyCache(cache_path)
            self.assertFalse(reloaded.is_missing(track))
            self.assertEqual(reloaded.version, cache.version)
            self.assertEqual(
                reloaded.get_or_proxy(track, 128.0)[1],
                "audio",
            )

    def test_energy_cache_v2_profile_keeps_style_and_embedding(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-energy-v2-") as temp:
            root = Path(temp)
            track = root / "plug.mp3"
            track.write_bytes(b"audio")
            cache_path = root / "energy_cache.json"
            cache = energy.EnergyCache(cache_path)
            analysis = {
                "profile_version": energy.PROFILE_VERSION,
                "audio_part": 0.72,
                "content_energy": 0.72,
                "acoustic_energy": 0.70,
                "tag_energy": 0.78,
                "rms_db": -7.0,
                "onset": 1.1,
                "centroid": 1550.0,
                "sample_seconds": 18.0,
                "style": "pluggnb",
                "inferred_style": "pluggnb",
                "style_confidence": 0.81,
                "style_scores": {"pluggnb": 0.81, "trap": 0.42},
                "music_tags": {"Hip-Hop": 0.61, "rnb": 0.35},
                "embedding": [0.6, 0.8],
                "features": {"sub_bass": 0.78, "onset_rate": 5.2},
                "model_used": True,
            }
            self.assertTrue(cache.update(track, 142.0, analysis, genre="plug"))
            profile = cache.get_profile(
                track,
                142.0,
                genre="plug",
                include_embedding=True,
            )
            self.assertEqual(profile["style"], "pluggnb")
            self.assertEqual(profile["style_display"], "Pluggnb")
            self.assertEqual(profile["style_source"], "audio")
            self.assertEqual(profile["source"], "model")
            self.assertAlmostEqual(profile["energy"], 0.72, places=3)
            self.assertEqual(profile["embedding"], [0.6, 0.8])
            self.assertAlmostEqual(
                profile["features"]["sub_bass"],
                0.78,
            )
            cache.flush()
            reloaded = energy.EnergyCache(cache_path)
            self.assertFalse(reloaded.is_profile_missing(track))
            self.assertEqual(
                reloaded.get_profile(track, 142.0, genre="plug")["style"],
                "pluggnb",
            )

    def test_audio_energy_weight_can_outrank_same_key_bpm(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-energy-rank-") as temp:
            root = Path(temp)
            current = root / "current.mp3"
            close = root / "close.mp3"
            far = root / "far.mp3"
            for path in (current, close, far):
                path.write_bytes(b"audio")

            class FakeEnergyCache:
                version = 1

                def get_or_proxy(self, file_path, _bpm):
                    name = Path(file_path).name
                    if name == "current.mp3":
                        return 0.60, "audio"
                    if name == "close.mp3":
                        return 0.62, "audio"
                    return 0.90, "audio"

            current_track = {
                "portable_id": "current",
                "file_path": str(current),
                "title": "Current",
                "artist": "Artist",
                "bpm": 130.0,
                "key": "8A",
                "camelot": recommendations.CamelotKey(8, "A"),
                "genre": "rap",
                "play_count": 0,
            }
            library = [
                {
                    "portable_id": "close",
                    "file_path": str(close),
                    "title": "Close Energy",
                    "artist": "Artist",
                    "bpm": 130.0,
                    "key": "8A",
                    "camelot": recommendations.CamelotKey(8, "A"),
                    "genre": "rap",
                    "play_count": 0,
                },
                {
                    "portable_id": "far",
                    "file_path": str(far),
                    "title": "Far Energy",
                    "artist": "Artist",
                    "bpm": 130.0,
                    "key": "8A",
                    "camelot": recommendations.CamelotKey(8, "A"),
                    "genre": "rap",
                    "play_count": 0,
                },
            ]
            recommendations._SCORE_CACHE.clear()
            results, warm = recommendations._score_candidates(
                current_track,
                library,
                set(),
                tuple(),
                0,
                FakeEnergyCache(),
                0.60,
                1,
                limit=10,
            )
            self.assertEqual(
                [item["title"] for item in results],
                ["Close Energy", "Far Energy"],
            )
            self.assertGreater(
                results[0]["energy_score"],
                results[1]["energy_score"],
            )
            self.assertEqual(len(warm), 2)

    def test_style_and_embedding_similarity_prefer_same_vibe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-energy-style-") as temp:
            root = Path(temp)
            current = root / "current.mp3"
            same = root / "same.mp3"
            other = root / "other.mp3"
            for path in (current, same, other):
                path.write_bytes(b"audio")

            class FakeProfileCache:
                version = 2

                def get_profile(self, file_path, _bpm, genre="", include_embedding=False):
                    name = Path(file_path).name
                    if name == "same.mp3":
                        style = "trap"
                        embedding = [1.0, 0.0]
                    elif name == "other.mp3":
                        style = "afro"
                        embedding = [0.0, 1.0]
                    else:
                        style = "trap"
                        embedding = [1.0, 0.0]
                    return {
                        "energy": 0.60,
                        "content_energy": 0.60,
                        "source": "model",
                        "style": style,
                        "style_display": energy.style_display(style),
                        "style_source": "audio",
                        "style_confidence": 0.8,
                        "style_scores": {},
                        "features": {},
                        "embedding": embedding if include_embedding else [],
                    }

            current_track = {
                "portable_id": "current",
                "file_path": str(current),
                "title": "Current",
                "artist": "Artist",
                "bpm": 142.0,
                "key": "8A",
                "camelot": recommendations.CamelotKey(8, "A"),
                "genre": "",
                "play_count": 0,
            }
            library = [
                {
                    "portable_id": "same",
                    "file_path": str(same),
                    "title": "Same Vibe",
                    "artist": "Artist",
                    "bpm": 142.0,
                    "key": "8A",
                    "camelot": recommendations.CamelotKey(8, "A"),
                    "genre": "",
                    "play_count": 0,
                },
                {
                    "portable_id": "other",
                    "file_path": str(other),
                    "title": "Other Vibe",
                    "artist": "Artist",
                    "bpm": 142.0,
                    "key": "8A",
                    "camelot": recommendations.CamelotKey(8, "A"),
                    "genre": "",
                    "play_count": 0,
                },
            ]
            recommendations._SCORE_CACHE.clear()
            results, _warm = recommendations._score_candidates(
                current_track,
                library,
                set(),
                tuple(),
                0,
                FakeProfileCache(),
                0.60,
                2,
                limit=10,
            )
            self.assertEqual(
                [item["title"] for item in results],
                ["Same Vibe", "Other Vibe"],
            )
            self.assertGreater(
                results[0]["style_score"],
                results[1]["style_score"],
            )
            self.assertEqual(results[0]["style_display"], "Trap")
            self.assertEqual(results[1]["style_display"], "Afro")

    def test_ramp_recommendations_filter_energy_and_bpm(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-ramp-") as temp:
            root = Path(temp)
            names = (
                "current.mp3",
                "near-124.mp3",
                "duplicate-124.mp3",
                "near-126.mp3",
                "near-127.mp3",
                "near-128.mp3",
                "too-high-energy.mp3",
                "same-bpm.mp3",
                "too-fast.mp3",
                "half-250.mp3",
                "missing-129.mp3",
            )
            files = {}
            for name in names:
                path = root / name
                if name != "missing-129.mp3":
                    path.write_bytes(b"audio")
                files[name] = path

            profiles = {
                "current.mp3": (0.60, "trap", [1.0, 0.0]),
                "near-124.mp3": (0.61, "trap", [1.0, 0.0]),
                "duplicate-124.mp3": (0.61, "trap", [1.0, 0.0]),
                "near-126.mp3": (0.62, "pluggnb", [0.9, 0.4]),
                "near-127.mp3": (0.64, "trap", [0.97, 0.25]),
                "near-128.mp3": (0.66, "trap", [0.95, 0.3]),
                "too-high-energy.mp3": (0.90, "trap", [1.0, 0.0]),
                "same-bpm.mp3": (0.60, "trap", [1.0, 0.0]),
                "too-fast.mp3": (0.60, "trap", [1.0, 0.0]),
                "half-250.mp3": (0.58, "trap", [0.9, 0.4]),
                "missing-129.mp3": (0.60, "trap", [1.0, 0.0]),
            }

            class FakeProfileCache:
                version = 2

                def get_profile(
                    self,
                    file_path,
                    _bpm,
                    genre="",
                    include_embedding=False,
                ):
                    name = Path(file_path).name
                    value, style, embedding = profiles[name]
                    return {
                        "energy": value,
                        "content_energy": value,
                        "source": "model",
                        "style": style,
                        "style_display": energy.style_display(style),
                        "style_source": "audio",
                        "style_confidence": 0.8,
                        "style_scores": {},
                        "features": {},
                        "embedding": (
                            embedding if include_embedding else []
                        ),
                    }

            rows = [
                ("current.mp3", "Current", 120.0),
                ("near-124.mp3", "Up 4", 124.0),
                ("duplicate-124.mp3", "Up 4", 124.0),
                ("near-126.mp3", "Up 6", 126.0),
                ("near-127.mp3", "Up 7", 127.0),
                ("near-128.mp3", "Up 8", 128.0),
                ("too-high-energy.mp3", "Too High Energy", 130.0),
                ("same-bpm.mp3", "Same BPM", 120.0),
                ("too-fast.mp3", "Too Fast", 132.0),
                ("half-250.mp3", "Half Time Up", 250.0),
                ("missing-129.mp3", "Missing High Score", 129.0),
            ]
            library = [
                {
                    "portable_id": name,
                    "file_path": str(files[name]),
                    "title": title,
                    "artist": "Artist",
                    "bpm": bpm,
                    "key": "8A",
                    "camelot": recommendations.CamelotKey(8, "A"),
                    "genre": "",
                    "play_count": 0,
                    "length_ms": 180000,
                }
                for name, title, bpm in rows
            ]
            current_track = library[0]
            current_track["portable_id"] = "current"
            recommendation_candidates = library[1:]
            recommendations._RAMP_CACHE.clear()
            ramp, _warm = recommendations._score_ramp_candidates(
                current_track,
                recommendation_candidates,
                set(),
                tuple(),
                0,
                FakeProfileCache(),
                0.60,
                2,
                limit=5,
            )
            titles = [item["title"] for item in ramp]
            self.assertEqual(len(ramp), 5)
            self.assertEqual(titles.count("Up 4"), 1)
            self.assertNotIn("Missing High Score", titles)
            self.assertIn("Up 4", titles)
            self.assertIn("Up 6", titles)
            self.assertIn("Half Time Up", titles)
            self.assertNotIn("Same BPM", titles)
            self.assertNotIn("Too Fast", titles)
            self.assertNotIn("Too High Energy", titles)
            self.assertTrue(
                all(0.25 <= item["ramp_step_bpm"] <= 10.0 for item in ramp)
            )
            self.assertTrue(
                all(
                    item["ramp_bpm_start"] == 120.0
                    and item["ramp_bpm_end"] == 130.0
                    for item in ramp
                )
            )
            half_item = next(
                item for item in ramp if item["title"] == "Half Time Up"
            )
            self.assertEqual(half_item["bpm_label"], "半速")
            self.assertAlmostEqual(half_item["effective_bpm"], 125.0)
            self.assertAlmostEqual(half_item["ramp_step_bpm"], 5.0)

    def test_ramp_recommendations_spread_across_bpm_window(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-ramp-spread-") as temp:
            root = Path(temp)
            rows = [
                ("current.mp3", "Current", 120.0),
                ("spread-low.mp3", "Low Step", 120.8),
                ("spread-mid-low.mp3", "Mid Low Step", 122.4),
                ("spread-mid-high.mp3", "Mid High Step", 126.5),
                ("spread-high.mp3", "High Step", 129.2),
            ]
            rows.extend(
                (f"cluster-{index}.mp3", f"Cluster {index}", 125.0)
                for index in range(8)
            )
            files = {}
            for name, _title, _bpm in rows:
                path = root / name
                path.write_bytes(b"audio")
                files[name] = path

            class FakeProfileCache:
                version = 2

                def get_profile(
                    self,
                    _file_path,
                    _bpm,
                    genre="",
                    include_embedding=False,
                ):
                    return {
                        "energy": 0.60,
                        "content_energy": 0.60,
                        "source": "model",
                        "style": "trap",
                        "style_display": energy.style_display("trap"),
                        "style_source": "audio",
                        "style_confidence": 0.8,
                        "style_scores": {},
                        "features": {},
                        "embedding": [1.0, 0.0] if include_embedding else [],
                    }

            library = [
                {
                    "portable_id": name,
                    "file_path": str(files[name]),
                    "title": title,
                    "artist": f"Artist {index}",
                    "bpm": bpm,
                    "key": "8A",
                    "camelot": recommendations.CamelotKey(8, "A"),
                    "genre": "",
                    "play_count": 0,
                    "length_ms": 180000,
                }
                for index, (name, title, bpm) in enumerate(rows)
            ]
            current_track = library[0]
            current_track["portable_id"] = "current"
            recommendations._RAMP_CACHE.clear()
            ramp, _warm = recommendations._score_ramp_candidates(
                current_track,
                library[1:],
                set(),
                tuple(),
                0,
                FakeProfileCache(),
                0.60,
                2,
                limit=5,
            )
            steps = [item["ramp_step_bpm"] for item in ramp]
            self.assertEqual(len(ramp), 5)
            self.assertEqual(steps, sorted(steps))
            bands = {
                min(
                    4,
                    int(
                        (step - recommendations.RAMP_MIN_STEP_BPM)
                        / (
                            recommendations.RAMP_MAX_STEP_BPM
                            - recommendations.RAMP_MIN_STEP_BPM
                        )
                        * 5
                    ),
                )
                for step in steps
            }
            self.assertEqual(bands, {0, 1, 2, 3, 4})
            self.assertEqual(
                sum(abs(step - 5.0) < 0.2 for step in steps),
                1,
            )

    @unittest.skipUnless(HAS_AUDIO_DEPS, "analysis dependencies required")
    def test_real_audio_energy_distinguishes_quiet_and_loud_signals(self) -> None:
        import numpy as np
        import soundfile as sf

        with tempfile.TemporaryDirectory(prefix="ncm-energy-audio-") as temp:
            root = Path(temp)
            quiet_path = root / "quiet.wav"
            loud_path = root / "loud.wav"
            sample_rate = 8000
            seconds = 5
            axis = np.arange(sample_rate * seconds, dtype=np.float64) / sample_rate
            quiet = 0.04 * np.sin(2.0 * np.pi * 220.0 * axis)
            loud = (
                0.45 * np.sin(2.0 * np.pi * 220.0 * axis)
                + 0.30
                * np.sin(2.0 * np.pi * 1800.0 * axis)
                * (0.6 + 0.4 * np.sin(2.0 * np.pi * 6.0 * axis))
            )
            sf.write(quiet_path, quiet.astype(np.float32), sample_rate)
            sf.write(loud_path, loud.astype(np.float32), sample_rate)
            quiet_info = energy.analyze_audio_energy(quiet_path)
            loud_info = energy.analyze_audio_energy(loud_path)
            self.assertIsNotNone(quiet_info)
            self.assertIsNotNone(loud_info)
            assert quiet_info is not None and loud_info is not None
            self.assertGreater(
                loud_info["audio_part"],
                quiet_info["audio_part"],
            )


class DJSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        live_patch = patch.object(
            config,
            "LIVE_DECK_BPM_FILE",
            Path("/nonexistent/crateflow-live-deck-bpm.json"),
        )
        live_patch.start()
        self.addCleanup(live_patch.stop)

    @staticmethod
    def _make_history_db(
        root: Path,
    ) -> tuple[Path, sqlite3.Connection]:
        db_path = root / "master.sqlite"
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE connection (
                location_id INTEGER PRIMARY KEY,
                database_uri TEXT
            );
            CREATE TABLE history_session (
                id INTEGER PRIMARY KEY,
                start_time INTEGER,
                end_time INTEGER
            );
            CREATE TABLE history_entry (
                id INTEGER PRIMARY KEY,
                session_id INTEGER,
                deck TEXT,
                name TEXT,
                artist TEXT,
                genre TEXT,
                bpm REAL,
                key TEXT,
                file_name TEXT,
                length_ms INTEGER,
                portable_id TEXT,
                location_id INTEGER,
                start_time INTEGER,
                end_time INTEGER,
                played INTEGER
            );
            """
        )
        conn.execute(
            "INSERT INTO connection VALUES (2, ?)",
            (str(root / "root.sqlite"),),
        )
        conn.execute(
            "INSERT INTO history_session VALUES (1, 100, 200)"
        )
        return db_path, conn

    @staticmethod
    def _insert_entry(
        conn: sqlite3.Connection,
        entry_id: int,
        deck: str,
        portable_id: str,
        title: str,
        artist: str,
        bpm: float,
        start_time: int,
        end_time: int,
        played: int,
    ) -> None:
        conn.execute(
            """
            INSERT INTO history_entry VALUES
            (?, 1, ?, ?, ?, '', ?, '8A', ?, 180000, ?, 2, ?, ?, ?)
            """,
            (
                entry_id,
                deck,
                title,
                artist,
                bpm,
                Path(portable_id).name,
                portable_id,
                start_time,
                end_time,
                played,
            ),
        )

    def test_session_sync_learning_and_idempotent_stop(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-dj-set-") as temp:
            root = Path(temp).resolve()
            db_path, conn = self._make_history_db(root)
            self._insert_entry(
                conn, 1, "2", "/music/a.mp3", "Track A", "Artist One",
                120.0, 101, 120, 1,
            )
            self._insert_entry(
                conn, 2, "1", "/music/b.mp3", "Track B", "Artist One",
                124.0, 115, 125, 1,
            )
            self._insert_entry(
                conn, 3, "2", "/music/b.mp3", "Track B", "Artist One",
                124.0, 125, 140, 1,
            )
            self._insert_entry(
                conn, 4, "1", "/music/c.mp3", "Track C", "Artist Two",
                126.0, 130, 140, 0,
            )
            self._insert_entry(
                conn, 5, "2", "/music/c.mp3", "Track C", "Artist Two",
                126.0, 141, 160, 1,
            )
            self._insert_entry(
                conn, 6, "2", "/music/d.mp3", "Track D", "Artist Three",
                150.0, 161, 180, 1,
            )
            conn.commit()

            class FakeEnergyCache:
                def get_profile(
                    self,
                    file_path,
                    _bpm,
                    genre="",
                    include_embedding=False,
                ):
                    name = Path(file_path).name
                    values = {
                        "a.mp3": (0.60, "trap"),
                        "b.mp3": (0.65, "trap"),
                        "c.mp3": (0.72, "trap"),
                        "d.mp3": (0.30, "afro"),
                    }
                    value, style = values[name]
                    return {
                        "energy": value,
                        "content_energy": value,
                        "style": style,
                        "style_display": energy.style_display(style),
                        "style_confidence": 0.9,
                    }

            library = {
                "/music/a.mp3": {
                    "title": "Track A",
                    "artist": "Artist One",
                    "bpm": 120.0,
                    "genre": "rap",
                    "key": "8A",
                    "length_ms": 180000,
                },
                "/music/b.mp3": {
                    "title": "Track B",
                    "artist": "Artist One",
                    "bpm": 124.0,
                    "genre": "rap",
                    "key": "8A",
                    "length_ms": 180000,
                },
                "/music/c.mp3": {
                    "title": "Track C",
                    "artist": "Artist Two",
                    "bpm": 126.0,
                    "genre": "rap",
                    "key": "8A",
                    "length_ms": 180000,
                },
                "/music/d.mp3": {
                    "title": "Track D",
                    "artist": "Artist Three",
                    "bpm": 150.0,
                    "genre": "rap",
                    "key": "8A",
                    "length_ms": 180000,
                },
            }
            state_path = root / "dj_set_state.json"
            model_path = root / "dj_set_model.json"
            cache = FakeEnergyCache()
            dj_session.start_session(
                now=100,
                path=state_path,
                session_id="set-1",
            )
            synced = dj_session.sync_active_session(
                conn,
                library_by_identity=library,
                energy_cache=cache,
                now=190,
                state_path=state_path,
            )
            self.assertEqual(
                [track["title"] for track in synced["tracks"]],
                ["Track A", "Track B", "Track C", "Track D"],
            )
            track_b = synced["tracks"][1]
            self.assertEqual(track_b["history_ids"], [2, 3])
            self.assertEqual(
                set(synced["excluded_identities"]),
                {"/music/a.mp3", "/music/b.mp3", "/music/c.mp3", "/music/d.mp3"},
            )
            self.assertEqual(len(synced["excluded_song_keys"]), 4)

            stopped = dj_session.stop_session(
                now=190,
                state_path=state_path,
                model_path=model_path,
                master_db=db_path,
                energy_cache=cache,
                library_by_identity=library,
            )
            self.assertTrue(stopped["ok"])
            self.assertEqual(stopped["played_count"], 4)
            self.assertEqual(stopped["last_session_transition_count"], 3)
            self.assertEqual(stopped["learned_sessions"], 1)
            self.assertEqual(stopped["learned_transitions"], 3)

            stopped_again = dj_session.stop_session(
                now=195,
                state_path=state_path,
                model_path=model_path,
                master_db=db_path,
                energy_cache=cache,
                library_by_identity=library,
            )
            self.assertTrue(stopped_again["already_stopped"])
            self.assertEqual(stopped_again["learned_sessions"], 1)
            self.assertEqual(stopped_again["learned_transitions"], 3)

            model = dj_session.load_model(model_path)
            close_score = dj_session.transition_affinity(
                model,
                from_identity="/music/a.mp3",
                from_bpm=120.0,
                from_energy=0.60,
                from_style="trap",
                from_artist="Artist One",
                to_identity="/music/b.mp3",
                to_bpm=124.0,
                to_energy=0.65,
                to_style="trap",
                to_artist="Artist One",
            )
            far_score = dj_session.transition_affinity(
                model,
                from_identity="/music/a.mp3",
                from_bpm=120.0,
                from_energy=0.60,
                from_style="trap",
                from_artist="Artist One",
                to_identity="/music/d.mp3",
                to_bpm=150.0,
                to_energy=0.30,
                to_style="afro",
                to_artist="Artist Three",
            )
            self.assertIsNotNone(close_score)
            self.assertIsNotNone(far_score)
            self.assertGreater(float(close_score), float(far_score))
            conn.close()

    def test_snapshot_uses_active_set_status_and_suppresses_played_songs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-dj-snapshot-") as temp:
            root = Path(temp).resolve()
            db_path, conn = self._make_history_db(root)
            conn.executescript(
                """
                CREATE TABLE asset (
                    portable_id TEXT,
                    location_id INTEGER,
                    file_name TEXT,
                    artist TEXT,
                    name TEXT,
                    album TEXT,
                    genre TEXT,
                    bpm REAL,
                    key TEXT,
                    length_ms INTEGER,
                    dj_play_count INTEGER,
                    time_added INTEGER,
                    is_missing INTEGER
                );
                """
            )
            files = {}
            for name, title, bpm in (
                ("a.mp3", "Current A", 120.0),
                ("b.mp3", "Played B", 122.0),
                ("c.mp3", "Allowed C", 124.0),
            ):
                path = root / name
                path.write_bytes(b"mp3")
                files[name] = path
                conn.execute(
                    """
                    INSERT INTO asset VALUES
                    (?, 2, ?, 'Artist', ?, 'Album', 'rap', ?, '8A',
                     180000, 0, 1700000000, 0)
                    """,
                    (
                        str(path).lstrip("/"),
                        name,
                        title,
                        bpm,
                    ),
                )
            self._insert_entry(
                conn, 1, "2", str(files["b.mp3"]), "Played B", "Artist",
                122.0, 101, 110, 1,
            )
            self._insert_entry(
                conn, 2, "2", str(files["a.mp3"]), "Current A", "Artist",
                120.0, 110, -1, 1,
            )
            self._insert_entry(
                conn, 3, "2", str(files["c.mp3"]), "Allowed C", "Artist",
                124.0, 90, 95, 0,
            )
            # This snapshot simulates an open performance, not the closed
            # history fixture used by the session-learning tests above.
            conn.execute("UPDATE history_session SET end_time = NULL")
            conn.commit()
            conn.close()

            state_path = root / "dj_set_state.json"
            model_path = root / "dj_set_model.json"
            variable_path = root / "variable_tracks.json"
            dj_session.start_session(
                now=100,
                path=state_path,
                session_id="set-snapshot",
            )

            recommendations._SCORE_CACHE.clear()
            recommendations._RAMP_CACHE.clear()
            with (
                patch.object(config, "DJ_SET_STATE_FILE", state_path),
                patch.object(config, "DJ_SET_MODEL_FILE", model_path),
                patch.object(config, "VARIABLE_TRACKS_FILE", variable_path),
            ):
                snapshot = recommendations.build_snapshot(
                    master_db=db_path,
                    cache=recommendations.LibraryCache(db_path),
                    serato_running=True,
                    energy_cache=energy.EnergyCache(
                        root / "energy_cache.json"
                    ),
                    recommendation_mode="both",
                )
            self.assertTrue(snapshot["dj_set"]["active"])
            self.assertEqual(snapshot["dj_set"]["played_count"], 2)
            self.assertIn("Current A", snapshot["dj_set"]["played_titles"])
            deck = next(
                item for item in snapshot["decks"] if item["deck"] == 2
            )
            same_titles = [
                item["title"] for item in deck["recommendations"]
            ]
            ramp_titles = [
                item["title"] for item in deck["ramp_recommendations"]
            ]
            self.assertNotIn("Played B", same_titles + ramp_titles)
            self.assertNotIn("Current A", same_titles + ramp_titles)
            self.assertIn("Allowed C", same_titles)
            self.assertIn("Allowed C", ramp_titles)


class DiscoveryTests(unittest.TestCase):
    def test_candidate_normalization_supports_both_netease_shapes(self) -> None:
        search_shape = netease_discovery._candidate_from_song(
            {
                "id": 11,
                "name": "Search Song",
                "duration": 201000,
                "fee": 8,
                "artists": [{"id": 7, "name": "Artist One"}],
                "album": {
                    "name": "Album One",
                    "picUrl": "http://img.example/cover.jpg",
                },
            },
            "similar",
        )
        top_shape = netease_discovery._candidate_from_song(
            {
                "id": 12,
                "name": "Top Song",
                "dt": 185000,
                "ar": [{"id": 8, "name": "Artist Two"}],
                "al": {
                    "name": "Album Two",
                    "picUrl": "https://img.example/cover.png",
                },
            },
            "artist",
        )
        self.assertEqual(
            search_shape["artist"],
            "Artist One",
        )
        self.assertEqual(
            search_shape["cover_url"],
            "https://img.example/cover.jpg",
        )
        self.assertEqual(
            top_shape["duration_ms"],
            185000,
        )
        self.assertEqual(top_shape["artist_ids"], ["8"])

    def test_generate_suggestions_returns_three_downloadable_new_songs(self) -> None:
        now = real_time.time()
        with tempfile.TemporaryDirectory(prefix="ncm-discovery-") as temp:
            root = Path(temp).resolve()
            config_history = root / "history.json"
            config_suggestions = root / "suggestions.json"
            config_lock = root / "discovery.lock"
            config_covers = root / "covers"
            source = {
                "song_id": "100",
                "title": "Current",
                "artist": "Current Artist",
                "artists": ["Current Artist"],
                "artist_ids": ["1"],
                "album": "Current Album",
                "cover_url": "",
                "duration_ms": 180000,
                "source": "detail",
                "downloadable": False,
                "download_quality": 0,
                "status": "suggested",
                "local_path": "",
                "error": "",
            }
            candidates = [
                {
                    **source,
                    "song_id": "1",
                    "title": "In Library",
                    "artist": "Known Artist",
                },
                {
                    **source,
                    "song_id": "2",
                    "title": "Recent Song",
                    "artist": "Recent Artist",
                },
                {
                    **source,
                    "song_id": "3",
                    "title": "Unavailable",
                    "artist": "VIP Artist",
                },
                {
                    **source,
                    "song_id": "4",
                    "title": "Good One",
                    "artist": "Artist A",
                },
                {
                    **source,
                    "song_id": "5",
                    "title": "Good Two",
                    "artist": "Artist B",
                },
                {
                    **source,
                    "song_id": "6",
                    "title": "Good Three",
                    "artist": "Artist C",
                },
            ]
            history = {
                "version": 1,
                "items": {
                    "2": {
                        "last_recommended_at": now - 10,
                    }
                },
            }
            with (
                patch.object(
                    config,
                    "NETEASE_DISCOVERY_HISTORY_FILE",
                    config_history,
                ),
                patch.object(
                    config,
                    "NETEASE_SUGGESTIONS_FILE",
                    config_suggestions,
                ),
                patch.object(
                    config,
                    "NETEASE_DISCOVERY_LOCK_FILE",
                    config_lock,
                ),
                patch.object(
                    config,
                    "NETEASE_DISCOVERY_COVERS_DIR",
                    config_covers,
                ),
                patch.object(
                    netease_discovery,
                    "_song_detail",
                    return_value=source,
                ),
                patch.object(
                    netease_discovery,
                    "_candidate_pool",
                    return_value=candidates,
                ),
                patch.object(
                    netease_discovery,
                    "_library_index",
                    return_value={
                        "inlibrary": {"knownartist"},
                    },
                ),
                patch.object(
                    netease_discovery,
                    "_load_history",
                    return_value=history,
                ),
                patch.object(
                    netease_discovery,
                    "_save_history",
                ),
                patch.object(
                    netease_discovery,
                    "_cache_cover",
                    return_value="",
                ),
                patch.object(
                    netease_discovery,
                    "_download_info",
                    side_effect=lambda song_id: (
                        {}
                        if song_id == "3"
                        else {
                            "url": f"https://example.invalid/{song_id}.mp3",
                            "quality": 320000,
                        }
                    ),
                ),
            ):
                payload = netease_discovery.generate_suggestions(
                    "Current",
                    "Current Artist",
                    source_song_id="100",
                    now=now,
                )
            self.assertEqual(payload["status"], "ready")
            self.assertEqual(
                [item["title"] for item in payload["suggestions"]],
                ["Good One", "Good Two", "Good Three"],
            )
            self.assertTrue(
                all(item["downloadable"] for item in payload["suggestions"])
            )

    def test_download_only_writes_after_request_and_reconciles(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-download-") as temp:
            root = Path(temp).resolve()
            ncm_dir = root / "ncm"
            output_dir = root / "output"
            processed_dir = root / "processed"
            state_dir = root / "state"
            for folder in (
                ncm_dir,
                output_dir,
                processed_dir,
                state_dir,
            ):
                folder.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 1,
                "updated_at": 1,
                "status": "ready",
                "message": "",
                "source": {"title": "Current", "artist": "Artist"},
                "suggestions": [
                    {
                        "song_id": "321",
                        "title": "New Song",
                        "artist": "Artist X",
                        "artists": ["Artist X"],
                        "album": "New Album",
                        "cover_url": "",
                        "cover_path": "",
                        "downloadable": True,
                        "download_quality": 320000,
                        "status": "suggested",
                        "local_path": "",
                        "error": "",
                    }
                ],
            }
            config_paths = {
                "NCM_DIR": ncm_dir,
                "OUTPUT_DIR": output_dir,
                "PROCESSED_DIR": processed_dir,
                "STATE_DIR": state_dir,
                "MANIFEST_FILE": state_dir / "processed.json",
                "NETEASE_SUGGESTIONS_FILE": state_dir / "suggestions.json",
                "NETEASE_DISCOVERY_HISTORY_FILE": state_dir / "history.json",
                "NETEASE_DISCOVERY_LOCK_FILE": state_dir / "lock",
                "NETEASE_DOWNLOAD_DIR": state_dir / "downloads",
                "NETEASE_DISCOVERY_COVERS_DIR": state_dir / "covers",
            }
            with (
                patch.object(config, "NCM_DIR", ncm_dir),
                patch.object(config, "OUTPUT_DIR", output_dir),
                patch.object(config, "PROCESSED_DIR", processed_dir),
                patch.object(config, "STATE_DIR", state_dir),
                patch.object(
                    config,
                    "MANIFEST_FILE",
                    config_paths["MANIFEST_FILE"],
                ),
                patch.object(
                    config,
                    "NETEASE_SUGGESTIONS_FILE",
                    config_paths["NETEASE_SUGGESTIONS_FILE"],
                ),
                patch.object(
                    config,
                    "NETEASE_DISCOVERY_HISTORY_FILE",
                    config_paths["NETEASE_DISCOVERY_HISTORY_FILE"],
                ),
                patch.object(
                    config,
                    "NETEASE_DISCOVERY_LOCK_FILE",
                    config_paths["NETEASE_DISCOVERY_LOCK_FILE"],
                ),
                patch.object(
                    config,
                    "NETEASE_DOWNLOAD_DIR",
                    config_paths["NETEASE_DOWNLOAD_DIR"],
                ),
                patch.object(
                    config,
                    "NETEASE_DISCOVERY_COVERS_DIR",
                    config_paths["NETEASE_DISCOVERY_COVERS_DIR"],
                ),
                patch.object(
                    netease_discovery,
                    "_download_info",
                    return_value={
                        "url": "https://example.invalid/321.mp3",
                        "quality": 320000,
                    },
                ),
                patch.object(
                    netease_discovery,
                    "_download_to_file",
                    side_effect=lambda _url, target: target.write_bytes(
                        b"\xff\xfb\x90\x64" + b"\x00" * 4096
                    ),
                ),
            ):
                netease_discovery.save_suggestions(payload)
                result = netease_discovery.download_song(
                    "321",
                    wait=False,
                )
                self.assertTrue(result["ok"])
                self.assertEqual(result["status"], "converting")
                downloaded = ncm_dir / "Artist X - New Song.mp3"
                self.assertTrue(downloaded.is_file())
                self.assertEqual(
                    id3.read_text_frame(downloaded, b"TIT2"),
                    "New Song",
                )
                self.assertFalse(
                    (state_dir / "downloads" / "321.raw.mp3").exists()
                )
                updated = netease_discovery.load_suggestions()
                source_hash = updated["suggestions"][0]["source_hash"]
                converted = output_dir / downloaded.name
                converted.write_bytes(downloaded.read_bytes())
                config_paths["MANIFEST_FILE"].write_text(
                    json.dumps(
                        {
                            source_hash: {
                                "output": str(converted),
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                self.assertTrue(
                    netease_discovery._reconcile_payload(updated)
                )
                self.assertEqual(
                    updated["suggestions"][0]["status"],
                    "ready",
                )
                self.assertEqual(
                    updated["suggestions"][0]["local_path"],
                    str(converted),
                )

    def test_d2_track_is_the_discovery_source(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-d2-source-") as temp:
            path = Path(temp).resolve() / "recommendations.json"
            path.write_text(
                json.dumps(
                    {
                        "decks": [
                            {
                                "deck": 1,
                                "track": {
                                    "title": "D1 Track",
                                    "artist": "Artist One",
                                },
                            },
                            {
                                "deck": 2,
                                "track": {
                                    "title": "D2 Track",
                                    "artist": "Artist Two",
                                    "portable_id": "portable-d2",
                                },
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            value = netease_discovery.read_d2_track(path=path)
            self.assertEqual(value["title"], "D2 Track")
            self.assertEqual(value["artist"], "Artist Two")
            self.assertEqual(value["key"], "d2track|artisttwo")
            self.assertEqual(value["portable_id"], "portable-d2")

            path.write_text(
                json.dumps(
                    {
                        "decks": [
                            {
                                "deck": 1,
                                "track": {
                                    "title": "D1 Only",
                                    "artist": "Artist One",
                                },
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                netease_discovery.read_d2_track(path=path),
                {},
            )


class BeatgridTests(unittest.TestCase):
    @staticmethod
    def _write_mp3_with_beatgrid(
        path: Path,
        footer: int = 7,
        markers: list[dict[str, object]] | None = None,
        bpm_tag: float = 130.0,
    ) -> None:
        if markers is None:
            markers = [
                {"position_s": 0.125, "beats_till_next": 4},
                {"position_s": 2.0, "bpm": 130.0},
            ]
        raw_grid = beatgrid.serialize_beatgrid(
            markers,
            footer=footer,
        )
        frames = [
            id3._frame(
                b"TBPM",
                f"\x00{bpm_tag:.2f}".encode("ascii"),
            ),
            id3._geob_frame(beatgrid.BEATGRID_GEOB, raw_grid),
            id3._geob_frame("Serato Markers2", b"serato-cues"),
        ]
        tag = bytearray()
        for frame in frames:
            tag.extend(frame)
        tag.extend(b"\x00" * 64)
        audio = b"\xff\xfb\x90\x00" + b"a" * 4096
        path.write_bytes(
            b"ID3\x03\x00\x00" + id3._synchsafe(len(tag)) + bytes(tag) + audio
        )

    def test_parse_serialize_and_replace_beatgrid_preserving_other_tags(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-beatgrid-") as temp:
            path = Path(temp) / "track.mp3"
            self._write_mp3_with_beatgrid(path, footer=7)
            info = beatgrid.inspect_file(path)
            self.assertTrue(info["has_beatgrid"])
            self.assertEqual(info["serato_bpm"], 130.0)
            self.assertEqual(info["footer"], 7)
            self.assertEqual(len(info["markers"]), 2)
            raw = id3.read_geob(path, beatgrid.BEATGRID_GEOB)
            assert raw is not None
            parsed = beatgrid.parse_beatgrid(raw)
            rebuilt = beatgrid.serialize_beatgrid(
                parsed["markers"],
                footer=parsed["footer"],
            )
            self.assertEqual(rebuilt, raw)
            self.assertTrue(
                id3.replace_geob(path, beatgrid.BEATGRID_GEOB, rebuilt)
            )
            self.assertEqual(
                id3.read_geob(path, "Serato Markers2"),
                b"serato-cues",
            )
            self.assertTrue(id3.read_text_frame(path, b"TBPM"))
            self.assertTrue(
                id3.replace_text_frame(
                    path,
                    b"TIT2",
                    "Track [145→166 BPM]",
                )
            )
            self.assertEqual(
                id3.read_text_frame(path, b"TIT2"),
                "Track [145→166 BPM]",
            )
            self.assertEqual(
                id3.read_geob(path, beatgrid.BEATGRID_GEOB),
                rebuilt,
            )
            self.assertEqual(
                id3.read_geob(path, "Serato Markers2"),
                b"serato-cues",
            )

    def test_sparse_dynamic_analysis_and_constant_tempo(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-beatgrid-analyze-") as temp:
            path = Path(temp) / "track.mp3"
            self._write_mp3_with_beatgrid(
                path,
                footer=3,
                markers=[{"position_s": 0.0, "bpm": 120.0}],
                bpm_tag=130.0,
            )
            beats = [
                index * 0.5
                if index < 32
                else 16.0 + (index - 32) * (60.0 / 150.0)
                for index in range(96)
            ]
            dynamic = {
                "tempo": 120.0,
                "bpm_avg": 135.0,
                "beats": beats,
                "duration": beats[-1] + 1.0,
                "segments": [
                    {
                        "start_beat": 0,
                        "end_beat": 32,
                        "bpm": 120.0,
                        "phase": 0.0,
                        "score": 1.0,
                    },
                    {
                        "start_beat": 32,
                        "end_beat": 96,
                        "bpm": 150.0,
                        "phase": 16.0,
                        "score": 1.0,
                    },
                ],
                "marker_bpms": [120.0, 150.0],
                "window_bpms": [120.0, 150.0],
                "long_tempo_span": 30.0,
                "interval_cv": 0.08,
                "consistency": 0.90,
            }
            with patch.object(
                beatgrid,
                "_analyze_audio",
                return_value=dynamic,
            ):
                result = beatgrid.analyze_and_write(path)
            self.assertTrue(result["ok"])
            self.assertTrue(result["dynamic"])
            self.assertTrue(result["written"])
            self.assertEqual(result["markers"], 2)
            info = beatgrid.inspect_file(path)
            self.assertEqual(info["footer"], 3)
            self.assertEqual(len(info["markers"]), 2)
            self.assertAlmostEqual(
                info["markers"][0]["position_s"],
                0.0,
                places=3,
            )
            self.assertEqual(info["markers"][0]["beats_till_next"], 32)
            self.assertAlmostEqual(
                info["markers"][1]["position_s"],
                16.0,
                places=3,
            )
            self.assertAlmostEqual(info["markers"][1]["bpm"], 150.0)
            self.assertIn(b"Serato Markers2", path.read_bytes())

            constant_beats = [index * 0.5 for index in range(96)]
            constant = {
                "tempo": 120.0,
                "bpm_avg": 120.0,
                "beats": constant_beats,
                "duration": constant_beats[-1] + 1.0,
                "segments": [
                    {
                        "start_beat": 0,
                        "end_beat": 96,
                        "bpm": 120.0,
                        "phase": 0.0,
                        "score": 1.0,
                    }
                ],
                "marker_bpms": [120.0],
                "window_bpms": [120.0],
                "long_tempo_span": 0.0,
                "interval_cv": 0.01,
                "consistency": 0.999,
            }
            before = id3.read_geob(path, beatgrid.BEATGRID_GEOB)
            with patch.object(
                beatgrid,
                "_analyze_audio",
                return_value=constant,
            ):
                result = beatgrid.analyze_and_write(path)
            after = id3.read_geob(path, beatgrid.BEATGRID_GEOB)
            self.assertTrue(result["ok"])
            self.assertFalse(result["dynamic"])
            self.assertFalse(result["written"])
            self.assertEqual(result["reason"], "constant_tempo")
            self.assertEqual(before, after)

    def test_native_serato_anchor_keeps_phase_with_sparse_markers(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-beatgrid-intro-") as temp:
            path = Path(temp) / "track.mp3"
            self._write_mp3_with_beatgrid(
                path,
                footer=5,
                markers=[{"position_s": 1.02, "bpm": 120.0}],
                bpm_tag=120.0,
            )
            beats = [
                1.0 + index * 0.5
                if index < 32
                else 17.0 + (index - 32) * 0.4
                for index in range(96)
            ]
            analyzed = {
                "tempo": 120.0,
                "bpm_avg": 135.0,
                "beats": beats,
                "duration": beats[-1] + 1.0,
                "segments": [
                    {
                        "start_beat": 0,
                        "end_beat": 32,
                        "bpm": 120.0,
                        "phase": 1.0,
                        "score": 1.0,
                    },
                    {
                        "start_beat": 32,
                        "end_beat": 96,
                        "bpm": 150.0,
                        "phase": 17.0,
                        "score": 1.0,
                    },
                ],
                "marker_bpms": [120.0, 150.0],
                "window_bpms": [120.0, 150.0],
                "long_tempo_span": 30.0,
                "interval_cv": 0.08,
                "consistency": 0.99,
            }
            with patch.object(beatgrid, "_analyze_audio", return_value=analyzed):
                result = beatgrid.analyze_and_write(path)
            self.assertFalse(result["intro_marker"])
            self.assertTrue(result["written"])
            self.assertAlmostEqual(result["phase_shift_ms"], 20.0, places=1)
            info = beatgrid.inspect_file(path)
            self.assertEqual(len(info["markers"]), 2)
            self.assertAlmostEqual(
                info["markers"][0]["position_s"],
                1.02,
                places=3,
            )
            self.assertEqual(info["markers"][0]["beats_till_next"], 32)
            self.assertAlmostEqual(
                info["markers"][1]["position_s"],
                17.02,
                places=3,
            )
            self.assertAlmostEqual(info["markers"][1]["bpm"], 150.0)

    def test_phase_jump_uses_single_bridge_beat_without_drifting_segment(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-beatgrid-bridge-") as temp:
            path = Path(temp) / "track.mp3"
            self._write_mp3_with_beatgrid(
                path,
                footer=1,
                markers=[{"position_s": 0.0, "bpm": 120.0}],
                bpm_tag=120.0,
            )
            beats = [index * 0.5 for index in range(32)]
            beats.extend(
                16.03 + (index - 32) * (60.0 / 150.0)
                for index in range(32, 96)
            )
            analyzed = {
                "tempo": 120.0,
                "bpm_avg": 135.0,
                "beats": beats,
                "duration": beats[-1] + 1.0,
                "segments": [
                    {
                        "start_beat": 0,
                        "end_beat": 32,
                        "bpm": 120.0,
                        "phase": 0.0,
                        "score": 1.0,
                    },
                    {
                        "start_beat": 32,
                        "end_beat": 96,
                        "bpm": 150.0,
                        "phase": 16.03,
                        "score": 1.0,
                    },
                ],
                "marker_bpms": [120.0, 150.0],
                "window_bpms": [120.0, 150.0],
                "long_tempo_span": 30.0,
                "interval_cv": 0.08,
                "consistency": 0.99,
            }
            with patch.object(beatgrid, "_analyze_audio", return_value=analyzed):
                result = beatgrid.analyze_and_write(path)
            self.assertTrue(result["written"])
            info = beatgrid.inspect_file(path)
            self.assertEqual(len(info["markers"]), 3)
            self.assertEqual(info["markers"][0]["beats_till_next"], 31)
            self.assertAlmostEqual(
                info["markers"][1]["position_s"],
                15.5,
                places=3,
            )
            self.assertEqual(info["markers"][1]["beats_till_next"], 1)
            self.assertAlmostEqual(
                info["markers"][2]["position_s"],
                16.03,
                places=3,
            )
            self.assertAlmostEqual(info["markers"][2]["bpm"], 150.0)
            self.assertAlmostEqual(
                result["tempo_segments"][0]["bpm"],
                120.0,
            )
            self.assertEqual(len(result["transitions"]), 1)
            self.assertAlmostEqual(
                result["transitions"][0]["bpm"],
                60.0 / 0.53,
                places=2,
            )

    def test_analysis_requires_serato_native_grid_first(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-beatgrid-missing-") as temp:
            path = Path(temp) / "track.mp3"
            path.write_bytes(b"\xff\xfb\x90\x00" + b"a" * 1024)
            result = beatgrid.analyze_and_write(path)
            self.assertFalse(result["ok"])
            self.assertEqual(result["reason"], "not_analyzed_by_serato")

    def test_cli_analysis_uses_neural_grid_only_for_variable_tempo(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-neural-cli-") as temp:
            path = Path(temp) / "track.mp3"
            self._write_mp3_with_beatgrid(path)
            constant = {
                "tempo": 128.0,
                "segments": [
                    {
                        "start_s": 0.0,
                        "end_s": 180.0,
                        "bpm": 128.0,
                    }
                ],
            }
            with patch.object(
                beatgrid,
                "_analyze_audio",
                return_value=constant,
            ), patch.object(
                neural_grid,
                "analyze_and_write_grid",
            ) as neural_write:
                result = beatgrid.analyze_with_neural_grid(path)
            self.assertTrue(result["ok"])
            self.assertFalse(result["dynamic"])
            self.assertFalse(result["written"])
            self.assertEqual(result["reason"], "constant_tempo")
            neural_write.assert_not_called()

            dynamic = {
                "tempo": 140.0,
                "segments": [
                    {
                        "start_s": 0.0,
                        "end_s": 60.0,
                        "bpm": 140.0,
                    },
                    {
                        "start_s": 60.0,
                        "end_s": 120.0,
                        "bpm": 150.0,
                    },
                ],
            }
            neural_result = {
                "ok": True,
                "written": True,
                "markers": [
                    {"position_s": 0.1, "beats_till_next": 140},
                    {"position_s": 60.1, "bpm": 150.0},
                ],
                "tempo_segments": [
                    {"start_s": 0.1, "end_s": 60.1, "bpm": 140.0},
                    {"start_s": 60.1, "end_s": 120.0, "bpm": 150.0},
                ],
            }
            with patch.object(
                beatgrid,
                "_analyze_audio",
                return_value=dynamic,
            ), patch.object(
                neural_grid,
                "analyze_and_write_grid",
                return_value=neural_result,
            ) as neural_write:
                result = beatgrid.analyze_with_neural_grid(path)
            self.assertTrue(result["dynamic"])
            self.assertEqual(result["markers"], 2)
            self.assertEqual(len(result["beatgrid_markers"]), 2)
            self.assertAlmostEqual(result["bpm_min"], 140.0)
            self.assertAlmostEqual(result["bpm_max"], 150.0)
            neural_write.assert_called_once()
            self.assertEqual(
                neural_write.call_args.kwargs.get("dry_run"),
                False,
            )
            self.assertEqual(
                neural_write.call_args.args[0].resolve(),
                path.resolve(),
            )


class NeuralGridTests(unittest.TestCase):
    def test_mp3_serato_offset_reads_audio_after_large_id3_tag(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-neural-offset-") as temp:
            path = Path(temp) / "large-id3.mp3"
            tag_payload = b"\x00" * 300000
            tag_size = len(tag_payload)
            header = b"ID3\x03\x00\x00" + bytes(
                (
                    (tag_size >> 21) & 0x7F,
                    (tag_size >> 14) & 0x7F,
                    (tag_size >> 7) & 0x7F,
                    tag_size & 0x7F,
                )
            )
            audio = bytearray(b"\x00" * 4096)
            audio[0:4] = b"\xff\xfb\xe0\x00"
            audio[36:40] = b"Info"
            audio[156:160] = b"Lavc"
            audio[156 + 21] = 0x24
            audio[156 + 22] = 0x00
            path.write_bytes(header + tag_payload + bytes(audio))

            info = neural_grid.mp3_serato_offset_info(path)

            self.assertTrue(info["has_xing"])
            self.assertEqual(info["sample_rate"], 44100)
            self.assertEqual(info["encoder_delay"], 576)
            self.assertAlmostEqual(
                info["offset_s"],
                (1152 + 576 + 529) / 44100,
                places=6,
            )

    @unittest.skipUnless(HAS_AUDIO_DEPS, "audio dependencies not installed")
    def test_flux_refinement_corrects_half_beat_and_integer_bpm(self) -> None:
        import numpy as np

        frames_per_second = 1000.0
        duration = 100.0
        true_phase = 0.11
        true_bpm = 150.0
        period = 60.0 / true_bpm
        flux = np.zeros(int(duration * frames_per_second), dtype=float)
        for index in range(int(duration / period) + 1):
            beat_s = true_phase + index * period
            center = int(round(beat_s * frames_per_second))
            if 2 <= center < len(flux) - 2:
                flux[center - 1 : center + 2] = 1.0
            half_center = int(
                round((beat_s + period * 0.5) * frames_per_second)
            )
            if 2 <= half_center < len(flux) - 2:
                flux[half_center - 1 : half_center + 2] = np.maximum(
                    flux[half_center - 1 : half_center + 2],
                    0.25,
                )
        segment = {
            "start_s": 0.0,
            "end_s": duration,
            "bpm": 150.08,
            "phase": (true_phase + period * 0.5) % period,
        }

        audit = neural_grid._refine_segment_with_flux(
            segment,
            flux,
            frames_per_second,
            duration,
        )

        self.assertTrue(audit["applied"])
        self.assertAlmostEqual(segment["bpm"], true_bpm, places=3)
        phase_error = (
            segment["phase"] - true_phase + period * 0.5
        ) % period - period * 0.5
        self.assertLess(abs(phase_error), 0.004)

    def test_previous_old_beat_guard_tolerates_calibrated_phase(self) -> None:
        phase = 0.21915344668759262
        bpm = 163.40100000000012
        previous, index, _period = neural_grid._previous_old_beat(
            phase,
            bpm,
            94.98338028169027,
        )

        self.assertEqual(index, 257)
        self.assertAlmostEqual(
            previous,
            phase + index * (60.0 / bpm),
            places=6,
        )

    @unittest.skipUnless(HAS_AUDIO_DEPS, "audio dependencies not installed")
    def test_window_drift_polish_recovers_slow_bpm_error(self) -> None:
        import numpy as np

        frames_per_second = 1000.0
        duration = 100.0
        true_phase = 0.11
        true_period = 0.5
        flux = np.zeros(int(duration * frames_per_second), dtype=float)
        for index in range(int(duration / true_period) + 1):
            center = int(
                round(
                    (true_phase + index * true_period)
                    * frames_per_second
                )
            )
            if 2 <= center < len(flux) - 2:
                flux[center - 1 : center + 2] = 1.0
        segment = {
            "start_s": 0.0,
            "end_s": duration,
            "bpm": 120.05,
            "phase": true_phase,
        }

        audit = neural_grid._polish_segment_flux_windows(
            segment,
            flux,
            frames_per_second,
            duration,
        )

        self.assertTrue(audit["applied"])
        self.assertAlmostEqual(segment["bpm"], 120.0, places=2)
        self.assertLess(audit["p90_after_ms"], 2.0)
        self.assertLess(abs(segment["phase"] - true_phase), 0.005)


class BeatGridDoctorTests(unittest.TestCase):
    @staticmethod
    def _synthetic_beats(
        sections: list[tuple[float, float]],
    ) -> list[float]:
        beats: list[float] = []
        cursor = 0.0
        for bpm, duration in sections:
            period = 60.0 / bpm
            count = int(duration / period)
            beats.extend(cursor + index * period for index in range(count))
            cursor += count * period
        return beats

    def test_bpm_tag_update_preserves_beatgrid_footer(self) -> None:
        encoded = beatgrid.serialize_beatgrid(
            [{"position_s": 0.25, "bpm": 120.0}],
            footer=7,
        )
        updated = bpm_tags._replace_beatgrid_bpm(encoded, 150.0)
        parsed = beatgrid.parse_beatgrid(updated)
        self.assertEqual(parsed["footer"], 7)
        self.assertAlmostEqual(parsed["markers"][-1]["bpm"], 150.0, places=3)
        payload = bpm_tags._build_geob(
            b"application/octet-stream",
            b"",
            b"Serato BeatGrid",
            encoded,
        )
        self.assertAlmostEqual(
            bpm_tags._read_geob_bpm(payload),
            120.0,
            places=3,
        )

    def test_constant_bpm_candidates_normalize_low_tempo(self) -> None:
        candidates = beatgrid_doctor._constant_bpm_candidates(
            147.0,
            73.36,
        )
        self.assertIn(147.0, candidates)
        self.assertTrue(all(value >= 90.0 for value in candidates))

    def test_constant_bpm_candidates_double_ninety_bpm(self) -> None:
        candidates = beatgrid_doctor._constant_bpm_candidates(
            90.0,
            90.0,
        )
        self.assertIn(180.0, candidates)
        self.assertTrue(all(value >= 120.0 for value in candidates))

    def test_marker_anchor_detects_later_equivalent_beat(self) -> None:
        with patch.object(
            beatgrid_doctor,
            "_early_audio_energy_ratio",
            return_value=0.47,
        ):
            self.assertTrue(
                beatgrid_doctor._marker_anchor_requires_shift(
                    Path("song.mp3"),
                    [{"position_s": 0.4630752503871918}],
                    {"position_s": 0.0598752498626709, "bpm": 147.0},
                    0.04702083333333333,
                    147.0,
                )
            )
        with patch.object(
            beatgrid_doctor,
            "_early_audio_energy_ratio",
            return_value=0.0,
        ):
            self.assertFalse(
                beatgrid_doctor._marker_anchor_requires_shift(
                    Path("song.mp3"),
                    [{"position_s": 0.4630752503871918}],
                    {"position_s": 0.0598752498626709, "bpm": 147.0},
                    0.04702083333333333,
                    147.0,
                )
            )

    def test_normalized_target_bpm_doubles_at_ninety(self) -> None:
        target = serato_sync._normalized_target_bpm(
            90.0,
            90.0,
            [90.0],
        )
        self.assertEqual(target, 180.0)

    @unittest.skipUnless(HAS_AUDIO_DEPS, "audio dependencies not installed")
    def test_beat_profile_doubles_low_tempo_to_mix_tempo(self) -> None:
        beats = self._synthetic_beats([(73.5, 90.0)])
        profile = beatgrid_doctor.analyze_beat_profile(beats)
        self.assertTrue(profile["ok"])
        self.assertEqual(profile["global_scale"], 2.0)
        self.assertAlmostEqual(profile["dominant_bpm"], 147.0, delta=0.5)

    def test_database_bpm_update_does_not_write_root_history(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-bpm-db-") as temp:
            root = Path(temp).resolve()
            master_db = root / "master.sqlite"
            root_db = root / "root.sqlite"
            master = sqlite3.connect(master_db)
            root_conn = sqlite3.connect(root_db)
            try:
                master.executescript(
                    """
                    CREATE TABLE asset (
                        id INTEGER PRIMARY KEY,
                        bpm REAL
                    );
                    CREATE TABLE history_entry (
                        portable_id TEXT,
                        bpm REAL
                    );
                    INSERT INTO asset (id, bpm) VALUES (7, 137.99);
                    INSERT INTO history_entry (portable_id, bpm)
                    VALUES ('Users/test/song.mp3', 137.99);
                    """
                )
                root_conn.executescript(
                    """
                    CREATE TABLE asset (
                        portable_id TEXT,
                        bpm REAL,
                        revision INTEGER
                    );
                    INSERT INTO asset (portable_id, bpm, revision)
                    VALUES ('Users/test/song.mp3', 137.99, 1);
                    """
                )
                master.commit()
                root_conn.commit()
            finally:
                master.close()
                root_conn.close()

            with patch.multiple(
                config,
                SERATO_MASTER_DB=master_db,
                SERATO_ROOT_DB=root_db,
            ), patch.object(
                serato_sync,
                "is_serato_running",
                return_value=False,
            ), patch.object(
                serato_sync,
                "backup_databases",
                return_value=[],
            ), patch.object(
                serato_sync,
                "_register_master_functions",
            ), patch.object(
                serato_sync,
                "_root_revision",
                return_value=9,
            ), patch.object(
                serato_sync,
                "_bump_location_revision",
            ), patch.object(
                serato_sync,
                "_sync_root_revision",
            ), patch.object(
                beatgrid_doctor,
                "_resolve_master_assets",
                return_value={
                    "/Users/test/song.mp3": [
                        (7, "Users/test/song.mp3", 137.99)
                    ]
                },
            ):
                result = beatgrid_doctor._update_database_bpms(
                    {"/Users/test/song.mp3": 138.0}
                )

            self.assertTrue(result["ok"])
            self.assertEqual(result["updated"], 1)
            self.assertEqual(result["assets"], 1)
            master = sqlite3.connect(master_db)
            root_conn = sqlite3.connect(root_db)
            try:
                self.assertEqual(
                    master.execute(
                        "SELECT bpm FROM asset WHERE id = 7"
                    ).fetchone()[0],
                    138.0,
                )
                self.assertEqual(
                    master.execute(
                        "SELECT bpm FROM history_entry"
                    ).fetchone()[0],
                    138.0,
                )
                self.assertEqual(
                    root_conn.execute(
                        "SELECT bpm FROM asset"
                    ).fetchone()[0],
                    138.0,
                )
            finally:
                master.close()
                root_conn.close()

    @unittest.skipUnless(HAS_AUDIO_DEPS, "audio dependencies not installed")
    def test_half_time_beat_points_expand_to_stable_quarter_bpm(self) -> None:
        raw_beats = [0.10 + index * 0.80 for index in range(100)]
        expanded = beatgrid_doctor._raw_beats_in_runs(
            raw_beats,
            [
                {
                    "start_s": 0.0,
                    "end_s": 80.0,
                    "grid_multiplier": 2.0,
                }
            ],
        )
        metrics = beatgrid_doctor._circular_phase_metrics(
            expanded,
            150.0,
        )
        self.assertEqual(metrics["count"], 199)
        self.assertLess(metrics["median_abs_ms"], 2.0)
        self.assertLess(metrics["p90_abs_ms"], 2.0)

    @unittest.skipUnless(HAS_AUDIO_DEPS, "audio dependencies not installed")
    def test_spectral_phase_uses_global_audio_time(self) -> None:
        import numpy as np

        bpm = 120.0
        period = 60.0 / bpm
        base_s = 71.37
        start_s = 72.0
        end_s = 76.0
        frames_per_second = 100.0
        curves = {
            name: np.zeros(600, dtype=float)
            for name in ("kick", "mid", "hat", "full")
        }
        true_phase = 0.05
        cursor = start_s + true_phase
        while cursor <= end_s:
            index = int(round((cursor - base_s) * frames_per_second))
            if 0 <= index < 599:
                for curve in curves.values():
                    curve[index] = 1.0
                    curve[index + 1] = 1.0
            cursor += period
        bank = {
            "curves": curves,
            "weights": {
                "kick": 2.0,
                "mid": 1.0,
                "hat": 1.0,
                "full": 2.0,
            },
            "frames_per_second": frames_per_second,
            "base_s": base_s,
            "start_s": start_s,
            "end_s": end_s,
        }
        result = beatgrid_doctor._spectral_phase_for_bpm(bank, bpm)
        self.assertTrue(result["good"])
        self.assertAlmostEqual(result["phase_s"], true_phase, delta=0.004)
        peak_score = beatgrid_doctor._spectral_score_for_phase(
            bank,
            bpm,
            true_phase,
        )
        off_score = beatgrid_doctor._spectral_score_for_phase(
            bank,
            bpm,
            true_phase + period * 0.5,
        )
        self.assertGreater(
            peak_score["score"],
            off_score["score"]
            + beatgrid_doctor.SPECTRAL_OVERRIDE_MARGIN,
        )

    @unittest.skipUnless(HAS_AUDIO_DEPS, "audio dependencies not installed")
    def test_red_band_peak_phase_finds_low_frequency_peak(self) -> None:
        import wave
        import numpy as np

        sample_rate = 22050
        duration = 16.0
        bpm = 132.0
        period = 60.0 / bpm
        true_phase = 0.12
        times = np.arange(int(sample_rate * duration)) / sample_rate
        samples = np.zeros_like(times)
        pulse_index = 0
        while true_phase + pulse_index * period < duration:
            center = true_phase + pulse_index * period
            indices = np.where(np.abs(times - center) < 0.08)[0]
            local = times[indices] - center
            samples[indices] += (
                np.exp(-0.5 * (local / 0.012) ** 2)
                * np.sin(2.0 * np.pi * 180.0 * local)
            )
            pulse_index += 1
        pcm = (
            samples / np.max(np.abs(samples)) * 0.8 * 32767.0
        ).astype("<i2")
        with tempfile.TemporaryDirectory(prefix="ncm-red-peak-") as temp:
            path = Path(temp) / "pulse.wav"
            with wave.open(str(path), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(sample_rate)
                handle.writeframes(pcm.tobytes())
            result = beatgrid_doctor._red_band_peak_phase(
                path,
                2.0,
                14.0,
                bpm,
            )
        self.assertTrue(result["good"])
        self.assertAlmostEqual(result["phase_s"], true_phase, delta=0.004)

    def test_constant_phase_alignment_compares_marker_phase(self) -> None:
        offset = 0.051
        reference = {"position_s": 0.250 + offset, "bpm": 120.0}
        aligned = {"position_s": 0.258 + offset, "bpm": 120.0}
        misaligned = {"position_s": 0.340 + offset, "bpm": 120.0}
        good = beatgrid_doctor._constant_phase_alignment_metrics(
            [aligned],
            reference,
            offset,
            120.0,
        )
        bad = beatgrid_doctor._constant_phase_alignment_metrics(
            [misaligned],
            reference,
            offset,
            120.0,
        )
        self.assertTrue(good["good"])
        self.assertFalse(bad["good"])
        self.assertAlmostEqual(good["median_abs_ms"], 8.0, places=2)

    @unittest.skipUnless(HAS_AUDIO_DEPS, "audio dependencies not installed")
    def test_beat_profile_handles_constant_variable_and_octave(self) -> None:
        constant = beatgrid_doctor.analyze_beat_profile(
            self._synthetic_beats([(160.0, 90.0)])
        )
        self.assertTrue(constant["ok"])
        self.assertFalse(constant["variable"])
        self.assertAlmostEqual(constant["dominant_bpm"], 160.0, delta=0.5)

        variable = beatgrid_doctor.analyze_beat_profile(
            self._synthetic_beats([(150.0, 55.0), (160.0, 55.0)])
        )
        self.assertTrue(variable["ok"])
        self.assertTrue(variable["variable"])
        self.assertGreaterEqual(len(variable["tempo_path"]), 2)
        self.assertLessEqual(min(variable["tempo_path"]), 150.5)
        self.assertGreaterEqual(max(variable["tempo_path"]), 159.5)

        octave = beatgrid_doctor.analyze_beat_profile(
            self._synthetic_beats([(75.0, 55.0), (150.0, 55.0)])
        )
        self.assertTrue(octave["ok"])
        self.assertFalse(octave["variable"])
        self.assertAlmostEqual(octave["dominant_bpm"], 150.0, delta=1.0)

    @unittest.skipUnless(HAS_AUDIO_DEPS, "audio dependencies not installed")
    def test_anchor_markers_align_long_track_within_serato_limit(self) -> None:
        beats = self._synthetic_beats([(160.0, 420.0)])
        profile = beatgrid_doctor.analyze_beat_profile(beats)
        grid_runs = beatgrid_doctor._grid_runs(
            profile["runs"],
            beats,
        )
        markers = beatgrid_doctor._build_anchor_markers(
            grid_runs,
            profile["dominant_bpm"],
            0.051,
        )
        metrics = beatgrid_doctor._alignment_metrics(
            markers,
            beats,
            0.051,
        )
        self.assertLessEqual(len(markers), beatgrid.MAX_MARKERS)
        self.assertTrue(metrics["ok"])
        self.assertLess(metrics["median_abs_ms"], 2.0)
        self.assertLess(metrics["p90_abs_ms"], 20.0)


class UIPipelineTests(unittest.TestCase):
    def test_snapshot_plan_and_ack_without_serato_db_writes(self) -> None:
        names = (
            "STATE_DIR",
            "SERATO_MASTER_DB",
            "SERATO_ROOT_DB",
            "PENDING_SERATO_FILE",
            "LOG_DIR",
        )
        original = {name: getattr(config, name) for name in names}
        original_lock = serato_sync.SERATO_WRITE_LOCK_FILE
        original_state = serato_sync.NEW_IMPORT_STATE_FILE
        original_running = serato_sync.is_serato_running
        try:
            with tempfile.TemporaryDirectory(prefix="ncm-ui-plan-") as temp:
                root = Path(temp).resolve()
                state_dir = root / "state"
                state_dir.mkdir()
                music_dir = root / "tracks"
                music_dir.mkdir()
                existing = music_dir / "existing.mp3"
                existing.write_bytes(b"ID3" + b"a" * 100)
                incoming = music_dir / "incoming.mp3"
                incoming.write_bytes(b"ID3" + b"b" * 100)
                db_path = root / "master.sqlite"
                conn = sqlite3.connect(db_path)
                conn.executescript(
                    """
                    CREATE TABLE asset (
                        id INTEGER PRIMARY KEY,
                        location_id INTEGER,
                        portable_id TEXT,
                        file_name TEXT,
                        name TEXT,
                        artist TEXT,
                        bpm REAL,
                        analysis_flags INTEGER,
                        is_missing INTEGER
                    );
                    CREATE TABLE container (
                        id INTEGER PRIMARY KEY,
                        parent_id INTEGER,
                        name TEXT,
                        type INTEGER,
                        expanded INTEGER
                    );
                    CREATE TABLE location_container (
                        id INTEGER PRIMARY KEY,
                        container_id INTEGER,
                        location_id INTEGER
                    );
                    CREATE TABLE container_asset (
                        location_container_id INTEGER,
                        asset_id INTEGER
                    );
                    """
                )
                conn.execute(
                    "INSERT INTO container VALUES (5, NULL, 'root', 0, 0)"
                )
                conn.execute(
                    "INSERT INTO container VALUES (85, 5, 'hiphop\u4e2d\u6587', 1, 1)"
                )
                conn.execute(
                    "INSERT INTO container VALUES (90, 85, 'hiphop(ch 121-150)', 1, 1)"
                )
                conn.execute(
                    "INSERT INTO container VALUES (114, 5, '\u65b0\u6b4c\u5b58\u653e', 1, 1)"
                )
                conn.execute(
                    "INSERT INTO location_container VALUES (95, 90, 2)"
                )
                conn.execute(
                    "INSERT INTO location_container VALUES (116, 114, 2)"
                )
                portable_existing = str(existing).lstrip("/")
                conn.execute(
                    """
                    INSERT INTO asset VALUES
                    (1, 2, ?, 'existing.mp3', '\u6d4b\u8bd5\u6b4c\u66f2', '\u9a6c\u601d\u552f', 130.0, 31, 0)
                    """,
                    (portable_existing,),
                )
                conn.execute(
                    "INSERT INTO container_asset VALUES (116, 1)"
                )
                conn.commit()
                conn.close()

                pending_file = state_dir / "pending_serato.json"
                pending_file.write_text(
                    json.dumps(
                        [{"file_path": str(incoming)}],
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                state_file = state_dir / "serato_new_imports.json"
                state_file.write_text(
                    json.dumps(
                        {portable_existing: {"imported_at": 1}},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )

                config.STATE_DIR = state_dir
                config.SERATO_MASTER_DB = db_path
                config.SERATO_ROOT_DB = root / "root.sqlite"
                config.PENDING_SERATO_FILE = pending_file
                config.LOG_DIR = root / "logs"
                serato_sync.SERATO_WRITE_LOCK_FILE = state_dir / "lock"
                serato_sync.NEW_IMPORT_STATE_FILE = state_file
                serato_sync.is_serato_running = lambda: True

                snapshot = serato_sync.ui_pipeline_snapshot()
                self.assertEqual(snapshot["item_count"], 2)
                self.assertEqual(snapshot["import_needed_count"], 1)
                self.assertEqual(snapshot["analysis_needed_count"], 1)
                self.assertNotIn("groups", snapshot)
                self.assertNotIn("crate_needed_count", snapshot)
                self.assertNotIn("unclassified", snapshot)
                self.assertFalse(snapshot["complete"])

                result = serato_sync.acknowledge_ui_batch(
                    snapshot["items"],
                    snapshot["unresolved"],
                )
                self.assertEqual(result["remaining_pending"], 0)
                after = serato_sync.ui_pipeline_snapshot()
                self.assertEqual(after["item_count"], 0)
                self.assertTrue(after["complete"])
        finally:
            for name, value in original.items():
                setattr(config, name, value)
            serato_sync.SERATO_WRITE_LOCK_FILE = original_lock
            serato_sync.NEW_IMPORT_STATE_FILE = original_state
            serato_sync.is_serato_running = original_running


class BackgroundWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        watcher._reset_closed_batch_tracking()
        watcher._serato_closed_since = None
        watcher._serato_retry_after = 0.0
        watcher._serato_worker_thread = None

    def tearDown(self) -> None:
        watcher._reset_closed_batch_tracking()
        watcher._serato_closed_since = None
        watcher._serato_retry_after = 0.0
        watcher._serato_worker_thread = None

    @staticmethod
    def _immediate_thread_factory(created: list[object]):
        class ImmediateThread:
            def __init__(self, *args, target=None, **kwargs):
                self.target = target
                self.started = False

            def start(self) -> None:
                self.started = True
                if self.target is not None:
                    self.target()

            def is_alive(self) -> bool:
                return False

        def factory(*args, **kwargs):
            thread = ImmediateThread(*args, **kwargs)
            created.append(thread)
            return thread

        return factory

    def test_closed_serato_batches_downloads_before_one_analysis(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-bg-batch-") as temp:
            root = Path(temp).resolve()
            ncm = root / "netease"
            radio = ncm / "radio"
            meta = ncm / "meta"
            output = root / "output"
            state = root / "state"
            for folder in (ncm, radio, meta, output, state):
                folder.mkdir(parents=True, exist_ok=True)

            pending_file = state / "pending_serato.json"
            queue_file = state / "background_queue.json"
            status_file = state / "background_status.json"
            source_file = ncm / "downloading.ncm"
            source_file.write_bytes(b"n" * 100)

            imported_batches: list[list[dict[str, object]]] = []

            def fake_import(pending):
                imported = [
                    {
                        "portable_id": Path(item["file_path"]).stem,
                        "file_path": item["file_path"],
                    }
                    for item in pending
                ]
                imported_batches.append(imported)
                return imported, []

            helper = MagicMock(return_value={"ok": True})
            finalize = MagicMock(
                return_value={
                    "ok": True,
                    "bpm_result": "bpm_fixed_0",
                    "crate_result": "organized_2_duplicates_0_skipped_0",
                    "unresolved": [],
                }
            )
            analysis_states = iter(
                [
                    {
                        "p1": {"bpm": 0.0, "analysis_flags": 0, "is_missing": 0},
                        "p2": {"bpm": 0.0, "analysis_flags": 0, "is_missing": 0},
                    },
                    {
                        "p1": {"bpm": 128.0, "analysis_flags": 31, "is_missing": 0},
                        "p2": {"bpm": 130.0, "analysis_flags": 31, "is_missing": 0},
                    },
                ]
            )
            analysis = MagicMock(side_effect=lambda _ids: next(analysis_states))
            created_threads: list[object] = []
            clock = {"now": 100.0}
            fake_time = types.SimpleNamespace(
                monotonic=lambda: clock["now"],
                time=real_time.time,
                sleep=lambda _seconds: None,
            )

            with patch.multiple(
                config,
                NCM_DIR=ncm,
                RADIO_DIR=radio,
                META_DIR=meta,
                OUTPUT_DIR=output,
                STATE_DIR=state,
                PENDING_SERATO_FILE=pending_file,
            ), patch.object(
                serato_sync,
                "BACKGROUND_QUEUE_FILE",
                queue_file,
            ), patch.object(
                serato_sync,
                "PENDING_QUEUE_LOCK_FILE",
                state / "pending.lock",
            ), patch.object(
                serato_sync,
                "SERATO_WRITE_LOCK_FILE",
                state / "serato-write.lock",
            ), patch.object(
                watcher,
                "BACKGROUND_STATUS_FILE",
                status_file,
            ), patch.object(
                watcher,
                "time",
                fake_time,
            ), patch.object(
                watcher,
                "threading",
                types.SimpleNamespace(
                    Thread=self._immediate_thread_factory(created_threads)
                ),
            ), patch.object(
                serato_sync,
                "is_serato_running",
                return_value=False,
            ), patch.object(
                serato_sync,
                "_import_tracks_to_serato",
                side_effect=fake_import,
            ), patch.object(
                watcher,
                "_run_analyzer_helper",
                helper,
            ), patch.object(
                serato_sync,
                "analysis_state_for_portable_ids",
                analysis,
            ), patch.object(
                serato_sync,
                "finalize_background_imports",
                finalize,
            ):
                serato_sync.add_pending(
                    {"file_path": str(ncm / "p1.mp3")}
                )
                watcher._ensure_serato_worker()
                self.assertEqual(created_threads, [])
                self.assertEqual(helper.call_count, 0)
                collecting = json.loads(
                    status_file.read_text(encoding="utf-8")
                )
                self.assertEqual(collecting["phase"], "collecting")
                self.assertEqual(collecting["batch_count"], 1)

                clock["now"] = 106.0
                source_file.write_bytes(b"n" * 200)
                serato_sync.add_pending(
                    {"file_path": str(ncm / "p2.mp3")}
                )
                watcher._ensure_serato_worker()
                self.assertEqual(created_threads, [])
                self.assertEqual(helper.call_count, 0)
                collecting = json.loads(
                    status_file.read_text(encoding="utf-8")
                )
                self.assertEqual(collecting["batch_count"], 2)
                self.assertGreater(collecting["batch_wait_seconds"], 11.0)

                clock["now"] = 114.0
                watcher._ensure_serato_worker()
                self.assertEqual(created_threads, [])
                self.assertEqual(helper.call_count, 0)

                clock["now"] = 118.1
                watcher._ensure_serato_worker()
                self.assertEqual(len(created_threads), 1)
                self.assertTrue(created_threads[0].started)
                self.assertEqual(len(imported_batches), 1)
                self.assertEqual(
                    {item["portable_id"] for item in imported_batches[0]},
                    {"p1", "p2"},
                )
                helper.assert_called_once_with({"p1", "p2"})
                finalize.assert_called_once_with({"p1", "p2"})
                self.assertEqual(
                    json.loads(pending_file.read_text(encoding="utf-8")),
                    [],
                )
                self.assertEqual(
                    json.loads(queue_file.read_text(encoding="utf-8")),
                    [],
                )
                completed = json.loads(
                    status_file.read_text(encoding="utf-8")
                )
                self.assertEqual(completed["phase"], "complete")

    def test_background_finalize_accepts_beatgrid_doctor(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-bg-grid-") as temp:
            root = Path(temp).resolve()
            state = root / "state"
            state.mkdir()
            track = root / "new-song.mp3"
            track.write_bytes(b"ID3" + b"a" * 100)
            (root / "beatgrid_doctor.py").write_text(
                "print('{}')\n",
                encoding="utf-8",
            )
            payload = {
                "ok": True,
                "backup_root": str(root / "backup"),
                "summary": {
                    "rewritten": 1,
                    "variable": 0,
                    "bpm_updated_db": 1,
                },
                "results": [
                    {
                        "ok": True,
                        "path": str(track),
                        "written": True,
                        "status": "rewritten",
                    }
                ],
            }
            fake_proc = types.SimpleNamespace(
                returncode=0,
                stdout="01/01 new-song.mp3 ok=True\n"
                + json.dumps(payload),
                stderr="",
            )
            portable_id = str(track.resolve()).lstrip("/")
            with patch.multiple(
                config,
                PROJECT_DIR=root,
                STATE_DIR=state,
                ANALYSIS_PYTHON=Path("/usr/bin/python3"),
                BEATGRID_QUALITY_FILE=state / "beatgrid_quality.json",
            ), patch.object(
                serato_sync,
                "is_serato_running",
                return_value=False,
            ), patch.object(
                serato_sync.subprocess,
                "run",
                return_value=fake_proc,
            ) as runner:
                result = serato_sync.repair_beatgrids_for_ids(
                    {portable_id}
                )

            self.assertTrue(result["ok"])
            self.assertTrue(result["invoked"])
            self.assertEqual(result["written"], 1)
            self.assertEqual(result["bpm_updated"], 1)
            self.assertEqual(result["variable"], 0)
            command = runner.call_args.args[0]
            self.assertIn("beatgrid_doctor.py", " ".join(command))
            self.assertIn("--apply", command)
            self.assertIn("--json", command)
            self.assertNotIn("--auto-only", command)
            self.assertIn(str(track), command)

    def test_open_serato_bypasses_closed_batch_wait(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-bg-open-wait-") as temp:
            status_file = Path(temp) / "background_status.json"
            created_threads: list[object] = []
            with patch.object(watcher, "BACKGROUND_STATUS_FILE", status_file), \
                    patch.object(
                        watcher,
                        "threading",
                        types.SimpleNamespace(
                            Thread=self._immediate_thread_factory(
                                created_threads
                            )
                        ),
                    ), \
                    patch.object(
                        serato_sync,
                        "pending_sync_count",
                        return_value=1,
                    ), \
                    patch.object(
                        serato_sync,
                        "background_queue_count",
                        return_value=1,
                    ), \
                    patch.object(
                        serato_sync,
                        "is_serato_running",
                        return_value=True,
                    ), \
                    patch.object(
                        serato_sync,
                        "hot_import_pending",
                        return_value={
                            "ok": True,
                            "imported": [
                                {
                                    "portable_id": "p1",
                                    "file_path": "/tmp/p1.mp3",
                                }
                            ],
                            "failed": [],
                        },
                    ) as hot_import:
                watcher._ensure_serato_worker()
                self.assertEqual(len(created_threads), 1)
                hot_import.assert_called_once()

    def test_open_serato_hot_import_only(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-bg-open-") as temp:
            status_file = Path(temp) / "background_status.json"
            with patch.object(watcher, "BACKGROUND_STATUS_FILE", status_file), \
                    patch.object(serato_sync, "pending_sync_count", return_value=1), \
                    patch.object(serato_sync, "background_queue_count", return_value=1), \
                    patch.object(serato_sync, "is_serato_running", return_value=True), \
                    patch.object(
                        serato_sync,
                        "hot_import_pending",
                        return_value={
                            "ok": True,
                            "imported": [{"portable_id": "p1", "file_path": "/tmp/p1.mp3"}],
                            "failed": [],
                        },
                    ) as hot_import:
                ok = watcher._run_serato_round()
                self.assertTrue(ok)
                hot_import.assert_called_once()
            status = json.loads(status_file.read_text(encoding="utf-8"))
            self.assertEqual(status["phase"], "imported_open")

    def test_closed_serato_runs_native_analysis_and_finalizes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-bg-closed-") as temp:
            status_file = Path(temp) / "background_status.json"
            helper = MagicMock(return_value={"ok": True})
            finalize = MagicMock(
                return_value={
                    "ok": True,
                    "bpm_result": "bpm_fixed_0",
                    "crate_result": "organized_1_duplicates_0_skipped_0",
                    "unresolved": [],
                }
            )
            with patch.object(watcher, "BACKGROUND_STATUS_FILE", status_file), \
                    patch.object(watcher, "_run_analyzer_helper", helper), \
                    patch.object(serato_sync, "pending_sync_count", return_value=0), \
                    patch.object(
                        serato_sync,
                        "background_queue_entries",
                        return_value=[{"portable_id": "p1", "file_path": "/tmp/p1.mp3"}],
                    ), \
                    patch.object(serato_sync, "background_queue_count", return_value=0), \
                    patch.object(serato_sync, "is_serato_running", return_value=False), \
                    patch.object(
                        serato_sync,
                        "analysis_state_for_portable_ids",
                        side_effect=[
                            {"p1": {"bpm": 0.0, "analysis_flags": 0, "is_missing": 0}},
                            {"p1": {"bpm": 130.0, "analysis_flags": 31, "is_missing": 0}},
                        ],
                    ), \
                    patch.object(serato_sync, "finalize_background_imports", finalize), \
                    patch.object(serato_sync, "remove_background_entries") as remove:
                ok = watcher._run_serato_round()
                self.assertTrue(ok)
                helper.assert_called_once_with({"p1"})
                finalize.assert_called_once_with({"p1"})
                remove.assert_called_once_with({"p1"})
            status = json.loads(status_file.read_text(encoding="utf-8"))
            self.assertEqual(status["phase"], "complete")

    def test_missing_permission_keeps_queue_for_retry(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-bg-perm-") as temp:
            status_file = Path(temp) / "background_status.json"
            with patch.object(watcher, "BACKGROUND_STATUS_FILE", status_file), \
                    patch.object(
                        watcher,
                        "_run_analyzer_helper",
                        return_value={"ok": False, "reason": "needs_accessibility"},
                    ), \
                    patch.object(serato_sync, "pending_sync_count", return_value=0), \
                    patch.object(
                        serato_sync,
                        "background_queue_entries",
                        return_value=[{"portable_id": "p1", "file_path": "/tmp/p1.mp3"}],
                    ), \
                    patch.object(serato_sync, "background_queue_count", return_value=1), \
                    patch.object(serato_sync, "is_serato_running", return_value=False), \
                    patch.object(
                        serato_sync,
                        "analysis_state_for_portable_ids",
                        return_value={"p1": {"bpm": 0.0, "analysis_flags": 0, "is_missing": 0}},
                    ):
                ok = watcher._run_serato_round()
                self.assertFalse(ok)
            status = json.loads(status_file.read_text(encoding="utf-8"))
            self.assertEqual(status["phase"], "needs_permissions")
            self.assertEqual(status["queue_count"], 1)

    def test_analysis_progress_accepts_ready_flags_24(self) -> None:
        with patch.object(
            serato_sync,
            "analysis_state_for_portable_ids",
            return_value={
                "p1": {
                    "bpm": 134.0,
                    "analysis_flags": 24,
                    "is_missing": 0,
                },
                "p2": {
                    "bpm": 0.0,
                    "analysis_flags": 8,
                    "is_missing": 0,
                },
            },
        ):
            complete, incomplete, _state = watcher._analysis_progress(
                {"p1", "p2"}
            )
        self.assertEqual(complete, {"p1"})
        self.assertEqual(incomplete, {"p2"})

    def test_background_finalize_accepts_ready_flags_24(self) -> None:
        with patch.object(
            serato_sync,
            "is_serato_running",
            return_value=False,
        ), patch.object(
            serato_sync,
            "analysis_state_for_portable_ids",
            return_value={
                "p1": {
                    "bpm": 134.0,
                    "analysis_flags": 24,
                    "is_missing": 0,
                }
            },
        ), patch.object(
            serato_sync,
            "repair_beatgrids_for_ids",
            return_value={
                "ok": True,
                "invoked": False,
                "reason": "nothing_to_repair",
            },
        ) as repair, patch.object(
            serato_sync,
            "serato_write_lock",
        ), patch.object(
            serato_sync,
            "double_low_bpm_in_new_crate",
            return_value="nothing_to_fix",
        ), patch.object(
            serato_sync,
            "_load_new_import_state",
            return_value={},
        ), patch.object(
            serato_sync,
            "_save_new_import_state",
        ):
            result = serato_sync.finalize_background_imports({"p1"})
        self.assertTrue(result["ok"])
        self.assertNotIn("crate_result", result)
        repair.assert_called_once_with({"p1"})

    def test_finalize_doubles_bpm_before_beatgrid_repair(self) -> None:
        calls: list[str] = []

        def normalize(**_kwargs: object) -> str:
            calls.append("bpm")
            return "bpm_fixed_1"

        def repair(_portable_ids: set[str]) -> dict[str, object]:
            calls.append("grid")
            return {
                "ok": True,
                "invoked": False,
                "reason": "nothing_to_repair",
            }

        ready = {
            "p1": {
                "bpm": 72.0,
                "analysis_flags": 24,
                "is_missing": 0,
            }
        }
        with patch.object(
            serato_sync,
            "is_serato_running",
            return_value=False,
        ), patch.object(
            serato_sync,
            "analysis_state_for_portable_ids",
            side_effect=[
                ready,
                {
                    "p1": {
                        "bpm": 144.0,
                        "analysis_flags": 24,
                        "is_missing": 0,
                    }
                },
            ],
        ), patch.object(
            serato_sync,
            "serato_write_lock",
        ), patch.object(
            serato_sync,
            "double_low_bpm_in_new_crate",
            side_effect=normalize,
        ), patch.object(
            serato_sync,
            "repair_beatgrids_for_ids",
            side_effect=repair,
        ), patch.object(
            serato_sync,
            "_load_new_import_state",
            return_value={},
        ), patch.object(
            serato_sync,
            "_save_new_import_state",
        ):
            result = serato_sync.finalize_background_imports({"p1"})
        self.assertTrue(result["ok"])
        self.assertEqual(calls, ["bpm", "grid"])
        self.assertNotIn("crate_result", result)

    def test_auto_finish_runs_bpm_then_beatgrid_without_crate_classification(
        self,
    ) -> None:
        calls: list[str] = []

        def normalize(**_kwargs: object) -> str:
            calls.append("bpm")
            return "bpm_fixed_1"

        def repair(portable_ids: set[str]) -> dict[str, object]:
            calls.append("grid:" + ",".join(sorted(portable_ids)))
            return {"ok": True, "invoked": True, "written": 1}

        saved: list[dict[str, object]] = []

        def save_state(value: dict[str, object]) -> None:
            saved.append(json.loads(json.dumps(value)))

        with patch.object(
            serato_sync,
            "is_serato_running",
            return_value=False,
        ), patch.object(
            serato_sync,
            "_pending_new_imports",
            return_value={"p1"},
        ) as pending_call, patch.object(
            serato_sync,
            "serato_write_lock",
        ), patch.object(
            serato_sync,
            "double_low_bpm_in_new_crate",
            side_effect=normalize,
        ), patch.object(
            serato_sync,
            "repair_beatgrids_for_ids",
            side_effect=repair,
        ), patch.object(
            serato_sync,
            "_remove_staging_crate_unlocked",
            return_value=True,
        ), patch.object(
            serato_sync,
            "_reconcile_unresolved_new_imports_unlocked",
            return_value=0,
        ), patch.object(
            serato_sync,
            "auto_pipeline_status",
            return_value={"ok": True},
        ), patch.object(
            serato_sync,
            "_load_new_import_state",
            return_value={"p1": {"imported_at": 1}},
        ), patch.object(
            serato_sync,
            "_save_new_import_state",
            side_effect=save_state,
        ):
            result = serato_sync.auto_finish_pending()
        self.assertTrue(result["ok"])
        self.assertEqual(calls, ["bpm", "grid:p1"])
        pending_call.assert_called_once_with("bpm_processed_at")
        self.assertNotIn("crate_result", result)
        self.assertTrue(saved)
        record = saved[-1]["p1"]
        self.assertIn("bpm_processed_at", record)
        self.assertNotIn("crate_organized_at", record)
        self.assertNotIn("crate_unclassified", record)

    def test_legacy_language_crate_helpers_are_removed(self) -> None:
        for name in (
            "organize_crates_by_language_bpm",
            "_artist_uses_chinese_crate",
            "_bpm_child_name",
            "double_low_bpm_in_crate_trees",
            "move_low_bpm_from_70100_crates",
        ):
            self.assertFalse(hasattr(serato_sync, name), name)


class P0P1FeatureTests(unittest.TestCase):
    def test_energy_calibration_interpolates_and_wires_cache(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-calibration-") as temp:
            root = Path(temp)
            calibration_path = root / "calibration.json"
            anchors = {}
            band_specs = (
                ("1", 0.30, 0.20, 10, "1"),
                ("2", 0.45, 0.40, 10, "2"),
                ("3", 0.55, 0.60, 10, "mid"),
                ("4", 0.70, 0.80, 10, "4"),
                ("5", 0.85, 0.95, 9, "5"),
            )
            for band, raw, target, count, stored_band in band_specs:
                for index in range(count):
                    anchors[f"band-{band}-{index}"] = {
                        "path": f"band-{band}-{index}",
                        "raw_energy": raw,
                        "target_energy": target,
                        "band": stored_band,
                    }
            energy_calibration._save(
                {
                    "version": 1,
                    "revision": 1,
                    "anchors": anchors,
                },
                calibration_path,
            )
            inactive_value, inactive_detail = energy_calibration.apply(
                0.48,
                calibration_path,
            )
            self.assertAlmostEqual(inactive_value, 0.48, places=4)
            self.assertFalse(inactive_detail["applied"])
            self.assertEqual(inactive_detail["anchor_count"], 49)
            self.assertEqual(inactive_detail["remaining"], 1)

            anchors["band-5-9"] = {
                "path": "band-5-9",
                "raw_energy": 0.85,
                "target_energy": 0.95,
                "band": "5",
            }
            energy_calibration._save(
                {
                    "version": 1,
                    "revision": 2,
                    "anchors": anchors,
                },
                calibration_path,
            )
            value, detail = energy_calibration.apply(
                0.48,
                calibration_path,
            )
            self.assertAlmostEqual(value, 0.46, places=4)
            self.assertTrue(detail["applied"])
            self.assertEqual(
                detail["counts"],
                {"1": 10, "2": 10, "3": 10, "4": 10, "5": 10},
            )
            self.assertNotEqual(
                energy_calibration.signature(calibration_path),
                "0",
            )

            track = root / "track.mp3"
            track.write_bytes(b"audio")
            cache = energy.EnergyCache(
                root / "energy_cache.json",
                calibration_file=calibration_path,
            )
            cache.update(
                track,
                128.0,
                {
                    "profile_version": energy.PROFILE_VERSION,
                    "audio_part": 0.48,
                    "content_energy": 0.48,
                    "acoustic_energy": 0.60,
                    "rms_db": -10.0,
                    "onset": 1.0,
                    "centroid": 1200.0,
                    "model_used": True,
                    "model_backend": energy.ESSENTIA_BACKEND,
                },
            )
            profile = cache.get_profile(track, 128.0)
            self.assertAlmostEqual(profile["energy"], 0.46, places=3)
            self.assertTrue(profile["calibration"]["applied"])

    def test_energy_calibration_requires_all_five_bands(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-calibration-five-") as temp:
            calibration_path = Path(temp) / "calibration.json"
            anchors = {}
            for index in range(50):
                band = str((index % 4) + 1)
                anchors[str(index)] = {
                    "path": str(index),
                    "raw_energy": 0.30 + 0.10 * (int(band) - 1),
                    "target_energy": energy_calibration.BAND_TARGETS[band],
                    "band": band,
                }
            energy_calibration._save(
                {
                    "version": 1,
                    "revision": 1,
                    "anchors": anchors,
                },
                calibration_path,
            )
            value, detail = energy_calibration.apply(0.50, calibration_path)
            self.assertAlmostEqual(value, 0.50, places=4)
            self.assertFalse(detail["applied"])
            self.assertEqual(detail["anchor_count"], 50)
            self.assertEqual(detail["missing_bands"], ["5"])
            self.assertEqual(detail["reason"], "missing_band")

    def test_recommendation_feedback_changes_pair_score(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-feedback-") as temp:
            path = Path(temp) / "feedback.json"
            good = recommendation_feedback.record(
                "from-a",
                "to-b",
                "good",
                path=path,
            )
            self.assertGreater(good["adjustment"]["value"], 0.0)
            bad = recommendation_feedback.record(
                "from-a",
                "to-b",
                "bad",
                path=path,
            )
            self.assertLess(bad["adjustment"]["value"], 0.0)
            block = recommendation_feedback.record(
                "from-a",
                "to-b",
                "block",
                path=path,
            )
            self.assertLessEqual(block["adjustment"]["value"], -0.40)
            self.assertIn(
                "不要",
                recommendation_feedback.explanation(
                    "from-a",
                    "to-b",
                    path=path,
                ),
            )

    @unittest.skipUnless(HAS_AUDIO_DEPS, "analysis dependencies required")
    def test_energy_worker_uses_isolated_helper(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-energy-worker-") as temp:
            root = Path(temp)
            track = root / "track.mp3"
            track.write_bytes(b"audio")
            cache = energy.EnergyCache(root / "energy_cache.json")
            worker = recommendations.EnergyWorker(cache, max_items=1)
            analysis = {
                "profile_version": energy.PROFILE_VERSION,
                "audio_part": 0.71,
                "content_energy": 0.71,
                "acoustic_energy": 0.65,
                "semantic_energy": 0.72,
                "essentia_energy": 0.72,
                "rms_db": -9.0,
                "onset": 1.0,
                "centroid": 1500.0,
                "style": "trap",
                "inferred_style": "trap",
                "style_confidence": 0.8,
                "embedding": [0.1, 0.2],
                "features": {},
                "model_used": True,
                "model_backend": energy.ESSENTIA_BACKEND,
            }
            with patch.object(
                recommendations,
                "_energy_helper_batch",
                return_value=[analysis],
            ) as helper, patch.object(
                recommendations,
                "_write_energy_backfill_status",
            ), patch.object(
                task_center,
                "energy_control",
                return_value={"paused": False},
            ), patch.object(
                recommendations.serato_process,
                "is_serato_running",
                return_value=False,
            ):
                worker.start()
                worker.enqueue(
                    [(str(track), 128.0, "")],
                    mode="priority",
                    total=1,
                    missing_count=1,
                )
                deadline = real_time.time() + 5.0
                while real_time.time() < deadline:
                    if (
                        not cache.is_profile_missing(track)
                        and not worker.is_busy()
                    ):
                        break
                    real_time.sleep(0.02)
                worker.stop()
                worker._thread.join(timeout=2.0)
            self.assertFalse(cache.is_profile_missing(track))
            self.assertEqual(helper.call_count, 1)
            self.assertEqual(
                cache.get_profile(track, 128.0)["style"],
                "trap",
            )

    def test_task_center_aggregates_and_pause_control(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-task-center-") as temp:
            root = Path(temp)
            (root / "background_status.json").write_text(
                json.dumps(
                    {
                        "phase": "idle",
                        "title": "后台监听运行中",
                        "detail": "已转换 2 首",
                        "busy": False,
                        "updated_at": 10.0,
                    }
                ),
                encoding="utf-8",
            )
            energy_file = root / "energy_backfill.json"
            energy_file.write_text(
                json.dumps(
                    {
                        "state": "analyzing",
                        "running": True,
                        "total": 10,
                        "analyzed": 3,
                        "remaining": 7,
                        "current_file": "a.mp3",
                        "updated_at": 11.0,
                    }
                ),
                encoding="utf-8",
            )
            with patch.multiple(
                config,
                STATE_DIR=root,
                ENERGY_BACKFILL_FILE=energy_file,
                ENERGY_BACKFILL_CONTROL_FILE=root / "control.json",
                TASK_CENTER_FILE=root / "task_center.json",
                BEATGRID_QUALITY_FILE=root / "beatgrid_quality.json",
            ):
                task_center.set_energy_paused(True)
                payload = task_center.snapshot()
            ids = {task["id"] for task in payload["tasks"]}
            self.assertIn("new_song_pipeline", ids)
            self.assertIn("energy_backfill", ids)
            self.assertTrue(payload["energy_paused"])
            energy_task = next(
                task
                for task in payload["tasks"]
                if task["id"] == "energy_backfill"
            )
            self.assertTrue(energy_task["paused"])

    def test_session_summary_exposes_timeline(self) -> None:
        tracks = [
            {
                "title": "A",
                "artist": "One",
                "bpm": 140.0,
                "energy": 0.55,
                "style": "trap",
                "style_display": "Trap",
            },
            {
                "title": "B",
                "artist": "Two",
                "bpm": 147.0,
                "energy": 0.72,
                "style": "trap",
                "style_display": "Trap",
            },
        ]
        summary = dj_session._session_summary(tracks, 100, 220)
        self.assertEqual(summary["played_count"], 2)
        self.assertEqual(summary["transition_count"], 1)
        self.assertEqual(summary["bpm_start"], 140.0)
        self.assertEqual(summary["bpm_end"], 147.0)
        self.assertAlmostEqual(summary["energy_delta"], 0.17)
        model = {
            "sessions": [
                {
                    "id": "set-1",
                    "started_at": 100,
                    "ended_at": 220,
                    "summary": summary,
                    "tracks": tracks,
                }
            ]
        }
        status = dj_session.public_status(
            {"active": False, "last_session_played_count": 2},
            model,
        )
        self.assertEqual(status["last_session_summary"]["bpm_end"], 147.0)
        self.assertEqual(len(status["last_session_tracks"]), 2)


class ProfileTransferTests(unittest.TestCase):
    @staticmethod
    def _track(identity: str, title: str, artist: str, bpm: float) -> dict:
        return {
            "identity": identity,
            "title": title,
            "artist": artist,
            "bpm": bpm,
            "energy": 0.5,
            "style": "trap",
            "style_display": "Trap",
            "played_at": 1000,
            "last_played_at": 1500,
        }

    def _write_source_profile(self, root: Path) -> tuple[Path, Path, Path]:
        model_path = root / "old" / "dj_set_model.json"
        feedback_path = root / "old" / "recommendation_feedback.json"
        calibration_path = root / "old" / "energy_calibration.json"
        sessions = [
            {
                "id": "session-a",
                "started_at": 1000,
                "ended_at": 2000,
                "tracks": [
                    self._track("users/old/song one.mp3", "Song One", "Artist A", 120.0),
                    self._track("users/old/song two.mp3", "Song Two", "Artist B", 130.0),
                ],
            },
            {
                "id": "session-b",
                "started_at": 3000,
                "ended_at": 4000,
                "tracks": [
                    self._track("users/old/song three.mp3", "Song Three", "Artist C", 140.0),
                    self._track("users/old/song one.mp3", "Song One", "Artist A", 120.0),
                ],
            },
        ]
        model = profile_transfer.rebuild_model_from_sessions(sessions)
        model_path.parent.mkdir(parents=True)
        dj_session._save_model(model_path, model)
        recommendation_feedback.record(
            "users/old/song one.mp3",
            "users/old/song two.mp3",
            "good",
            from_title="Song One",
            to_title="Song Two",
            path=feedback_path,
        )
        energy_calibration._save(
            {
                "version": 1,
                "revision": 1,
                "updated_at": 10.0,
                "anchors": {
                    "/Users/old/song two.mp3": {
                        "path": "/Users/old/song two.mp3",
                        "title": "Song Two",
                        "artist": "Artist B",
                        "raw_energy": 0.6,
                        "target_energy": 0.8,
                        "band": "4",
                        "model_backend": "acoustic",
                        "updated_at": 10.0,
                    }
                },
            },
            calibration_path,
        )
        return model_path, feedback_path, calibration_path

    @staticmethod
    def _new_machine_db(root: Path) -> Path:
        db_path = root / "new" / "master.sqlite"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE asset (
                id INTEGER PRIMARY KEY,
                location_id INTEGER,
                portable_id TEXT,
                file_name TEXT,
                name TEXT,
                artist TEXT,
                bpm REAL,
                is_missing INTEGER
            );
            CREATE TABLE container (
                id INTEGER PRIMARY KEY,
                parent_id INTEGER,
                name TEXT,
                type INTEGER
            );
            """
        )
        assets = [
            (1, "Users/new/Music/song one.mp3", "song one.mp3", "Song One", "Artist A", 120.0),
            (2, "Users/new/Music/song two.mp3", "song two.mp3", "Song Two", "Artist B", 130.0),
            (3, "Users/new/Music/song three.mp3", "song three.mp3", "Song Three", "Artist C", 140.0),
        ]
        for asset_id, portable, file_name, name, artist, bpm in assets:
            conn.execute(
                "INSERT INTO asset VALUES (?, 2, ?, ?, ?, ?, ?, 0)",
                (asset_id, portable, file_name, name, artist, bpm),
            )
        conn.execute("INSERT INTO container VALUES (5, NULL, 'root', 0)")
        conn.execute(
            "INSERT INTO container VALUES (10, 5, '\u65b0\u6b4c\u5b58\u653e', 1)"
        )
        conn.commit()
        conn.close()
        return db_path

    def test_export_then_import_remaps_paths_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-profile-") as temp:
            root = Path(temp).resolve()
            model_path, feedback_path, calibration_path = self._write_source_profile(root)
            export_path = root / "CrateFlow-profile.crateflow.json"
            exported = profile_transfer.export_profile(
                export_path,
                model_path=model_path,
                feedback_path=feedback_path,
                calibration_path=calibration_path,
                app_version="1.1.0",
            )
            self.assertTrue(exported["ok"])
            self.assertEqual(exported["summary"]["sessions"], 2)
            self.assertEqual(exported["summary"]["tracks"], 4)
            self.assertEqual(exported["summary"]["feedback_pairs"], 1)
            self.assertEqual(exported["summary"]["calibration_anchors"], 1)
            payload = json.loads(export_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["format"], "crateflow-profile")
            self.assertEqual(payload["format_version"], 1)
            self.assertEqual(payload["app_version"], "1.1.0")

            master_db = self._new_machine_db(root)
            new_model = root / "new" / "state" / "dj_set_model.json"
            new_feedback = root / "new" / "state" / "recommendation_feedback.json"
            new_calibration = root / "new" / "state" / "energy_calibration.json"
            backup_dir = root / "new" / "backup"
            kwargs = dict(
                master_db=master_db,
                model_path=new_model,
                feedback_path=new_feedback,
                calibration_path=new_calibration,
            )
            preview = profile_transfer.preview_import(export_path, **kwargs)
            self.assertTrue(preview["ok"])
            self.assertEqual(preview["preview"]["sessions_added"], 2)
            self.assertGreater(preview["preview"]["identities_remapped"], 0)
            self.assertEqual(preview["preview"]["feedback_added"], 1)
            self.assertEqual(preview["preview"]["anchors_added"], 1)
            self.assertTrue(preview["preview"]["changed"])
            self.assertFalse(new_model.exists())

            applied = profile_transfer.apply_import(
                export_path, backup_dir=backup_dir, **kwargs
            )
            self.assertTrue(applied["ok"])
            self.assertTrue(applied["applied"])
            self.assertEqual(applied["summary"]["sessions"], 2)
            self.assertEqual(applied["summary"]["tracks"], 4)

            model = json.loads(new_model.read_text(encoding="utf-8"))
            self.assertEqual(model["session_count"], 2)
            self.assertEqual(model["transition_count"], 2)
            self.assertEqual(len(model["sessions"]), 2)
            first_track = model["sessions"][0]["tracks"][0]
            self.assertEqual(
                first_track["identity"],
                "users/new/music/song one.mp3",
            )

            feedback = json.loads(new_feedback.read_text(encoding="utf-8"))
            self.assertIn(
                "users/new/music/song one.mp3=>users/new/music/song two.mp3",
                feedback["pairs"],
            )
            calibration = json.loads(
                new_calibration.read_text(encoding="utf-8")
            )
            self.assertIn(
                "/Users/new/Music/song two.mp3",
                calibration["anchors"],
            )
            self.assertTrue(backup_dir.is_dir())

            again = profile_transfer.apply_import(
                export_path, backup_dir=backup_dir, **kwargs
            )
            self.assertFalse(again["applied"])
            self.assertEqual(again["preview"]["sessions_added"], 0)
            self.assertEqual(again["preview"]["feedback_added"], 0)
            self.assertEqual(again["preview"]["anchors_added"], 0)
            model_after = json.loads(new_model.read_text(encoding="utf-8"))
            self.assertEqual(
                model_after["transition_count"],
                model["transition_count"],
            )
            self.assertEqual(model_after["pair_counts"], model["pair_counts"])

    def test_import_merges_with_existing_local_history(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-profile-merge-") as temp:
            root = Path(temp).resolve()
            model_path, feedback_path, calibration_path = self._write_source_profile(root)
            export_path = root / "profile.json"
            profile_transfer.export_profile(
                export_path,
                model_path=model_path,
                feedback_path=feedback_path,
                calibration_path=calibration_path,
            )
            local_model = root / "local" / "dj_set_model.json"
            local_extra = {
                "id": "session-local",
                "started_at": 5000,
                "ended_at": 6000,
                "tracks": [
                    self._track("users/new/music/song one.mp3", "Song One", "Artist A", 120.0),
                    self._track("users/new/music/song three.mp3", "Song Three", "Artist C", 140.0),
                ],
            }
            local = profile_transfer.rebuild_model_from_sessions(
                [local_extra]
            )
            dj_session._save_model(local_model, local)
            master_db = self._new_machine_db(root)
            result = profile_transfer.apply_import(
                export_path,
                master_db=master_db,
                model_path=local_model,
                feedback_path=root / "local" / "feedback.json",
                calibration_path=root / "local" / "calibration.json",
                backup_dir=root / "local" / "backup",
            )
            self.assertTrue(result["applied"])
            self.assertEqual(result["preview"]["sessions_added"], 2)
            model = json.loads(local_model.read_text(encoding="utf-8"))
            self.assertEqual(len(model["sessions"]), 3)
            self.assertEqual(
                [item["id"] for item in model["sessions"]],
                ["session-a", "session-b", "session-local"],
            )
            self.assertEqual(model["transition_count"], 3)

    def test_import_rejects_invalid_or_newer_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-profile-bad-") as temp:
            root = Path(temp).resolve()
            bad_json = root / "bad.json"
            bad_json.write_text("{not json", encoding="utf-8")
            with self.assertRaises(profile_transfer.ProfileImportError):
                profile_transfer.preview_import(bad_json)

            wrong_format = root / "wrong.json"
            wrong_format.write_text(
                json.dumps({"format": "something-else"}),
                encoding="utf-8",
            )
            with self.assertRaises(profile_transfer.ProfileImportError):
                profile_transfer.preview_import(wrong_format)

            newer = root / "newer.json"
            newer.write_text(
                json.dumps(
                    {
                        "format": "crateflow-profile",
                        "format_version": 99,
                        "data": {},
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(profile_transfer.ProfileImportError):
                profile_transfer.preview_import(newer)



    def test_rebuild_model_preserves_session_meta(self) -> None:
        sessions = [
            {
                "id": "meta-session",
                "name": "跨年夜",
                "date": "2026-12-31",
                "venue": "上海 XX 酒吧",
                "started_at": 1000,
                "ended_at": 2000,
                "tracks": [
                    self._track("users/old/a.mp3", "A", "X", 120.0),
                ],
            }
        ]
        model = profile_transfer.rebuild_model_from_sessions(sessions)
        saved = model["sessions"][0]
        self.assertEqual(saved["name"], "跨年夜")
        self.assertEqual(saved["date"], "2026-12-31")
        self.assertEqual(saved["venue"], "上海 XX 酒吧")

    def test_merge_sessions_fills_missing_meta(self) -> None:
        resolver = profile_transfer.IdentityResolver(
            [
                {
                    "portable_id": "users/old/a.mp3",
                    "file_name": "a.mp3",
                    "name": "A",
                    "artist": "X",
                }
            ]
        )
        base = {
            "id": "s1",
            "started_at": 1000,
            "ended_at": 2000,
            "tracks": [self._track("users/old/a.mp3", "A", "X", 120.0)],
        }
        stats = {"sessions_added": 0, "sessions_updated": 0}
        merged = profile_transfer._merge_sessions(
            [dict(base)],
            [
                {
                    **base,
                    "name": "跨年夜",
                    "date": "2026-12-31",
                    "venue": "上海",
                }
            ],
            resolver,
            stats,
        )
        self.assertEqual(merged[0]["name"], "跨年夜")
        self.assertEqual(merged[0]["date"], "2026-12-31")
        self.assertEqual(merged[0]["venue"], "上海")
        self.assertEqual(stats["sessions_updated"], 1)

class PreflightCheckTests(unittest.TestCase):
    def test_report_flags_missing_bpm_energy_and_crate_issues(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-preflight-") as temp:
            root = Path(temp).resolve()
            db_path = root / "master.sqlite"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE asset (
                    id INTEGER PRIMARY KEY,
                    location_id INTEGER,
                    portable_id TEXT,
                    file_name TEXT,
                    name TEXT,
                    artist TEXT,
                    bpm REAL,
                    is_missing INTEGER
                );
                CREATE TABLE container (
                    id INTEGER PRIMARY KEY,
                    parent_id INTEGER,
                    name TEXT,
                    type INTEGER
                );
                """
            )
            rows = [
                (1, "Users/test/good.mp3", "good.mp3", "Good Song", "Artist", 128.0, 0),
                (2, "Users/test/nobpm.mp3", "nobpm.mp3", "No BPM", "Artist", 0.0, 0),
                (3, "Users/test/low.mp3", "low.mp3", "Low BPM", "Artist", 80.0, 0),
                (4, "Users/test/gone.mp3", "gone.mp3", "Gone Song", "Artist", 120.0, 1),
            ]
            for asset_id, portable, file_name, name, artist, bpm, missing in rows:
                conn.execute(
                    "INSERT INTO asset VALUES (?, 2, ?, ?, ?, ?, ?, ?)",
                    (asset_id, portable, file_name, name, artist, bpm, missing),
                )
            conn.execute("INSERT INTO container VALUES (5, NULL, 'root', 0)")
            conn.execute(
                "INSERT INTO container VALUES (10, 5, '\u65b0\u6b4c\u5b58\u653e', 1)"
            )
            conn.commit()
            conn.close()
            energy_cache = root / "energy_cache.json"
            energy_cache.write_text(
                json.dumps(
                    {
                        "algorithm_version": energy.PROFILE_VERSION,
                        "revision": 1,
                        "tracks": {
                            "/Users/test/good.mp3": {"content_energy": 0.5}
                        },
                    }
                ),
                encoding="utf-8",
            )
            report = preflight_check.build_report(
                master_db=db_path,
                crate_name="\u65b0\u6b4c\u5b58\u653e",
                energy_cache_path=energy_cache,
                calibration_path=root / "calibration.json",
                quality_path=root / "quality.json",
                include_pipeline=False,
            )
            self.assertTrue(report["ok"])
            self.assertEqual(report["level"], "error")
            summary = report["summary"]
            self.assertEqual(summary["library_total"], 4)
            self.assertEqual(summary["missing_files"], 1)
            self.assertEqual(summary["no_bpm"], 1)
            self.assertEqual(summary["low_bpm"], 1)
            self.assertEqual(summary["energy_missing"], 3)
            items = {item["id"]: item for item in report["items"]}
            self.assertEqual(items["missing_files"]["level"], "error")
            self.assertEqual(items["no_bpm"]["level"], "warn")
            self.assertEqual(items["low_bpm"]["level"], "warn")
            self.assertEqual(items["new_crate"]["level"], "ok")
            self.assertEqual(items["energy_coverage"]["count"], 3)

    def test_report_handles_missing_library(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-preflight-missing-") as temp:
            root = Path(temp).resolve()
            report = preflight_check.build_report(
                master_db=root / "nope.sqlite",
                crate_name="x",
                energy_cache_path=root / "energy.json",
                calibration_path=root / "cal.json",
                quality_path=root / "quality.json",
                include_pipeline=False,
            )
            self.assertEqual(report["level"], "error")
            self.assertEqual(report["items"][0]["id"], "serato_library")


    def test_stop_session_records_event_metadata(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-dj-meta-") as temp:
            root = Path(temp).resolve()
            state_path = root / "state.json"
            model_path = root / "model.json"
            dj_session.start_session(
                now=1798376091, path=state_path, session_id="set-meta"
            )
            state = dj_session.load_active_state(state_path)
            state["tracks"] = [
                {
                    "identity": "a",
                    "title": "Track A",
                    "artist": "Artist",
                    "bpm": 120.0,
                    "energy": 0.5,
                    "style": "trap",
                    "played_at": 1798376100,
                }
            ]
            state_path.write_text(json.dumps(state), encoding="utf-8")
            stopped = dj_session.stop_session(
                now=1798376200,
                state_path=state_path,
                model_path=model_path,
                master_db=root / "missing.sqlite",
                meta={
                    "name": "  跨年夜  ",
                    "date": "2026-12-31",
                    "venue": " 上海 XX 酒吧 ",
                },
            )
            self.assertTrue(stopped["ok"])
            expected = {
                "name": "跨年夜",
                "date": "2026-12-31",
                "venue": "上海 XX 酒吧",
            }
            self.assertEqual(stopped["last_session_meta"], expected)
            model = dj_session.load_model(model_path)
            saved = model["sessions"][0]
            self.assertEqual(saved["name"], expected["name"])
            self.assertEqual(saved["date"], expected["date"])
            self.assertEqual(saved["venue"], expected["venue"])

    def test_stop_session_falls_back_to_suggested_meta(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-dj-meta-") as temp:
            root = Path(temp).resolve()
            state_path = root / "state.json"
            model_path = root / "model.json"
            started_at = 1798376091
            local = real_time.localtime(started_at)
            expected = {
                "name": f"{local.tm_mon}月{local.tm_mday}日 演出",
                "date": real_time.strftime("%Y-%m-%d", local),
                "venue": "",
            }
            for index, meta in enumerate(
                (
                    None,
                    {"name": "   ", "date": "bad-date", "venue": "  "},
                )
            ):
                session_id = f"set-default-{index}"
                dj_session.start_session(
                    now=started_at, path=state_path, session_id=session_id
                )
                state = dj_session.load_active_state(state_path)
                state["tracks"] = [
                    {
                        "identity": f"song-{index}",
                        "title": "Track",
                        "artist": "Artist",
                        "bpm": 120.0,
                        "energy": 0.5,
                        "style": "trap",
                        "played_at": started_at + 10,
                    }
                ]
                state_path.write_text(json.dumps(state), encoding="utf-8")
                stopped = dj_session.stop_session(
                    now=started_at + 100,
                    state_path=state_path,
                    model_path=model_path,
                    master_db=root / "missing.sqlite",
                    meta=meta,
                )
                self.assertEqual(stopped["last_session_meta"], expected)
            model = dj_session.load_model(model_path)
            self.assertEqual(len(model["sessions"]), 2)
            for saved in model["sessions"]:
                self.assertEqual(saved["name"], expected["name"])
                self.assertEqual(saved["date"], expected["date"])
                self.assertEqual(saved["venue"], "")


class SessionHistoryTests(unittest.TestCase):
    def _model(self) -> dict:
        return {
            "session_count": 2,
            "transition_count": 5,
            "sessions": [
                {
                    "id": "older",
                    "started_at": 1000,
                    "ended_at": 2000,
                    "summary": {
                        "played_count": 2,
                        "transition_count": 1,
                        "bpm_start": 120,
                        "bpm_end": 128,
                    },
                    "tracks": [
                        {
                            "identity": "a",
                            "title": "First",
                            "artist": "Don Toliver",
                            "bpm": 120,
                            "energy": 0.4,
                            "style": "cloud_rap",
                            "played_at": 1010,
                        },
                        {
                            "identity": "b",
                            "title": "Second",
                            "artist": "don toliver",
                            "bpm": 128,
                            "energy": 0.6,
                            "style": "cloud_rap",
                            "played_at": 1100,
                        },
                    ],
                },
                {
                    "id": "newer",
                    "name": "跨年夜",
                    "date": "2026-12-31",
                    "venue": "上海 XX 酒吧",
                    "started_at": 3000,
                    "ended_at": 3600,
                    "tracks": [
                        {
                            "identity": "c",
                            "title": "Third",
                            "artist": "A",
                            "bpm": 100,
                            "energy": 0.5,
                            "style": "house",
                        },
                        {
                            "identity": "d",
                            "title": "Fourth",
                            "artist": "B",
                            "bpm": 104,
                            "energy": 0.7,
                            "style": "house",
                        },
                    ],
                    "transitions": [
                        {"bpm_delta": 4.0, "energy_delta": 0.2},
                    ],
                },
            ],
        }

    def test_build_history_orders_sessions_newest_first(self) -> None:
        history = session_history.build_history(self._model())
        self.assertTrue(history["ok"])
        self.assertEqual(
            [item["id"] for item in history["sessions"]],
            ["newer", "older"],
        )
        self.assertEqual(history["totals"]["sessions"], 2)
        self.assertEqual(history["totals"]["tracks"], 4)
        self.assertEqual(history["totals"]["transitions"], 2)
        self.assertEqual(history["totals"]["learned_sessions"], 2)
        self.assertEqual(history["totals"]["learned_transitions"], 5)

    def test_build_history_limit(self) -> None:
        history = session_history.build_history(self._model(), limit=1)
        self.assertEqual([item["id"] for item in history["sessions"]], ["newer"])
        self.assertEqual(history["totals"]["sessions"], 2)

    def test_transitions_computed_when_missing(self) -> None:
        history = session_history.build_history(self._model())
        older = history["sessions"][1]
        self.assertEqual(len(older["transitions"]), 1)
        mix = older["transitions"][0]
        self.assertEqual(mix["from_title"], "First")
        self.assertEqual(mix["to_title"], "Second")
        self.assertEqual(mix["from_index"], 0)
        self.assertEqual(mix["to_index"], 1)
        self.assertAlmostEqual(mix["bpm_delta"], 8.0, places=2)
        self.assertAlmostEqual(mix["energy_delta"], 0.2, places=3)
        self.assertTrue(mix["same_artist"])
        self.assertTrue(mix["from_style_display"])
        self.assertEqual(older["tracks"][0]["position"], 1)

    def test_stored_transitions_are_preferred(self) -> None:
        history = session_history.build_history(self._model())
        newer = history["sessions"][0]
        self.assertEqual(len(newer["transitions"]), 1)
        mix = newer["transitions"][0]
        self.assertAlmostEqual(mix["bpm_delta"], 4.0, places=2)
        self.assertAlmostEqual(mix["energy_delta"], 0.2, places=3)
        self.assertFalse(mix["same_artist"])
        self.assertEqual(mix["from_style"], "house")

    def test_missing_track_fields_default_safely(self) -> None:
        history = session_history.build_history(
            {
                "sessions": [
                    {
                        "started_at": 10,
                        "ended_at": 20,
                        "tracks": [{"title": ""}, "not-a-dict"],
                    }
                ]
            }
        )
        session = history["sessions"][0]
        self.assertEqual(session["played_count"], 1)
        self.assertEqual(session["tracks"][0]["title"], "未知曲目")
        self.assertEqual(session["tracks"][0]["bpm"], 0.0)
        self.assertEqual(session["tracks"][0]["energy"], 0.0)
        self.assertEqual(session["transitions"], [])

    def test_render_html_escapes_script_close(self) -> None:
        history = self._model()
        history["sessions"][0]["tracks"][0]["title"] = "</script><script>x"
        html = session_history.render_session_history_html(history)
        self.assertNotIn("__PAYLOAD__", html)
        self.assertIn("<\\/script><script>x", html)
        self.assertNotIn("</script><script>x", html)
        self.assertEqual(html.count("</script>"), 2)
        self.assertIn("演出历史", html)
        self.assertIn('data-action="edit"', html)
        self.assertIn('data-action="delete"', html)
        self.assertIn("sessionAction", html)

    def test_update_and_delete_session_functions(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-history-edit-") as temp:
            root = Path(temp).resolve()
            model_path = root / "model.json"
            dj_session._save_model(model_path, self._model())
            updated = session_history.update_session_meta(
                "older",
                {
                    "name": "圣诞夜",
                    "date": "2026-12-24",
                    "venue": "杭州 XX Livehouse",
                },
                model_path=model_path,
            )
            self.assertEqual(updated["revision"], 1)
            saved = {
                item["id"]: item
                for item in dj_session.load_model(model_path)["sessions"]
            }
            self.assertEqual(saved["older"]["name"], "圣诞夜")
            self.assertEqual(saved["older"]["date"], "2026-12-24")
            self.assertEqual(saved["older"]["venue"], "杭州 XX Livehouse")
            self.assertEqual(saved["newer"]["name"], "跨年夜")
            with self.assertRaises(KeyError):
                session_history.update_session_meta(
                    "missing", {"name": "x"}, model_path=model_path
                )

            remaining = session_history.delete_session(
                "newer", model_path=model_path
            )
            self.assertEqual(
                [item["id"] for item in remaining["sessions"]], ["older"]
            )
            self.assertEqual(remaining["session_count"], 1)
            self.assertEqual(remaining["transition_count"], 1)
            self.assertEqual(remaining["sessions"][0]["name"], "圣诞夜")
            reloaded = dj_session.load_model(model_path)
            self.assertEqual(
                [item["id"] for item in reloaded["sessions"]], ["older"]
            )
            self.assertNotIn("newer", reloaded["completed_sessions"])
            with self.assertRaises(KeyError):
                session_history.delete_session("missing", model_path=model_path)

    def test_cli_update_and_delete_with_html(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-history-cli-") as temp:
            root = Path(temp).resolve()
            model_path = root / "model.json"
            html_path = root / "history.html"
            dj_session._save_model(model_path, self._model())
            with patch.object(config, "DJ_SET_MODEL_FILE", model_path):
                output = io.StringIO()
                with patch.object(
                    sys,
                    "argv",
                    [
                        "session_history.py",
                        "--update",
                        "older",
                        "--name",
                        "圣诞夜",
                        "--date",
                        "2026-12-24",
                        "--venue",
                        "杭州",
                        "--html-out",
                        str(html_path),
                    ],
                ), redirect_stdout(output):
                    code = session_history.main()
                updated = json.loads(output.getvalue())
                self.assertEqual(code, 0)
                self.assertTrue(updated["ok"])
                self.assertEqual(updated["action"], "updated")
                self.assertEqual(updated["session_id"], "older")
                self.assertTrue(html_path.is_file())
                html = html_path.read_text(encoding="utf-8")
                self.assertIn("圣诞夜", html)

                output = io.StringIO()
                with patch.object(
                    sys,
                    "argv",
                    [
                        "session_history.py",
                        "--delete",
                        "newer",
                        "--html-out",
                        str(html_path),
                    ],
                ), redirect_stdout(output):
                    code = session_history.main()
                deleted = json.loads(output.getvalue())
                self.assertEqual(code, 0)
                self.assertTrue(deleted["ok"])
                self.assertEqual(deleted["action"], "deleted")
                self.assertEqual(deleted["sessions"], 1)
                self.assertNotIn("跨年夜", html_path.read_text(encoding="utf-8"))

                output = io.StringIO()
                with patch.object(
                    sys,
                    "argv",
                    ["session_history.py", "--delete", "missing"],
                ), redirect_stdout(output):
                    code = session_history.main()
                missing = json.loads(output.getvalue())
                self.assertEqual(code, 1)
                self.assertFalse(missing["ok"])

    def test_session_meta_fields_with_fallback(self) -> None:
        history = session_history.build_history(
            self._model(), include_covers=False
        )
        newer, older = history["sessions"]
        self.assertEqual(newer["name"], "跨年夜")
        self.assertEqual(newer["date"], "2026-12-31")
        self.assertEqual(newer["venue"], "上海 XX 酒吧")
        local = real_time.localtime(1000)
        self.assertEqual(
            older["name"], f"{local.tm_mon}月{local.tm_mday}日 演出"
        )
        self.assertEqual(
            older["date"], real_time.strftime("%Y-%m-%d", local)
        )
        self.assertEqual(older["venue"], "")

    def test_covers_resolved_from_track_identity(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ncm-history-cover-") as temp:
            root = Path(temp).resolve()
            audio = root / "song.mp3"
            audio.write_bytes(b"\x00" * 16)
            cover = root / "cover.jpg"
            cover.write_bytes(b"\xff\xd8\xff")
            model = {
                "sessions": [
                    {
                        "started_at": 1,
                        "ended_at": 2,
                        "tracks": [
                            {"identity": str(audio), "title": "T", "artist": "A"},
                            {
                                "identity": "missing::key",
                                "title": "T2",
                                "artist": "B",
                            },
                        ],
                    }
                ]
            }
            with patch.object(
                recommendations,
                "cover_path_for_track",
                return_value=str(cover),
            ) as mocked:
                history = session_history.build_history(model)
                disabled = session_history.build_history(
                    model, include_covers=False
                )
        tracks = history["sessions"][0]["tracks"]
        self.assertEqual(tracks[0]["cover"], cover.as_uri())
        self.assertEqual(tracks[1]["cover"], "")
        mocked.assert_called_once_with(str(audio))
        self.assertEqual(
            [track["cover"] for track in disabled["sessions"][0]["tracks"]],
            ["", ""],
        )


if __name__ == "__main__":
    unittest.main()
