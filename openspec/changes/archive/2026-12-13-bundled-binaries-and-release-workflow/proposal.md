# Proposal

## Why

Asterismo currently tracks `bin/fpcalc.exe` directly in Git while omitting `ffmpeg`, `ffprobe`, and all Linux binaries, and lacks an automated release workflow. To ship zero-config, offline-ready desktop releases for both Windows and Linux, external binaries must be provisioned reproducibly at build time and packaged cleanly into self-contained release artifacts.

## What Changes

- Remove `bin/fpcalc.exe` from Git tracking and ignore binary artifacts under `bin/` while retaining `bin/.gitkeep`.
- Add a declarative pinned binary manifest (`packaging/binaries.json`) and a cross-platform provisioning/verification CLI (`scripts/fetch_binaries.py`) for `win-x64` and `linux-x64` (`BtbN/FFmpeg-Builds` month-end GPL static builds with `librubberband`, plus official `acoustid/chromaprint` releases), enforcing SHA-256 checksums, path-traversal protection, POSIX executable bits, `rubberband` filter verification, and `THIRD_PARTY_LICENSES.txt` generation.
- Add AppImage-safe writable runtime `base_dir` resolution (`resolve_runtime_base_dir()`) in `src/main.py` using `$XDG_DATA_HOME/Asterismo` (`~/.local/share/Asterismo`) when running inside a Linux AppImage mount.
- Disable UPX (`upx=False`) in `asterismo.spec` to avoid Windows Defender false positives on bundled native binaries and bundle `THIRD_PARTY_LICENSES.txt` via `datas`.
- Propagate `BinaryLocator`-resolved `ffmpeg` paths to `YtDlpAdapter` via `ffmpeg_location` so bundled FFmpeg works without system `PATH`.
- Add `.github/workflows/release.yml` to build, smoke-test, and publish Windows portable `.zip` (`windows-latest`), Linux `.AppImage` and portable `.tar.gz` (`ubuntu-22.04`), and `SHA256SUMS.txt`.

## Capabilities

### New Capabilities
- `external-binary-provisioning-and-release`: Declarative pinned binary manifest, verified cross-platform binary fetching and smoke testing, repository binary hygiene, and automated GitHub Actions multi-platform release packaging.

### Modified Capabilities
- `pyinstaller-frozen-runtime`: Add AppImage-safe XDG writable `base_dir` resolution in `src/main.py`, disable UPX compression in `asterismo.spec`, and bundle `THIRD_PARTY_LICENSES.txt`.
- `crossplatform-binary-lookup`: Propagate `BinaryLocator`-resolved `ffmpeg` location to `YtDlpAdapter` via `ffmpeg_location`.

## Non-Goals

- macOS DMG packaging or code notarization (manifest schema remains extensible for future macOS support).
- Windows MSI/NSIS installers, Windows Authenticode signing, or an in-app auto-updater.
- Removing `DependencyDoctorService` diagnostics or `winget` repair for source/dev setups.
- Modifying vendored `audfprint` internals under `src/core/fingerprinter/audfprint`.

## Key Risks

- **Upstream URL retention**: Mitigated by pinning BtbN month-end builds (retained 2 years) and permanent Chromaprint GitHub Releases.
- **GPL/LGPL redistribution compliance**: Mitigated by bundling `THIRD_PARTY_LICENSES.txt` and keeping CLI-subprocess isolation so Asterismo remains MIT.
- **Linux glibc and FUSE portability**: Mitigated by building on `ubuntu-22.04`, using modern `appimagetool`, and publishing both `.AppImage` and `.tar.gz`.
- **Windows antivirus false positives**: Mitigated by disabling UPX on `EXE` and `COLLECT`.

## Impact

- **Code**: `src/main.py`, `src/core/harvester/ytdlp_adapter.py`, `src/core/harvester/service.py`.
- **Packaging & Tooling**: `asterismo.spec`, `packaging/binaries.json`, `packaging/THIRD_PARTY_LICENSES.txt`, `packaging/linux/*`, `scripts/fetch_binaries.py`, `.gitignore`, `bin/`, `.github/workflows/release.yml`, `README.md`.
- **Tests**: Unit tests for binary provisioning, AppImage `base_dir` resolution, `yt-dlp` `ffmpeg_location`, `asterismo.spec` invariants, and release workflow validation.
