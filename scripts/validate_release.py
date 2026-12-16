#!/usr/bin/env python3
"""Validate release metadata and emit GitHub Actions outputs for release.yml.

Ensures tagged releases follow Semantic Versioning (vMAJOR.MINOR.PATCH[-prerelease]),
match [project].version in pyproject.toml, and flag pre-releases accurately.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sys
import tomllib

DEFAULT_PYPROJECT_PATH = Path("pyproject.toml")
TAG_REF_PREFIX = "refs/tags/"
SHORT_SHA_LENGTH = 7

# Strict SemVer 2.0.0 tag pattern (leading 'v', no build metadata in git tags).
SEMVER_TAG_RE = re.compile(
    r"^v(?P<core>(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))"
    r"(?:-(?P<prerelease>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)

# Maps SemVer pre-release identifiers to their PEP 440 canonical equivalents.
PEP440_PRERELEASE_MAP = {
    "alpha": "a",
    "beta": "b",
    "rc": "rc",
}
PEP440_PRERELEASE_RE = re.compile(r"^(alpha|beta|rc)\.(0|[1-9]\d*)$")


class ReleaseValidationError(ValueError):
    """Raised when release tag or project version metadata is invalid."""


@dataclass(frozen=True, slots=True)
class ReleaseMetadata:
    """Resolved release version and channel flags for CI jobs."""

    release_version: str
    is_prerelease: bool
    is_tag_release: bool


def load_pyproject_version(pyproject_path: Path = DEFAULT_PYPROJECT_PATH) -> str:
    """Read and return [project].version from pyproject.toml."""
    if not pyproject_path.is_file():
        raise ReleaseValidationError(f"pyproject.toml not found at: {pyproject_path}")

    with pyproject_path.open("rb") as handle:
        data = tomllib.load(handle)

    project = data.get("project")
    if not isinstance(project, dict):
        raise ReleaseValidationError("Missing [project] table in pyproject.toml")

    version = project.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ReleaseValidationError("Missing or empty [project].version in pyproject.toml")

    return version.strip()


def accepted_pyproject_versions(core: str, prerelease: str | None) -> set[str]:
    """Return the set of pyproject.toml version strings accepted for a SemVer tag."""
    if prerelease is None:
        return {core}

    accepted = {f"{core}-{prerelease}"}
    pep_match = PEP440_PRERELEASE_RE.match(prerelease)
    if pep_match:
        label, number = pep_match.groups()
        accepted.add(f"{core}{PEP440_PRERELEASE_MAP[label]}{number}")
    return accepted


def validate_release_ref(
    github_ref: str,
    github_ref_name: str,
    github_sha: str,
    pyproject_path: Path = DEFAULT_PYPROJECT_PATH,
) -> ReleaseMetadata:
    """Validate git ref metadata against pyproject.toml and resolve release version.

    For tag pushes (`refs/tags/v*`), enforces strict SemVer and version parity with
    pyproject.toml. For non-tag runs (e.g. `workflow_dispatch`), resolves a `dev-<sha>`
    version after verifying pyproject.toml is readable.
    """
    pyproject_version = load_pyproject_version(pyproject_path)

    if not github_ref.startswith(TAG_REF_PREFIX):
        cleaned_sha = github_sha.strip()
        if len(cleaned_sha) < SHORT_SHA_LENGTH:
            raise ReleaseValidationError(
                f"GITHUB_SHA must be at least {SHORT_SHA_LENGTH} characters, got: {github_sha!r}"
            )
        return ReleaseMetadata(
            release_version=f"dev-{cleaned_sha[:SHORT_SHA_LENGTH]}",
            is_prerelease=False,
            is_tag_release=False,
        )

    tag = github_ref_name.strip()
    match = SEMVER_TAG_RE.match(tag)
    if not match:
        raise ReleaseValidationError(
            f"Tag {tag!r} is not a valid SemVer tag. Expected format: "
            "vMAJOR.MINOR.PATCH or vMAJOR.MINOR.PATCH-prerelease (e.g. v0.2.0 or v0.2.0-beta.1)."
        )

    core = match.group("core")
    prerelease = match.group("prerelease")
    accepted = accepted_pyproject_versions(core, prerelease)

    if pyproject_version not in accepted:
        expected_display = " or ".join(sorted(accepted))
        raise ReleaseValidationError(
            f"Tag {tag!r} does not match pyproject.toml [project].version ({pyproject_version!r}). "
            f"Expected pyproject.toml version to be {expected_display}."
        )

    return ReleaseMetadata(
        release_version=tag,
        is_prerelease=prerelease is not None,
        is_tag_release=True,
    )


def write_github_outputs(metadata: ReleaseMetadata, output_path: Path) -> None:
    """Append resolved release outputs to the GitHub Actions GITHUB_OUTPUT file."""
    lines = [
        f"release_version={metadata.release_version}\n",
        f"is_prerelease={'true' if metadata.is_prerelease else 'false'}\n",
        f"is_tag_release={'true' if metadata.is_tag_release else 'false'}\n",
    ]
    with output_path.open("a", encoding="utf-8") as handle:
        handle.writelines(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate release tag against pyproject.toml and emit CI outputs."
    )
    parser.add_argument(
        "--pyproject",
        type=Path,
        default=DEFAULT_PYPROJECT_PATH,
        help="Path to pyproject.toml (default: pyproject.toml).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for GitHub Actions release validation."""
    args = _build_parser().parse_args(argv)
    github_ref = os.environ.get("GITHUB_REF", "")
    github_ref_name = os.environ.get("GITHUB_REF_NAME", "")
    github_sha = os.environ.get("GITHUB_SHA", "")

    try:
        metadata = validate_release_ref(
            github_ref=github_ref,
            github_ref_name=github_ref_name,
            github_sha=github_sha,
            pyproject_path=args.pyproject,
        )
    except ReleaseValidationError as exc:
        print(f"Release validation failed: {exc}", file=sys.stderr)
        return 1

    print(
        f"Release validated: version={metadata.release_version}, "
        f"is_prerelease={metadata.is_prerelease}, "
        f"is_tag_release={metadata.is_tag_release}"
    )

    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        write_github_outputs(metadata, Path(github_output))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
