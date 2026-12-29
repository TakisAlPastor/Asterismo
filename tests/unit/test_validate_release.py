"""Unit tests for scripts/validate_release.py."""

from __future__ import annotations

from pathlib import Path
import pytest

from scripts.validate_release import (
    ReleaseMetadata,
    ReleaseValidationError,
    load_app_version,
    load_pyproject_version,
    main,
    validate_release_ref,
)
from src.core.config.constants import APP_VERSION


def _write_pyproject(tmp_path: Path, version: str) -> Path:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        f'[project]\nname = "asterismo"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    return pyproject


def _write_constants(tmp_path: Path, content: str) -> Path:
    constants = tmp_path / "constants.py"
    constants.write_text(content, encoding="utf-8")
    return constants


def _write_constants_version(tmp_path: Path, version: str) -> Path:
    return _write_constants(
        tmp_path,
        f'APP_VERSION: str = "{version}"  # x-release-please-version\n',
    )


def test_stable_tag_matching_pyproject_succeeds(tmp_path: Path) -> None:
    pyproject = _write_pyproject(tmp_path, "0.2.0")
    constants = _write_constants_version(tmp_path, "0.2.0")

    metadata = validate_release_ref(
        github_ref="refs/tags/v0.2.0",
        github_ref_name="v0.2.0",
        github_sha="abcdef1234567890",
        pyproject_path=pyproject,
        constants_path=constants,
    )

    assert metadata == ReleaseMetadata(
        release_version="v0.2.0",
        is_prerelease=False,
        is_tag_release=True,
    )


@pytest.mark.parametrize(
    ("tag", "pyproject_version"),
    [
        ("v0.2.0-alpha.1", "0.2.0-alpha.1"),
        ("v0.2.0-alpha.1", "0.2.0a1"),
        ("v0.2.0-beta.2", "0.2.0-beta.2"),
        ("v0.2.0-beta.2", "0.2.0b2"),
        ("v0.2.0-rc.1", "0.2.0-rc.1"),
        ("v0.2.0-rc.1", "0.2.0rc1"),
        ("v1.0.0-preview.3", "1.0.0-preview.3"),
    ],
)
def test_prerelease_tag_sets_prerelease_flag_and_accepts_semver_or_pep440(
    tmp_path: Path,
    tag: str,
    pyproject_version: str,
) -> None:
    pyproject = _write_pyproject(tmp_path, pyproject_version)
    constants = _write_constants_version(tmp_path, pyproject_version)

    metadata = validate_release_ref(
        github_ref=f"refs/tags/{tag}",
        github_ref_name=tag,
        github_sha="abcdef1234567890",
        pyproject_path=pyproject,
        constants_path=constants,
    )

    assert metadata == ReleaseMetadata(
        release_version=tag,
        is_prerelease=True,
        is_tag_release=True,
    )


def test_tag_version_mismatch_raises(tmp_path: Path) -> None:
    pyproject = _write_pyproject(tmp_path, "0.1.0")
    constants = _write_constants_version(tmp_path, "0.1.0")

    with pytest.raises(ReleaseValidationError, match="does not match pyproject.toml"):
        validate_release_ref(
            github_ref="refs/tags/v0.2.0",
            github_ref_name="v0.2.0",
            github_sha="abcdef1234567890",
            pyproject_path=pyproject,
            constants_path=constants,
        )


@pytest.mark.parametrize(
    ("github_ref", "github_ref_name"),
    [
        ("refs/tags/v0.2.1", "v0.2.1"),
        ("refs/heads/main", "main"),
    ],
)
def test_app_version_mismatch_raises_on_tag_and_workflow_dispatch(
    tmp_path: Path,
    github_ref: str,
    github_ref_name: str,
) -> None:
    pyproject = _write_pyproject(tmp_path, "0.2.1")
    constants = _write_constants_version(tmp_path, "0.1.0")

    with pytest.raises(ReleaseValidationError) as exc_info:
        validate_release_ref(
            github_ref=github_ref,
            github_ref_name=github_ref_name,
            github_sha="abcdef1234567890",
            pyproject_path=pyproject,
            constants_path=constants,
        )

    message = str(exc_info.value)
    assert "0.1.0" in message
    assert "0.2.1" in message


@pytest.mark.parametrize(
    "bad_tag",
    [
        "v1",
        "v1.2",
        "v01.2.3",
        "v1.2.3-",
        "v1.2.3+build1",
        "1.2.3",
        "v1.2.3;echo pwned",
    ],
)
def test_invalid_semver_tag_raises(tmp_path: Path, bad_tag: str) -> None:
    pyproject = _write_pyproject(tmp_path, "1.2.3")
    constants = _write_constants_version(tmp_path, "1.2.3")

    with pytest.raises(ReleaseValidationError, match="not a valid SemVer tag"):
        validate_release_ref(
            github_ref=f"refs/tags/{bad_tag}",
            github_ref_name=bad_tag,
            github_sha="abcdef1234567890",
            pyproject_path=pyproject,
            constants_path=constants,
        )


def test_workflow_dispatch_non_tag_resolves_dev_sha(tmp_path: Path) -> None:
    pyproject = _write_pyproject(tmp_path, "0.1.0")
    constants = _write_constants_version(tmp_path, "0.1.0")

    metadata = validate_release_ref(
        github_ref="refs/heads/main",
        github_ref_name="main",
        github_sha="1234567890abcdef",
        pyproject_path=pyproject,
        constants_path=constants,
    )

    assert metadata == ReleaseMetadata(
        release_version="dev-1234567",
        is_prerelease=False,
        is_tag_release=False,
    )


def test_cli_writes_github_outputs_and_returns_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pyproject = _write_pyproject(tmp_path, "0.2.0b1")
    constants = _write_constants_version(tmp_path, "0.2.0b1")
    output_file = tmp_path / "github_output.txt"

    monkeypatch.setenv("GITHUB_REF", "refs/tags/v0.2.0-beta.1")
    monkeypatch.setenv("GITHUB_REF_NAME", "v0.2.0-beta.1")
    monkeypatch.setenv("GITHUB_SHA", "abcdef1234567890")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))

    exit_code = main(["--pyproject", str(pyproject), "--constants", str(constants)])

    assert exit_code == 0
    assert output_file.read_text(encoding="utf-8") == (
        "release_version=v0.2.0-beta.1\n"
        "is_prerelease=true\n"
        "is_tag_release=true\n"
    )


def test_cli_returns_nonzero_on_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pyproject = _write_pyproject(tmp_path, "0.1.0")
    constants = _write_constants_version(tmp_path, "0.1.0")

    monkeypatch.setenv("GITHUB_REF", "refs/tags/v0.3.0")
    monkeypatch.setenv("GITHUB_REF_NAME", "v0.3.0")
    monkeypatch.setenv("GITHUB_SHA", "abcdef1234567890")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)

    exit_code = main(["--pyproject", str(pyproject), "--constants", str(constants)])

    assert exit_code == 1
    assert "Release validation failed" in capsys.readouterr().err


def test_cli_returns_nonzero_on_app_version_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pyproject = _write_pyproject(tmp_path, "0.2.1")
    constants = _write_constants_version(tmp_path, "0.1.0")

    monkeypatch.setenv("GITHUB_REF", "refs/tags/v0.2.1")
    monkeypatch.setenv("GITHUB_REF_NAME", "v0.2.1")
    monkeypatch.setenv("GITHUB_SHA", "abcdef1234567890")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)

    exit_code = main(["--pyproject", str(pyproject), "--constants", str(constants)])

    assert exit_code == 1
    stderr = capsys.readouterr().err
    assert "Release validation failed" in stderr
    assert "0.1.0" in stderr
    assert "0.2.1" in stderr


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('APP_VERSION: str = "0.2.1"  # x-release-please-version\n', "0.2.1"),
        ('APP_VERSION = "0.2.0b1"\n', "0.2.0b1"),
        ('APP_NAME = "Asterismo"\nAPP_VERSION: str = "1.0.0-rc.1"\n', "1.0.0-rc.1"),
    ],
)
def test_load_app_version_reads_annotated_and_plain_assignments(
    tmp_path: Path,
    source: str,
    expected: str,
) -> None:
    constants = _write_constants(tmp_path, source)

    assert load_app_version(constants) == expected


def test_load_app_version_missing_file_raises(tmp_path: Path) -> None:
    missing = tmp_path / "missing_constants.py"

    with pytest.raises(ReleaseValidationError, match="not found"):
        load_app_version(missing)


def test_load_app_version_invalid_syntax_raises(tmp_path: Path) -> None:
    constants = _write_constants(tmp_path, "APP_VERSION: str = (\n")

    with pytest.raises(ReleaseValidationError, match="syntax"):
        load_app_version(constants)


@pytest.mark.parametrize(
    "source",
    [
        'APP_NAME: str = "Asterismo"\n',
        'APP_VERSION: str = ""\n',
        'APP_VERSION: str = "   "\n',
        "APP_VERSION: int = 123\n",
        "APP_VERSION = None\n",
        'APP_VERSION = f"{1}.0.0"\n',
    ],
)
def test_load_app_version_missing_or_invalid_value_raises(
    tmp_path: Path,
    source: str,
) -> None:
    constants = _write_constants(tmp_path, source)

    with pytest.raises(ReleaseValidationError, match="APP_VERSION"):
        load_app_version(constants)


def test_repository_pyproject_and_app_version_are_in_sync() -> None:
    pyproject_version = load_pyproject_version()
    parsed_app_version = load_app_version()

    assert parsed_app_version == pyproject_version
    assert APP_VERSION == pyproject_version
