# Asterismo

**Asterismo** is a desktop audio research application for Windows and Linux. It combines media harvesting, `.pklz` acoustic fingerprint database management, and multi-engine lostwave identification into a single desktop app.

<img width="1920" height="1080" alt="image" src="https://github.com/user-attachments/assets/60b906f9-7028-4675-95e3-a581b8207129" />

## Features

- **Multi-Engine Scanner**: Queue candidate audio snippets, run **Quick Scan** or **Long Scan** (pitch and analog speed-drift variations), and match against local `.pklz` databases and cloud services (**Shazam**, **AcoustID**, **AudioTag**). Supports CSV/JSON/Markdown report export, and Discord webhook alerts.
- **Media Harvester**: Batch-download audio from YouTube, SoundCloud, and web directories or ingest local folders and compile `.pklz` landmark databases.
- **Database Catalog**: Manage a `.pklz` library across different folders, and standalone `.pklz` files.

## Download & Installation

Download the latest version for your operating system from the [Releases page](https://github.com/TakisAlPastor/Asterismo/releases/latest):

### Windows
1. Download `Asterismo-<version>-windows-x64-portable.zip`.
2. Extract the `.zip` folder anywhere you like (for example, `Documents` or `Desktop`).
3. Open the extracted folder and double-click `Asterismo.exe` to launch the app.

### Linux
- **AppImage (recommended)**:
  1. Download `Asterismo-<version>-x86_64.AppImage`.
  2. Right-click the file → **Properties** → enable **Allow executing file as program** (or run `chmod +x Asterismo-*.AppImage`).
  3. Double-click the file to launch Asterismo.
- **Portable archive (`.tar.gz`)**: If AppImages are not supported on your system, download `Asterismo-<version>-linux-x86_64.tar.gz`, extract it, and run the `Asterismo` executable inside.

## External Binaries & Setup

Asterismo uses `ffmpeg`, `ffprobe`, and `fpcalc` (Chromaprint) as external CLI tools. It checks its configured local `bin/` directory first and falls back to executables already installed on your system `PATH`. If `ffmpeg` or `ffprobe` is missing on launch, Asterismo displays a startup banner linking directly to **Dependency Doctor**, where you can install them atomically into a local directory with no administrator privileges required.

## Running from Source

Requires **Python 3.12+** and [`uv`](https://docs.astral.sh/uv/).

```bash
# Install runtime and dev dependencies
uv sync --group dev

# (Optional) Provision and smoke-test pinned external binaries into bin/
uv run python scripts/fetch_binaries.py --verify

# Launch the desktop application
uv run python -m src.main

# Run the test suite
uv run pytest
```

`scripts/fetch_binaries.py` options:
- `--platform win-x64|linux-x64`: Override auto-detected target platform.
- `--bin-dir <path>`: Destination directory for extracted executables (default: `bin/`).
- `--manifest <path>`: Path to pinned binary manifest JSON (default: `packaging/binaries.json`).
- `--force`: Re-download and re-extract binaries even if already present in `bin/`.
- `--verify`: Smoke-test `ffmpeg -version`, `ffmpeg -filters` (`rubberband`), `ffprobe -version`, and `fpcalc -v`.

## Functional Inspiration & Credits

Asterismo is conceptually and functionally inspired by:

- [**WerZatSonGUI**](https://github.com/LostwaveItalia/WerZatSonGUI): For establishing the multi-engine desktop workflow (Audfprint, Shazam, AcoustID, AudioTag) and tempo/pitch shift analysis.
- [**Fingerprinter**](https://github.com/EierkuchenHD/fingerprinter): For pioneering automated batch downloading via `yt-dlp`, audio segmentation, and `.pklz` acoustic database compilation.
- [**audfprint**](https://github.com/dpwe/audfprint) (and the [WerZatSong fork](https://github.com/Nel80s/WerZatSong/tree/main/libs/audfprint)): The landmark-based acoustic fingerprinting algorithm powering local lostwave databases.

This is an independent reimplementation built from scratch; it does not reuse the codebases of WerZatSonGUI or Fingerprinter.

*(Development note: Asterismo is built using AI-assisted engineering workflows backed by behavioral specifications in `openspec/`, test-driven development, and automated cross-platform CI. See [CONTRIBUTING.md](CONTRIBUTING.md) for details.)*

## License

This project is licensed under the [MIT License](LICENSE).
