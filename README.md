# clipstitch

Scans a folder for video clips whose footage overlaps in time, for example NVIDIA ShadowPlay or OBS replay-buffer saves, and merges each overlapping run into one longer clip. Clips that are fully inside another clip, or are exact duplicates, are dropped. Clips with no overlap are left alone.

## Requirements

- [uv](https://docs.astral.sh/uv/)
- `ffmpeg` and `ffprobe` on `PATH`

## Usage

Run from the project folder:

```
uv run clipstitch "D:\Videos\Fortnite"
```

Or install it once as a tool and run it from anywhere:

```
uv tool install .
clipstitch "D:\Videos\Fortnite"
```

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
