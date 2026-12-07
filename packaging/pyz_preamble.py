# shiv runs this inside clipstitch.pyz before clipstitch starts, with `site_packages` set to the unpacked
# site-packages. numpy ships there as one zip per platform (see build_pyz.py): unpack the one for this
# machine next to site-packages, once, and put it first on sys.path.
import importlib.util
import json
import os
import platform
import shutil
import sys
import sysconfig
import zipfile


def platform_key():
    if sys.platform == "win32":
        # get_platform() follows the interpreter, which matters for x64 Python emulated on ARM
        return {"win-amd64": "windows-x64", "win-arm64": "windows-arm64"}.get(sysconfig.get_platform())
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    if arch is None:
        return None
    if sys.platform == "darwin":
        return f"macos-{arch}"
    if sys.platform.startswith("linux") and platform.libc_ver()[0] == "glibc":
        return f"linux-{arch}"
    return None


def unpack(archive, target):
    if target.exists():
        return
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(tmp)
    try:
        os.rename(tmp, target)
    except OSError:
        # another run got there first
        shutil.rmtree(tmp, ignore_errors=True)
        if not target.exists():
            raise


bundle = site_packages / "_clipstitch_numpy"  # noqa: F821, set by shiv
index = json.loads((bundle / "index.json").read_text())
python = f"{sys.version_info.major}.{sys.version_info.minor}"
key = platform_key()

if python in index["pythons"] and key in index["platforms"] and not sysconfig.get_config_var("Py_GIL_DISABLED"):
    target = site_packages.parent / f"numpy-{key}"  # noqa: F821
    unpack(bundle / f"{key}.zip", target)
    sys.path.insert(0, str(target))
elif importlib.util.find_spec("numpy") is None:
    sys.exit(
        f"clipstitch.pyz has numpy for Python {', '.join(index['pythons'])} on {', '.join(index['platforms'])}, "
        f"but this is Python {python} on {platform.system()} {platform.machine()}. "
        "Use a supported Python, or install numpy for this one."
    )
