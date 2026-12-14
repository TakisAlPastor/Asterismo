#!/usr/bin/env python3
"""Cross-platform external binary provisioning and smoke-verification CLI.

Downloads pinned external binaries (ffmpeg, ffprobe, fpcalc) declared in
``packaging/binaries.json``, verifies SHA-256 checksums before extraction,
blocks archive path traversal (zip-slip / tar traversal), installs binaries
atomically into ``bin/`` with POSIX ``0o755`` permissions, generates
``packaging/THIRD_PARTY_LICENSES.txt``, and optionally runs ``--verify``
smoke checks including FFmpeg ``rubberband`` filter availability.

Uses only the Python standard library so it can run in minimal CI or local
environments before dependency installation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST_PATH = REPO_ROOT / "packaging" / "binaries.json"
DEFAULT_BIN_DIR = REPO_ROOT / "bin"
DEFAULT_LICENSES_PATH = REPO_ROOT / "packaging" / "THIRD_PARTY_LICENSES.txt"

SUPPORTED_FORMATS = frozenset({"zip", "tar.xz", "tar.gz"})
REQUIRED_ARCHIVE_STRING_FIELDS = (
    "name",
    "version",
    "url",
    "sha256",
    "format",
    "license",
    "source_url",
)
REQUIRED_BINARIES_BY_PLATFORM: dict[str, tuple[str, ...]] = {
    "win-x64": ("ffmpeg.exe", "ffprobe.exe", "fpcalc.exe"),
    "linux-x64": ("ffmpeg", "ffprobe", "fpcalc"),
}

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
DOWNLOAD_CHUNK_BYTES = 1024 * 1024
POSIX_EXECUTABLE_MODE = 0o755
VERIFY_TIMEOUT_SECONDS = 30
RUBBERBAND_FILTER_TOKEN = "rubberband"


class ManifestError(ValueError):
    """Raised when the binary manifest is malformed or lacks the target platform."""


class ChecksumMismatchError(RuntimeError):
    """Raised when a downloaded archive does not match its pinned SHA-256 digest."""


class ArchiveSecurityError(RuntimeError):
    """Raised when an archive contains unsafe paths (zip-slip / tar traversal)."""


class VerificationError(RuntimeError):
    """Raised when binary smoke verification fails."""


def detect_platform() -> str:
    """Detect the current host platform key (e.g. ``win-x64`` or ``linux-x64``)."""
    machine = platform.machine().lower()
    is_x64 = machine in {"amd64", "x86_64"}
    if sys.platform == "win32" and is_x64:
        return "win-x64"
    if sys.platform.startswith("linux") and is_x64:
        return "linux-x64"
    raise ManifestError(
        f"Unsupported host platform/architecture: sys.platform={sys.platform!r}, "
        f"machine={platform.machine()!r}. Pass --platform explicitly if supported."
    )


def _load_manifest_root(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.is_file():
        raise ManifestError(f"Manifest file not found: {manifest_path}")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ManifestError(f"Invalid JSON in manifest {manifest_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError("Manifest root must be a JSON object.")
    platforms = data.get("platforms")
    if not isinstance(platforms, dict) or not platforms:
        raise ManifestError("Manifest must contain a non-empty 'platforms' object.")
    return data


def load_and_validate_manifest(manifest_path: Path, platform_key: str) -> dict[str, Any]:
    """Load and validate the manifest entry for ``platform_key``."""
    data = _load_manifest_root(manifest_path)
    platforms = data["platforms"]
    if platform_key not in platforms:
        supported = ", ".join(sorted(platforms.keys()))
        raise ManifestError(
            f"Unsupported platform {platform_key!r}. Declared platforms: {supported}"
        )

    platform_cfg = platforms[platform_key]
    if not isinstance(platform_cfg, dict):
        raise ManifestError(f"Platform entry {platform_key!r} must be a JSON object.")

    archives = platform_cfg.get("archives")
    if not isinstance(archives, list) or not archives:
        raise ManifestError(f"Platform {platform_key!r} must declare a non-empty 'archives' list.")

    declared_targets: set[str] = set()
    for idx, archive in enumerate(archives):
        if not isinstance(archive, dict):
            raise ManifestError(f"Archive #{idx} for {platform_key!r} must be a JSON object.")
        for field in REQUIRED_ARCHIVE_STRING_FIELDS:
            val = archive.get(field)
            if not isinstance(val, str) or not val.strip():
                raise ManifestError(
                    f"Archive #{idx} for {platform_key!r} is missing required field {field!r}."
                )

        if not archive["url"].startswith("https://"):
            raise ManifestError(
                f"Archive {archive['name']!r} url must use https:// (got {archive['url']!r})."
            )
        if not archive["source_url"].startswith("https://"):
            raise ManifestError(
                f"Archive {archive['name']!r} source_url must use https://."
            )
        if not SHA256_RE.match(archive["sha256"]):
            raise ManifestError(
                f"Archive {archive['name']!r} has invalid sha256 digest: {archive['sha256']!r}."
            )
        if archive["format"] not in SUPPORTED_FORMATS:
            raise ManifestError(
                f"Archive {archive['name']!r} has unsupported format {archive['format']!r}."
            )

        extract = archive.get("extract")
        if not isinstance(extract, dict) or not extract:
            raise ManifestError(
                f"Archive {archive['name']!r} is missing required non-empty 'extract' mapping."
            )
        for member_suffix, target_name in extract.items():
            if not isinstance(member_suffix, str) or not member_suffix.strip():
                raise ManifestError(
                    f"Archive {archive['name']!r} has invalid extract source key {member_suffix!r}."
                )
            if (
                not isinstance(target_name, str)
                or not target_name.strip()
                or "/" in target_name
                or "\\" in target_name
                or target_name in {".", ".."}
            ):
                raise ManifestError(
                    f"Archive {archive['name']!r} has invalid extract target filename {target_name!r}."
                )
            declared_targets.add(target_name)

    required_bins = REQUIRED_BINARIES_BY_PLATFORM.get(platform_key)
    if required_bins:
        missing_bins = [b for b in required_bins if b not in declared_targets]
        if missing_bins:
            raise ManifestError(
                f"Platform {platform_key!r} manifest is missing required binaries: {missing_bins}"
            )

    return platform_cfg


def compute_sha256(file_path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of ``file_path``."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        while chunk := fh.read(DOWNLOAD_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256(file_path: Path, expected_sha256: str) -> None:
    """Verify ``file_path`` matches ``expected_sha256`` or raise ``ChecksumMismatchError``."""
    actual = compute_sha256(file_path)
    if actual != expected_sha256.lower():
        raise ChecksumMismatchError(
            f"SHA-256 mismatch for {file_path.name}: expected {expected_sha256}, got {actual}"
        )


def validate_archive_member_path(member_name: str) -> PurePosixPath:
    """Validate an archive member path against zip-slip and tar traversal attacks."""
    if not member_name or "\x00" in member_name:
        raise ArchiveSecurityError(f"Unsafe archive member name: {member_name!r}")

    normalized = member_name.replace("\\", "/")
    if normalized.startswith("/") or WINDOWS_DRIVE_RE.match(normalized):
        raise ArchiveSecurityError(f"Absolute or drive-prefixed archive path rejected: {member_name!r}")

    posix_path = PurePosixPath(normalized)
    if ".." in posix_path.parts:
        raise ArchiveSecurityError(f"Path traversal archive member rejected: {member_name!r}")

    return posix_path


def _match_extract_target(posix_path: PurePosixPath, extract_map: dict[str, str]) -> str | None:
    path_str = posix_path.as_posix()
    for suffix, target_name in extract_map.items():
        clean_suffix = suffix.replace("\\", "/").lstrip("/")
        if path_str == clean_suffix or path_str.endswith(f"/{clean_suffix}"):
            return target_name
    return None


def extract_archive_members(
    archive_path: Path,
    archive_format: str,
    extract_map: dict[str, str],
    staging_dir: Path,
) -> dict[str, Path]:
    """Validate all members in ``archive_path`` and extract declared targets into ``staging_dir``."""
    staged: dict[str, Path] = {}
    resolved_staging = staging_dir.resolve()

    if archive_format == "zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            infos = zf.infolist()
            validated_pairs = [(info, validate_archive_member_path(info.filename)) for info in infos]
            for info, posix_path in validated_pairs:
                if info.is_dir():
                    continue
                target_name = _match_extract_target(posix_path, extract_map)
                if target_name is None:
                    continue
                dest = (resolved_staging / target_name).resolve()
                if dest.parent != resolved_staging:
                    raise ArchiveSecurityError(f"Resolved output escapes staging dir: {dest}")
                with zf.open(info, "r") as src_fh, dest.open("wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh, length=DOWNLOAD_CHUNK_BYTES)
                staged[target_name] = dest
    elif archive_format in {"tar.xz", "tar.gz"}:
        mode = "r:xz" if archive_format == "tar.xz" else "r:gz"
        with tarfile.open(archive_path, mode) as tf:
            members = tf.getmembers()
            validated_pairs = [(member, validate_archive_member_path(member.name)) for member in members]
            for member, posix_path in validated_pairs:
                if not member.isfile():
                    continue
                target_name = _match_extract_target(posix_path, extract_map)
                if target_name is None:
                    continue
                dest = (resolved_staging / target_name).resolve()
                if dest.parent != resolved_staging:
                    raise ArchiveSecurityError(f"Resolved output escapes staging dir: {dest}")
                extracted_fh = tf.extractfile(member)
                if extracted_fh is None:
                    raise ArchiveSecurityError(f"Unable to read tar member: {member.name!r}")
                with extracted_fh, dest.open("wb") as dst_fh:
                    shutil.copyfileobj(extracted_fh, dst_fh, length=DOWNLOAD_CHUNK_BYTES)
                staged[target_name] = dest
    else:
        raise ManifestError(f"Unsupported archive format: {archive_format!r}")

    missing_targets = [target for target in extract_map.values() if target not in staged]
    if missing_targets:
        raise ManifestError(
            f"Archive {archive_path.name} did not contain expected members for targets: {missing_targets}"
        )

    return staged


def install_binaries_atomically(
    staged_files: dict[str, Path],
    bin_dir: Path,
    *,
    is_posix: bool | None = None,
) -> list[Path]:
    """Set POSIX executable permissions and atomically replace targets in ``bin_dir``."""
    apply_posix_mode = (os.name != "nt") if is_posix is None else is_posix
    bin_dir.mkdir(parents=True, exist_ok=True)
    installed: list[Path] = []
    for target_name, staged_path in sorted(staged_files.items()):
        if apply_posix_mode:
            os.chmod(staged_path, POSIX_EXECUTABLE_MODE)
        final_path = bin_dir / target_name
        os.replace(staged_path, final_path)
        installed.append(final_path)
    return installed


def default_download_file(url: str, dest: Path) -> None:
    """Download ``url`` to ``dest`` using stdlib ``urllib.request``."""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Asterismo-BinaryProvisioner/1.0"},
    )
    with urllib.request.urlopen(req) as resp, dest.open("wb") as out_fh:
        shutil.copyfileobj(resp, out_fh, length=DOWNLOAD_CHUNK_BYTES)


def render_third_party_licenses(manifest_root: dict[str, Any]) -> str:
    """Render deterministic ``THIRD_PARTY_LICENSES.txt`` content from manifest metadata."""
    lines: list[str] = [
        "Asterismo Third-Party Bundled Binaries & License Notices",
        "========================================================",
        "",
        "Asterismo itself is licensed under the MIT License.",
        "Release distributions bundle unmodified external command-line executables",
        "invoked strictly as separate subprocesses. Attribution, versions, licenses,",
        "and upstream source locations for each bundled component are listed below.",
        "",
    ]

    platforms = manifest_root.get("platforms", {})
    for platform_key in sorted(platforms.keys()):
        lines.append(f"Platform: {platform_key}")
        lines.append("-" * (len("Platform: ") + len(platform_key)))
        archives = platforms[platform_key].get("archives", [])
        for archive in archives:
            targets = ", ".join(sorted(archive["extract"].values()))
            lines.append(f"Component : {archive['name']} ({targets})")
            lines.append(f"Version   : {archive['version']}")
            lines.append(f"License   : {archive['license']}")
            lines.append(f"Source URL: {archive['source_url']}")
            lines.append(f"Archive   : {archive['url']}")
            lines.append(f"SHA-256   : {archive['sha256']}")
            lines.append("")

    lines.extend(
        [
            "License Text References",
            "-----------------------",
            "- GNU General Public License v3.0 (GPL-3.0-or-later): https://www.gnu.org/licenses/gpl-3.0.txt",
            "- GNU Lesser General Public License v2.1 (LGPL-2.1-or-later): https://www.gnu.org/licenses/old-licenses/lgpl-2.1.txt",
            "- MIT License: https://opensource.org/license/mit",
            "",
        ]
    )
    return "\n".join(lines)


def write_third_party_licenses(manifest_root: dict[str, Any], output_path: Path) -> Path:
    """Write ``THIRD_PARTY_LICENSES.txt`` atomically."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    content = render_third_party_licenses(manifest_root)
    tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, output_path)
    return output_path


def verify_binaries(
    bin_dir: Path,
    platform_key: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    """Run smoke checks on provisioned binaries, including FFmpeg rubberband support."""
    exe_suffix = ".exe" if platform_key.startswith("win-") else ""
    ffmpeg_path = bin_dir / f"ffmpeg{exe_suffix}"
    ffprobe_path = bin_dir / f"ffprobe{exe_suffix}"
    fpcalc_path = bin_dir / f"fpcalc{exe_suffix}"

    for binary_path in (ffmpeg_path, ffprobe_path, fpcalc_path):
        if not binary_path.is_file():
            raise VerificationError(f"Required binary not found: {binary_path}")

    checks: list[tuple[str, list[str], str | None]] = [
        ("ffmpeg -version", [str(ffmpeg_path), "-version"], None),
        ("ffmpeg -filters", [str(ffmpeg_path), "-filters"], RUBBERBAND_FILTER_TOKEN),
        ("ffprobe -version", [str(ffprobe_path), "-version"], None),
        ("fpcalc -v", [str(fpcalc_path), "-v"], None),
    ]

    for label, cmd, required_substring in checks:
        try:
            proc = runner(
                cmd,
                capture_output=True,
                text=True,
                timeout=VERIFY_TIMEOUT_SECONDS,
                check=False,
            )
        except OSError as exc:
            raise VerificationError(f"Failed to execute {label}: {exc}") from exc

        if proc.returncode != 0:
            stderr_preview = (proc.stderr or proc.stdout or "").strip()
            raise VerificationError(
                f"Smoke check {label!r} exited with code {proc.returncode}: {stderr_preview}"
            )

        if required_substring is not None:
            combined_output = f"{proc.stdout or ''}\n{proc.stderr or ''}"
            if required_substring not in combined_output:
                raise VerificationError(
                    f"Smoke check {label!r} failed: required filter {required_substring!r} not found."
                )


def provision_binaries(
    *,
    platform_key: str,
    bin_dir: Path = DEFAULT_BIN_DIR,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    licenses_path: Path | None = DEFAULT_LICENSES_PATH,
    force: bool = False,
    verify: bool = False,
    downloader: Callable[[str, Path], None] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[Path]:
    """Provision external binaries for ``platform_key`` into ``bin_dir``."""
    manifest_root = _load_manifest_root(manifest_path)
    platform_cfg = load_and_validate_manifest(manifest_path, platform_key)
    download_fn = downloader or default_download_file

    bin_dir.mkdir(parents=True, exist_ok=True)
    installed_paths: list[Path] = []

    for archive in platform_cfg["archives"]:
        extract_map: dict[str, str] = archive["extract"]
        expected_targets = [bin_dir / target_name for target_name in sorted(extract_map.values())]

        if not force and all(p.is_file() and p.stat().st_size > 0 for p in expected_targets):
            installed_paths.extend(expected_targets)
            continue

        with tempfile.TemporaryDirectory(prefix=".fetch_staging_", dir=bin_dir) as tmp_dir_str:
            staging_dir = Path(tmp_dir_str)
            archive_file = staging_dir / f"{archive['name']}.{archive['format']}"
            download_fn(archive["url"], archive_file)
            verify_sha256(archive_file, archive["sha256"])
            staged_files = extract_archive_members(
                archive_file,
                archive["format"],
                extract_map,
                staging_dir,
            )
            installed_paths.extend(
                install_binaries_atomically(staged_files, bin_dir)
            )

    if licenses_path is not None:
        write_third_party_licenses(manifest_root, licenses_path)

    if verify:
        verify_binaries(bin_dir, platform_key, runner=runner)

    return installed_paths


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for ``scripts/fetch_binaries.py``."""
    parser = argparse.ArgumentParser(
        prog="fetch_binaries.py",
        description="Provision and verify pinned external binaries (ffmpeg, ffprobe, fpcalc).",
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
        "--licenses-out",
        type=Path,
        default=DEFAULT_LICENSES_PATH,
        help="Path for generated THIRD_PARTY_LICENSES.txt (default: packaging/THIRD_PARTY_LICENSES.txt).",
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
            licenses_path=args.licenses_out,
            force=args.force,
            verify=args.verify,
        )
        names = ", ".join(p.name for p in installed)
        print(f"Provisioned {platform_key} binaries in {args.bin_dir}: {names}")
        if args.verify:
            print("Verification passed: ffmpeg (with rubberband), ffprobe, and fpcalc are operational.")
        return 0
    except (
        ManifestError,
        ChecksumMismatchError,
        ArchiveSecurityError,
        VerificationError,
        OSError,
    ) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
