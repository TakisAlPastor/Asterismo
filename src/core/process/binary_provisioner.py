"""Stdlib-only verified external binary provisioning engine.

Downloads pinned external binaries (ffmpeg, ffprobe, fpcalc, deno) declared in
``packaging/binaries.json``, verifies SHA-256 checksums before extraction,
blocks archive path traversal (zip-slip / tar traversal), supports streaming
progress callbacks and cooperative cancellation via ``threading.Event``,
installs targets atomically into ``bin_dir`` with POSIX ``0o755`` permissions,
and runs optional smoke checks.

Strictly decoupled from PySide6 and third-party dependencies so both the
runtime application and ``scripts/fetch_binaries.py`` can share it.
"""

from __future__ import annotations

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
import threading
import urllib.request
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from src.core.process.env_utils import sanitize_frozen_external_env


REPO_ROOT = Path(__file__).resolve().parents[3]
MANIFEST_REL_DIR = "packaging"
MANIFEST_FILENAME = "binaries.json"
DEFAULT_BIN_DIR = REPO_ROOT / "bin"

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
    "win-x64": ("ffmpeg.exe", "ffprobe.exe", "fpcalc.exe", "deno.exe"),
    "linux-x64": ("ffmpeg", "ffprobe", "fpcalc", "deno"),
}

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
DOWNLOAD_CHUNK_BYTES = 256 * 1024
HTTP_TIMEOUT_SECONDS = 60
POSIX_EXECUTABLE_MODE = 0o755
VERIFY_TIMEOUT_SECONDS = 30
RUBBERBAND_FILTER_TOKEN = "rubberband"
USER_AGENT = "Asterismo-BinaryProvisioner/1.0"
STAGING_DIR_PREFIX = ".fetch_staging_"
_WIN32_CREATE_NO_WINDOW = 0x08000000
_WIN32_SW_HIDE = 0


class ManifestError(ValueError):
    """Raised when the binary manifest is malformed or lacks the target platform."""


class ChecksumMismatchError(RuntimeError):
    """Raised when a downloaded archive does not match its pinned SHA-256 digest."""


class ArchiveSecurityError(RuntimeError):
    """Raised when an archive contains unsafe paths (zip-slip / tar traversal)."""


class VerificationError(RuntimeError):
    """Raised when binary smoke verification fails."""


class ProvisioningCancelledError(RuntimeError):
    """Raised when binary provisioning is cancelled cooperatively."""


def resolve_manifest_path() -> Path:
    """Resolve ``packaging/binaries.json`` across source and PyInstaller frozen runtimes."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass) / MANIFEST_REL_DIR / MANIFEST_FILENAME
    return REPO_ROOT / MANIFEST_REL_DIR / MANIFEST_FILENAME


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


def is_platform_supported(
    *,
    manifest_path: Path | None = None,
    platform_key: str | None = None,
) -> bool:
    """Return True when the current or given platform is validly declared in the manifest."""
    try:
        resolved_platform = platform_key or detect_platform()
        resolved_manifest = manifest_path or resolve_manifest_path()
        load_and_validate_manifest(resolved_manifest, resolved_platform)
        return True
    except ManifestError:
        return False


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ProvisioningCancelledError("Binary provisioning cancelled by user.")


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


def compute_sha256(
    file_path: Path,
    *,
    cancel_event: threading.Event | None = None,
) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of ``file_path``."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        while chunk := fh.read(DOWNLOAD_CHUNK_BYTES):
            _check_cancelled(cancel_event)
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256(
    file_path: Path,
    expected_sha256: str,
    *,
    cancel_event: threading.Event | None = None,
) -> None:
    """Verify ``file_path`` matches ``expected_sha256`` or raise ``ChecksumMismatchError``."""
    actual = compute_sha256(file_path, cancel_event=cancel_event)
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
        raise ArchiveSecurityError(
            f"Absolute or drive-prefixed archive path rejected: {member_name!r}"
        )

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
    *,
    cancel_event: threading.Event | None = None,
) -> dict[str, Path]:
    """Validate all members in ``archive_path`` and extract declared targets into ``staging_dir``."""
    _check_cancelled(cancel_event)
    staged: dict[str, Path] = {}
    resolved_staging = staging_dir.resolve()

    if archive_format == "zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            infos = zf.infolist()
            validated_pairs = [
                (info, validate_archive_member_path(info.filename)) for info in infos
            ]
            for info, posix_path in validated_pairs:
                _check_cancelled(cancel_event)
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
            validated_pairs = [
                (member, validate_archive_member_path(member.name)) for member in members
            ]
            for member, posix_path in validated_pairs:
                _check_cancelled(cancel_event)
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


def _parse_content_length(headers: Any) -> int | None:
    if headers is None:
        return None
    raw = headers.get("Content-Length") if hasattr(headers, "get") else None
    if raw is None:
        return None
    try:
        parsed = int(str(raw).strip())
        return parsed if parsed >= 0 else None
    except ValueError:
        return None


def download_file(
    url: str,
    dest: Path,
    *,
    progress_callback: Callable[[int, int | None], None] | None = None,
    cancel_event: threading.Event | None = None,
    chunk_size: int = DOWNLOAD_CHUNK_BYTES,
    opener: Callable[..., Any] | None = None,
) -> None:
    """Stream ``url`` to ``dest`` with progress reporting and cooperative cancellation."""
    _check_cancelled(cancel_event)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    open_fn = opener or urllib.request.urlopen

    with open_fn(req, timeout=HTTP_TIMEOUT_SECONDS) as resp, dest.open("wb") as out_fh:
        total_bytes = _parse_content_length(getattr(resp, "headers", None))
        downloaded_bytes = 0
        if progress_callback is not None:
            progress_callback(0, total_bytes)

        while True:
            _check_cancelled(cancel_event)
            chunk = resp.read(chunk_size)
            if not chunk:
                break
            out_fh.write(chunk)
            downloaded_bytes += len(chunk)
            if progress_callback is not None:
                progress_callback(downloaded_bytes, total_bytes)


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
    deno_path = bin_dir / f"deno{exe_suffix}"

    for binary_path in (ffmpeg_path, ffprobe_path, fpcalc_path, deno_path):
        if not binary_path.is_file():
            raise VerificationError(f"Required binary not found: {binary_path}")

    checks: list[tuple[str, list[str], str | None]] = [
        ("ffmpeg -version", [str(ffmpeg_path), "-version"], None),
        ("ffmpeg -filters", [str(ffmpeg_path), "-filters"], RUBBERBAND_FILTER_TOKEN),
        ("ffprobe -version", [str(ffprobe_path), "-version"], None),
        ("fpcalc -v", [str(fpcalc_path), "-v"], None),
        ("deno --version", [str(deno_path), "--version"], None),
    ]

    run_kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": VERIFY_TIMEOUT_SECONDS,
        "check": False,
        "env": sanitize_frozen_external_env(os.environ),
    }
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = _WIN32_SW_HIDE
        run_kwargs["creationflags"] = _WIN32_CREATE_NO_WINDOW
        run_kwargs["startupinfo"] = startupinfo

    for label, cmd, required_substring in checks:
        try:
            proc = runner(cmd, **run_kwargs)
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
    manifest_path: Path | None = None,
    components: Sequence[str] | None = None,
    force: bool = False,
    verify: bool = False,
    cancel_event: threading.Event | None = None,
    progress_callback: Callable[[int, int | None, str], None] | None = None,
    log_callback: Callable[[str], None] | None = None,
    downloader: Callable[[str, Path], None] | None = None,
    opener: Callable[..., Any] | None = None,
    chunk_size: int = DOWNLOAD_CHUNK_BYTES,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[Path]:
    """Provision external binaries for ``platform_key`` into ``bin_dir``."""
    resolved_manifest = manifest_path or resolve_manifest_path()
    platform_cfg = load_and_validate_manifest(resolved_manifest, platform_key)

    archives: list[dict[str, Any]] = platform_cfg["archives"]
    if components is not None:
        requested = {c.strip().lower() for c in components if c.strip()}
        available_names = {a["name"].lower() for a in archives}
        unknown = sorted(requested - available_names)
        if unknown:
            raise ManifestError(
                f"Unknown component(s) {unknown} for platform {platform_key!r}. "
                f"Available: {sorted(available_names)}"
            )
        archives = [a for a in archives if a["name"].lower() in requested]

    bin_dir.mkdir(parents=True, exist_ok=True)
    installed_paths: list[Path] = []

    for archive in archives:
        _check_cancelled(cancel_event)
        component_name: str = archive["name"]
        extract_map: dict[str, str] = archive["extract"]
        expected_targets = [bin_dir / target_name for target_name in sorted(extract_map.values())]

        if not force and all(p.is_file() and p.stat().st_size > 0 for p in expected_targets):
            if log_callback is not None:
                log_callback(f"Reusing existing {component_name} binaries in {bin_dir}.")
            installed_paths.extend(expected_targets)
            continue

        with tempfile.TemporaryDirectory(prefix=STAGING_DIR_PREFIX, dir=bin_dir) as tmp_dir_str:
            staging_dir = Path(tmp_dir_str)
            archive_file = staging_dir / f"{component_name}.{archive['format']}"

            if log_callback is not None:
                log_callback(f"Downloading {component_name} ({archive['version']})...")

            if downloader is not None:
                _check_cancelled(cancel_event)
                downloader(archive["url"], archive_file)
            else:
                def _report_download(done: int, total: int | None) -> None:
                    if progress_callback is not None:
                        progress_callback(done, total, f"Downloading {component_name}...")

                download_file(
                    archive["url"],
                    archive_file,
                    progress_callback=_report_download,
                    cancel_event=cancel_event,
                    chunk_size=chunk_size,
                    opener=opener,
                )

            _check_cancelled(cancel_event)
            if progress_callback is not None:
                progress_callback(0, None, f"Verifying SHA-256 for {component_name}...")
            if log_callback is not None:
                log_callback(f"Verifying SHA-256 checksum for {component_name}...")
            verify_sha256(archive_file, archive["sha256"], cancel_event=cancel_event)

            _check_cancelled(cancel_event)
            if progress_callback is not None:
                progress_callback(0, None, f"Extracting {component_name}...")
            if log_callback is not None:
                log_callback(f"Extracting {component_name}...")
            staged_files = extract_archive_members(
                archive_file,
                archive["format"],
                extract_map,
                staging_dir,
                cancel_event=cancel_event,
            )

            _check_cancelled(cancel_event)
            installed_paths.extend(install_binaries_atomically(staged_files, bin_dir))
            if log_callback is not None:
                names = ", ".join(sorted(staged_files.keys()))
                log_callback(f"Installed {component_name}: {names}")

    if verify:
        verify_binaries(bin_dir, platform_key, runner=runner)

    return installed_paths
