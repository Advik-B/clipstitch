# Contributing

## Modules left out of the release builds

The release builds leave out modules that clipstitch doesn't use, to keep the downloads small. Running from source (`uv run clipstitch`) still has everything, so code that works from source can fail in a downloaded build with `ModuleNotFoundError`.

Two lists control what is left out:

- `excludes` in `packaging/clipstitch.spec`, for the binaries. It covers standard library modules (`ssl`, `urllib`, `http`, `email`, `bz2`, `lzma` and others), `pygments`, `markdown_it`, and the unused parts of numpy (`numpy.random`, `numpy.polynomial`, `numpy.typing`).
- `SKIP` in `packaging/build_pyz.py`, for the numpy copies inside `clipstitch.pyz`. It drops the same numpy subpackages. Keep the two in step.

When you add a feature or a dependency, check whether it needs anything on those lists, directly or through a library it calls. An update check, for example, would need `ssl` and `urllib`. If it does, remove the module from the list.

Libraries can also import modules lazily from inside a function, so an import that is missing only shows up when that code runs. `np.unique` loads `numpy.ma` this way, which is why `numpy.ma` is not excluded. Before a release, build the binary and run the smoke test on it:

```
uv sync --group build
uv run pyinstaller packaging/clipstitch.spec
uv run python packaging/smoke_test.py dist/clipstitch.exe
```

The smoke test only covers what it runs: matching two clips and encoding them with the software encoder. A new code path needs its own manual run of the built binary, or an addition to `packaging/smoke_test.py`.
