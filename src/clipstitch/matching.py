from __future__ import annotations

import itertools
from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from clipstitch.media import Clip

PLANE_CHUNK = 16
TIE_RADIUS = 2
TIE_FACTOR = 1.5
TIE_SLACK = 0.5


@dataclass
class Match:
    a: int
    b: int
    lag: int
    dist: float
    overlap: int
    ties: list[tuple[int, float]] = field(default_factory=list)
    audio: bool = False


def fast_len(n: int) -> int:
    best = 1 << max(0, (n - 1).bit_length())
    p5 = 1
    while p5 < best:
        p35 = p5
        while p35 < best:
            p = p35
            while p < n:
                p *= 2
            best = min(best, p)
            p35 *= 3
        p5 *= 5
    return best


def frame_hashes(clip: Clip) -> np.ndarray:
    return np.ascontiguousarray(clip.packed).view(">u8").reshape(-1).astype(np.uint64)


def candidate_pairs(clips: list[Clip], exhaustive: bool, min_shared: int = 2) -> list[tuple[int, int]]:
    """Pairs of clips sharing at least `min_shared` identical frame hashes, cheap prefilter."""
    if exhaustive:
        return list(itertools.combinations(range(len(clips)), 2))
    keys, owners = [], []
    for clip in clips:
        unique = np.unique(frame_hashes(clip)[clip.mask])
        keys.append(unique)
        owners.append(np.full(unique.size, clip.index))
    if not keys:
        return []
    keys_all = np.concatenate(keys)
    owners_all = np.concatenate(owners)
    order = np.argsort(keys_all, kind="stable")
    keys_all, owners_all = keys_all[order], owners_all[order]
    starts = np.flatnonzero(np.r_[True, keys_all[1:] != keys_all[:-1]])
    ends = np.r_[starts[1:], keys_all.size]
    multi = (ends - starts) >= 2
    shared: Counter = Counter()
    for start, end in zip(starts[multi], ends[multi]):
        shared.update(itertools.combinations(owners_all[start:end].tolist(), 2))
    return sorted(pair for pair, count in shared.items() if count >= min_shared)


def features(clip: Clip) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    bits = np.unpackbits(clip.packed, axis=1)
    weight = clip.mask.astype(np.float64)
    planes = bits.T.astype(np.float64) * weight
    popcount = bits.sum(axis=1, dtype=np.float64) * weight
    return weight, popcount, planes


def score_pair(
    a: Clip, b: Clip, min_frames: int, guard: int, max_dist: float, ambiguity: float
) -> tuple[Match | None, str]:
    """Mean Hamming distance between overlapping frames for every possible alignment of b against a.

    Lag k means frame 0 of b lines up with frame k of a; negative k means b starts first.
    Flat frames (black, fades) are masked out on both sides. All lags are scored at once by
    cross-correlating the 64 hash bit planes with FFTs.
    """
    n, m = a.frames, b.frames
    if min(n, m) < min_frames:
        return None, "too short"
    size = fast_len(n + m - 1)
    rfft, irfft = np.fft.rfft, np.fft.irfft

    wa, pa, planes_a = features(a)
    wb, pb, planes_b = features(b)
    fwa, fwb = rfft(wa, size), rfft(wb, size)
    spec = rfft(pa, size) * np.conj(fwb) + fwa * np.conj(rfft(pb, size))
    for start in range(0, 64, PLANE_CHUNK):
        fa = rfft(planes_a[start : start + PLANE_CHUNK], size, axis=1)
        fb = rfft(planes_b[start : start + PLANE_CHUNK], size, axis=1)
        spec -= 2 * (fa * np.conj(fb)).sum(axis=0)

    index = np.r_[size - (m - 1) : size, 0:n]
    lags = np.arange(-(m - 1), n)
    diff = np.maximum(irfft(spec, size)[index], 0.0)
    weight = np.rint(irfft(fwa * np.conj(fwb), size)[index])
    overlap = np.minimum(n, lags + m) - np.maximum(0, lags)

    valid = (overlap >= min_frames) & (weight >= max(2, min_frames // 2)) & (weight >= 0.2 * overlap)
    if not valid.any():
        return None, "no usable overlap"
    dist = np.full(lags.shape, np.inf)
    dist[valid] = diff[valid] / weight[valid]

    best = int(np.argmin(dist))
    if dist[best] > max_dist:
        return None, "too different"
    rivals = dist[valid & (np.abs(lags - lags[best]) > guard)]
    if rivals.size and dist[best] > ambiguity * rivals.min():
        return None, "ambiguous"

    # Neighbouring lags that video alone cannot tell apart, e.g. a 30 fps clip matched at 60 fps.
    limit = TIE_FACTOR * dist[best] + TIE_SLACK
    near = range(max(0, best - TIE_RADIUS), min(len(lags), best + TIE_RADIUS + 1))
    ties = sorted(((int(lags[k]), float(dist[k])) for k in near if dist[k] <= limit), key=lambda t: t[1])
    return Match(a.index, b.index, int(lags[best]), float(dist[best]), int(overlap[best]), ties), "ok"
