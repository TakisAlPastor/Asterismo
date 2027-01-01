# Spec Delta

## MODIFIED Requirements

### Requirement: Declarative Project Metadata and Dependency Groups
The repository root SHALL provide a `pyproject.toml` file declaring Python `>=3.12` compatibility, lean runtime dependencies using `PySide6-Essentials>=6.8.0` and omitting `scipy` (matched by `REQUIRED_PYTHON_PACKAGES` in `src/core/config/constants.py`), separate `dev` and `packaging` dependency groups, and default pytest discovery settings.

#### Scenario: Clean environment installs runtime and test dependencies reproducibly
- **GIVEN** a clean Python `>=3.12` environment with `pyproject.toml` and the committed lockfile
- **WHEN** dependencies are synced in frozen mode with the `dev` group enabled
- **THEN** `PySide6-Essentials` and all runtime/test dependencies SHALL install cleanly without `scipy`, `PySide6-Addons`, `PySide6-WebEngine`, or `PySide6-Pdf` and without modifying the lockfile, `DependencyDoctorService.check_python_packages()` SHALL pass without `scipy`, and `pytest` SHALL discover tests under `tests/` without extra CLI path flags.

#### Scenario: Packaging dependencies remain isolated from default installs
- **GIVEN** `pyproject.toml` with separate `dev` and `packaging` dependency groups
- **WHEN** only runtime and `dev` dependencies are synced
- **THEN** packaging-only tools such as PyInstaller SHALL NOT be installed unless the `packaging` group is explicitly requested.

#### Scenario: Unsupported Python version is rejected
- **GIVEN** an environment running Python `< 3.12`
- **WHEN** dependency resolution or installation evaluates `pyproject.toml`
- **THEN** the installer SHALL reject the environment based on the `requires-python = ">=3.12"` constraint.

### Requirement: Strict Interface-Checked UI Test Doubles and Cross-Platform Packaging Spec Validation
UI-layer tests SHALL focus on critical behavioral seams using strict interface-checked test doubles (`create_autospec` or concrete instances) while excluding purely visual/presentation assertions, and packaging spec tests SHALL validate executed cross-platform `datas`/`binaries` collection, Qt6 TOC pruning, and platform-specific `strip`/`upx` invariants for `asterismo.spec`.

#### Scenario: UI-layer tests target critical behavioral seams instead of visual presentation
- **GIVEN** the automated test suite covering `src/ui/` and integration vertical slices
- **WHEN** UI-layer tests are authored or maintained
- **THEN** they SHALL verify critical behavioral seams (`QThread` lifecycle and bounded shutdown, worker signal/cancellation/teardown contracts, shared runner/locator propagation, scan/quota guards, cross-view wiring, and end-to-end persistence/pipeline flows) and SHALL NOT assert purely visual presentation details such as QSS hex color tokens, exact localized button labels, or private table/card layout indices.

#### Scenario: Misspelled collaborator attribute fails immediately under strict autospec
- **GIVEN** a scanner view unit test mocking a cloud recognition adapter via `create_autospec`
- **WHEN** test setup or production code accesses a non-existent attribute such as `quota_exhausted` instead of `is_quota_exhausted`
- **THEN** Python SHALL raise `AttributeError` immediately rather than silently creating a mock attribute.

#### Scenario: Packaging spec AST validation checks structural and runtime invariants
- **GIVEN** the repository's `asterismo.spec` file
- **WHEN** packaging spec unit tests inspect its configuration
- **THEN** they SHALL verify that the `Analysis` entry script resolves to `src/main.py`, all `src.*` entries in `hidden_imports` are deduplicated and resolve to existing modules or packages, `"scipy"` and unused `PySide6.*` modules are in `excludes`, explicit `PySide6.{QtCore,QtGui,QtWidgets,QtSvg}` and `shiboken6` plus core runtime packages (`numpy`, `joblib`, `docopt`, `psutil`, `httpx`, `shazamio`, `yt_dlp`, `yt_dlp_ejs`, `curl_cffi`, `sqlite3`) are included, `pytest` is in `excludes`, and `PYZ`, `EXE` (`console=False`, `name="Asterismo"`), and `COLLECT` targets are present.

#### Scenario: Packaging spec execution tests verify vendored audfprint bundling and OS-specific binary filtering
- **GIVEN** `asterismo.spec` executed with stub `Analysis`/`PYZ`/`EXE`/`COLLECT` globals (enforcing PyInstaller's 3-tuple `(dest, src, typecode)` TOC contract) against temporary `SPECPATH` fixtures containing `src/core/fingerprinter/audfprint/` (with `.py` files and `__pycache__`), `packaging/binaries.json`, `packaging/THIRD_PARTY_LICENSES.txt`, and synthetic Windows (`PySide6/...`) and POSIX (`PySide6/Qt/...`) Qt6 binary/data TOC entries
- **WHEN** packaging spec unit tests run simulating `win32`, `linux`, and `darwin` platforms
- **THEN** they SHALL verify that vendored `audfprint` `.py` files and `packaging/binaries.json` are bundled without `__pycache__` or `THIRD_PARTY_LICENSES.txt`, `binaries` remains empty, pruned Qt6 plugins/libs/translations are filtered out while required desktop/CI/IME/SVG plugins and `qtbase_{en,es}.qm` are retained, `strip` is `True` on `linux` and `False` on `win32` and `darwin`, and `upx` is `False` everywhere.
