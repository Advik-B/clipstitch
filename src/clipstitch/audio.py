from __future__ import annotations

import subprocess

import numpy as np

from clipstitch.matching import Match
from clipstitch.media import Clip

SAMPLE_RATE = 8000
WINDOW_SECONDS = 6.0
MIN_CORRELATION = 0.5


def load_pcm(clip: Clip) -> np.ndarray | None:
    """First audio track as mono float32 at SAMPLE_RATE, or None when there is no usable audio."""
    if not clip.audio_offsets:
        return None
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-i", str(clip.path), "-map", "0:a:0",
        "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-",
    ]
    result = subprocess.run(cmd, capture_output=True)
    if result.returncode != 0 or not result.stdout:
        return None
    return np.frombuffer(result.stdout, dtype=np.float32)


def correlation(x: np.ndarray, y: np.ndarray) -> float:
    x = x - x.mean()
    y = y - y.mean()
    norm = float(np.linalg.norm(x) * np.linalg.norm(y))
    return float(np.dot(x, y) / norm) if norm > 1e-6 else -1.0


def window(pcm: np.ndarray, clip: Clip, seconds: float, length: int) -> np.ndarray | None:
    # `seconds` is measured from the clip's first video frame.
    start = round((seconds + clip.video_offset - clip.audio_offsets[0]) * SAMPLE_RATE)
    if start < 0 or start + length > len(pcm):
        return None
    return pcm[start : start + length]


def audio_span(pcm: np.ndarray, clip: Clip) -> tuple[float, float]:
    # Where the decoded audio exists, measured from the clip's first video frame.
    lo = clip.audio_offsets[0] - clip.video_offset
    return lo, lo + len(pcm) / SAMPLE_RATE


def refine(match: Match, a: Clip, b: Clip, fps: float, pcm_a: np.ndarray, pcm_b: np.ndarray) -> bool:
    """Pick among near-tied video alignments using the audio. Returns True if the audio decided."""
    a_lo, a_hi = audio_span(pcm_a, a)
    b_lo, b_hi = audio_span(pcm_b, b)
    # One window, in a's timeline, that every candidate can be scored on.
    lo, hi = a_lo + 0.05, a_hi - 0.05
    for lag, _ in match.ties:
        shift = lag / fps
        lo = max(lo, max(0, lag) / fps, b_lo + shift + 0.05)
        hi = min(hi, min(a.frames, lag + b.frames) / fps, b_hi + shift - 0.05)
    span = min(WINDOW_SECONDS, hi - lo)
    if span < 0.5:
        return False
    begin = (lo + hi - span) / 2
    length = int(span * SAMPLE_RATE)

    best_lag, best_score = match.lag, MIN_CORRELATION
    for lag, _ in match.ties:
        xa = window(pcm_a, a, begin, length)
        xb = window(pcm_b, b, begin - lag / fps, length)
        if xa is None or xb is None:
            continue
        score = correlation(xa, xb)
        if score > best_score:
            best_lag, best_score = lag, score
    if best_score <= MIN_CORRELATION:
        return False
    if best_lag != match.lag:
        match.dist = dict(match.ties)[best_lag]
        match.lag = best_lag
        match.overlap = min(a.frames, best_lag + b.frames) - max(0, best_lag)
    match.audio = True
    return True
