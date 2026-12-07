from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from clipstitch.media import rate_str
from clipstitch.timeline import Group, Segment

DEFAULT_QUALITY = {"h264": 19, "hevc": 22, "av1": 30}
SOFTWARE_ENCODERS = {"h264": "libx264", "hevc": "libx265", "av1": "libsvtav1"}
HW_FAMILIES = ["nvenc", "qsv", "amf", "videotoolbox"]
ENCODER_CHOICES = ["auto", "software", *HW_FAMILIES]
AUDIO_FORMAT = "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
MAX_INLINE_GRAPH = 20000


@dataclass
class Encoder:
    family: str
    codec: str
    quality: int

    @property
    def name(self) -> str:
        return SOFTWARE_ENCODERS[self.codec] if self.family == "software" else f"{self.codec}_{self.family}"

    @property
    def pix_fmt(self) -> str:
        return "nv12" if self.family == "qsv" else "yuv420p"

    def args(self) -> list[str]:
        q = str(self.quality)
        if self.family == "nvenc":
            extra = ["-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", q, "-b:v", "0"]
        elif self.family == "qsv":
            extra = ["-preset", "medium", "-global_quality", q]
        elif self.family == "amf":
            extra = ["-rc", "cqp", "-qp_i", q, "-qp_p", q]
        elif self.family == "videotoolbox":
            extra = ["-q:v", str(max(1, min(100, 100 - 2 * self.quality)))]
        elif self.codec == "av1":
            extra = ["-preset", "8", "-crf", q]
        else:
            extra = ["-preset", "medium", "-crf", q]
        if self.codec == "hevc":
            extra += ["-tag:v", "hvc1"]
        return ["-c:v", self.name, *extra]

    def works(self) -> bool:
        cmd = [
            "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "color=c=black:s=256x256:r=30:d=0.2",
            "-pix_fmt", self.pix_fmt, *self.args(), "-f", "null", "-",
        ]
        return subprocess.run(cmd, capture_output=True).returncode == 0


def pick_encoder(choice: str, codec: str, quality: int | None) -> Encoder | None:
    quality = DEFAULT_QUALITY[codec] if quality is None else quality
    if choice == "auto":
        families = [f for f in HW_FAMILIES if f != "videotoolbox" or sys.platform == "darwin"] + ["software"]
    else:
        families = [choice]
    for family in families:
        encoder = Encoder(family, codec, quality)
        if encoder.works():
            return encoder
    return None


def target_size(segments: list[Segment]) -> tuple[int, int]:
    weights: Counter = Counter()
    for segment in segments:
        weights[(segment.clip.width, segment.clip.height)] += segment.frames
    width, height = max(weights, key=lambda size: (weights[size], size[0] * size[1]))
    return width - width % 2, height - height % 2


def filter_graph(segments: list[Segment], rate: Fraction, tracks: int, pix_fmt: str) -> str:
    fps = float(rate)
    width, height = target_size(segments)
    filters, labels = [], []
    for i, segment in enumerate(segments):
        clip = segment.clip
        filters.append(
            f"[{i}:v:{clip.vindex}]fps={rate_str(rate)},trim=start_frame={segment.start}:end_frame={segment.end},"
            f"setpts=PTS-STARTPTS,scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format={pix_fmt}[v{i}]"
        )
        labels.append(f"[v{i}]")
        # Audio is cut on the same timestamps as the video frames, then padded at the head if it starts late.
        t0 = clip.video_offset + segment.start / fps
        duration = segment.frames / fps
        for t in range(tracks):
            label = f"[a{i}_{t}]"
            if t < len(clip.audio_offsets):
                filters.append(
                    f"[{i}:a:{t}]atrim=start={t0:.6f}:end={t0 + duration:.6f},asetpts=PTS-{t0:.6f}/TB,"
                    f"aresample=48000:async=1:first_pts=0,{AUDIO_FORMAT}{label}"
                )
            else:
                filters.append(f"anullsrc=r=48000:cl=stereo:d={duration:.6f},{AUDIO_FORMAT}{label}")
            labels.append(label)
    outputs = "[v]" + "".join(f"[a{t}]" for t in range(tracks))
    filters.append(f"{''.join(labels)}concat=n={len(segments)}:v=1:a={tracks}{outputs}")
    return ";".join(filters)


def encode_group(
    group: Group,
    rate: Fraction,
    target: Path,
    encoder: Encoder,
    audio: bool,
    audio_bitrate: str,
    on_progress: Callable[[float], None],
) -> None:
    segments = group.segments
    tracks = max(len(s.clip.audio_offsets) for s in segments) if audio else 0
    graph = filter_graph(segments, rate, tracks, encoder.pix_fmt)
    partial = target.with_name(f"{target.stem}.partial{target.suffix}")

    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-progress", "pipe:1", "-nostats"]
    for segment in segments:
        cmd += ["-i", str(segment.clip.path)]

    graph_file = None
    if len(graph) > MAX_INLINE_GRAPH:
        graph_file = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
        graph_file.write(graph)
        graph_file.close()
        cmd += ["-/filter_complex", graph_file.name]
    else:
        cmd += ["-filter_complex", graph]

    cmd += ["-map", "[v]"]
    for t in range(tracks):
        cmd += ["-map", f"[a{t}]"]
    cmd += encoder.args()
    if tracks:
        cmd += ["-c:a", "aac", "-b:a", audio_bitrate]
    cmd += ["-movflags", "+faststart", str(partial)]

    try:
        run_ffmpeg(cmd, on_progress)
        os.replace(partial, target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    finally:
        if graph_file is not None:
            Path(graph_file.name).unlink(missing_ok=True)

    mtime = segments[-1].clip.mtime_ns
    os.utime(target, ns=(mtime, mtime))


def run_ffmpeg(cmd: list[str], on_progress: Callable[[float], None]) -> None:
    with tempfile.TemporaryFile() as errors:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errors, text=True)
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and value.isdigit():
                    on_progress(int(value) / 1e6)
            proc.wait()
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        if proc.returncode != 0:
            errors.seek(0)
            message = errors.read().decode(errors="replace").strip()
            raise RuntimeError(message or f"ffmpeg exited with code {proc.returncode}")
