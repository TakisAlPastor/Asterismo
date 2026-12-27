#!/usr/bin/env python3
"""Thin CLI wrapper for external binary provisioning and smoke verification.

Delegates all manifest validation, HTTPS download, SHA-256 verification,
zip-slip/tar-traversal protection, atomic installation, and ``--verify`` smoke
checks to ``src.core.process.binary_provisioner``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.core.process.binary_provisioner import (  # noqa: E402
    ArchiveSecurityError,
    ChecksumMismatchError,
    DEFAULT_BIN_DIR,
    ManifestError,
    ProvisioningCancelledError,
    VerificationError,
    compute_sha256,
    detect_platform,
    extract_archive_members,
    install_binaries_atomically,
    load_and_validate_manifest,
    provision_binaries,
    resolve_manifest_path,
    validate_archive_member_path,
    verify_binaries,
    verify_sha256,
)

DEFAULT_MANIFEST_PATH = resolve_manifest_path()

__all__ = [
    "ArchiveSecurityError",
    "ChecksumMismatchError",
    "DEFAULT_BIN_DIR",
    "DEFAULT_MANIFEST_PATH",
    "ManifestError",
    "ProvisioningCancelledError",
    "REPO_ROOT",
    "VerificationError",
    "build_arg_parser",
    "compute_sha256",
    "detect_platform",
    "extract_archive_members",
    "install_binaries_atomically",
    "load_and_validate_manifest",
    "main",
    "provision_binaries",
    "validate_archive_member_path",
    "verify_binaries",
    "verify_sha256",
]


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for ``scripts/fetch_binaries.py``."""
    parser = argparse.ArgumentParser(
        prog="fetch_binaries.py",
        description="Provision and verify pinned external binaries (ffmpeg, ffprobe, fpcalc, deno).",
    )
    parser.add_argument(
        "--platform",
        default=None,
        help="Target platform key (e.g. win-x64, linux-x64). Auto-detected if omitted.",
    )
    parser.add_argument(
        "--bin-dir",
        type=Path,
        default=DEFAULT_BIN_DIR,
        help="Destination directory for extracted executables (default: bin/).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help="Path to pinned binary manifest JSON (default: packaging/binaries.json).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force re-download and re-extraction even when binaries already exist.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Run smoke checks on provisioned binaries (including FFmpeg rubberband filter).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        platform_key = args.platform or detect_platform()
        installed = provision_binaries(
            platform_key=platform_key,
            bin_dir=args.bin_dir,
            manifest_path=args.manifest,
            force=args.force,
            verify=args.verify,
        )
        names = ", ".join(p.name for p in installed)
        print(f"Provisioned {platform_key} binaries in {args.bin_dir}: {names}")
        if args.verify:
            print(
                "Verification passed: ffmpeg (with rubberband), ffprobe, fpcalc, and deno are operational."
            )
        return 0
    except (
        ManifestError,
        ChecksumMismatchError,
        ArchiveSecurityError,
        VerificationError,
        ProvisioningCancelledError,
        OSError,
    ) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
