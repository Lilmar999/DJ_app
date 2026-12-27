# CrateFlow Privacy

CrateFlow runs on the user's Mac and does not include telemetry, login,
analytics, crash reporting, or a CrateFlow account.

## Local Data

Configuration, application state, logs, database backups, cover caches and
downloaded files are stored on the user's Mac. Packaged builds use:

```text
~/Library/Application Support/CrateFlow/
```

CrateFlow automatically detects the local Serato app and the current macOS
user's standard Serato library. Users can override the Serato app path and
configure their NetEase download directory, converted-song output directory
and Serato crate name. CrateFlow does not upload local audio files or the
Serato library to a CrateFlow server.

## Performance Profile Export

The optional "导出演出档案 / 导入演出档案" feature writes a single JSON
file containing your session history, recommendation learning summary,
recommendation feedback and energy calibration anchors. The file stays on
the user's Mac unless the user chooses to copy it (for example to migrate
to a new Mac). It does not contain audio files.

## Network Requests

The optional "网易云新歌推荐与下载" feature is disabled by default. When the
user explicitly enables it, CrateFlow sends current song metadata or song IDs
to `music.163.com` to search for similar tracks and request download URLs.
Users must only download content they have the right to use. CrateFlow does
not bypass membership, DRM or copyright restrictions.

The Beat This model loader may download a public checkpoint from
`cloud.cp.jku.at` when the model has not been bundled or cached. Packaged
release builds ship the model locally and normally do not need this request.

## Third-Party Services

CrateFlow is not affiliated with Serato, Pioneer DJ, NetEase Cloud Music or
their affiliates. Serato and NetEase Cloud Music are separate products
governed by their own terms.

## Removing Data

Quit CrateFlow, delete the application, then remove
`~/Library/Application Support/CrateFlow/` and any configured music folders
that the user wants to delete. The app does not delete Serato MP3 files.
