# Goldfish Review

## Findings

### Blocker
- **Windows Qt6 TOC paths omit the `Qt/` directory segment** (`design.md:71`, `specs/pyinstaller-frozen-runtime/spec.md:16`): On Windows, `PySide6-Essentials` places translations at `PySide6/translations/`, plugins at `PySide6/plugins/`, and DLLs at `PySide6/` (no `Qt/` segment). Filtering only `pyside6/qt/...` leaves Windows translations and plugins unpruned.
- **Unpruned `PySide6-Essentials` plugin directories link pruned Qt6 libraries** (`design.md:68-70`, `specs/pyinstaller-frozen-runtime/spec.md:16`): `PySide6-Essentials` 6.12.1 includes `plugins/vectorimageformats/libqlottievectorimage.so` (links `Qt6Quick`/`Qt6Qml`/`Qt6Network`/`Qt6Lottie`), `plugins/generic/libqtuiotouchplugin.so` (links `Qt6Network`), and `plugins/egldeviceintegrations/libqeglfs-*.so` (links `Qt6EglFSDeviceIntegration`). Pruning `Qt6Qml`/`Qt6Quick`/`Qt6Network` without pruning those directories and `Qt6EglFS*`/`Qt6Lottie*` leaves dangling binaries.
- **Linux `ldd` smoke check missing runner libraries and Wayland EGL target** (`design.md:72,82`, `specs/external-binary-provisioning-and-release/spec.md:16`, `.github/workflows/release.yml:136-153`): `libqwayland.so` links `libwayland-client.so.0` and `libwayland-cursor.so.0`, and `libqxcb.so` links `libxkbcommon-x11.so.0`, which are not installed in `release.yml`'s `ubuntu-22.04` step. Also `libqt-plugin-wayland-egl.so` was omitted from the `ldd` target list and `LD_LIBRARY_PATH` omitted `_internal/PySide6` and `_internal/shiboken6`.

### Major
- **`wave.open()` rejects `pathlib.Path` in Python 3.12** (`design.md:45-48,51-52`, `src/core/fingerprinter/audfprint/audio_read.py:94-100`): `audio_read.wavread()` must normalize `os.fspath(filename)` when `isinstance(filename, os.PathLike)` and `audio_helpers.py` must pass `str(path)`.
- **`strip = sys.platform != "win32"` breaks macOS Mach-O code signatures** (`design.md:18,63`, `specs/pyinstaller-frozen-runtime/spec.md:6,36`): Stripping Mach-O binaries invalidates ad-hoc/Apple code signatures (`SIGKILL` on ARM64). Scope `strip` to Linux (`sys.platform.startswith("linux")`).
- **PyInstaller 3-tuple TOC contract vs 2-tuple stub in `test_packaging_spec.py`** (`design.md:66-67,100`, `tests/unit/test_packaging_spec.py:18-28`): Real PyInstaller `a.binaries`/`a.datas` use 3-tuples `(dest_name, src_path, typecode)` where `entry[0]` is destination, whereas the current stub forwards 2-tuples `(src_path, dest_dir)`. Both `_filter_qt_toc` and the test stub must enforce the 3-tuple contract.
- **Windows `7z` PowerShell command pitfalls** (`design.md:77`, `.github/workflows/release.yml:104-111`): Relative `$zipPath` breaks when changing directory into `dist/`, `7z a` appends if a file exists, and `$ErrorActionPreference = "Stop"` does not catch non-zero `$LASTEXITCODE` from native tools.
- **`apply_first_order_hpf` dtype upcast risk on `np.float64` pole** (`design.md:38-40`): Passing a `np.float64` scalar for `pole` or omitting `dtype=xT.dtype` on `z` silently upcasts the recurrence to `float64`. Explicitly cast `pole = xT.dtype.type(pole)` and allocate `z` in `xT.dtype`.

### Nit
- **Translation pruning wording mismatch** (`specs/pyinstaller-frozen-runtime/spec.md:16` vs `design.md:71`): Align `spec.md` to cover all non-retained `*.qm` files (not only `qtbase_*.qm`).
- **Missed `.tar.gz` reference in issue template** (`.github/ISSUE_TEMPLATE/bug_report.yml:18`): Update alongside `README.md`.
- **Missing test file in `proposal.md` Impact** (`proposal.md:27`): Include `tests/unit/test_dependency_doctor.py`.
- **24-bit PCM WAV sign extension** (`design.md:47`): Pad LSB byte with `0` into `<i4` and divide by `2**31` so bit 23 sign-extends cleanly.

## Decisions & Applied Updates

- **All 3 Blockers fixed directly in `specs/` and `design.md`**:
  - Normalized `_filter_qt_toc` and `specs/pyinstaller-frozen-runtime/spec.md` to match both Windows (`PySide6/...`) and POSIX (`PySide6/Qt/...`) layouts.
  - Added `vectorimageformats`, `generic`, `egldeviceintegrations`, `qt6eglfs*`, and `qt6lottie*` to pruned Qt6 plugins/libs.
  - Added `libwayland-client0`, `libwayland-cursor0`, `libxkbcommon-x11-0`, `libqt-plugin-wayland-egl.so`, and `_internal/PySide6:_internal/shiboken6` `LD_LIBRARY_PATH` to the Linux `ldd` smoke check in `specs/external-binary-provisioning-and-release/spec.md` and `design.md`.
- **All 5 Majors fixed directly in `proposal.md`, `specs/`, and `design.md`**:
  - Scoped `strip` to `sys.platform.startswith("linux")` across `proposal.md`, `specs/`, and `design.md`.
  - Required `os.fspath()` normalization in `audio_read.wavread()` and `str(path)` in `audio_helpers.py`.
  - Specified the 3-tuple `(dest_name, src_path, typecode)` TOC contract for `_filter_qt_toc` and `test_packaging_spec.py`.
  - Documented absolute `$zipPath`, pre-removal, and `$LASTEXITCODE` check for Windows `7z` packaging.
  - Specified `xT.dtype.type(pole)` cast and `dtype=xT.dtype` accumulator in `apply_first_order_hpf`.
- **All 4 Nits fixed directly in `proposal.md`, `specs/`, and `design.md`**:
  - Aligned `*.qm` translation pruning wording, added `.github/ISSUE_TEMPLATE/bug_report.yml` and `tests/unit/test_dependency_doctor.py`, and documented 24-bit PCM LSB-zero-pad sign extension.
