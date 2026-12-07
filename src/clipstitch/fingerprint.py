from __future__ import annotations

import hashlib
import os
import subprocess
import threading
from fractions import Fraction
from pathlib import Path

import numpy as np

from clipstitch.media import Clip, last_line, rate_str

HASH_VERSION = 1
FRAME_BYTES = 72
FLAT_STD = 2.0


def cache_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_CACHE_HOME")
    return (Path(base) if base else Path.home() / ".cache") / "clipstitch"


def cache_path(clip: Clip, rate: Fraction) -> Path:
    raw = f"{HASH_VERSION}|{clip.path}|{clip.size}|{clip.mtime_ns}|{rate_str(rate)}|{clip.vindex}"
    return cache_dir() / f"{hashlib.sha1(raw.encode()).hexdigest()}.npz"


def decode_tiny(clip: Clip, rate: Fraction, hwaccel: bool) -> subprocess.CompletedProcess:
    cmd = ["ffmpeg", "-v", "error", "-nostdin"]
    if hwaccel:
        cmd += ["-hwaccel", "auto"]
    cmd += [
        "-i", str(clip.path), "-map", f"0:v:{clip.vindex}",
        "-vf", f"fps={rate_str(rate)},scale=9:8:flags=area,format=gray",
        "-f", "rawvideo", "-",
    ]
    return subprocess.run(cmd, capture_output=True)


def decode(clip: Clip, rate: Fraction) -> bytes:
    expected = clip.duration * float(rate)
    hw = decode_tiny(clip, rate, hwaccel=True)
    if hw.returncode == 0 and len(hw.stdout) // FRAME_BYTES >= 0.9 * expected:
        return hw.stdout
    sw = decode_tiny(clip, rate, hwaccel=False)
    if sw.returncode == 0:
        return sw.stdout
    if hw.returncode == 0:
        return hw.stdout
    raise RuntimeError(last_line(sw.stderr) or "ffmpeg failed to decode")


def fingerprint(clip: Clip, rate: Fraction, use_cache: bool) -> tuple[np.ndarray, np.ndarray]:
    """Return packed 64-bit dHashes (n, 8) and the per-frame brightness spread (n,)."""
    target = cache_path(clip, rate)
    if use_cache and target.exists():
        try:
            with np.load(target) as data:
                return data["packed"], data["std"]
        except (OSError, ValueError, KeyError):
            pass

    raw = decode(clip, rate)
    count = len(raw) // FRAME_BYTES
    frames = np.frombuffer(raw, dtype=np.uint8, count=count * FRAME_BYTES).reshape(count, 8, 9)
    bits = (frames[:, :, 1:] > frames[:, :, :-1]).reshape(count, 64)
    packed = np.packbits(bits, axis=1)
    std = frames.reshape(count, FRAME_BYTES).std(axis=1).astype(np.float32)

    if use_cache:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
            with open(tmp, "wb") as handle:
                np.savez(handle, packed=packed, std=std)
            os.replace(tmp, target)
        except OSError:
            pass
    return packed, std


def attach(clip: Clip, packed: np.ndarray, std: np.ndarray) -> None:
    clip.packed = packed
    clip.mask = std >= FLAT_STD
    clip.frames = len(packed)
