"""Unit tests for pure drag-and-drop filesystem path classification."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator

import pytest

from src.core.matcher.drop_classifier import ClassifiedDrop, classify_dropped_paths


def test_classifies_individual_audio_pklz_and_unsupported_files(tmp_path: Path) -> None:
    audio_mp3 = tmp_path / "clip.mp3"
    audio_upper = tmp_path / "LOSSLESS.WAV"
    audio_webm = tmp_path / "stream.webm"
    audio_mp4 = tmp_path / "video.MP4"
    pklz_lower = tmp_path / "pack.pklz"
    pklz_upper = tmp_path / "ARCHIVE.PKLZ"
    ignored_txt = tmp_path / "notes.txt"
    missing_path = tmp_path / "does_not_exist.mp3"

    for path in (
        audio_mp3,
        audio_upper,
        audio_webm,
        audio_mp4,
        pklz_lower,
        pklz_upper,
        ignored_txt,
    ):
        path.write_bytes(b"data")

    result = classify_dropped_paths(
        [
            audio_mp3,
            audio_upper,
            audio_webm,
            audio_mp4,
            pklz_lower,
            pklz_upper,
            ignored_txt,
            missing_path,
        ]
    )

    assert isinstance(result, ClassifiedDrop)
    assert result.audio_files == (audio_mp3, audio_upper, audio_webm, audio_mp4)
    assert result.pklz_files == (pklz_lower, pklz_upper)
    assert result.audio_folders == ()
    assert result.pklz_folders == ()
    assert result.mixed_folders == ()
    assert result.ignored_paths == (ignored_txt, missing_path)


def test_classifies_pure_audio_pure_pklz_mixed_and_empty_folders(tmp_path: Path) -> None:
    audio_dir = tmp_path / "audio_only"
    (audio_dir / "nested").mkdir(parents=True)
    (audio_dir / "nested" / "song.flac").write_bytes(b"audio")
    (audio_dir / "readme.md").write_text("ignore me", encoding="utf-8")

    pklz_dir = tmp_path / "pklz_only"
    (pklz_dir / "sub").mkdir(parents=True)
    (pklz_dir / "sub" / "index.PKLZ").write_bytes(b"pklz")

    mixed_dir = tmp_path / "mixed"
    (mixed_dir / "a").mkdir(parents=True)
    (mixed_dir / "b").mkdir(parents=True)
    (mixed_dir / "a" / "track.ogg").write_bytes(b"audio")
    (mixed_dir / "b" / "db.pklz").write_bytes(b"pklz")

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()

    unsupported_dir = tmp_path / "docs_only"
    unsupported_dir.mkdir()
    (unsupported_dir / "info.txt").write_text("text", encoding="utf-8")

    result = classify_dropped_paths(
        [audio_dir, pklz_dir, mixed_dir, empty_dir, unsupported_dir]
    )

    assert result.audio_folders == (audio_dir,)
    assert result.pklz_folders == (pklz_dir,)
    assert result.mixed_folders == (mixed_dir,)
    assert result.ignored_paths == (empty_dir, unsupported_dir)
    assert result.audio_files == ()
    assert result.pklz_files == ()


def test_prunes_dot_prefixed_hidden_subdirectories(tmp_path: Path) -> None:
    audio_with_hidden_pklz = tmp_path / "audio_with_hidden"
    (audio_with_hidden_pklz / ".tmp").mkdir(parents=True)
    (audio_with_hidden_pklz / ".staging_task_1").mkdir(parents=True)
    (audio_with_hidden_pklz / "sample.mp3").write_bytes(b"audio")
    (audio_with_hidden_pklz / ".tmp" / "hidden.pklz").write_bytes(b"pklz")
    (audio_with_hidden_pklz / ".staging_task_1" / "temp.pklz").write_bytes(b"pklz")

    only_hidden_contents = tmp_path / "only_hidden"
    (only_hidden_contents / ".cache").mkdir(parents=True)
    (only_hidden_contents / ".cache" / "cached.mp3").write_bytes(b"audio")
    (only_hidden_contents / ".cache" / "cached.pklz").write_bytes(b"pklz")

    result = classify_dropped_paths([audio_with_hidden_pklz, only_hidden_contents])

    assert result.audio_folders == (audio_with_hidden_pklz,)
    assert result.mixed_folders == ()
    assert result.ignored_paths == (only_hidden_contents,)


def test_mixed_folder_walk_short_circuits_once_both_types_found(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contract check: directory traversal stops early once both audio and PKLZ are found."""
    mixed_dir = tmp_path / "huge_mixed"
    mixed_dir.mkdir()

    walk_steps = 0

    def fake_walk(
        top: Path | str,
        *,
        followlinks: bool = False,
    ) -> Iterator[tuple[str, list[str], list[str]]]:
        nonlocal walk_steps
        assert followlinks is False
        walk_steps += 1
        yield (str(top), ["deep_branch"], ["first.mp3", "second.pklz"])
        walk_steps += 1
        raise AssertionError("os.walk should have short-circuited after finding both types")

    monkeypatch.setattr(os, "walk", fake_walk)

    result = classify_dropped_paths([mixed_dir])

    assert result.mixed_folders == (mixed_dir,)
    assert walk_steps == 1
