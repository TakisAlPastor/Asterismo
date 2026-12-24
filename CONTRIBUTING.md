# Contributing to Asterismo

Thank you for your interest in contributing to **Asterismo**. This project is maintained by a solo developer, so clear issue reports and focused, well-tested pull requests help keep the codebase healthy and reviews fast.

## Before You Start

- **Small fixes and docs**: Feel free to open a pull request directly for typos, documentation updates, or clearly scoped bug fixes.
- **New features or architectural changes**: Please open a [Feature Request](https://github.com/TakisAlPastor/Asterismo/issues/new?template=feature_request.yml) first so we can align on scope and design before you invest time in implementation.
- **Keep PRs focused**: One concern per pull request. Avoid mixing unrelated refactors, formatting sweeps, or multiple features in a single PR.

## Development Setup

Asterismo requires **Python 3.12+** and [`uv`](https://docs.astral.sh/uv/).

```bash
# 1. Clone your fork and enter the repository
git clone https://github.com/<your-username>/Asterismo.git
cd Asterismo

# 2. Install runtime and development dependencies
uv sync --group dev

# 3. (Optional) Download and smoke-test pinned external binaries into bin/
uv run python scripts/fetch_binaries.py --verify

# 4. Run the application
uv run python -m src.main
```

### Running Tests

```bash
# Run the full test suite
uv run pytest

# Run only unit tests (faster, no external binary/full-restart integration tests)
uv run pytest -m "not integration"
```

On headless Linux environments, set `QT_QPA_PLATFORM=offscreen` when running `pytest`.

## Architecture & Code Guidelines

Please keep contributions aligned with the existing structure and invariants:

- **Strict `core` / `ui` separation**: Everything under `src/core/` must remain completely decoupled from `PySide6` and UI concerns.
- **Non-blocking UI**: Long-running operations (downloads, audio synthesis, `.pklz` indexing/building, scanning) must run off the Qt main thread with cooperative cancellation and clean worker/subprocess shutdown.
- **Centralized UI strings**: Route all user-facing copy through `src/ui/strings.py` instead of hardcoding strings in widgets so localization remains straightforward.
- **Cross-platform compatibility**: Preserve compatibility across Windows and Linux (use `pathlib.Path`, avoid shell-specific assumptions, and keep subprocess handling safe for frozen PyInstaller builds).
- **Secrets & third-party binaries**: Never hardcode, log, or commit API keys, webhooks, `.secrets.json`, or third-party binaries

### Reference Documentation

The repository includes behavioral specifications under [`openspec/specs/`](openspec/specs/) along with [`DESIGN.md`](DESIGN.md) and [`PRODUCT.md`](PRODUCT.md) for UI and product guidelines. These documents are useful reference material for understanding existing design decisions, though you do not need to learn or use OpenSpec to submit a contribution.

## Pull Request Titles & Conventional Commits

Asterismo uses **squash-merge** and `release-please` to derive version numbers and changelogs from PR titles. Please format your PR title using [Conventional Commits](https://www.conventionalcommits.org/):

- `feat(<scope>): ...` — new user-facing feature (appears in changelog)
- `fix(<scope>): ...` — user-facing bug fix (appears in changelog)
- `perf(<scope>): ...` — user-facing performance improvement (appears in changelog)
- `docs(<scope>): ...` — documentation only
- `test(<scope>): ...` — tests only
- `refactor(<scope>): ...` — internal code restructuring without behavior change
- `ci(<scope>): ...` / `chore(<scope>): ...` — CI, build, or maintenance tasks

Only use `feat`, `fix`, or `perf` when the change has direct user-visible impact.

## AI-Assisted Contributions

Asterismo itself is developed using AI coding agents under a structured engineering workflow—relying on **OpenSpec** for behavioral specifications, **TDD** for domain logic and bug fixes, **Impeccable** (`DESIGN.md` / `PRODUCT.md`) for UI consistency, and automated cross-platform CI as a safety net.

Both manual and AI-assisted contributions are welcome (especially idiomatic Python and PySide6 improvements). If you contribute with an AI agent, I **strongly recommend** following a similar discipline to keep changes consistent with the codebase:

- Feed your agent relevant specs from `openspec/specs/` and guidelines from `DESIGN.md` before generating code.
- Use a test-first (TDD) workflow for domain logic, persistence, and bug fixes.
- Understand, and locally test what you submit.
- Keep diffs minimal and scoped to a single issue—unreviewed bulk refactors or low-context generated PRs may be closed without review.

## Reporting Security Issues

Please do not open public issues for security vulnerabilities. See [SECURITY.md](SECURITY.md) for private reporting instructions.
