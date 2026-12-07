# clipstitch

Scans a folder for video clips whose footage overlaps in time, for example NVIDIA ShadowPlay or OBS replay-buffer saves, and merges each overlapping run into one longer clip. Clips that are fully inside another clip, or are exact duplicates, are dropped. Clips with no overlap are left alone.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/how-it-works-noir.gif">
  <img alt="Two overlapping Fortnite replay saves are fingerprinted, scored at every offset, lined up at +14.0 s, cut halfway through the 12.4 s overlap and joined into one 34 s clip" src="docs/how-it-works-blanc.gif">
</picture>

This is a real run on two ShadowPlay saves, recorded 8 seconds apart. The barcodes are the actual frame fingerprints and the curve is the actual match score. Player names in the footage are blurred.

## Download

Every build needs `ffmpeg` and `ffprobe` on `PATH`.

| Platform | x64 | ARM64 |
| --- | --- | --- |
| Windows 10+ | [clipstitch-windows-x64.exe][win-x64] | [clipstitch-windows-arm64.exe][win-arm64] |
| Linux (glibc 2.35+) | [clipstitch-linux-x64][linux-x64] | [clipstitch-linux-arm64][linux-arm64] |
| macOS 14+ | [clipstitch-macos-x64][macos-x64] | [clipstitch-macos-arm64][macos-arm64] |
| Any platform (Python 3.12+) | [clipstitch.pyz][pyz] | [clipstitch.pyz][pyz] |

[win-x64]: https://github.com/Advik-B/clipstitch/releases/latest/download/clipstitch-windows-x64.exe
[win-arm64]: https://github.com/Advik-B/clipstitch/releases/latest/download/clipstitch-windows-arm64.exe
[linux-x64]: https://github.com/Advik-B/clipstitch/releases/latest/download/clipstitch-linux-x64
[linux-arm64]: https://github.com/Advik-B/clipstitch/releases/latest/download/clipstitch-linux-arm64
[macos-x64]: https://github.com/Advik-B/clipstitch/releases/latest/download/clipstitch-macos-x64
[macos-arm64]: https://github.com/Advik-B/clipstitch/releases/latest/download/clipstitch-macos-arm64
[pyz]: https://github.com/Advik-B/clipstitch/releases/latest/download/clipstitch.pyz

The binaries are single files with Python and numpy inside. On Linux and macOS, run `chmod +x` on the file first. The macOS builds are not signed, so remove the quarantine flag before the first run: `xattr -d com.apple.quarantine clipstitch-macos-arm64`.

`clipstitch.pyz` is one file for every OS above. Run it with `python clipstitch.pyz "D:\Videos\Fortnite"`. It contains numpy for each platform, so it's large. On first run it unpacks to `~/.shiv`, or to `SHIV_ROOT` if that is set.

Each [release](https://github.com/Advik-B/clipstitch/releases) also lists a `SHA256SUMS` file.

## Running from source

You need [uv](https://docs.astral.sh/uv/) and `ffmpeg`/`ffprobe` on `PATH`. From the project folder:

```
uv run clipstitch "D:\Videos\Fortnite"
```

Or install it once as a tool and run it from anywhere:

```
uv tool install .
clipstitch "D:\Videos\Fortnite"
```

To build the release files yourself, run `uv sync --group build`, then `uv run pyinstaller packaging/clipstitch.spec` for a binary or `uv run python packaging/build_pyz.py` for the zipapp. Both write to `dist/`. Pushing a tag builds everything on GitHub Actions and publishes a release.

## Usage

Merged clips go to `<folder>/stitched/` and are named after the first clip of each run. Each merged file gets the modification time of its last source clip, so it sorts correctly next to the originals.

Useful options:

| Option | Effect |
| --- | --- |
| `-n`, `--dry-run` | Show the overlaps and the merge plan, write nothing |
| `-r`, `--recursive` | Scan subfolders too |
| `--archive` | After a successful merge, move the used and duplicate source clips into `stitched/originals/` |
| `--codec h264\|hevc\|av1` | Output codec (default `h264`) |
| `--encoder auto\|nvenc\|qsv\|amf\|videotoolbox\|software` | `auto` tests hardware encoders first and falls back to software |
| `--quality N` | CQ/CRF value, lower is better (defaults: h264 19, hevc 22, av1 30) |
| `--min-overlap S` | Minimum overlap in seconds to accept a match (default 1.0) |
| `--exhaustive` | Compare every pair of clips, skipping the fast prefilter |
| `-v`, `--verbose` | List rejected pairs and untouched clips |

Run `clipstitch --help` for the full list.

## How it works

1. **Probe** each clip with ffprobe (frame rate, size, rotation, stream start times, audio track count).
2. **Fingerprint** every frame as a 64-bit difference hash at one common frame rate (the highest among the clips). Decoding uses `-hwaccel auto` and runs in parallel. Results are cached in `~/.cache/clipstitch` (`%LOCALAPPDATA%\clipstitch` on Windows), so later runs on the same files skip decoding. Flat frames such as black screens and fades are marked and ignored, because they match anything.
3. **Prefilter** pairs: only clips that share at least two identical frame hashes are compared in detail.
4. **Match** each candidate pair at every possible offset at once, by cross-correlating the 64 hash bit planes with FFTs. A match is accepted when the mean distance is low (`--max-dist`) and clearly better than any unrelated offset (`--ambiguity`).
5. **Refine with audio** when video cannot separate neighbouring offsets, for example a 30 fps clip matched against 60 fps footage. The audio of both clips is cross-correlated to pick the right frame.
6. **Build a timeline**: matched clips are placed on a shared frame timeline, strongest matches first. The tool then picks the fewest clips that cover the whole run, preferring longer and higher-resolution clips.
7. **Encode**: each clip is cut on exact frame numbers, in the middle of each overlap, so neither clip contributes its first or last frames. Audio is cut on the same timestamps. All audio tracks are kept, and a clip that lacks a track gets silence for it. Output is written to a `.partial` file and renamed when it is complete.

## Notes

- All clips are matched and encoded at the highest frame rate found. Use `--fps 60` to force one.
- Clips of a different resolution are scaled and letterboxed to the resolution used for most of the merged runtime.
- Output is 8-bit 4:2:0, so HDR or 10-bit sources are converted.

## License

[WTFPL](LICENSE). Do what you want with it.
