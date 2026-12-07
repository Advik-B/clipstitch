from __future__ import annotations

import argparse
import os
import shutil
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from fractions import Fraction
from pathlib import Path
from typing import TypeVar

from rich.console import Console
from rich.markup import escape
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)
from rich.table import Table

from clipstitch import __version__
from clipstitch.audio import load_pcm, refine
from clipstitch.encode import (
    DEFAULT_QUALITY,
    ENCODER_CHOICES,
    encode_group,
    pick_encoder,
)
from clipstitch.fingerprint import attach, fingerprint
from clipstitch.matching import Match, candidate_pairs, score_pair
from clipstitch.media import Clip, collect, display_names, parse_rate, probe, snap_rate
from clipstitch.timeline import Group, assemble

console = Console(highlight=False)
T = TypeVar("T")
R = TypeVar("R")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="clipstitch",
        description="Scan folders for clips whose footage overlaps in time and merge them into longer clips.",
    )
    parser.add_argument("inputs", nargs="*", default=["."], help="folders to scan and/or individual clips (default: .)")
    parser.add_argument("-o", "--output-dir", type=Path, help="where merged clips go (default: <folder>/stitched)")
    parser.add_argument("-r", "--recursive", action="store_true", help="scan subfolders too")
    parser.add_argument("--min-overlap", type=float, default=1.0, help="minimum overlap in seconds (default: 1.0)")
    parser.add_argument(
        "--max-dist", type=float, default=6.0, help="max mean hash distance in bits out of 64 (default: 6.0)"
    )
    parser.add_argument(
        "--ambiguity", type=float, default=0.6,
        help="best alignment must be below this fraction of the best unrelated one (default: 0.6)",
    )
    parser.add_argument(
        "--fps", help="frame rate for matching and output, e.g. 60 or 60000/1001 (default: highest among clips)"
    )
    parser.add_argument("--codec", choices=sorted(DEFAULT_QUALITY), default="h264", help="output video codec (default: h264)")
    parser.add_argument(
        "--encoder", choices=ENCODER_CHOICES, default="auto", help="encoder family (default: auto, hardware first)"
    )
    parser.add_argument("--quality", type=int, help="CRF/CQ value, lower is better (default depends on codec)")
    parser.add_argument("--audio-bitrate", default="192k", help="AAC bitrate per track (default: 192k)")
    parser.add_argument("--no-audio", action="store_true", help="write video only")
    parser.add_argument("-j", "--jobs", type=int, help="parallel decodes while fingerprinting")
    parser.add_argument("--exhaustive", action="store_true", help="compare every pair of clips instead of prefiltering")
    parser.add_argument("--no-cache", action="store_true", help="do not read or write the fingerprint cache")
    parser.add_argument("--overwrite", action="store_true", help="replace merged clips that already exist")
    parser.add_argument(
        "--archive", action="store_true", help="move clips that were merged or are duplicates into <output>/originals"
    )
    parser.add_argument("-n", "--dry-run", action="store_true", help="only show what would be merged")
    parser.add_argument("-v", "--verbose", action="store_true", help="show rejected pairs and untouched clips")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def fail(message: str, code: int = 1) -> None:
    console.print(f"[red]{escape(message)}[/]")
    sys.exit(code)


def clock(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours >= 1:
        return f"{int(hours)}:{int(minutes):02d}:{secs:04.1f}"
    return f"{int(minutes)}:{secs:04.1f}"


def counting_progress() -> Progress:
    return Progress(
        SpinnerColumn(), TextColumn("{task.description}"), BarColumn(), MofNCompleteColumn(), TimeElapsedColumn(),
        console=console,
    )


def timed_progress() -> Progress:
    return Progress(
        SpinnerColumn(), TextColumn("{task.description}"), BarColumn(), TaskProgressColumn(), TimeRemainingColumn(),
        console=console,
    )


def run_parallel(
    label: str, items: list[T], func: Callable[[T], R], workers: int
) -> tuple[list[tuple[T, R]], list[tuple[T, Exception]]]:
    results: dict[int, R] = {}
    failures: list[tuple[T, Exception]] = []
    with counting_progress() as progress:
        task = progress.add_task(label, total=len(items))
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {pool.submit(func, item): i for i, item in enumerate(items)}
            for future in as_completed(futures):
                i = futures[future]
                try:
                    results[i] = future.result()
                except Exception as exc:
                    failures.append((items[i], exc))
                progress.advance(task)
    return [(items[i], results[i]) for i in sorted(results)], failures


def show_matches(clips: list[Clip], matches: list[Match], fps: float) -> None:
    table = Table(title="Overlaps", title_justify="left")
    table.add_column("Earlier")
    table.add_column("Later")
    table.add_column("Relation")
    table.add_column("Later starts at", justify="right")
    table.add_column("Overlap", justify="right")
    table.add_column("Distance", justify="right")
    table.add_column("Aligned by")
    for match in sorted(matches, key=lambda m: (clips[m.a].mtime_ns, m.lag)):
        first, second, offset = (match.a, match.b, match.lag) if match.lag >= 0 else (match.b, match.a, -match.lag)
        contained = offset + clips[second].frames <= clips[first].frames
        table.add_row(
            escape(clips[first].name),
            escape(clips[second].name),
            "contains" if contained else "continues",
            clock(offset / fps),
            f"{match.overlap / fps:.1f}s",
            f"{match.dist:.2f}",
            "video + audio" if match.audio else "video",
        )
    console.print(table)


def show_plan(groups: list[Group], targets: dict[int, Path], fps: float) -> None:
    table = Table(title="Plan", title_justify="left", show_lines=True)
    table.add_column("Output")
    table.add_column("Sources (used range)")
    table.add_column("Length", justify="right")
    table.add_column("Dropped as redundant")
    for n, group in enumerate(groups):
        sources = "\n".join(
            f"{escape(s.clip.name)}  {clock(s.start / fps)} - {clock(s.end / fps)}" for s in group.segments
        )
        output = escape(targets[n].name) if n in targets else "[dim]nothing to merge[/]"
        redundant = "\n".join(escape(c.name) for c in group.redundant) or "-"
        table.add_row(output, sources, clock(group.frames / fps), redundant)
    console.print(table)


def unique_target(directory: Path, stem: str, taken: set[Path]) -> Path:
    candidate = directory / f"{stem}_stitched.mp4"
    counter = 2
    while candidate in taken:
        candidate = directory / f"{stem}_stitched_{counter}.mp4"
        counter += 1
    taken.add(candidate)
    return candidate


def archive(clips: list[Clip], folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for clip in clips:
        if not clip.path.exists():
            continue
        destination = folder / clip.path.name
        counter = 2
        while destination.exists():
            destination = folder / f"{clip.path.stem}_{counter}{clip.path.suffix}"
            counter += 1
        shutil.move(str(clip.path), str(destination))


def main(argv: list[str] | None = None) -> None:
    try:
        run(parse_args(argv))
    except KeyboardInterrupt:
        console.print("[yellow]Interrupted[/]")
        sys.exit(130)


def run(args: argparse.Namespace) -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            fail(f"{tool} was not found on PATH")

    inputs = [Path(p).expanduser() for p in args.inputs]
    for path in inputs:
        if not path.exists():
            fail(f"{path} does not exist")
    folders = [p for p in inputs if p.is_dir()]
    output_dir = args.output_dir or ((folders[0] if len(folders) == 1 else Path.cwd()) / "stitched")

    paths = collect(inputs, args.recursive, excluded=[output_dir])
    if len(paths) < 2:
        console.print(f"Found {len(paths)} clip(s), nothing to merge.")
        return
    names = display_names(paths)
    console.print(f"Found [bold]{len(paths)}[/] clips")

    probed, failures = run_parallel("Probing", paths, lambda p: probe(p, names[p]), workers=8)
    for path, exc in failures:
        console.print(f"[yellow]Skipping {escape(names[path])}: {escape(str(exc))}[/]")
    clips = [clip for _, clip in probed]

    if args.fps:
        user_rate = parse_rate(args.fps)
        if user_rate is None:
            fail(f"Invalid --fps value: {args.fps}")
        rate = snap_rate(user_rate)
    else:
        rate = max((c.rate for c in clips), default=Fraction(30))
    fps = float(rate)
    min_frames = max(2, round(args.min_overlap * fps))
    guard = max(1, int(fps / 2))

    jobs = args.jobs or max(1, min(4, (os.cpu_count() or 2) // 2))
    hashed, failures = run_parallel(
        f"Fingerprinting at {fps:g} fps", clips, lambda c: fingerprint(c, rate, not args.no_cache), workers=jobs
    )
    for clip, exc in failures:
        console.print(f"[yellow]Skipping {escape(clip.name)}: {escape(str(exc))}[/]")
    for clip, (packed, std) in hashed:
        attach(clip, packed, std)
    clips = [clip for clip, _ in hashed if clip.frames >= min_frames]
    for index, clip in enumerate(clips):
        clip.index = index

    pairs = candidate_pairs(clips, args.exhaustive)
    matches: list[Match] = []
    rejected: list[tuple[int, int, str]] = []
    with counting_progress() as progress:
        task = progress.add_task("Matching", total=len(pairs))
        for i, j in pairs:
            match, reason = score_pair(clips[i], clips[j], min_frames, guard, args.max_dist, args.ambiguity)
            if match:
                matches.append(match)
            else:
                rejected.append((i, j, reason))
            progress.advance(task)

    tied = [m for m in matches if len(m.ties) > 1 and clips[m.a].audio_offsets and clips[m.b].audio_offsets]
    if tied:
        pcm: dict[int, object] = {}
        with counting_progress() as progress:
            task = progress.add_task("Refining with audio", total=len(tied))
            for match in tied:
                for i in (match.a, match.b):
                    if i not in pcm:
                        pcm[i] = load_pcm(clips[i])
                if pcm[match.a] is not None and pcm[match.b] is not None:
                    refine(match, clips[match.a], clips[match.b], fps, pcm[match.a], pcm[match.b])
                progress.advance(task)

    if args.verbose and rejected:
        for i, j, reason in rejected:
            console.print(f"[dim]{escape(clips[i].name)} / {escape(clips[j].name)}: {reason}[/]")
    if not matches:
        console.print("No overlapping clips found, nothing to do.")
        return
    show_matches(clips, matches, fps)

    groups, warnings = assemble(clips, matches)
    for warning in warnings:
        console.print(f"[yellow]Warning: {escape(warning)}[/]")

    taken: set[Path] = set()
    targets = {
        n: unique_target(output_dir, group.segments[0].clip.path.stem, taken)
        for n, group in enumerate(groups)
        if len(group.segments) > 1
    }
    show_plan(groups, targets, fps)

    grouped = {c.index for g in groups for c in g.sources}
    untouched = [c for c in clips if c.index not in grouped]
    if untouched:
        console.print(f"{len(untouched)} clip(s) have no overlap and are left as they are")
        if args.verbose:
            for clip in untouched:
                console.print(f"[dim]  {escape(clip.name)}[/]")

    if args.dry_run:
        return

    encoder = None
    if targets:
        encoder = pick_encoder(args.encoder, args.codec, args.quality)
        if encoder is None:
            fail(f"No working {args.codec} encoder for --encoder {args.encoder}")
        console.print(f"Encoding with [bold]{encoder.name}[/] at quality {encoder.quality}")
        output_dir.mkdir(parents=True, exist_ok=True)

    originals = output_dir / "originals"
    merged = errors = 0
    for n, group in enumerate(groups):
        target = targets.get(n)
        if target is None:
            if args.archive and group.redundant:
                archive(group.redundant, originals)
            continue
        if target.exists() and not args.overwrite:
            console.print(f"[yellow]{escape(target.name)} already exists, skipping (use --overwrite)[/]")
            continue
        total = group.frames / fps
        with timed_progress() as progress:
            task = progress.add_task(escape(target.name), total=total)
            try:
                encode_group(
                    group, rate, target, encoder, not args.no_audio, args.audio_bitrate,
                    lambda seconds, task=task, total=total: progress.update(task, completed=min(total, seconds)),
                )
                progress.update(task, completed=total)
            except RuntimeError as exc:
                errors += 1
                console.print(f"[red]Failed to write {escape(target.name)}:[/]\n{escape(str(exc))}")
                continue
        merged += 1
        if args.archive:
            archive(group.sources, originals)

    used = sum(len(groups[n].sources) for n in targets)
    console.print(f"Wrote [bold]{merged}[/] merged clip(s) from {used} source clips into {escape(str(output_dir))}")
    if args.archive:
        console.print(f"Moved merged and duplicate sources into {escape(str(originals))}")
    if errors:
        sys.exit(1)
