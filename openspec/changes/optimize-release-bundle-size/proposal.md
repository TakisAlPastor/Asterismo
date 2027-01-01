# Proposal

## Why

Even after moving external binaries (`ffmpeg`, `ffprobe`, `fpcalc`, `deno`) to on-demand provisioning, Asterismo releases still weigh ~125–145 MB on Windows (`.zip`) and ~140–165 MB on Linux (`.tar.gz` / `.AppImage`, ~360–420 MB uncompressed). Four clean, avoidable sources account for most of this weight: full `PySide6` (WebEngine/Addons/PDF) plus unpruned Qt6 plugins/libs/translations, `scipy` (~132 MB raw with a duplicate 24 MB OpenBLAS) used for only four small call sites in vendored `audfprint`, unstripped ELF DWARF debug symbols on Linux (~56 MB raw, including 31.6 MB in `curl_cffi`), and default `Compress-Archive`/`gzip` archive compression.

## What Changes

- **Switch GUI dependency to `PySide6-Essentials` and remove `scipy`**: Update `pyproject.toml` (`PySide6-Essentials>=6.8.0`, drop `scipy>=1.14.0`), regenerate universal `uv.lock`, and remove `"scipy"` from `REQUIRED_PYTHON_PACKAGES` in `src/core/config/constants.py`.
- **Replace SciPy usage in vendored `audfprint` and test helpers**: Replace `scipy.fft.rfft` with NumPy 2.x single-precision `np.fft.rfft`, replace `scipy.signal.lfilter` with a pure-NumPy Direct Form II Transposed `float32` 1st-order IIR filter, replace `scipy.io.wavfile` with stdlib `wave`, and make `HashTable.load_matlab()` fail cleanly without a top-level `scipy.io` import—preserving 100% landmark hash parity.
- **Prune unused Qt6 runtime files and enable Linux stripping in `asterismo.spec`**: Set `strip=sys.platform.startswith("linux")` (keeping `upx=False` and leaving Windows/macOS unstripped), declare explicit `PySide6.{QtCore,QtGui,QtWidgets,QtSvg}` + `shiboken6` hidden imports, exclude `scipy` and unused `PySide6.*` modules, and deterministically filter unused Qt6 plugins, transitive Qt6 libs (`Qt6Qml*`, `Qt6Quick*`, `Qt6VirtualKeyboard*`, `Qt6Pdf*`, `Qt6Network*`, `Qt6EglFS*`, `Qt6Lottie*`), and extra `*.qm` locales (retaining only `qtbase_en.qm` and `qtbase_es.qm`).
- **Upgrade release archive compression and smoke tests**: Package Windows `.zip` via `7z a -tzip -mx=9`, Linux portable archive as `.tar.xz` (`xz -T0 -6`, replacing `.tar.gz`), and Linux `.AppImage` via `appimagetool --comp zstd`, updating `README.md` and `.github/ISSUE_TEMPLATE/bug_report.yml` and adding frozen bundle linkage (`ldd`) and pruning assertions in `.github/workflows/release.yml`.

## Capabilities

### New Capabilities

### Modified Capabilities
- `pyinstaller-frozen-runtime`: Exclude `scipy` and unused Qt6 modules/plugins/libs/translations while preserving required desktop/CI/IME/SVG plugins and enabling Linux-only `strip`.
- `external-binary-provisioning-and-release`: Upgrade Windows `.zip` compression, switch Linux tarball to `.tar.xz` and AppImage to `zstd`, and strengthen frozen smoke tests.
- `high-throughput-local-scanning`: Perform chunked `float32` STFT and 1st-order IIR onset filtering in pure NumPy 2.x and fallback WAV reading via stdlib `wave` without `scipy`.
- `reproducible-dev-and-ci-baseline`: Declare `PySide6-Essentials>=6.8.0`, omit `scipy` from dependencies/doctor checks, and update packaging spec validation expectations.

## Impact

- **Dependencies & Packaging**: `pyproject.toml`, `uv.lock`, `asterismo.spec`, `.github/workflows/release.yml`, `README.md`, `.github/ISSUE_TEMPLATE/bug_report.yml`.
- **Core & Tests**: `src/core/config/constants.py`, `src/core/fingerprinter/audfprint/{stft,audfprint_analyze,audfprint_match,audio_read,hash_table}.py`, `tests/helpers/audio_helpers.py`, `tests/unit/test_vendored_audfprint.py`, `tests/unit/test_packaging_spec.py`, `tests/unit/test_dependency_doctor.py`.
- **Non-Goals**: UPX compression, Nuitka migration, PyInstaller `optimize=1`/`2`, modifying `yt-dlp[default]`/`curl_cffi`/`shazamio`/`numpy`, `--onefile` mode, or SQLite schema changes.
- **Key Risks**: Audfprint hash drift (mitigated by bit-exact TDD parity tests against an independent `float64` reference and real audio fixture); Qt6 over-pruning breaking X11/Wayland/IME/SVG/HiDPI (mitigated by explicit plugin allowlists and Linux `ldd` checks in CI); legacy MATLAB `.mat` calls in `hash_table.py` (mitigated by a clear runtime error since Asterismo uses `.pklz`).
