# Spec Delta

## MODIFIED Requirements

### Requirement: Automated Multi-Platform Self-Contained Release Workflow
`.github/workflows/release.yml` (triggered on `v*` tags and `workflow_dispatch`) SHALL build, smoke-test, and package lean Windows `.zip` (`7z a -tzip -mx=9`) and Linux `.tar.xz` (`xz -T0 -6`) plus `.AppImage` (`--comp zstd`) distributions bundling `packaging/binaries.json` without `scipy`, pruned Qt6 libraries, external OS binaries, or `THIRD_PARTY_LICENSES.txt`, publishing artifacts and `SHA256SUMS.txt` on tag pushes with least-privilege permissions.

#### Scenario: Windows release job builds and smoke-tests portable zip
- **GIVEN** a `v*` tag push or manual `workflow_dispatch` trigger
- **WHEN** the Windows release job executes on `windows-latest`
- **THEN** it SHALL NOT invoke `scripts/fetch_binaries.py`, SHALL sync dependencies with `uv sync --frozen --group packaging`, build `asterismo.spec` via PyInstaller, verify `Asterismo.exe --audfprint-worker --version` succeeds without `scipy`, verify bundled `_internal/packaging/binaries.json`, `_internal/yt_dlp_ejs` solver `.js` assets, and required Qt6 plugins (`qwindows.dll`, `qsvg.dll`, `qsvgicon.dll`), assert `_internal/scipy`, pruned Qt6 DLLs (`Qt6Qml*`, `Qt6Quick*`, `Qt6Pdf*`, `Qt6VirtualKeyboard*`, `Qt6Network*`, `Qt6WebEngine*`, `Qt6EglFS*`, `Qt6Lottie*`), `_internal/bin/{ffmpeg,ffprobe,fpcalc,deno}.exe`, and `_internal/THIRD_PARTY_LICENSES.txt` are absent, and package `Asterismo-<version>-windows-x64-portable.zip` (preserving top-level `Asterismo/` folder structure) using `7z a -tzip -mx=9`.

#### Scenario: Linux release job builds glibc-portable tar.gz and AppImage
- **GIVEN** a `v*` tag push or manual `workflow_dispatch` trigger
- **WHEN** the Linux release job executes on `ubuntu-22.04`
- **THEN** it SHALL NOT invoke `scripts/fetch_binaries.py` and SHALL NOT install `ffmpeg`, `chromaprint`, or `deno` via `apt-get`, SHALL install required Qt XCB/Wayland/OpenGL runtime libraries (including `libwayland-client0`, `libwayland-cursor0`, and `libxkbcommon-x11-0`), SHALL sync `uv sync --frozen --group packaging`, build `asterismo.spec`, verify `Asterismo --audfprint-worker --version` succeeds without `scipy`, verify bundled `_internal/packaging/binaries.json`, `_internal/yt_dlp_ejs` solver `.js` assets, and required Qt6 plugins (`libqxcb.so`, `libqwayland.so`, `libqoffscreen.so`, `libqsvg.so`, `libqsvgicon.so`, `libqt-plugin-wayland-egl.so`), assert `_internal/scipy`, pruned Qt6 shared libraries (`libQt6Qml*`, `libQt6Quick*`, `libQt6Pdf*`, `libQt6VirtualKeyboard*`, `libQt6Network*`, `libQt6WebEngine*`, `libQt6EglFS*`, `libQt6Lottie*`), `_internal/bin/{ffmpeg,ffprobe,fpcalc,deno}`, and `_internal/THIRD_PARTY_LICENSES.txt` are absent, verify via `ldd` against `_internal` (including `_internal/PySide6`, `_internal/PySide6/Qt/lib`, and `_internal/shiboken6`) that core PySide6 modules and retained Qt plugins (including `libqt-plugin-wayland-egl.so`) have zero `"not found"` shared library dependencies, and produce both `Asterismo-<version>-linux-x86_64.tar.xz` (via `xz -T0 -6`) and `Asterismo-<version>-x86_64.AppImage` (via `appimagetool --comp zstd`).

#### Scenario: Tag push publishes GitHub Release with checksums while manual dispatch stays dry-run
- **GIVEN** completed Windows and Linux release build jobs
- **WHEN** the workflow was triggered by a `v*` tag push versus `workflow_dispatch`
- **THEN** on a `v*` tag push the publish job (scoped with `contents: write`, while build jobs keep `contents: read`) SHALL generate `SHA256SUMS.txt` and publish all release archives (`.zip`, `.tar.xz`, `.AppImage`) to a GitHub Release, whereas on `workflow_dispatch` it SHALL upload workflow artifacts without creating or modifying a GitHub Release.
