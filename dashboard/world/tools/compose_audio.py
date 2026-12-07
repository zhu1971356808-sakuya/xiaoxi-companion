#!/usr/bin/env python3
"""
Procedural Dynamic BGM Composer for Tidelight Town (汐光浮屿)
Synthesizes 3 lush, seamlessly-looping stereo ambient tracks (Dawn / Dusk / Night)
using harmonic additive synthesis, detuned warm pads, stereo delay + multi-tap reverb,
and tail-wrapped seamless looping, encoded to lightweight stereo .ogg via ffmpeg.
"""
from __future__ import annotations

import math
import os
import subprocess
import wave
from pathlib import Path
import numpy as np

SR = 44100
OUT_DIR = Path(__file__).resolve().parents[1] / "assets" / "audio"


def midi_to_hz(m: float) -> float:
    return 440.0 * (2.0 ** ((m - 69.0) / 12.0))


def add_note_stereo(
    buf: np.ndarray,
    start_s: float,
    dur_s: float,
    midi: float,
    vel: float = 0.25,
    voice: str = "harp",
    pan: float = 0.0,
) -> None:
    """Synthesize an expressive note and wrap overflow cleanly for seamless loop."""
    n_total = buf.shape[0]
    n_samp = max(1, int(dur_s * SR))
    t = np.arange(n_samp, dtype=np.float64) / SR
    f0 = midi_to_hz(midi)

    if voice == "harp":
        # Plucked Celtic harp: rich harmonics with fast high-partial decay
        sig = (
            1.00 * np.sin(2 * np.pi * f0 * t) * np.exp(-t * 1.45)
            + 0.48 * np.sin(2 * np.pi * 2.0 * f0 * t + 0.2) * np.exp(-t * 2.6)
            + 0.22 * np.sin(2 * np.pi * 3.0 * f0 * t + 0.7) * np.exp(-t * 4.5)
            + 0.10 * np.sin(2 * np.pi * 4.0 * f0 * t) * np.exp(-t * 7.2)
            + 0.04 * np.sin(2 * np.pi * 5.0 * f0 * t) * np.exp(-t * 10.0)
        )
        atk = np.minimum(1.0, t / 0.008)
        sig *= atk
    elif voice == "musicbox":
        # Crystalline celesta / music-box with delicate bell-like overtone
        sig = (
            1.00 * np.sin(2 * np.pi * f0 * t) * np.exp(-t * 1.35)
            + 0.35 * np.sin(2 * np.pi * 2.0 * f0 * t) * np.exp(-t * 2.8)
            + 0.16 * np.sin(2 * np.pi * 3.98 * f0 * t) * np.exp(-t * 5.2)
            + 0.08 * np.sin(2 * np.pi * 5.95 * f0 * t) * np.exp(-t * 9.0)
        )
        atk = np.minimum(1.0, t / 0.004)
        sig *= atk
    elif voice == "piano":
        # Warm felt piano: soft hammer attack, gentle mellow decay
        sig = (
            1.00 * np.sin(2 * np.pi * f0 * t) * np.exp(-t * 0.95)
            + 0.42 * np.sin(2 * np.pi * 2.0 * f0 * t + 0.1) * np.exp(-t * 1.9)
            + 0.16 * np.sin(2 * np.pi * 3.0 * f0 * t) * np.exp(-t * 3.2)
            + 0.05 * np.sin(2 * np.pi * 4.0 * f0 * t) * np.exp(-t * 5.0)
        )
        atk = np.minimum(1.0, t / 0.018)
        sig *= atk
    elif voice == "chime":
        # Ethereal starry wind-chime shimmer
        sig = (
            0.85 * np.sin(2 * np.pi * f0 * t) * np.exp(-t * 0.9)
            + 0.30 * np.sin(2 * np.pi * 2.756 * f0 * t) * np.exp(-t * 2.2)
            + 0.12 * np.sin(2 * np.pi * 5.404 * f0 * t) * np.exp(-t * 4.5)
        )
        atk = np.minimum(1.0, t / 0.005)
        sig *= atk
    else:
        # Lush warm detuned pad (dawn/dusk/deep-sea string choir)
        vib = 1.0 + 0.0022 * np.sin(2 * np.pi * 3.4 * t)
        phase1 = 2 * np.pi * f0 * np.cumsum(vib) / SR
        phase2 = 2 * np.pi * (f0 * 1.0035) * t
        phase3 = 2 * np.pi * (f0 * 0.9965) * t
        sig = (
            0.55 * np.sin(phase1)
            + 0.30 * np.sin(phase2)
            + 0.30 * np.sin(phase3)
            + 0.16 * np.sin(2.0 * phase1)
            + 0.05 * np.sin(3.0 * phase1)
        )
        fade_in = np.minimum(1.0, t / max(0.4, dur_s * 0.28))
        fade_out = np.minimum(1.0, np.maximum(0.0, (dur_s - t) / max(0.5, dur_s * 0.32)))
        sig *= (fade_in * fade_out)

    # Smooth tail fade-out at buffer end
    tail = min(int(0.04 * SR), n_samp)
    if tail > 0:
        sig[-tail:] *= np.linspace(1.0, 0.0, tail)

    # Constant-power stereo pan (-1 = left, +1 = right)
    ang = (pan + 1.0) * math.pi * 0.25
    gl = math.cos(ang) * vel
    gr = math.sin(ang) * vel

    idx = (int(start_s * SR) + np.arange(n_samp)) % n_total
    np.add.at(buf[:, 0], idx, sig * gl)
    np.add.at(buf[:, 1], idx, sig * gr)


def apply_lush_reverb(buf: np.ndarray, wet: float = 0.36) -> np.ndarray:
    """Circular multi-tap stereo reverb + gentle warm low-pass diffusion (100% seamless loop!)."""
    out = buf.copy()
    taps = [
        (0.083, 0.24, 0.18),
        (0.147, 0.18, 0.25),
        (0.231, 0.16, 0.14),
        (0.359, 0.13, 0.17),
        (0.517, 0.11, 0.10),
        (0.733, 0.09, 0.12),
        (1.041, 0.07, 0.06),
        (1.429, 0.05, 0.06),
    ]
    rev = np.zeros_like(buf)
    for d_s, gl, gr in taps:
        shift = int(d_s * SR)
        rev[:, 0] += np.roll(buf[:, 0], shift) * gl + np.roll(buf[:, 1], shift + 137) * (gr * 0.45)
        rev[:, 1] += np.roll(buf[:, 1], shift + 89) * gr + np.roll(buf[:, 0], shift + 211) * (gl * 0.45)

    # Soft 1-pole low-pass warmth on reverb tail via FFT (exact circular filtering!)
    freqs = np.fft.rfftfreq(buf.shape[0], d=1.0 / SR)
    lpf = 1.0 / (1.0 + (freqs / 3400.0) ** 2)
    for ch in (0, 1):
        spec = np.fft.rfft(rev[:, ch])
        rev[:, ch] = np.fft.irfft(spec * lpf, n=buf.shape[0])

    out = out * (1.0 - wet * 0.3) + rev * wet
    # Soft limiting + normalize to -2.5 dBFS
    peak = float(np.max(np.abs(out))) + 1e-9
    out = np.tanh(out / max(peak * 0.92, 0.85)) * 0.78
    return out


def save_ogg(buf: np.ndarray, stem: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    wav_p = OUT_DIR / f"{stem}.tmp.wav"
    ogg_p = OUT_DIR / f"{stem}.ogg"
    pcm = np.clip(buf * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(wav_p), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav_p), "-c:a", "libvorbis", "-q:a", "5", str(ogg_p)],
        check=True,
    )
    wav_p.unlink(missing_ok=True)
    return ogg_p


def compose_dawn() -> Path:
    """清晨 · Morning Harbor Harp & Celesta (D Major / Bm9, 76 BPM, 16 bars -> ~25.26s loop)."""
    beat = 60.0 / 76.0
    total_beats = 32  # 8 bars of 4/4
    buf = np.zeros((int(round(total_beats * beat * SR)), 2), dtype=np.float64)

    chords = [
        # (bar_idx, bass, pad_notes, arp_notes)
        (0, 50, [62, 66, 69, 73], [62, 66, 69, 73, 74, 78, 74, 69]),  # Dmaj7
        (1, 47, [59, 62, 66, 69], [59, 62, 66, 69, 73, 74, 69, 66]),  # Bm9
        (2, 43, [55, 59, 62, 66], [55, 59, 62, 66, 71, 74, 71, 66]),  # Gmaj7
        (3, 45, [57, 61, 64, 69], [57, 61, 64, 69, 73, 76, 73, 69]),  # A6
        (4, 50, [62, 66, 69, 74], [62, 66, 69, 74, 78, 81, 78, 74]),  # Dadd9
        (5, 42, [54, 57, 61, 66], [54, 57, 61, 66, 69, 73, 69, 66]),  # F#m7
        (6, 43, [55, 59, 62, 67], [55, 59, 62, 66, 71, 74, 71, 66]),  # Gmaj7
        (7, 45, [57, 62, 64, 69], [57, 62, 64, 69, 73, 74, 73, 69]),  # A7sus4
    ]
    melody = [
        (0.0, 1.5, 78), (1.5, 0.5, 76), (2.0, 1.5, 74), (3.5, 0.5, 73),
        (4.0, 2.0, 74), (6.0, 1.0, 69), (7.0, 1.0, 73),
        (8.0, 1.5, 71), (9.5, 0.5, 74), (10.0, 2.0, 78),
        (12.0, 1.5, 76), (13.5, 0.5, 74), (14.0, 2.0, 73),
        (16.0, 1.5, 81), (17.5, 0.5, 78), (18.0, 1.5, 76), (19.5, 0.5, 74),
        (20.0, 2.0, 73), (22.0, 1.0, 74), (23.0, 1.0, 76),
        (24.0, 1.5, 74), (25.5, 0.5, 71), (26.0, 2.0, 69),
        (28.0, 1.5, 71), (29.5, 0.5, 73), (30.0, 2.0, 74),
    ]
    for bar, bass, pads, arp in chords:
        b0 = bar * 4.0
        add_note_stereo(buf, b0 * beat, 4.3 * beat, bass, vel=0.14, voice="pad", pan=0.0)
        for i, p in enumerate(pads):
            add_note_stereo(buf, b0 * beat, 4.4 * beat, p, vel=0.06, voice="pad", pan=-0.35 + i * 0.23)
        for step, n in enumerate(arp):
            add_note_stereo(buf, (b0 + step * 0.5) * beat, 2.2 * beat, n, vel=0.13, voice="harp", pan=-0.5 + (step % 4) * 0.33)
    for st, d, m in melody:
        add_note_stereo(buf, st * beat, (d + 1.2) * beat, m, vel=0.16, voice="musicbox", pan=0.18)
        if st % 4.0 == 0:
            add_note_stereo(buf, (st + 0.25) * beat, 2.8 * beat, m + 12, vel=0.045, voice="chime", pan=-0.4)
    return save_ogg(apply_lush_reverb(buf, wet=0.38), "bgm_dawn")


def compose_dusk() -> Path:
    """黄昏 · Twilight Cathedral Piano & Strings (D minor / F Major, 66 BPM, ~29.1s loop)."""
    beat = 60.0 / 66.0
    total_beats = 32
    buf = np.zeros((int(round(total_beats * beat * SR)), 2), dtype=np.float64)

    chords = [
        (0, 50, [57, 60, 64, 69], [57, 62, 65, 69, 72, 69, 65, 62]),  # Dm9
        (1, 46, [53, 57, 60, 65], [53, 58, 62, 65, 69, 65, 62, 58]),  # Bbmaj7
        (2, 48, [55, 60, 64, 67], [55, 60, 64, 67, 72, 67, 64, 60]),  # Cadd9
        (3, 45, [52, 57, 60, 64], [52, 57, 60, 64, 69, 64, 60, 57]),  # Am7
        (4, 46, [53, 58, 62, 65], [58, 62, 65, 69, 74, 69, 65, 62]),  # Bbmaj7
        (5, 48, [55, 60, 64, 69], [60, 64, 67, 72, 76, 72, 67, 64]),  # C6
        (6, 41, [53, 57, 60, 64], [53, 57, 60, 64, 69, 64, 60, 57]),  # Fmaj7
        (7, 45, [52, 57, 61, 64], [52, 57, 61, 64, 69, 67, 64, 61]),  # A7(b9) twilight resolve
    ]
    melody = [
        (0.0, 2.0, 77), (2.0, 1.0, 76), (3.0, 1.0, 74),
        (4.0, 2.5, 72), (6.5, 1.5, 69),
        (8.0, 1.5, 72), (9.5, 0.5, 74), (10.0, 2.0, 76),
        (12.0, 2.5, 72), (14.5, 1.5, 69),
        (16.0, 2.0, 74), (18.0, 1.0, 77), (19.0, 1.0, 76),
        (20.0, 2.0, 79), (22.0, 2.0, 76),
        (24.0, 2.0, 77), (26.0, 1.0, 76), (27.0, 1.0, 74),
        (28.0, 2.5, 73), (30.5, 1.5, 69),
    ]
    for bar, bass, pads, arp in chords:
        b0 = bar * 4.0
        add_note_stereo(buf, b0 * beat, 4.4 * beat, bass, vel=0.16, voice="pad", pan=0.0)
        for i, p in enumerate(pads):
            add_note_stereo(buf, b0 * beat, 4.5 * beat, p, vel=0.065, voice="pad", pan=-0.45 + i * 0.30)
        for step, n in enumerate(arp):
            add_note_stereo(buf, (b0 + step * 0.5) * beat, 2.6 * beat, n, vel=0.12, voice="piano", pan=-0.35 + (step % 4) * 0.22)
    for st, d, m in melody:
        add_note_stereo(buf, st * beat, (d + 1.5) * beat, m, vel=0.18, voice="piano", pan=0.12)
        if st in (0.0, 16.0, 24.0):
            add_note_stereo(buf, st * beat, 3.5 * beat, m + 12, vel=0.05, voice="chime", pan=-0.35)
    return save_ogg(apply_lush_reverb(buf, wet=0.44), "bgm_dusk")


def compose_night() -> Path:
    """夜晚 · Starlight Deep-Sea Music-Box & Whale Pad (C minor / Eb Major, 58 BPM, ~33.1s loop)."""
    beat = 60.0 / 58.0
    total_beats = 32
    buf = np.zeros((int(round(total_beats * beat * SR)), 2), dtype=np.float64)

    chords = [
        (0, 48, [55, 58, 62, 63], [60, 63, 67, 70, 74, 70, 67, 63]),  # Cm9
        (1, 44, [51, 55, 58, 63], [56, 60, 63, 67, 72, 67, 63, 60]),  # Abmaj7
        (2, 41, [53, 56, 60, 63], [53, 56, 60, 63, 67, 63, 60, 56]),  # Fm9
        (3, 43, [55, 58, 62, 65], [55, 59, 62, 65, 67, 65, 62, 59]),  # G7
        (4, 51, [55, 58, 62, 63], [63, 67, 70, 74, 75, 74, 70, 67]),  # Ebmaj7
        (5, 44, [51, 56, 60, 63], [56, 60, 63, 67, 70, 67, 63, 60]),  # Abmaj9
        (6, 41, [53, 56, 60, 65], [53, 56, 60, 65, 67, 65, 60, 56]),  # Fm7
        (7, 43, [53, 55, 59, 62], [55, 59, 62, 67, 71, 67, 62, 59]),  # G7sus4 -> G7
    ]
    melody = [
        (0.0, 2.0, 79), (2.0, 1.0, 75), (3.0, 1.0, 74),
        (4.0, 3.0, 72), (7.0, 1.0, 70),
        (8.0, 2.0, 68), (10.0, 1.0, 70), (11.0, 1.0, 72),
        (12.0, 4.0, 74),
        (16.0, 2.0, 79), (18.0, 1.0, 82), (19.0, 1.0, 79),
        (20.0, 2.5, 75), (22.5, 1.5, 74),
        (24.0, 2.0, 72), (26.0, 1.0, 74), (27.0, 1.0, 75),
        (28.0, 3.0, 74), (31.0, 1.0, 71),
    ]
    for bar, bass, pads, arp in chords:
        b0 = bar * 4.0
        add_note_stereo(buf, b0 * beat, 4.5 * beat, bass - 12, vel=0.14, voice="pad", pan=0.0)
        add_note_stereo(buf, b0 * beat, 4.5 * beat, bass, vel=0.11, voice="pad", pan=0.0)
        for i, p in enumerate(pads):
            add_note_stereo(buf, b0 * beat, 4.6 * beat, p, vel=0.06, voice="pad", pan=-0.5 + i * 0.33)
        for step, n in enumerate(arp):
            add_note_stereo(buf, (b0 + step * 0.5) * beat, 2.4 * beat, n, vel=0.10, voice="harp", pan=-0.45 + (step % 4) * 0.30)
    for st, d, m in melody:
        add_note_stereo(buf, st * beat, (d + 1.8) * beat, m, vel=0.17, voice="musicbox", pan=0.22)
        if st % 4.0 == 0:
            add_note_stereo(buf, (st + 0.5) * beat, 3.8 * beat, m + 12, vel=0.055, voice="chime", pan=-0.45)
    return save_ogg(apply_lush_reverb(buf, wet=0.50), "bgm_night")


if __name__ == "__main__":
    for fn in (compose_dawn, compose_dusk, compose_night):
        p = fn()
        print(f"Composed {p.name}: {p.stat().st_size / 1024:.1f} KB")
