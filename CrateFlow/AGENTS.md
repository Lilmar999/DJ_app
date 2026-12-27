# Project Versioning

- `VERSION` is the single source of truth for the user-facing app version.
  The current baseline is `3.0.27`.
- After every user-requested code, UI, or behavior change, increment the patch
  version by one (`3.0.4` -> `3.0.5`, `3.0.5` -> `3.0.6`, and so on) unless
  the user explicitly specifies a different version.
- Update only `VERSION`, then rebuild with `./build_v2_app.sh`. The build
  script propagates the version to the app bundle filename, `Info.plist`, and
  the Objective-C UI. `config.APP_VERSION` and USB export metadata read the
  same file automatically.
- Keep `CFBundleIdentifier` (`com.a1234.music-auto.v2`), the legacy
  `V2-Info.plist` template filename, the executable name
  (`DJ_LilmarAudioV2`), and the codesign designated requirement unchanged
  unless explicitly requested. They preserve existing Accessibility and
  Screen Recording permissions.
- After rebuilding, move the desktop shortcut to
  `~/Desktop/CrateFlow V<version>.app` pointing at the matching app under
  `dist/`, then relaunch the app.
