"""System-first multi-candidate JavaScript runtime detection for yt-dlp EJS."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
from typing import Callable

from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import SilentProcessRunner

_PROBE_TIMEOUT_SECONDS: float = 5.0

_DENO_MIN_VERSION: tuple[int, ...] = (2, 3, 0)
_NODE_MIN_VERSION: tuple[int, ...] = (22, 0, 0)
_BUN_MIN_VERSION: tuple[int, ...] = (1, 2, 11)
_QUICKJS_MIN_VERSION: tuple[int, ...] = (2023, 12, 9)
_QUICKJS_NG_MIN_EXCLUSIVE: tuple[int, ...] = (0,)

_DENO_VERSION_REGEX: re.Pattern[str] = re.compile(
    r"\bdeno\s+(\d+(?:\.\d+)+)", re.IGNORECASE
)
_SEMVER_REGEX: re.Pattern[str] = re.compile(r"\bv?(\d+(?:\.\d+)+)")
_QUICKJS_NG_VERSION_REGEX: re.Pattern[str] = re.compile(
    r"quickjs-ng\s+version\s+(\d+(?:\.\d+)*)", re.IGNORECASE
)
_QUICKJS_CLASSIC_VERSION_REGEX: re.Pattern[str] = re.compile(
    r"quickjs\s+version\s+(\d{4})-(\d{2})-(\d{2})", re.IGNORECASE
)


@dataclass(frozen=True, slots=True)
class DetectedJsRuntime:
    """Verified compatible JavaScript runtime discovered on the host."""

    runtime_key: str
    display_name: str
    path: Path
    version: str


@dataclass(frozen=True, slots=True)
class JsRuntimeProbeResult:
    """Outcome of probing all candidate JavaScript runtimes in priority order."""

    detected: DetectedJsRuntime | None
    rejected_details: tuple[str, ...] = ()
    local_deno_broken: bool = False


@dataclass(frozen=True, slots=True)
class _JsRuntimeSpec:
    """Specification for probing and validating one supported JS runtime."""

    runtime_key: str
    executable: str
    display_name: str
    version_args: tuple[str, ...]
    allow_nonzero_exit: bool
    parse_version: Callable[[str], tuple[str, str, bool, str] | None]


def _parse_int_tuple(version_str: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version_str.split("."))


def _pad_version(version: tuple[int, ...], length: int) -> tuple[int, ...]:
    if len(version) >= length:
        return version
    return version + (0,) * (length - len(version))


def _version_meets_min(
    parsed: tuple[int, ...], minimum: tuple[int, ...]
) -> bool:
    width = max(len(parsed), len(minimum))
    return _pad_version(parsed, width) >= _pad_version(minimum, width)


def _format_min_version(minimum: tuple[int, ...]) -> str:
    return ".".join(str(part) for part in minimum)


def _parse_deno_version(output: str) -> tuple[str, str, bool, str] | None:
    match = _DENO_VERSION_REGEX.search(output) or _SEMVER_REGEX.search(output)
    if not match:
        return None
    version_str = match.group(1)
    is_supported = _version_meets_min(
        _parse_int_tuple(version_str), _DENO_MIN_VERSION
    )
    return (
        "Deno",
        version_str,
        is_supported,
        f">= {_format_min_version(_DENO_MIN_VERSION)}",
    )


def _parse_node_version(output: str) -> tuple[str, str, bool, str] | None:
    match = _SEMVER_REGEX.search(output)
    if not match:
        return None
    version_str = match.group(1)
    is_supported = _version_meets_min(
        _parse_int_tuple(version_str), _NODE_MIN_VERSION
    )
    return (
        "Node.js",
        version_str,
        is_supported,
        f">= {_format_min_version(_NODE_MIN_VERSION)}",
    )


def _parse_bun_version(output: str) -> tuple[str, str, bool, str] | None:
    match = _SEMVER_REGEX.search(output)
    if not match:
        return None
    version_str = match.group(1)
    is_supported = _version_meets_min(
        _parse_int_tuple(version_str), _BUN_MIN_VERSION
    )
    return (
        "Bun",
        version_str,
        is_supported,
        f">= {_format_min_version(_BUN_MIN_VERSION)}",
    )


def _parse_quickjs_version(output: str) -> tuple[str, str, bool, str] | None:
    ng_match = _QUICKJS_NG_VERSION_REGEX.search(output)
    if ng_match:
        version_str = ng_match.group(1)
        is_supported = _parse_int_tuple(version_str) > _QUICKJS_NG_MIN_EXCLUSIVE
        return ("QuickJS-ng", version_str, is_supported, "> 0")

    classic_match = _QUICKJS_CLASSIC_VERSION_REGEX.search(output)
    if classic_match:
        year, month, day = (
            int(classic_match.group(1)),
            int(classic_match.group(2)),
            int(classic_match.group(3)),
        )
        version_str = f"{year:04d}-{month:02d}-{day:02d}"
        is_supported = (year, month, day) >= _QUICKJS_MIN_VERSION
        return ("QuickJS", version_str, is_supported, ">= 2023-12-09")

    return None


_SUPPORTED_JS_RUNTIMES: tuple[_JsRuntimeSpec, ...] = (
    _JsRuntimeSpec(
        runtime_key="deno",
        executable="deno",
        display_name="Deno",
        version_args=("--version",),
        allow_nonzero_exit=False,
        parse_version=_parse_deno_version,
    ),
    _JsRuntimeSpec(
        runtime_key="node",
        executable="node",
        display_name="Node.js",
        version_args=("--version",),
        allow_nonzero_exit=False,
        parse_version=_parse_node_version,
    ),
    _JsRuntimeSpec(
        runtime_key="bun",
        executable="bun",
        display_name="Bun",
        version_args=("--version",),
        allow_nonzero_exit=False,
        parse_version=_parse_bun_version,
    ),
    _JsRuntimeSpec(
        runtime_key="quickjs",
        executable="qjs",
        display_name="QuickJS",
        version_args=("--help",),
        allow_nonzero_exit=True,
        parse_version=_parse_quickjs_version,
    ),
)


def _is_inside_dir(path: Path, directory: Path | None) -> bool:
    if directory is None:
        return False
    try:
        path.resolve().relative_to(directory.resolve())
        return True
    except (OSError, ValueError):
        return False


def detect_js_runtime(
    locator: BinaryLocator,
    runner: SilentProcessRunner | None = None,
    *,
    timeout: float = _PROBE_TIMEOUT_SECONDS,
) -> JsRuntimeProbeResult:
    """Probe all unique local and PATH JS runtime candidates in yt-dlp priority order.

    Priority order: deno (>= 2.3.0), node (>= 22.0.0), bun (>= 1.2.11),
    quickjs (QuickJS-ng > 0 or classic QuickJS >= 2023-12-09).
    """
    active_runner = runner or SilentProcessRunner()
    rejected_details: list[str] = []
    local_deno_broken = False

    for spec in _SUPPORTED_JS_RUNTIMES:
        candidates = locator.locate_all(spec.executable)
        for candidate_path in candidates:
            is_local_deno = spec.runtime_key == "deno" and _is_inside_dir(
                candidate_path, locator.bin_dir
            )
            try:
                result = active_runner.run(
                    [str(candidate_path), *spec.version_args],
                    timeout=timeout,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                if is_local_deno:
                    local_deno_broken = True
                rejected_details.append(
                    f"{spec.display_name} at {candidate_path} failed to run ({exc})"
                )
                continue

            if not result.is_success and not spec.allow_nonzero_exit:
                if is_local_deno:
                    local_deno_broken = True
                rejected_details.append(
                    f"{spec.display_name} at {candidate_path} exited with code {result.returncode}"
                )
                continue

            combined_output = f"{result.stdout}\n{result.stderr}"
            parsed = spec.parse_version(combined_output)
            if parsed is None:
                if is_local_deno:
                    local_deno_broken = True
                rejected_details.append(
                    f"{spec.display_name} at {candidate_path} returned an unrecognized version"
                )
                continue

            display_name, version_str, is_supported, min_label = parsed
            if is_supported:
                return JsRuntimeProbeResult(
                    detected=DetectedJsRuntime(
                        runtime_key=spec.runtime_key,
                        display_name=display_name,
                        path=candidate_path,
                        version=version_str,
                    ),
                    rejected_details=tuple(rejected_details),
                    local_deno_broken=local_deno_broken,
                )

            rejected_details.append(
                f"{display_name} at {candidate_path} is outdated ({version_str}, requires {min_label})"
            )

    return JsRuntimeProbeResult(
        detected=None,
        rejected_details=tuple(rejected_details),
        local_deno_broken=local_deno_broken,
    )


def build_ytdlp_js_runtimes_opt(
    detected: DetectedJsRuntime | None,
) -> dict[str, dict[str, str]]:
    """Build yt-dlp's explicit ``js_runtimes`` option dict for a detected runtime."""
    if detected is None:
        return {}
    return {detected.runtime_key: {"path": str(detected.path)}}
