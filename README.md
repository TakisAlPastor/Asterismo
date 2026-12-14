# Asterismo

**Asterismo** is a unified audio research tool for Windows and Linux. It brings together the whole process of grabbing media, building fingerprint databases, and identifying lostwaves into one single desktop app.

1. **Archive Harvesting & Ingestion**: Downloading YouTube channels, sound archives, and mix-tapes, chopping up long audio files, and compiling `.pklz` landmark databases.
2. **Song Identification & Acoustic Matching**: Running unknown snippets against local fingerprint collections as well as online recognition services, often trying out different pitch and speed tweaks to catch distorted or analog recordings.

**Asterismo** aims to roll this entire workflow into a clean, modern, all-in-one app.

## External Binaries & Local Development

Asterismo uses `ffmpeg` (with `librubberband`), `ffprobe`, and `fpcalc` (Chromaprint) as external CLI tools. Release archives bundle verified static binaries automatically; for local development from source, provision them into `bin/` using the pinned manifest (`packaging/binaries.json`):

```bash
uv run python scripts/fetch_binaries.py --verify
```

Useful options:
- `--platform win-x64|linux-x64`: Override auto-detected target platform.
- `--force`: Re-download and re-extract binaries even if already present in `bin/`.
- `--verify`: Smoke-test `ffmpeg -version`, `ffmpeg -filters` (`rubberband`), `ffprobe -version`, and `fpcalc -v`.

## Release Distributions

Automated releases (`.github/workflows/release.yml`) build and publish self-contained, offline-ready distributions with bundled external binaries and `SHA256SUMS.txt`:

- **Windows (x64)**: `Asterismo-<version>-windows-x64-portable.zip` (portable directory archive; runtime state stored alongside the executable).
- **Linux (x86_64) AppImage**: `Asterismo-<version>-x86_64.AppImage` (single-file executable; runtime state stored in `$XDG_DATA_HOME/Asterismo` or `~/.local/share/Asterismo`).
- **Linux (x86_64) Portable Archive**: `Asterismo-<version>-linux-x86_64.tar.gz` (portable tarball for environments without FUSE).

## Functional Inspiration & Credits

Asterismo is conceptually and functionally inspired by two foundational tools developed by the lostwave community:

- [**WerZatSonGUI**](https://github.com/LostwaveItalia/WerZatSonGUI): For establishing the multi-engine desktop workflow (Audfprint, Shazam, AcoustID, AudioTag) and tempo/pitch shift analysis.
- [**Fingerprinter**](https://github.com/EierkuchenHD/fingerprinter): For pioneering automated batch downloading via `yt-dlp`, audio segmentation, and `.pklz` acoustic database compilation.
- [**audfprint**](https://github.com/dpwe/audfprint) (and the [WerZatSong fork](https://github.com/Nel80s/WerZatSong/tree/main/libs/audfprint)): The landmark-based acoustic fingerprinting algorithm powering local lostwave databases.

*(Note: Asterismo is an independent reimplementation built from scratch; it does not reuse the codebases of these tools).*

## 📄 License

This project is licensed under the [MIT License](LICENSE).
