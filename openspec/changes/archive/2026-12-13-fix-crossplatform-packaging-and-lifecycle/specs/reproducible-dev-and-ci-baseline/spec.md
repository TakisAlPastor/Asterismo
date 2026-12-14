# Spec Delta

## REMOVED Requirements

### Requirement: Strict Interface-Checked UI Test Doubles and Baseline Packaging Spec Validation
**Reason**: Superseded once `fix-crossplatform-packaging-and-lifecycle` implements full cross-platform PyInstaller bundling and spec execution tests, removing the deferred frozen-runtime baseline placeholder.
**Migration**: Replaced by `Strict Interface-Checked UI Test Doubles and Cross-Platform Packaging Spec Validation`.

## ADDED Requirements

### Requirement: Strict Interface-Checked UI Test Doubles and Cross-Platform Packaging Spec Validation
Scanner view unit tests SHALL use strict interface-checked test doubles (`create_autospec` or concrete instances) so attribute typos fail immediately, and packaging spec tests SHALL validate both AST invariants and executed cross-platform `datas`/`binaries` collection for `asterismo.spec`.

#### Scenario: Misspelled collaborator attribute fails immediately under strict autospec
- **GIVEN** a scanner view unit test mocking a cloud recognition adapter via `create_autospec`
- **WHEN** test setup or production code accesses a non-existent attribute such as `quota_exhausted` instead of `is_quota_exhausted`
- **THEN** Python SHALL raise `AttributeError` immediately rather than silently creating a mock attribute.

#### Scenario: Packaging spec AST validation checks structural and runtime invariants
- **GIVEN** the repository's `asterismo.spec` file
- **WHEN** packaging spec unit tests parse the spec AST
- **THEN** they SHALL verify that the `Analysis` entry script resolves to `src/main.py`, all `src.*` entries in `hidden_imports` are deduplicated and resolve to existing modules or packages, core runtime packages (`PySide6`, `numpy`, `scipy`, `joblib`, `docopt`, `psutil`, `httpx`, `shazamio`, `yt_dlp`, `curl_cffi`, `sqlite3`) are included and not in `excludes`, `pytest` is in `excludes`, and `PYZ`, `EXE` (`console=False`, `name="Asterismo"`), and `COLLECT` targets are present.

#### Scenario: Packaging spec execution tests verify vendored audfprint bundling and OS-specific binary filtering
- **GIVEN** `asterismo.spec` executed with stub `Analysis`/`PYZ`/`EXE`/`COLLECT` globals against temporary `SPECPATH` fixtures containing `src/core/fingerprinter/audfprint/` (with `.py` files and `__pycache__`) and `bin/` (with Windows `.exe`/`.DLL`, POSIX executables, and versioned `libfoo.so.1.2`/`.dylib` files)
- **WHEN** packaging spec unit tests run simulating both `win32` and POSIX platforms
- **THEN** they SHALL verify that vendored `audfprint` `.py` files are bundled into `datas` without `__pycache__`, Windows collects `.exe`/`.dll` case-insensitively, and POSIX excludes `.exe`/`.dll`/`.bat`/`.cmd` while collecting executable tools and `.so*`/`.dylib` libraries.
