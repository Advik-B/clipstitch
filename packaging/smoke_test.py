"""End-to-end check for a built clipstitch.

    python packaging/smoke_test.py dist/clipstitch.exe
    python packaging/smoke_test.py python dist/clipstitch.pyz

Makes two overlapping clips with ffmpeg, runs the given command on them and checks that one merged clip covering
both comes out. Needs ffmpeg and ffprobe on PATH.
"""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCE_SECONDS = 12


def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *args], check=True)


def duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return float(json.loads(out)["format"]["duration"])


def main() -> None:
    command = sys.argv[1:]
    if not command:
        sys.exit("usage: smoke_test.py <command...>")
    # CreateProcess won't take a relative path with forward slashes, so resolve it up front
    command[0] = shutil.which(command[0]) or command[0]

    version = subprocess.run([*command, "--version"], check=True, capture_output=True, text=True).stdout
    print(version.strip())
    if not version.startswith("clipstitch "):
        sys.exit(f"unexpected --version output: {version!r}")

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        clips = work / "clips"
        clips.mkdir()
        source = work / "source.mp4"
        # mpeg4 + aac are built into every ffmpeg, so this doesn't depend on how ffmpeg was compiled
        ffmpeg(
            "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=30:duration={SOURCE_SECONDS}",
            "-f", "lavfi", "-i", f"sine=frequency=440:beep_factor=4:duration={SOURCE_SECONDS}",
            "-c:v", "mpeg4", "-q:v", "3", "-c:a", "aac", str(source),
        )
        ffmpeg("-i", str(source), "-t", "7", "-c:v", "mpeg4", "-q:v", "3", "-c:a", "aac", str(clips / "a.mp4"))
        ffmpeg("-i", str(source), "-ss", "4", "-c:v", "mpeg4", "-q:v", "3", "-c:a", "aac", str(clips / "b.mp4"))

        subprocess.run([*command, "--no-cache", "--encoder", "software", str(clips)], check=True)

        merged = clips / "stitched" / "a_stitched.mp4"
        if not merged.exists():
            sys.exit(f"{merged} was not written")
        length = duration(merged)
        print(f"merged clip is {length:.2f}s")
        if abs(length - SOURCE_SECONDS) > 0.5:
            sys.exit(f"expected about {SOURCE_SECONDS}s, got {length:.2f}s")


if __name__ == "__main__":
    main()
