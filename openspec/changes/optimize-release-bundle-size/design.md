# Design

## Context

See `proposal.md` for motivation and scope, and the four delta specifications under `specs/` (`pyinstaller-frozen-runtime`, `external-binary-provisioning-and-release`, `high-throughput-local-scanning`, and `reproducible-dev-and-ci-baseline`) for behavioral contracts.

Current measured footprint in `.venv` (Linux x86_64) and `uv.lock` (Windows/Linux compressed wheels):
- `scipy` + `scipy.libs`: 132.4 MB uncompressed (~34–36 MB wheel), including 570 transitively imported modules on `import scipy.signal`, a second OpenBLAS shared library (`libscipy_openblas`, 24 MB), and `libgfortran` (5.5 MB).
- `PySide6` meta-package: 662 MB installed (`PySide6-WebEngine` 266 MB, `PySide6-Addons` 155 MB, `PySide6-Pdf` 6 MB, `PySide6-Essentials` 240 MB). Even inside `PySide6-Essentials` (Qt 6.12), `plugins/platforminputcontexts/libqtvirtualkeyboardplugin.so` pulls `libQt6Quick` (8 MB) + `libQt6Qml` (6.5 MB) + `libQt6Network` (2.1 MB) + `libQt6QmlModels` (1.2 MB), `plugins/imageformats/libqpdf.so` pulls `libQt6Pdf` (4.3 MB) + `libQt6Network` (2.1 MB), `plugins/platforms/libqvnc.so` pulls `libQt6Network`, and `Qt/translations/qtbase_*.qm` ships 33 languages (5.9 MB).
- Unstripped ELF binaries on Linux (`strip=False` in `asterismo.spec`): 56.4 MB of strippable DWARF debug info and symbol tables (`curl_cffi/_wrapper.abi3.so` alone drops from 38.18 MB to 6.59 MB; `_brotli.so` from 4.91 MB to 0.87 MB).
- Release archive compression in `.github/workflows/release.yml`: Windows uses PowerShell `Compress-Archive` (standard DEFLATE); Linux uses `tar -czf` (`gzip -6`) and `appimagetool` default (`gzip`).

## Goals / Non-Goals

**Goals:**
- Remove `scipy` completely with 100% deterministic acoustic landmark/hash parity and bounded memory.
- Switch runtime GUI dependency from `PySide6` to `PySide6-Essentials` and deterministically prune unused Qt6 plugins, transitive Qt6 libraries, and extra translations in `asterismo.spec` without breaking X11, Wayland, HiDPI, native file dialogs, IME, SVG icons, or headless CI.
- Enable Linux-only ELF stripping (`strip = sys.platform.startswith("linux")`) while preserving `upx=False` and leaving Windows and macOS unstripped.
- Upgrade Windows portable `.zip` compression (`7z a -tzip -mx=9`), switch Linux portable tarball to `.tar.xz` (`xz -T0 -6`), switch Linux AppImage to `--comp zstd`, and strengthen frozen release smoke tests (including Linux `ldd` linkage verification).

**Non-Goals:**
- UPX executable packing (triggers Windows Defender/SmartScreen false positives, breaks macOS signing, and defeats `mmap` page sharing across `--audfprint-worker` subprocesses).
- Migrating from PyInstaller to Nuitka (>90% of bundle weight is precompiled native `.dll`/`.so` libraries copied identically by Nuitka).
- Enabling PyInstaller `optimize=1` or `optimize=2` (`src/core/harvester/service.py` and `audfprint` contain active `assert` statements; `docopt` relies on usage strings; savings are <1 MB).
- Removing or modifying `yt-dlp[default]`, `curl_cffi`, `shazamio`, or `numpy` (all are core features whose replacement would be fragile).
- Switching PyInstaller from `--onedir` to `--onefile`.

## Decisions

### 1. Eliminating `scipy` Across Vendored `audfprint` and Test Helpers

**Justification for modifying vendored `audfprint`**: `scipy` cannot be partially pruned because `import scipy.signal` transitively loads 570 submodules plus a duplicate 24 MB OpenBLAS library. Removing `scipy` is the single largest cross-platform size reduction (~132 MB raw / ~35 MB compressed on both Windows and Linux) and reduces `--audfprint-worker` startup latency and RAM usage.

- **`src/core/fingerprinter/audfprint/stft.py`**:
  - Replace `import scipy.fft` and `scipy.fft.rfft(windowed_chunk, n_fft, overwrite_x=True)` with `np.fft.rfft(windowed_chunk, n=n_fft)`.
  - Verified on NumPy 2.5.5 (`pyproject.toml` already requires `numpy>=2.0.0`): `np.fft.rfft` natively preserves `float32 -> complex64` and `float64 -> complex128`, keeping `_DEFAULT_STFT_CHUNK_FRAMES = 2048` peak RAM bounded.
- **`src/core/fingerprinter/audfprint/audfprint_analyze.py`**:
  - Add a focused pure-NumPy helper `apply_first_order_hpf(sgram, pole)` implementing exact Direct Form II Transposed 1st-order IIR (`b = [1, -1]`, `a = [1, -pole]`) along `axis=1` in `sgram.dtype` (`float32`):
    - Transpose input to contiguous `(n_cols, n_rows)` (`xT = np.ascontiguousarray(sgram.T)`), cast `pole_typed = xT.dtype.type(pole)` and allocate `z = np.zeros(xT.shape[1], dtype=xT.dtype)` (preventing silent `float64` upcasting when `pole` is a `np.float64` scalar), run the recurrence `yi = xi + z; z = -xi + pole_typed * yi` across frames, and return `yT.T`.
    - Handles empty `n_cols == 0` cleanly without index errors.
  - Verified against real repo audio (`archive/syplonite_Videos/Unknown spanish song [Sf3R9_bjFnE].m4a`): **4,356 / 4,356 hashes (100.00% bit-identical)**; on 3-minute audio, HPF takes ~47 ms vs ~15 ms inside a ~547 ms `find_peaks()` call (+5.9% local cost, <2% total pipeline with FFmpeg, offset by faster worker startup without loading 570 SciPy modules).
  - *Alternative considered*: FFT overlap-add convolution or Hillis-Steele block prefix scan in NumPy. Rejected after benchmarking — both were slower (470–615 ms vs 47 ms on 3-min/15-min inputs) and allocated significantly more temporary RAM than the simple contiguous column recurrence.
- **`src/core/fingerprinter/audfprint/audfprint_match.py`**:
  - Remove top-level `import scipy.signal`; inside `illustrate_match()`, reuse `audfprint_analyze.apply_first_order_hpf(sgram, HPF_POLE)[:-1, :]`.
- **`src/core/fingerprinter/audfprint/audio_read.py`**:
  - Remove `import scipy.io.wavfile as wav` and implement `wavread(filename)` using stdlib `wave` + `np.frombuffer`:
    - Normalize `os.fspath(filename)` when `isinstance(filename, os.PathLike)` (Python 3.12's `wave.open()` rejects `pathlib.Path` directly).
    - Supports PCM sample widths: 1 byte (unsigned `uint8` centered at 128), 2 bytes (`<i2` divided by `32768.0`, matching original `wavread`), 3 bytes (24-bit signed little-endian unpacked by padding the LSB byte with `0` into `<i4` so bit 23 sign-extends cleanly, then divided by `2**31`), and 4 bytes (`<i4` divided by `2**31`).
    - Reshapes multi-channel audio to `(n_frames, n_channels)` (1D `(n_frames,)` for mono) and raises `ValueError` on unsupported sample widths or non-PCM `wave.Error`.
- **`src/core/fingerprinter/audfprint/hash_table.py`**:
  - Remove top-level `import scipy.io`. Inside `load_matlab()`, lazily attempt `import scipy.io` and raise a clear `RuntimeError("Loading legacy MATLAB .mat hash tables requires optional 'scipy', which is not bundled in Asterismo.")` if unavailable.
- **`tests/helpers/audio_helpers.py`**:
  - Replace `scipy.io.wavfile.write` with stdlib `wave.open(str(path), "wb")` writing 16-bit little-endian PCM WAV (`mono_int16` / interleaved stereo `int16`).
- **`src/core/config/constants.py`**:
  - Remove `"scipy"` from `REQUIRED_PYTHON_PACKAGES` so `DependencyDoctorService.check_python_packages()` succeeds in lean environments.

### 2. `PySide6-Essentials`, POSIX Stripping, and Surgical Qt6 TOC Filtering

- **`pyproject.toml` & `uv.lock`**:
  - Replace `"PySide6>=6.8.0"` with `"PySide6-Essentials>=6.8.0"` and remove `"scipy>=1.14.0"`.
  - Regenerate universal `uv.lock` via `uv lock` and sync via `uv sync --frozen --group dev`.
  - AST audit confirms `src/` and `tests/` import only `PySide6.QtCore`, `PySide6.QtGui`, `PySide6.QtWidgets`, `PySide6.QtSvg`, and `shiboken6` — all provided by `PySide6-Essentials` under the identical `PySide6` package namespace.
- **`asterismo.spec`**:
  - **Platform-aware stripping**: `strip_binaries = sys.platform.startswith("linux")` passed to both `EXE(..., strip=strip_binaries, upx=False)` and `COLLECT(..., strip=strip_binaries, upx=False)`. Keeps `strip=False` on Windows (PyInstaller warns against stripping MSVC binaries) and macOS (stripping Mach-O binaries invalidates ad-hoc/Apple code signatures and triggers `SIGKILL`), while stripping ~56.4 MB of ELF DWARF debug info on Linux.
  - **Explicit `hidden_imports`**: Replace `"PySide6"` and `"scipy*"` with `"PySide6.QtCore"`, `"PySide6.QtGui"`, `"PySide6.QtWidgets"`, `"PySide6.QtSvg"`, and `"shiboken6"`.
  - **Expanded `excludes`**: Add `"scipy"` and unused `PySide6.*` modules (`PySide6.QtQml`, `PySide6.QtQuick`, `PySide6.QtQuickWidgets`, `PySide6.QtQuickControls2`, `PySide6.QtNetwork`, `PySide6.QtSql`, `PySide6.QtOpenGL`, `PySide6.QtOpenGLWidgets`, `PySide6.QtMultimedia`, `PySide6.QtMultimediaWidgets`, `PySide6.QtPdf`, `PySide6.QtPdfWidgets`, `PySide6.Qt3DCore`, `PySide6.Qt3DRender`, `PySide6.Qt3DInput`, `PySide6.Qt3DLogic`, `PySide6.Qt3DExtras`, `PySide6.Qt3DAnimation`, `PySide6.QtCharts`, `PySide6.QtGraphs`, `PySide6.QtDataVisualization`, `PySide6.QtWebEngineCore`, `PySide6.QtWebEngineWidgets`, `PySide6.QtWebChannel`, `PySide6.QtPositioning`, `PySide6.QtLocation`, `PySide6.QtBluetooth`, `PySide6.QtSensors`, `PySide6.QtSerialPort`, `PySide6.QtSerialBus`, `PySide6.QtRemoteObjects`, `PySide6.QtHelp`, `PySide6.QtDesigner`, `PySide6.QtPrintSupport`, `PySide6.QtTest`, `PySide6.QtVirtualKeyboard`).
  - **Deterministic TOC filter `_filter_qt_toc(entries)`**:
    - Operates strictly on PyInstaller's 3-tuple TOC entries `(dest_name, src_path, typecode)` in `a.binaries` and `a.datas` before `COLLECT`, normalizing `entry[0]` (`dest_name`) to lowercase POSIX `/` and matching both POSIX (`pyside6/qt/...`) and Windows (`pyside6/...`, which omits the `qt/` directory segment):
      - Drops unused Qt6 plugin directories (`sqldrivers`, `qmltooling`, `vectorimageformats`, `generic`, `egldeviceintegrations`, `sceneparsers`, `assetimporters`, `renderers`, `geoservices`, `position`, `sensors`, `canbus`, `multimedia`, `tls`, `networkinformation`, `printsupport`, `designer`, `texttospeech`, `webview`, `wayland-graphics-integration-server`).
      - Drops specific unused plugins inside retained directories: `platforminputcontexts/*virtualkeyboard*`, `imageformats/*qpdf*/*qtiff*/*qwebp*/*qtga*/*qwbmp*/*qicns*`, `platforms/*qvnc*/*qeglfs*/*qlinuxfb*/*qminimalegl*/*qvkkhrdisplay*`.
      - Drops unused transitive Qt6 libraries: `qt6qml*`, `qt6quick*`, `qt6virtualkeyboard*`, `qt6pdf*`, `qt6network*`, `qt6webengine*`, `qt6sql*`, `qt6multimedia*`, `qt6shadertools*`, `qt6designer*`, `qt6eglfs*`, `qt6lottie*`.
      - Filters all `*.qm` files under `pyside6/qt/translations/` or `pyside6/translations/` to retain only `qtbase_en.qm` and `qtbase_es.qm`.
    - **Critical Linux linkage invariant**: `libQt6OpenGL.so.6` and `libQt6DBus.so.6` MUST NOT be pruned on Linux — `ldd` confirms `wayland-graphics-integration-client/*.so` (including `libqt-plugin-wayland-egl.so`) links `libQt6OpenGL.so.6`, and `libqxcb.so`, `libqwayland.so`, `libqgtk3.so`, and `libqxdgdesktopportal.so` link `libQt6DBus.so.6`.

### 3. Release Archive Compression & Frozen Smoke Verification

- **`.github/workflows/release.yml`**:
  - **Windows portable `.zip`**: Resolve `$zipPath` to an absolute path before changing directory into `dist/`, remove any pre-existing archive (`7z a` appends rather than overwrites), run `7z a -tzip -mx=9 "$zipPath" ".\Asterismo"`, and explicitly verify `if ($LASTEXITCODE -ne 0) { throw ... }` (since `$ErrorActionPreference = "Stop"` does not catch native command exit codes). Preserves top-level `Asterismo/` folder identical to `Compress-Archive`, using 7-Zip preinstalled on `windows-latest`.
  - **Linux portable tarball**: Replace `tar -C dist -czf ...tar.gz` with `tar -C dist -I "xz -T0 -6" -cf "release-assets/Asterismo-${RELEASE_VERSION}-linux-x86_64.tar.xz" Asterismo` and update upload artifact path to `release-assets/*.tar.xz`.
  - **Linux AppImage**: Pass `--comp zstd` to `appimagetool-x86_64.AppImage`: `./appimagetool-x86_64.AppImage --comp zstd AppDir ...`. Gives ~20–25% smaller AppImage with near-instant startup decompression (preferred over `--comp xz` which adds ~150 ms startup overhead).
  - **Expanded smoke checks**:
    - Both OSes: verify `--audfprint-worker --version` passes without `scipy`, assert `_internal/scipy` and pruned Qt6 libraries (`Qt6Qml*`, `Qt6Quick*`, `Qt6Pdf*`, `Qt6VirtualKeyboard*`, `Qt6Network*`, `Qt6WebEngine*`, `Qt6EglFS*`, `Qt6Lottie*`) do not exist, and assert required Qt6 plugins exist (`qwindows.dll`, `qsvg.dll`, `qsvgicon.dll` on Windows; `libqxcb.so`, `libqwayland.so`, `libqoffscreen.so`, `libqsvg.so`, `libqsvgicon.so`, `libqt-plugin-wayland-egl.so` on Linux).
    - Linux: install `libwayland-client0`, `libwayland-cursor0`, and `libxkbcommon-x11-0` alongside existing Qt XCB/OpenGL libraries on `ubuntu-22.04`, then run `ldd` with `LD_LIBRARY_PATH="dist/Asterismo/_internal:dist/Asterismo/_internal/PySide6:dist/Asterismo/_internal/PySide6/Qt/lib:dist/Asterismo/_internal/shiboken6"` across `QtCore.abi3.so`, `QtGui.abi3.so`, `QtWidgets.abi3.so`, `QtSvg.abi3.so`, `libqxcb.so`, `libqwayland.so`, `libqoffscreen.so`, `libqsvg.so`, `libqsvgicon.so`, and `libqt-plugin-wayland-egl.so`, failing if any `"not found"` line appears.
- **`README.md` & `.github/ISSUE_TEMPLATE/bug_report.yml`**: Update Linux portable archive references from `.tar.gz` to `.tar.xz`.

### 4. SQLite Schema, Qt Threading Boundaries & PyInstaller Packaging Impact

- **SQLite Schema Migrations & Rollback**: Zero SQLite schema changes, table modifications, or migrations. Existing `asterismo_state.db` files remain 100% compatible.
- **Qt Worker / Threading Boundaries**: Unchanged. `PySide6-Essentials` provides the exact same `QThread`, `Signal`, `Slot`, and `shiboken6` runtime used by `src/ui/workers/lifecycle.py` and all views.
- **PyInstaller Packaging Impact**: Expected release size drops from ~125–145 MB to ~60–72 MB on Windows (`.zip`), ~140–165 MB to ~45–55 MB on Linux (`.tar.xz`), and ~140–165 MB to ~50–65 MB on Linux (`.AppImage`), with uncompressed disk footprint dropping from ~360–420 MB to ~130–160 MB.

### 5. Pre-Agreed TDD Seams & Verification Strategy

- **Domain logic seams (strict vertical-slice red-green TDD)**:
  1. `stft.stft` / `stft.stft_magnitude`: chunked `float32 -> complex64` and `float64 -> complex128` via `np.fft.rfft` with zero `scipy` imports.
  2. `audfprint_analyze.apply_first_order_hpf` & `Analyzer.find_peaks` / `landmarks2hashes`: exact parity against an independent pure-Python `float64` scalar recurrence (never calling the production helper — avoiding tautological tests) and deterministic hash fixture parity.
  3. `audio_read.wavread` & `tests/helpers/audio_helpers.create_synthetic_wav`: stdlib `wave` round-trip for mono/stereo 16-bit PCM WAV, edge widths, and invalid-file error handling.
  4. `hash_table.HashTable.load_matlab` & `audfprint_match.illustrate_match`: clean module import without `scipy` and explicit `RuntimeError` when `load_matlab()` is called without `scipy`.
  5. `DependencyDoctorService.check_python_packages`: succeeds without `"scipy"` in `REQUIRED_PYTHON_PACKAGES`.
- **Packaging / CI seams (proportional behavioral tests + CI verification, no source-text/snapshot tests)**:
  6. `tests/unit/test_packaging_spec.py`: stub-executed `asterismo.spec` verification (using PyInstaller's real 3-tuple `(dest_name, src_path, typecode)` TOC contract for `a.binaries`/`a.datas`) of `strip` (`True` on `linux`, `False` on `win32` and `darwin`), `upx=False`, `scipy` & unused `PySide6.*` exclusions, explicit `PySide6.*` hidden imports, and `_filter_qt_toc` behavior on synthetic Windows (`PySide6/...`) and Linux (`PySide6/Qt/...`) Qt6 TOC trees.
  7. CI / manual verification: full `uv run pytest` suite after `uv lock` + `uv sync --frozen --group dev`, plus `workflow_dispatch` release workflow run on `windows-latest` and `ubuntu-22.04` validating smoke checks, `ldd`, and final archive sizes.

## Risks / Trade-offs

- **[Audfprint hash drift on edge audio inputs]** → Mitigated by exact Direct Form II Transposed `float32` math, independent `float64` reference parity tests, and real-track audio hash verification (`4356/4356` exact match).
- **[Qt6 over-pruning breaking a Linux desktop environment (Wayland/X11/IME/GTK theme)]** → Mitigated by explicit allowlisting of all desktop/IME/theme/Wayland/XCB/SVG plugins, retaining `libQt6OpenGL.so.6` and `libQt6DBus.so.6`, and automated `ldd` linkage verification in `release.yml`.
- **[Windows `7z` zip directory layout mismatch]** → Mitigated by invoking `7z` from `dist/` targeting `Asterismo` so the archive root contains `Asterismo/` identically to `Compress-Archive`, verified in CI.
- **[Legacy MATLAB `.mat` hash table load]** → Mitigated by lazy import + clear `RuntimeError`; Asterismo exclusively reads/writes `.pklz` databases.

## Migration Plan

- **Deployment**: Changes take effect automatically on the next `v*` tag release (and can be dry-run via `workflow_dispatch`). Existing user `.pklz` databases, SQLite state (`asterismo_state.db`), and provisioned `bin/` tools remain 100% compatible.
- **Rollback**: Reverting the PR restores `PySide6`, `scipy`, unpruned `asterismo.spec`, and `.tar.gz`/default compression cleanly with zero data migration required.
