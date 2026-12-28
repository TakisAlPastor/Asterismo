# Design

## Context

See `proposal.md` for motivation. Currently, `release-please` bumps `pyproject.toml` (via `release-type: "python"`) and `uv.lock` (via `extra-files`), while `scripts/validate_release.py` runs under `uv run --no-project --python 3.12 python scripts/validate_release.py` in `.github/workflows/release.yml` to enforce tag vs `pyproject.toml` parity. Because `pyproject.toml` sets `[tool.uv] package = false`, Asterismo is not installed as a wheel/dist-info package, and `asterismo.spec` does not bundle `pyproject.toml` in `datas`.

## Goals / Non-Goals

**Goals:**
- Keep `APP_VERSION` in `src/core/config/constants.py` a plain static string with zero runtime I/O or import-time side effects.
- Automatically bump `APP_VERSION` in every `release-please` PR.
- Catch any drift between `pyproject.toml` and `src/core/config/constants.py` in both `scripts/validate_release.py` and the unit test suite, while preserving `validate_release.py`'s stdlib-only (`--no-project`) execution constraint.

**Non-Goals:**
- Runtime parsing of `pyproject.toml` or converting the project to an installable package (`package = true`).
- Injecting `dev-<sha>` build identifiers into the UI for manual `workflow_dispatch` runs.
- Any changes to SQLite schemas, Qt worker/threading boundaries, or PyInstaller bundling (`asterismo.spec`).

## Decisions

### 1. Sync mechanism: `release-please` `generic` extra-file
- **Decision**: Add `src/core/config/constants.py` to `extra-files` in `release-please-config.json` with `"type": "generic"` and annotate `APP_VERSION: str = "0.2.1"  # x-release-please-version`.
- **Rationale**: Reuses the existing `release-please` automation pattern already established for `uv.lock`, requires zero new dependencies, and keeps `APP_VERSION` statically compiled into PyInstaller's `PYZ` archive across Windows, Linux, and macOS.
- **Alternatives considered**:
  - *Read `pyproject.toml` at runtime via `tomllib`*: Requires bundling `pyproject.toml` in `asterismo.spec` `datas`, adding `_MEIPASS` path resolution and fallback error handling at import time.
  - *`importlib.metadata.version("asterismo")`*: Requires flipping `[tool.uv] package = true`, adding a build backend, and copying package metadata in PyInstaller.
  - *Build-time `_build_info.py` / `build_version.txt` injection*: Adds complexity to `asterismo.spec` and `release.yml` solely to display `dev-<sha>` on occasional manual builds.

### 2. Parsing `APP_VERSION` in `scripts/validate_release.py` via stdlib `ast`
- **Decision**: Add `load_app_version(constants_path: Path = DEFAULT_CONSTANTS_PATH) -> str` to `scripts/validate_release.py` using `ast.parse()` with explicit `encoding="utf-8"` file reads. Support both annotated assignments (`APP_VERSION: str = "..."`) and plain assignments (`APP_VERSION = "..."`) where the RHS is a non-empty `str` constant.
- **Rationale**:
  - Preserves `--no-project` stdlib-only execution in `.github/workflows/release.yml` (no importing `src.*`, no risk of pulling in `PySide6` or executing module-level code).
  - Cross-platform safe on Windows (explicit UTF-8 avoids locale `cp1252` failures).
  - Exposes `constants_path: Path = DEFAULT_CONSTANTS_PATH` on `validate_release_ref()` and `--constants` on the CLI parser, mirroring the existing `pyproject_path` / `--pyproject` seam for isolated unit testing with `tmp_path`.
- **Alternative considered**: Regex matching on `APP_VERSION = ...`. Rejected because `ast.parse` cleanly handles quotes, inline comments (`# x-release-please-version`), type annotations, and syntax errors without fragile regex edge cases.

### 3. Parity check scope in `validate_release_ref()`
- **Decision**: Load both `pyproject_version` and `app_version` at the start of `validate_release_ref()` and fail immediately if `app_version != pyproject_version`, before branching on tag vs non-tag (`workflow_dispatch`) refs.
- **Rationale**: Ensures even non-tag `workflow_dispatch` builds fail fast if someone manually edited `pyproject.toml` or `constants.py` out of sync.

### 4. Architecture & Packaging Impact
- **SQLite migrations**: None (not applicable).
- **Qt worker/threading boundaries**: None; `src/ui/main_window.py` already imports `APP_VERSION` from `src.core.config` on the main thread during widget initialization.
- **PyInstaller packaging**: Zero changes to `asterismo.spec`. `src.core.config.constants` is already in `hidden_imports` and compiled into the frozen bundle on Windows, Linux tarball, and Linux AppImage.

### 5. Verification & TDD Seams
- **Pre-agreed test seams** (vertical red-green slices in `tests/unit/test_validate_release.py`):
  1. `load_app_version(constants_path)` — verifies annotated/plain extraction, missing file, syntax error, missing `APP_VERSION`, and non-string/blank value.
  2. `validate_release_ref(..., constants_path=...)` — verifies parity pass/fail on both tag pushes and `workflow_dispatch` refs.
  3. `main(["--pyproject", ..., "--constants", ...])` — verifies CLI exit codes and stderr error reporting on mismatch.
  4. Live repository parity test — verifies `load_pyproject_version()` matches `load_app_version()` (and imported `APP_VERSION`) against the real repository files.
- **Proportional non-TDD verification**: `release-please-config.json` and the `# x-release-please-version` marker are CI/release config verified by JSON schema inspection / manual review rather than brittle source-text matching tests.

## Risks / Trade-offs

- **Marker accidentally deleted during a future edit** → Mitigated by the live repository parity test in `tests/unit/test_validate_release.py` and the `validate_release.py` CI gate, which fail as soon as `pyproject.toml` and `constants.py` diverge on the next release.
- **Existing callers of `validate_release_ref` in tests omit `constants_path`** → Defaulting `constants_path` to `DEFAULT_CONSTANTS_PATH` (`Path("src/core/config/constants.py")`) preserves CLI zero-arg ergonomics, while existing unit tests in `tests/unit/test_validate_release.py` must pass a matching `tmp_path` constants fixture so they remain isolated from the live repo version.
