"""Unit tests for system-first multi-candidate JavaScript runtime detection."""
from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

from src.core.process.binary_locator import BinaryLocator
from src.core.process.js_runtime import (
    DetectedJsRuntime,
    build_ytdlp_js_runtimes_opt,
    detect_js_runtime,
)
from src.core.process.runner import ProcessResult, SilentProcessRunner


def _make_fake_locator(mapping: dict[str, list[Path]]) -> BinaryLocator:
    locator = MagicMock(spec=BinaryLocator)
    locator.bin_dir = Path("/fake/local/bin")
    locator.locate_all.side_effect = lambda name: list(mapping.get(name, []))
    return locator


def _ok_result(cmd: tuple[str, ...], stdout: str, stderr: str = "") -> ProcessResult:
    return ProcessResult(returncode=0, stdout=stdout, stderr=stderr, command=cmd)


def test_detect_js_runtime_prefers_deno_over_node_bun_and_qjs() -> None:
    deno_path = Path("/usr/bin/deno")
    node_path = Path("/usr/bin/node")
    bun_path = Path("/usr/bin/bun")
    qjs_path = Path("/usr/bin/qjs")
    locator = _make_fake_locator(
        {"deno": [deno_path], "node": [node_path], "bun": [bun_path], "qjs": [qjs_path]}
    )
    runner = MagicMock(spec=SilentProcessRunner)
    runner.run.return_value = _ok_result(
        (str(deno_path), "--version"),
        "deno 2.3.1 (stable, release, x86_64-unknown-linux-gnu)\nv8 13.5\n",
    )

    result = detect_js_runtime(locator, runner=runner)

    assert result.detected == DetectedJsRuntime(
        runtime_key="deno",
        display_name="Deno",
        path=deno_path,
        version="2.3.1",
    )
    assert build_ytdlp_js_runtimes_opt(result.detected) == {
        "deno": {"path": str(deno_path)}
    }


def test_detect_js_runtime_falls_back_past_outdated_or_broken_local_deno_to_path_deno() -> None:
    local_deno = Path("/fake/local/bin/deno")
    path_deno = Path("/usr/local/bin/deno")
    locator = _make_fake_locator({"deno": [local_deno, path_deno]})
    runner = MagicMock(spec=SilentProcessRunner)

    def _run(cmd: list[str], **_kwargs: object) -> ProcessResult:
        if cmd[0] == str(local_deno):
            return _ok_result(tuple(cmd), "deno 1.46.3 (release, x86_64)\n")
        return _ok_result(tuple(cmd), "deno 2.3.4 (stable, release, x86_64)\n")

    runner.run.side_effect = _run

    result = detect_js_runtime(locator, runner=runner)

    assert result.detected is not None
    assert result.detected.runtime_key == "deno"
    assert result.detected.path == path_deno
    assert result.detected.version == "2.3.4"
    assert len(result.rejected_details) == 1
    assert "1.46.3" in result.rejected_details[0]


def test_detect_js_runtime_falls_back_past_broken_local_deno_to_node_and_bun() -> None:
    local_deno = Path("/fake/local/bin/deno")
    old_node = Path("/usr/bin/node")
    good_bun = Path("/home/user/.bun/bin/bun")
    locator = _make_fake_locator(
        {"deno": [local_deno], "node": [old_node], "bun": [good_bun]}
    )
    runner = MagicMock(spec=SilentProcessRunner)

    def _run(cmd: list[str], **_kwargs: object) -> ProcessResult:
        if cmd[0] == str(local_deno):
            raise OSError("Exec format error")
        if cmd[0] == str(old_node):
            return _ok_result(tuple(cmd), "v20.18.0\n")
        return _ok_result(tuple(cmd), "1.2.11\n")

    runner.run.side_effect = _run

    result = detect_js_runtime(locator, runner=runner)

    assert result.detected == DetectedJsRuntime(
        runtime_key="bun",
        display_name="Bun",
        path=good_bun,
        version="1.2.11",
    )
    assert result.local_deno_broken is True
    assert build_ytdlp_js_runtimes_opt(result.detected) == {
        "bun": {"path": str(good_bun)}
    }


def test_detect_js_runtime_accepts_node_22_or_higher() -> None:
    node_path = Path("/usr/bin/node")
    locator = _make_fake_locator({"node": [node_path]})
    runner = MagicMock(spec=SilentProcessRunner)
    runner.run.return_value = _ok_result((str(node_path), "--version"), "v22.0.0\n")

    result = detect_js_runtime(locator, runner=runner)

    assert result.detected == DetectedJsRuntime(
        runtime_key="node",
        display_name="Node.js",
        path=node_path,
        version="22.0.0",
    )


def test_detect_js_runtime_supports_classic_quickjs_and_quickjs_ng_with_nonzero_help_exit() -> None:
    qjs_path = Path("/usr/bin/qjs")
    locator = _make_fake_locator({"qjs": [qjs_path]})
    runner = MagicMock(spec=SilentProcessRunner)

    # Classic QuickJS >= 2023-12-09 with non-zero exit code on --help
    runner.run.return_value = ProcessResult(
        returncode=1,
        stdout="",
        stderr="QuickJS version 2024-01-13\nusage: qjs [options]\n",
        command=(str(qjs_path), "--help"),
    )
    classic_result = detect_js_runtime(locator, runner=runner)
    assert classic_result.detected == DetectedJsRuntime(
        runtime_key="quickjs",
        display_name="QuickJS",
        path=qjs_path,
        version="2024-01-13",
    )
    assert build_ytdlp_js_runtimes_opt(classic_result.detected) == {
        "quickjs": {"path": str(qjs_path)}
    }

    # QuickJS-ng > 0 with non-zero exit code on --help
    runner.run.return_value = ProcessResult(
        returncode=2,
        stdout="QuickJS-ng version 0.8.0\n",
        stderr="",
        command=(str(qjs_path), "--help"),
    )
    ng_result = detect_js_runtime(locator, runner=runner)
    assert ng_result.detected == DetectedJsRuntime(
        runtime_key="quickjs",
        display_name="QuickJS-ng",
        path=qjs_path,
        version="0.8.0",
    )

    # Outdated classic QuickJS < 2023-12-09 is rejected
    runner.run.return_value = ProcessResult(
        returncode=1,
        stdout="QuickJS version 2021-03-27\n",
        stderr="",
        command=(str(qjs_path), "--help"),
    )
    old_result = detect_js_runtime(locator, runner=runner)
    assert old_result.detected is None
    assert len(old_result.rejected_details) == 1


def test_detect_js_runtime_returns_none_and_empty_opt_when_unavailable_or_timed_out() -> None:
    deno_path = Path("/fake/local/bin/deno")
    locator = _make_fake_locator({"deno": [deno_path]})
    runner = MagicMock(spec=SilentProcessRunner)
    runner.run.side_effect = subprocess.TimeoutExpired(cmd=[str(deno_path), "--version"], timeout=5.0)

    result = detect_js_runtime(locator, runner=runner)

    assert result.detected is None
    assert result.local_deno_broken is True
    assert len(result.rejected_details) == 1
    assert build_ytdlp_js_runtimes_opt(result.detected) == {}
