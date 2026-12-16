"""Unit tests validating .github/workflows/release.yml structure and security invariants."""

from __future__ import annotations

import re
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
RELEASE_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "release.yml"


def _read_workflow() -> str:
    assert RELEASE_WORKFLOW_PATH.is_file(), ".github/workflows/release.yml must exist"
    return RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8")


def _extract_top_level_block(content: str, key: str) -> str:
    """Extract a top-level YAML block (0-space indentation) by key name."""
    lines = content.splitlines()
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        if re.match(rf"^{re.escape(key)}:\s*$", line):
            start_idx = idx
            break
    assert start_idx is not None, f"Top-level key '{key}:' not found in release.yml"

    block_lines = [lines[start_idx]]
    for line in lines[start_idx + 1 :]:
        if line and not line.startswith((" ", "\t", "#")):
            break
        block_lines.append(line)
    return "\n".join(block_lines)


def _extract_job_block(content: str, job_name: str) -> str:
    """Extract a job block nested under top-level `jobs:` (2-space indentation)."""
    jobs_block = _extract_top_level_block(content, "jobs")
    lines = jobs_block.splitlines()
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        if re.match(rf"^  {re.escape(job_name)}:\s*$", line):
            start_idx = idx
            break
    assert start_idx is not None, f"Job '{job_name}' not found under jobs: in release.yml"

    block_lines = [lines[start_idx]]
    for line in lines[start_idx + 1 :]:
        if re.match(r"^  [A-Za-z0-9_-]+:\s*$", line):
            break
        block_lines.append(line)
    return "\n".join(block_lines)


def test_release_workflow_triggers_and_least_privilege_permissions() -> None:
    """Workflow triggers on v* tags and workflow_dispatch, with top-level contents: read only."""
    content = _read_workflow()
    on_block = _extract_top_level_block(content, "on")
    assert "workflow_dispatch:" in on_block
    assert "tags:" in on_block
    assert "v*" in on_block

    perms_block = _extract_top_level_block(content, "permissions")
    assert "contents: read" in perms_block
    assert "contents: write" not in perms_block


def test_validate_job_enforces_version_parity_and_least_privilege() -> None:
    """validate job runs first with read-only permissions and exposes release outputs."""
    content = _read_workflow()
    job = _extract_job_block(content, "validate")

    assert "runs-on: ubuntu-latest" in job
    assert "contents: write" not in job
    assert "scripts/validate_release.py" in job
    assert "release_version:" in job
    assert "is_prerelease:" in job


def test_build_windows_job_invariants() -> None:
    """build-windows runs on windows-latest, omits build-time binaries, builds, smoke-tests, and zips."""
    content = _read_workflow()
    job = _extract_job_block(content, "build-windows")

    assert "runs-on: windows-latest" in job
    assert "needs: [validate]" in job
    assert "needs.validate.outputs.release_version" in job
    assert "${{ github.ref" not in job
    assert "contents: write" not in job
    assert "fetch_binaries.py" not in job
    assert "uv sync --frozen --group packaging" in job
    assert "pyinstaller asterismo.spec --clean --noconfirm" in job
    assert "--audfprint-worker --version" in job
    assert "Start-Process" in job
    assert "-Wait" in job and "-PassThru" in job
    assert "-RedirectStandardOutput" in job and "-RedirectStandardError" in job
    assert "$proc.ExitCode" in job
    assert "$LASTEXITCODE" not in job
    assert r"dist\Asterismo\_internal\packaging\binaries.json" in job
    assert "ffmpeg.exe" in job and "ffprobe.exe" in job and "fpcalc.exe" in job
    assert "THIRD_PARTY_LICENSES.txt" in job
    assert "Unexpected bundled file" in job
    assert "-windows-x64-portable.zip" in job


def test_build_linux_job_invariants() -> None:
    """build-linux runs on ubuntu-22.04, omits build-time binaries, smoke-tests, and builds tar.gz + AppImage."""
    content = _read_workflow()
    job = _extract_job_block(content, "build-linux")

    assert "runs-on: ubuntu-22.04" in job
    assert "needs: [validate]" in job
    assert "needs.validate.outputs.release_version" in job
    assert "${{ github.ref" not in job
    assert "contents: write" not in job
    assert "fetch_binaries.py" not in job
    assert "uv sync --frozen --group packaging" in job
    assert "pyinstaller asterismo.spec --clean --noconfirm" in job
    assert "--audfprint-worker --version" in job
    assert "dist/Asterismo/_internal/packaging/binaries.json" in job
    assert "THIRD_PARTY_LICENSES.txt" in job
    assert "! test -e" in job
    assert "-linux-x86_64.tar.gz" in job
    assert "-x86_64.AppImage" in job
    assert "APPIMAGE_EXTRACT_AND_RUN" in job
    assert "name: release-linux-x86_64-tarball" in job
    assert "name: release-linux-x86_64-appimage" in job

    # Ensure apt-get never installs ffmpeg or fpcalc/chromaprint on the Linux release runner
    apt_lines = [line for line in job.splitlines() if "apt-get install" in line or "ffmpeg" in line]
    for line in apt_lines:
        if "apt-get install" in line:
            assert "ffmpeg" not in line
            assert "chromaprint" not in line
            assert "fpcalc" not in line


def test_publish_job_scopes_write_permission_and_generates_checksums() -> None:
    """publish job runs only on v* tags, requests contents: write, and generates SHA256SUMS.txt."""
    content = _read_workflow()
    job = _extract_job_block(content, "publish")

    assert "validate" in job and "build-windows" in job and "build-linux" in job
    assert "startsWith(github.ref, 'refs/tags/v')" in job
    assert "contents: write" in job
    assert "SHA256SUMS.txt" in job
    assert "sha256sum" in job
    assert "gh release create" in job
    assert "--repo" in job
    assert "GITHUB_REPOSITORY" in job
    assert "--verify-tag" in job
    assert "--prerelease" in job
    assert "needs.validate.outputs.is_prerelease" in job
