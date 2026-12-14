# Asterismo

**Asterismo** is a unified audio research tool for Windows and Linux. It brings together the whole process of grabbing media, building fingerprint databases, and identifying lostwaves into one single desktop app.

1. **Archive Harvesting & Ingestion**: Downloading YouTube channels, sound archives, and mix-tapes, chopping up long audio files, and compiling `.pklz` landmark databases.
2. **Song Identification & Acoustic Matching**: Running unknown snippets against local fingerprint collections as well as online recognition services, often trying out different pitch and speed tweaks to catch distorted or analog recordings.

**Asterismo** aims to roll this entire workflow into a clean, modern, all-in-one app.

## External Binaries & Setup

Asterismo uses `ffmpeg` (with automatic fallback when `librubberband` is not present), `ffprobe`, and `fpcalc` (Chromaprint) as external CLI tools.

- **System-first discovery**: Asterismo automatically checks its configured local `bin/` directory first and then falls back to executables already installed on your system `PATH`.
- **In-app SHA-256-verified setup**: If `ffmpeg` or `ffprobe` is missing on launch, Asterismo displays a non-blocking startup banner linking directly to **Dependency Doctor**, where you can:
  - Click **Download Missing Binaries** (Windows x64 & Linux x64) to fetch pinned upstream archives from `packaging/binaries.json`, verify SHA-256 checksums, and install atomically into your writable `bin/` directory with no administrator/`sudo` privileges required.
  - Use **Microsoft `winget`** buttons on Windows, or copy the native package-manager command (`apt`, `dnf`, `pacman`, or `brew`) on Linux and macOS.
- **Local development CLI**: When running from source, you can also provision `bin/` from the command line:

```bash
uv run python scripts/fetch_binaries.py --verify
```

Useful options:
- `--platform win-x64|linux-x64`: Override auto-detected target platform.
- `--bin-dir <path>`: Destination directory for extracted executables (default: `bin/`).
- `--manifest <path>`: Path to pinned binary manifest JSON (default: `packaging/binaries.json`).
- `--force`: Re-download and re-extract binaries even if already present in `bin/`.
- `--verify`: Smoke-test `ffmpeg -version`, `ffmpeg -filters` (`rubberband`), `ffprobe -version`, and `fpcalc -v`.

## Release Distributions

Automated releases (`.github/workflows/release.yml`) build and publish lean, self-contained application distributions bundling `packaging/binaries.json` (without redistributing third-party `ffmpeg`/`ffprobe`/`fpcalc` binaries) along with `SHA256SUMS.txt`:

- **Windows (x64)**: `Asterismo-<version>-windows-x64-portable.zip` (portable directory archive; runtime state and downloaded binaries stored alongside the executable).
- **Linux (x86_64) AppImage**: `Asterismo-<version>-x86_64.AppImage` (single-file executable; runtime state and downloaded binaries stored in `$XDG_DATA_HOME/Asterismo` or `~/.local/share/Asterismo`).
- **Linux (x86_64) Portable Archive**: `Asterismo-<version>-linux-x86_64.tar.gz` (portable tarball for environments without FUSE).

## Functional Inspiration & Credits

Asterismo is conceptually and functionally inspired by two foundational tools developed by the lostwave community:

- [**WerZatSonGUI**](https://github.com/LostwaveItalia/WerZatSonGUI): For establishing the multi-engine desktop workflow (Audfprint, Shazam, AcoustID, AudioTag) and tempo/pitch shift analysis.
- [**Fingerprinter**](https://github.com/EierkuchenHD/fingerprinter): For pioneering automated batch downloading via `yt-dlp`, audio segmentation, and `.pklz` acoustic database compilation.
- [**audfprint**](https://github.com/dpwe/audfprint) (and the [WerZatSong fork](https://github.com/Nel80s/WerZatSong/tree/main/libs/audfprint)): The landmark-based acoustic fingerprinting algorithm powering local lostwave databases.

*(Note: Asterismo is an independent reimplementation built from scratch; it does not reuse the codebases of these tools).*

## 📄 License

This project is licensed under the [MIT License](LICENSE).
