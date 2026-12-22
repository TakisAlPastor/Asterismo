"""Acoustic pitch and tempo variation synthesizer for Long Scan identification."""
from __future__ import annotations

import concurrent.futures
import contextlib
from dataclasses import dataclass
import logging
import math
import os
from pathlib import Path
import tempfile
import threading
from typing import Iterator, Sequence

from src.core.config.constants import (
    AUDFPRINT_DEFAULT_SAMPLERATE,
    BIN_NAME_FFMPEG,
    DEFAULT_LONG_SCAN_SEMITONE_STEPS,
    DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS,
    DEFAULT_SYNTH_MAX_WORKERS,
    FILTER_NAME_AFORMAT,
    FILTER_NAME_ARESAMPLE,
    FILTER_NAME_ASETRATE,
    FILTER_NAME_ATEMPO,
    FILTER_NAME_RUBBERBAND,
    STREAM_POLL_INTERVAL_SECONDS,
    SYNTH_DEFAULT_SAMPLERATE,
    SYNTH_FFMPEG_TIMEOUT_SEC,
    SYNTH_TEMP_DIRNAME,
)
from src.core.process.binary_locator import BinaryLocator
from src.core.process.runner import ProcessResult, SilentProcessRunner

logger = logging.getLogger(__name__)

FFMPEG_FILTER_PROBE_TIMEOUT_SEC = 10.0


class VariationSynthesizerError(Exception):
    """Raised when audio permutation synthesis fails."""


class VariationSynthesizerCancelledError(VariationSynthesizerError):
    """Raised when variation synthesis is cancelled by the user."""


@dataclass(frozen=True, slots=True)
class AudioVariation:
    """Ephemeral audio file representation of a synthesized pitch or speed permutation."""

    candidate_path: Path
    variation_path: Path
    variation_type: str  # "speed_drift" | "semitone_pitch"
    parameter_value: float
    label: str

    def __post_init__(self) -> None:
        """Validate variation attributes."""
        if not str(self.candidate_path).strip():
            raise VariationSynthesizerError("candidate_path cannot be empty")
        if not str(self.variation_path).strip():
            raise VariationSynthesizerError("variation_path cannot be empty")
        if not self.label.strip():
            raise VariationSynthesizerError("label cannot be empty")


class VariationSynthesizerService:
    """Service generating coupled speed drift and semitone pitch audio variations via FFmpeg."""

    def __init__(
        self,
        runner: SilentProcessRunner | None = None,
        locator: BinaryLocator | None = None,
        workspace_temp_dir: Path | None = None,
    ) -> None:
        self._runner = runner or SilentProcessRunner()
        self._locator = locator or BinaryLocator()
        self._temp_dir = (
            workspace_temp_dir.resolve()
            if workspace_temp_dir
            else Path(tempfile.gettempdir()) / SYNTH_TEMP_DIRNAME
        )
        self._temp_dir.mkdir(parents=True, exist_ok=True)
        self._active_temp_files: set[Path] = set()
        self._rubberband_cache: dict[tuple[Path, int | None], bool] = {}
        self._lock = threading.Lock()

    @property
    def temp_dir(self) -> Path:
        """Configured temporary directory holding ephemeral variations."""
        return self._temp_dir

    @property
    def runner(self) -> SilentProcessRunner:
        """Configured subprocess runner."""
        return self._runner

    @property
    def locator(self) -> BinaryLocator:
        """Configured external binary locator."""
        return self._locator

    def calculate_pitch_scale(self, semitones: float) -> float:
        """Calculate frequency multiplier for semitone pitch offset: 2^(semitones / 12)."""
        return 2.0 ** (semitones / 12.0)

    def calculate_drift_scale(self, drift_percent: float) -> float:
        """Calculate speed/playback multiplier for percentage drift: 1 + (drift / 100)."""
        return 1.0 + (drift_percent / 100.0)

    def build_speed_drift_filter(
        self,
        drift_percent: float,
        sample_rate: int = SYNTH_DEFAULT_SAMPLERATE,
    ) -> str:
        """Construct FFmpeg filtergraph for coupled analog speed drift via asetrate and aresample."""
        drift_scale = self.calculate_drift_scale(drift_percent)
        target_rate = int(round(sample_rate * drift_scale))
        return f"{FILTER_NAME_ASETRATE}={target_rate},{FILTER_NAME_ARESAMPLE}={sample_rate}"

    def build_semitone_filter(
        self,
        semitones: float,
        use_rubberband: bool = True,
        sample_rate: int = SYNTH_DEFAULT_SAMPLERATE,
    ) -> str:
        """Construct FFmpeg filtergraph for discrete semitone pitch shift."""
        pitch_scale = self.calculate_pitch_scale(semitones)
        if use_rubberband:
            return f"{FILTER_NAME_RUBBERBAND}=pitch={pitch_scale:.6f}:tempo=1.0"

        # Fallback: asetrate + atempo
        target_rate = int(round(sample_rate * pitch_scale))
        tempo_scale = 1.0 / pitch_scale
        return (
            f"{FILTER_NAME_ASETRATE}={target_rate},"
            f"{FILTER_NAME_ATEMPO}={tempo_scale:.6f},"
            f"{FILTER_NAME_ARESAMPLE}={sample_rate}"
        )

    def _get_ffmpeg_path(self) -> Path:
        """Resolve path to ffmpeg binary executable."""
        ffmpeg_bin = self._locator.locate(BIN_NAME_FFMPEG)
        if not ffmpeg_bin:
            raise VariationSynthesizerError(
                "ffmpeg executable not found in workspace bin directory or system PATH"
            )
        return ffmpeg_bin

    def has_rubberband_filter(self, ffmpeg_bin: Path) -> bool:
        """Return whether ``ffmpeg_bin`` advertises the ``rubberband`` filter, cached by (path, mtime_ns)."""
        resolved = ffmpeg_bin.resolve()
        try:
            mtime_ns: int | None = resolved.stat().st_mtime_ns
        except OSError:
            mtime_ns = None

        cache_key = (resolved, mtime_ns)
        with self._lock:
            cached = self._rubberband_cache.get(cache_key)
        if cached is not None:
            return cached

        supported = False
        try:
            result = self._runner.run(
                [str(ffmpeg_bin), "-filters"],
                timeout=FFMPEG_FILTER_PROBE_TIMEOUT_SEC,
            )
            if result.is_success or result.returncode == 0:
                combined = f"{result.stdout or ''}\n{result.stderr or ''}"
                supported = FILTER_NAME_RUBBERBAND in combined
        except Exception as exc:
            logger.warning(
                "Failed to probe FFmpeg filters for '%s': %s", ffmpeg_bin, exc
            )
            supported = False

        with self._lock:
            self._rubberband_cache[cache_key] = supported
        return supported

    def synthesize_variation(
        self,
        input_path: Path,
        variation_type: str,
        parameter_value: float,
        output_path: Path | None = None,
        use_rubberband: bool = True,
        cancel_token: threading.Event | None = None,
    ) -> AudioVariation:
        """Synthesize a single pitch or speed variation to disk."""
        if cancel_token and cancel_token.is_set():
            raise VariationSynthesizerCancelledError(
                "Synthesis cancelled by user.")

        resolved_input = input_path.resolve()
        if not resolved_input.is_file():
            raise VariationSynthesizerError(
                f"Input audio file does not exist: '{resolved_input}'"
            )

        ffmpeg_bin = self._get_ffmpeg_path()

        if variation_type == "speed_drift":
            filter_str = self.build_speed_drift_filter(parameter_value)
            label = f"Speed Drift ({parameter_value:+.2f}%)"
            tag = f"drift_{parameter_value:+.2f}".replace(
                ".", "_").replace("+", "p").replace("-", "m")
        elif variation_type == "semitone_pitch":
            effective_rubberband = False
            if use_rubberband:
                effective_rubberband = self.has_rubberband_filter(ffmpeg_bin)
                if not effective_rubberband:
                    logger.warning(
                        "FFmpeg '%s' lacks '%s' filter; falling back to asetrate+atempo+aresample.",
                        ffmpeg_bin,
                        FILTER_NAME_RUBBERBAND,
                    )
            filter_str = self.build_semitone_filter(
                parameter_value, use_rubberband=effective_rubberband
            )
            label = f"Pitch Shift ({parameter_value:+.1f} st)"
            tag = f"pitch_{parameter_value:+.1f}".replace(
                ".", "_").replace("+", "p").replace("-", "m")
        else:
            raise VariationSynthesizerError(
                f"Unknown variation_type: '{variation_type}'. Expected 'speed_drift' or 'semitone_pitch'."
            )

        if output_path is None:
            clean_stem = resolved_input.stem[:40]
            out_file = self._temp_dir / \
                f"var_{clean_stem}_{tag}_{os.getpid()}.wav"
        else:
            out_file = output_path.resolve()

        # Build FFmpeg command generating uncompressed PCM 16-bit WAV for maximum speed
        cmd = [
            str(ffmpeg_bin),
            "-y",
            "-vn",
            "-i",
            str(resolved_input),
            "-filter:a",
            filter_str,
            "-c:a",
            "pcm_s16le",
            "-ar",
            str(SYNTH_DEFAULT_SAMPLERATE),
            str(out_file),
        ]

        with self._lock:
            self._active_temp_files.add(out_file)

        try:
            result = self._runner.run(cmd, timeout=SYNTH_FFMPEG_TIMEOUT_SEC)
            if cancel_token and cancel_token.is_set():
                self._safe_unlink(out_file)
                raise VariationSynthesizerCancelledError(
                    "Synthesis cancelled by user.")

            if not result.is_success or not out_file.is_file():
                err_detail = result.stderr.strip(
                ) or f"FFmpeg exited with code {result.returncode}"
                self._safe_unlink(out_file)
                raise VariationSynthesizerError(
                    f"FFmpeg variation synthesis failed for '{resolved_input.name}': {err_detail}"
                )

            return AudioVariation(
                candidate_path=resolved_input,
                variation_path=out_file,
                variation_type=variation_type,
                parameter_value=parameter_value,
                label=label,
            )
        except Exception:
            self._safe_unlink(out_file)
            raise

    def synthesize_variation_pcm(
        self,
        input_path: Path,
        variation_type: str,
        parameter_value: float,
        target_sr: int = AUDFPRINT_DEFAULT_SAMPLERATE,
        channels: int = 1,
        use_rubberband: bool = True,
        cancel_token: threading.Event | None = None,
    ) -> tuple[bytes | bytearray, str]:
        """Synthesize a single variation directly to in-memory raw s16le PCM bytes without temp files."""
        if cancel_token and cancel_token.is_set():
            raise VariationSynthesizerCancelledError("Synthesis cancelled by user.")

        resolved_input = input_path.resolve()
        if not resolved_input.is_file():
            raise VariationSynthesizerError(
                f"Input audio file does not exist: '{resolved_input}'"
            )

        ffmpeg_bin = self._get_ffmpeg_path()
        channel_prefix = f"{FILTER_NAME_AFORMAT}=channel_layouts=mono," if channels == 1 else ""

        if variation_type == "speed_drift":
            drift_scale = self.calculate_drift_scale(parameter_value)
            target_rate = int(round(target_sr * drift_scale))
            # Normalize to target_sr before asetrate so non-44.1 kHz inputs (e.g. 48/96 kHz)
            # experience the exact requested drift ratio instead of a sample-rate pitch shift.
            filter_str = (
                f"{channel_prefix}{FILTER_NAME_ARESAMPLE}={target_sr},"
                f"{FILTER_NAME_ASETRATE}={target_rate},"
                f"{FILTER_NAME_ARESAMPLE}={target_sr}"
            )
            label = f"Speed Drift ({parameter_value:+.2f}%)"
        elif variation_type == "semitone_pitch":
            effective_rubberband = False
            if use_rubberband:
                effective_rubberband = self.has_rubberband_filter(ffmpeg_bin)
                if not effective_rubberband:
                    logger.warning(
                        "FFmpeg '%s' lacks '%s' filter; falling back to asetrate+atempo+aresample.",
                        ffmpeg_bin,
                        FILTER_NAME_RUBBERBAND,
                    )
            pitch_scale = self.calculate_pitch_scale(parameter_value)
            if effective_rubberband:
                filter_str = (
                    f"{channel_prefix}{FILTER_NAME_RUBBERBAND}=pitch={pitch_scale:.6f}:tempo=1.0,"
                    f"{FILTER_NAME_ARESAMPLE}={target_sr}"
                )
            else:
                target_rate = int(round(target_sr * pitch_scale))
                tempo_scale = 1.0 / pitch_scale
                filter_str = (
                    f"{channel_prefix}{FILTER_NAME_ARESAMPLE}={target_sr},"
                    f"{FILTER_NAME_ASETRATE}={target_rate},"
                    f"{FILTER_NAME_ATEMPO}={tempo_scale:.6f},"
                    f"{FILTER_NAME_ARESAMPLE}={target_sr}"
                )
            label = f"Pitch Shift ({parameter_value:+.1f} st)"
        else:
            raise VariationSynthesizerError(
                f"Unknown variation_type: '{variation_type}'. Expected 'speed_drift' or 'semitone_pitch'."
            )

        cmd = [
            str(ffmpeg_bin),
            "-y",
            "-vn",
            "-i",
            str(resolved_input),
            "-filter:a",
            filter_str,
            "-f",
            "s16le",
            "-ac",
            str(channels),
            "-ar",
            str(target_sr),
            "-",
        ]

        result = self._runner.run_binary(
            cmd,
            timeout=SYNTH_FFMPEG_TIMEOUT_SEC,
            cancel_event=cancel_token,
        )
        if cancel_token and cancel_token.is_set():
            raise VariationSynthesizerCancelledError("Synthesis cancelled by user.")

        if not result.is_success:
            err_detail = (
                result.stderr.strip() or f"FFmpeg exited with code {result.returncode}"
            )
            raise VariationSynthesizerError(
                f"FFmpeg PCM variation synthesis failed for '{resolved_input.name}': {err_detail}"
            )

        return result.stdout, label

    def iter_variations_pcm_parallel(
        self,
        input_path: Path,
        semitone_steps: Sequence[float] = DEFAULT_LONG_SCAN_SEMITONE_STEPS,
        speed_drift_steps: Sequence[float] = DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS,
        target_sr: int = AUDFPRINT_DEFAULT_SAMPLERATE,
        channels: int = 1,
        use_rubberband: bool = True,
        max_workers: int | None = None,
        cancel_token: threading.Event | None = None,
    ) -> Iterator[tuple[bytes | bytearray, str]]:
        """Stream configured speed drift and semitone PCM variations with bounded parallelism.

        Keeps total in-flight and buffered PCM variations bounded to at most ``effective_workers``,
        yields ``(pcm_bytes, label)`` pairs in deterministic order (speed drifts then semitone
        shifts, skipping ``0.0``), and shuts down the worker pool without blocking on cancellation,
        worker failure, or early consumer ``break``/``.close()``.
        """
        if cancel_token and cancel_token.is_set():
            raise VariationSynthesizerCancelledError("Long Scan synthesis cancelled.")

        specs: list[tuple[str, float]] = []
        for drift in speed_drift_steps:
            if not math.isclose(drift, 0.0, abs_tol=1e-5):
                specs.append(("speed_drift", drift))
        for semitones in semitone_steps:
            if not math.isclose(semitones, 0.0, abs_tol=1e-5):
                specs.append(("semitone_pitch", semitones))

        if not specs:
            return

        if use_rubberband and any(vtype == "semitone_pitch" for vtype, _ in specs):
            self.has_rubberband_filter(self._get_ffmpeg_path())

        default_workers = min(DEFAULT_SYNTH_MAX_WORKERS, os.cpu_count() or 1)
        requested_workers = max_workers if max_workers is not None else default_workers
        effective_workers = max(1, min(requested_workers, len(specs)))

        pending: dict[concurrent.futures.Future[tuple[bytes | bytearray, str]], int] = {}
        ready: dict[int, tuple[bytes | bytearray, str]] = {}
        next_submit_idx = 0
        next_yield_idx = 0
        total_specs = len(specs)

        # Manage executor manually so cancellation/early close can exit without waiting on workers
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=effective_workers)
        try:
            while next_yield_idx < total_specs:
                if cancel_token and cancel_token.is_set():
                    raise VariationSynthesizerCancelledError(
                        "Long Scan synthesis cancelled."
                    )

                while (
                    next_submit_idx < total_specs
                    and (len(pending) + len(ready)) < effective_workers
                ):
                    if cancel_token and cancel_token.is_set():
                        raise VariationSynthesizerCancelledError(
                            "Long Scan synthesis cancelled."
                        )
                    var_type, param_val = specs[next_submit_idx]
                    fut = pool.submit(
                        self.synthesize_variation_pcm,
                        input_path=input_path,
                        variation_type=var_type,
                        parameter_value=param_val,
                        target_sr=target_sr,
                        channels=channels,
                        use_rubberband=use_rubberband,
                        cancel_token=cancel_token,
                    )
                    pending[fut] = next_submit_idx
                    next_submit_idx += 1

                if next_yield_idx in ready:
                    idx_to_yield = next_yield_idx
                    next_yield_idx += 1
                    yield ready.pop(idx_to_yield)
                    continue

                done, _ = concurrent.futures.wait(
                    pending.keys(),
                    timeout=STREAM_POLL_INTERVAL_SECONDS,
                    return_when=concurrent.futures.FIRST_COMPLETED,
                )
                for fut in done:
                    idx = pending.pop(fut)
                    ready[idx] = fut.result()
        finally:
            ready.clear()
            if next_yield_idx == total_specs and not pending:
                pool.shutdown(wait=True)
            else:
                pool.shutdown(wait=False, cancel_futures=True)

    def synthesize_variations_pcm_parallel(
        self,
        input_path: Path,
        semitone_steps: Sequence[float] = DEFAULT_LONG_SCAN_SEMITONE_STEPS,
        speed_drift_steps: Sequence[float] = DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS,
        target_sr: int = AUDFPRINT_DEFAULT_SAMPLERATE,
        channels: int = 1,
        use_rubberband: bool = True,
        max_workers: int | None = None,
        cancel_token: threading.Event | None = None,
    ) -> list[tuple[bytes | bytearray, str]]:
        """Synthesize configured speed drift and semitone variations to PCM concurrently.

        Returns ``(pcm_bytes, label)`` pairs in deterministic input order and exits
        promptly without waiting for stuck workers when ``cancel_token`` is set.
        """
        return list(
            self.iter_variations_pcm_parallel(
                input_path=input_path,
                semitone_steps=semitone_steps,
                speed_drift_steps=speed_drift_steps,
                target_sr=target_sr,
                channels=channels,
                use_rubberband=use_rubberband,
                max_workers=max_workers,
                cancel_token=cancel_token,
            )
        )

    def _safe_unlink(self, file_path: Path) -> None:
        """Safely delete a temporary file without raising exceptions."""
        with self._lock:
            self._active_temp_files.discard(file_path)
        try:
            if file_path.is_file() or file_path.is_symlink():
                file_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning(
                "Failed to unlink temporary variation '%s': %s", file_path, exc)

    @contextlib.contextmanager
    def temporary_variation(
        self,
        input_path: Path,
        variation_type: str,
        parameter_value: float,
        use_rubberband: bool = True,
        cancel_token: threading.Event | None = None,
    ) -> Iterator[AudioVariation]:
        """Context manager managing the ephemeral lifecycle of a single audio variation."""
        variation = self.synthesize_variation(
            input_path=input_path,
            variation_type=variation_type,
            parameter_value=parameter_value,
            use_rubberband=use_rubberband,
            cancel_token=cancel_token,
        )
        try:
            yield variation
        finally:
            self._safe_unlink(variation.variation_path)

    def iterate_ephemeral_variations(
        self,
        input_path: Path,
        semitone_steps: Sequence[float] = DEFAULT_LONG_SCAN_SEMITONE_STEPS,
        speed_drift_steps: Sequence[float] = DEFAULT_LONG_SCAN_SPEED_DRIFT_STEPS,
        use_rubberband: bool = True,
        cancel_token: threading.Event | None = None,
    ) -> Iterator[AudioVariation]:
        """Iterate through all configured speed drift and semitone permutations one by one.

        Each variation exists on disk only while yielded to the caller. Advancing the generator
        or exiting cleanly/abruptly unlinks the active permutation file immediately.
        """
        # 1. Analog speed drift permutations first (highest probability for analog media)
        for drift in speed_drift_steps:
            if cancel_token and cancel_token.is_set():
                raise VariationSynthesizerCancelledError(
                    "Long Scan synthesis cancelled.")
            if math.isclose(drift, 0.0, abs_tol=1e-5):
                continue

            with self.temporary_variation(
                input_path=input_path,
                variation_type="speed_drift",
                parameter_value=drift,
                use_rubberband=use_rubberband,
                cancel_token=cancel_token,
            ) as var:
                yield var

        # 2. Discrete semitone shifts
        for semitones in semitone_steps:
            if cancel_token and cancel_token.is_set():
                raise VariationSynthesizerCancelledError(
                    "Long Scan synthesis cancelled.")
            if math.isclose(semitones, 0.0, abs_tol=1e-5):
                continue

            with self.temporary_variation(
                input_path=input_path,
                variation_type="semitone_pitch",
                parameter_value=semitones,
                use_rubberband=use_rubberband,
                cancel_token=cancel_token,
            ) as var:
                yield var

    def cleanup_all(self) -> int:
        """Purge all currently active temporary variation files."""
        with self._lock:
            files_to_clean = list(self._active_temp_files)
            self._active_temp_files.clear()

        cleaned_count = 0
        for f in files_to_clean:
            try:
                if f.is_file():
                    f.unlink(missing_ok=True)
                    cleaned_count += 1
            except OSError as exc:
                logger.warning(
                    "Error cleaning temporary file '%s': %s", f, exc)

        return cleaned_count
