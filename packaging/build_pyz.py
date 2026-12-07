"""Build dist/clipstitch.pyz, a shiv zipapp that runs on any OS with Python 3.12+.

    uv run python packaging/build_pyz.py

numpy has compiled parts, so the zipapp carries a numpy build for every platform in PLATFORMS, one zip each under
site-packages/_clipstitch_numpy/. Wheels come from the URLs and hashes pinned in uv.lock, for the newest numpy
there. Each platform's wheels for all Python versions are merged into one tree: the pure-Python files and the
BLAS library are identical between them, and the compiled modules have the Python version in their file names.
pyz_preamble.py picks the right tree at startup.
"""

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build" / "pyz"
SITE = BUILD / "site-packages"
WHEELS = BUILD / "wheels"
OUTPUT = ROOT / "dist" / "clipstitch.pyz"

# key -> regex on the wheel's platform tag. macOS 14 wheels use Accelerate instead of bundling OpenBLAS.
PLATFORMS = {
    "windows-x64": r"win_amd64",
    "windows-arm64": r"win_arm64",
    "linux-x64": r"manylinux.*x86_64",
    "linux-arm64": r"manylinux.*aarch64",
    "macos-x64": r"macosx_14_0_x86_64",
    "macos-arm64": r"macosx_14_0_arm64",
}

# files for building against or testing numpy, plus the lazy-loaded subpackages clipstitch never touches
# (keep the latter in step with the excludes in clipstitch.spec)
SKIP = re.compile(
    r"/tests/|\.pyi$|\.lib$|\.a$|/include/|^numpy/(f2py|_pyinstaller|random|polynomial|typing)/"
)
# differ between the per-Python wheels but nothing reads them at runtime
FIRST_WINS = re.compile(r"numpy/__config__\.py$|[^/]+\.dist-info/")


def run(*cmd: str) -> str:
    return subprocess.run(cmd, check=True, cwd=ROOT, capture_output=True, text=True).stdout


def locked_numpy() -> dict:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    numpys = [p for p in lock["package"] if p["name"] == "numpy"]
    return max(numpys, key=lambda p: tuple(int(x) for x in p["version"].split(".")))


def pick_wheels(numpy: dict) -> tuple[list[str], dict[str, list[dict]]]:
    by_platform: dict[str, dict[str, dict]] = {key: {} for key in PLATFORMS}
    for wheel in numpy["wheels"]:
        name = wheel["url"].rsplit("/", 1)[1]
        _, _, python, abi, plat = name[: -len(".whl")].split("-")
        # skip free-threaded (cp314t) builds
        if python != abi:
            continue
        for key, pattern in PLATFORMS.items():
            if re.search(pattern, plat):
                by_platform[key][python] = wheel

    pythons = sorted(set.intersection(*(set(w) for w in by_platform.values())), key=lambda t: int(t[3:]))
    if not pythons:
        sys.exit("no Python version has numpy wheels for every platform")
    for key, wheels in by_platform.items():
        missing = set(wheels) - set(pythons)
        if missing:
            print(f"  {key}: ignoring wheels for {', '.join(sorted(missing))}, not available everywhere")
    return pythons, {key: [wheels[py] for py in pythons] for key, wheels in by_platform.items()}


def download(wheel: dict) -> Path:
    target = WHEELS / wheel["url"].rsplit("/", 1)[1]
    algo, expected = wheel["hash"].split(":", 1)
    if not target.exists() or hashlib.new(algo, target.read_bytes()).hexdigest() != expected:
        print(f"  downloading {target.name}")
        with urllib.request.urlopen(wheel["url"]) as response:
            data = response.read()
        if hashlib.new(algo, data).hexdigest() != expected:
            sys.exit(f"hash mismatch for {target.name}")
        target.write_bytes(data)
    return target


def merge(key: str, wheels: list[Path], out: Path) -> None:
    files: dict[str, bytes] = {}
    for wheel in wheels:
        with zipfile.ZipFile(wheel) as zf:
            for info in zf.infolist():
                if info.is_dir() or SKIP.search(info.filename):
                    continue
                data = zf.read(info)
                seen = files.get(info.filename)
                if seen is None:
                    files[info.filename] = data
                elif seen != data and not FIRST_WINS.search(info.filename):
                    sys.exit(f"{key}: {info.filename} differs between {wheels[0].name} and {wheel.name}")

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, files[name], compresslevel=9)


def main() -> None:
    shutil.rmtree(SITE, ignore_errors=True)
    SITE.mkdir(parents=True)
    WHEELS.mkdir(parents=True, exist_ok=True)

    print("installing clipstitch and its pure-Python dependencies")
    requirements = run("uv", "export", "--frozen", "--no-dev", "--no-hashes", "--no-emit-project")
    requirements = "\n".join(line for line in requirements.splitlines() if not line.startswith("numpy"))
    (BUILD / "requirements.txt").write_text(requirements)
    run("uv", "pip", "install", "--target", str(SITE), "--no-deps", "-r", str(BUILD / "requirements.txt"))
    run("uv", "pip", "install", "--target", str(SITE), "--no-deps", ".")

    numpy = locked_numpy()
    pythons, wheels = pick_wheels(numpy)
    versions = [f"3.{py[3:]}" for py in pythons]
    print(f"bundling numpy {numpy['version']} for Python {', '.join(versions)}")
    bundle = SITE / "_clipstitch_numpy"
    bundle.mkdir()
    for key, picked in wheels.items():
        merge(key, [download(w) for w in picked], bundle / f"{key}.zip")
        print(f"  {key}: {(bundle / f'{key}.zip').stat().st_size / 1e6:.1f} MB")
    index = {"numpy": numpy["version"], "pythons": versions, "platforms": sorted(PLATFORMS)}
    (bundle / "index.json").write_text(json.dumps(index, indent=2))

    print("building the zipapp")
    OUTPUT.parent.mkdir(exist_ok=True)
    run(
        sys.executable, "-m", "shiv",
        "--site-packages", str(SITE),
        "--entry-point", "clipstitch.cli:main",
        "--preamble", str(ROOT / "packaging" / "pyz_preamble.py"),
        "--python", "/usr/bin/env python3",
        "--reproducible", "--compressed",
        "--output-file", str(OUTPUT),
    )
    print(f"wrote {OUTPUT.relative_to(ROOT)} ({OUTPUT.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
