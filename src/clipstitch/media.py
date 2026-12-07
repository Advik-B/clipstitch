from __future__ import annotations

import json
import math
import os
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import numpy as np

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".m4v", ".webm", ".avi", ".ts", ".m2ts", ".flv", ".wmv"}
COMMON_RATES = [
    Fraction(24000, 1001), Fraction(24), Fraction(25), Fraction(30000, 1001), Fraction(30),
    Fraction(48), Fraction(50), Fraction(60000, 1001), Fraction(60), Fraction(90),
    Fraction(100), Fraction(120), Fraction(144), Fraction(165), Fraction(240),
]


@dataclass
class Clip:
    path: Path
    name: str
    rate: Fraction
    vindex: int
    width: int
    height: int
    video_offset: float
    audio_offsets: list[float]
    duration: float
    size: int
    mtime_ns: int
    index: int = -1
    frames: int = 0
    packed: np.ndarray | None = None
    mask: np.ndarray | None = None

    @property
    def pixels(self) -> int:
        return self.width * self.height


def last_line(text: str | bytes) -> str:
    if isinstance(text, bytes):
        text = text.decode(errors="replace")
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return lines[-1] if lines else ""


def to_float(value, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def parse_rate(text) -> Fraction | None:
    try:
        value = Fraction(str(text))
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return value if 0 < value <= 1000 else None


def snap_rate(rate: Fraction) -> Fraction:
    nearest = min(COMMON_RATES, key=lambda common: abs(rate - common))
    if abs(rate - nearest) / nearest < Fraction(1, 100):
        return nearest
    return rate.limit_denominator(1001)


def rate_str(rate: Fraction) -> str:
    return f"{rate.numerator}/{rate.denominator}"


def rotation(stream: dict) -> int:
    for item in stream.get("side_data_list", []):
        if "rotation" in item:
            return int(round(to_float(item["rotation"])))
    return int(round(to_float(stream.get("tags", {}).get("rotate"))))


def probe(path: Path, name: str) -> Clip:
    cmd = ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(last_line(result.stderr) or "ffprobe failed")
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams", [])
    fmt = data.get("format", {})

    videos = [s for s in streams if s.get("codec_type") == "video"]
    vindex = next((i for i, s in enumerate(videos) if not s.get("disposition", {}).get("attached_pic")), None)
    if vindex is None:
        raise RuntimeError("no video stream")
    video = videos[vindex]

    rate = parse_rate(video.get("avg_frame_rate")) or parse_rate(video.get("r_frame_rate"))
    if rate is None:
        raise RuntimeError("unknown frame rate")
    width, height = int(video.get("width", 0)), int(video.get("height", 0))
    if width <= 0 or height <= 0:
        raise RuntimeError("unknown frame size")
    if rotation(video) % 180 == 90:
        width, height = height, width

    # ffmpeg shifts every input so that the container start time becomes zero.
    base = to_float(fmt.get("start_time"))

    def offset(stream: dict) -> float:
        return to_float(stream.get("start_time"), base) - base

    stat = path.stat()
    return Clip(
        path=path,
        name=name,
        rate=snap_rate(rate),
        vindex=vindex,
        width=width,
        height=height,
        video_offset=offset(video),
        audio_offsets=[offset(s) for s in streams if s.get("codec_type") == "audio"],
        duration=to_float(fmt.get("duration")) or to_float(video.get("duration")),
        size=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
    )


def is_within(path: Path, folders: list[Path]) -> bool:
    return any(path.is_relative_to(folder) for folder in folders)


def collect(inputs: list[Path], recursive: bool, excluded: list[Path]) -> list[Path]:
    excluded = [folder.resolve() for folder in excluded]
    found: set[Path] = set()
    for path in inputs:
        if path.is_dir():
            items = path.rglob("*") if recursive else path.iterdir()
            for item in items:
                if (
                    item.is_file()
                    and item.suffix.lower() in VIDEO_EXTS
                    and not item.name.startswith(".")
                    and ".partial." not in item.name
                ):
                    resolved = item.resolve()
                    if not is_within(resolved, excluded):
                        found.add(resolved)
        elif path.is_file():
            found.add(path.resolve())
    return sorted(found, key=lambda p: (p.stat().st_mtime_ns, str(p)))


def display_names(paths: list[Path]) -> dict[Path, str]:
    try:
        root = Path(os.path.commonpath([p.parent for p in paths]))
    except ValueError:
        return {p: str(p) for p in paths}
    return {p: str(p.relative_to(root)) for p in paths}
