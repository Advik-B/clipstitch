# PyInstaller spec for the single-file clipstitch binary.
# Build from the repo root: uv run pyinstaller packaging/clipstitch.spec
# CLIPSTITCH_BIN_NAME sets the output name (CI uses clipstitch-<os>-<arch>).
import os
import sys

root = os.path.dirname(SPECPATH)

# Everything here is either never imported or imported optionally (zipfile tries bz2/lzma/zstd,
# hashlib falls back to its builtin sha1 without _hashlib, which drags in libcrypto).
# pygments/markdown_it only back rich.syntax, rich.markdown and rich.traceback, which we never use.
# The numpy subpackages are lazy-loaded and nothing on our code paths reaches them. Careful adding to that list:
# numpy.ma looks unused but np.unique pulls it in.
excludes = [
    "tkinter", "_tkinter", "unittest", "doctest", "pydoc", "pydoc_data", "lib2to3",
    "sqlite3", "_sqlite3", "xmlrpc", "multiprocessing", "unicodedata",
    "ssl", "_ssl", "_hashlib", "bz2", "_bz2", "lzma", "_lzma", "compression.zstd", "_zstd",
    "email", "http", "urllib", "html", "tarfile", "ipaddress", "configparser", "difflib", "statistics",
    "_pydecimal", "_pydatetime",
    "pygments", "markdown_it", "mdurl",
    "numpy.random", "numpy.polynomial", "numpy.typing", "numpy.doc", "numpy.f2py", "numpy.testing",
    "numpy.distutils",
    "setuptools", "pip", "pkg_resources",
]

a = Analysis(
    [os.path.join(root, "src", "clipstitch", "__main__.py")],
    pathex=[os.path.join(root, "src")],
    excludes=excludes,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=os.environ.get("CLIPSTITCH_BIN_NAME", "clipstitch"),
    console=True,
    # upx breaks numpy's bundled libs and macOS signatures, and trips antivirus on Windows
    upx=False,
    strip=sys.platform != "win32",
)
