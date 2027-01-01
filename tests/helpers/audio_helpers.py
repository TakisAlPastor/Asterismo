"""Shared synthetic audio generation helpers for fast, deterministic tests."""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np


def create_synthetic_wav(
    path: Path,
    duration_sec: float = 3.0,
    freq_hz: float = 440.0,
    sr: int = 11025,
    channels: int = 1,
    seed: int = 42,
) -> Path:
    """Generate a deterministic pulsed PCM WAV file that yields audfprint landmarks."""
    total_samples = int(duration_sec * sr)
    t = np.linspace(0, duration_sec, total_samples, endpoint=False)
    rng = np.random.default_rng(seed)
    audio = rng.uniform(-0.05, 0.05, total_samples)

    pulse_interval = 0.25
    pulse_dur = 0.12
    p_len = int(pulse_dur * sr)
    if p_len > 0 and duration_sec > pulse_dur:
        for p_time in np.arange(0.1, duration_sec - pulse_dur, pulse_interval):
            idx = int(p_time * sr)
            if idx + p_len <= total_samples:
                freq = freq_hz + ((idx % 5) * 200.0)
                audio[idx : idx + p_len] += 0.8 * np.sin(2.0 * np.pi * freq * t[:p_len])

    max_amp = float(np.max(np.abs(audio))) or 1.0
    mono_int16 = (audio * 32767.0 / max_amp).astype(np.int16)
    if channels == 2:
        data = np.column_stack((mono_int16, mono_int16))
    elif channels == 1:
        data = mono_int16
    else:
        raise ValueError(f"Unsupported channel count: {channels}")

    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(np.ascontiguousarray(data, dtype="<i2").tobytes())
    return path
