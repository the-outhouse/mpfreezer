# Where mpfreezer came from

mpfreezer started as the Outhouse Framework's `tools/freeze/` (2026-07), built
so its tightest board, an ESP32 D1 mini, could run modules from flash rather
than compiling them into a heap it didn't have. The first version read a
board's own config, resolved the board from its id and imported the deploy
tool's staging, so it couldn't be used without the rest of the framework.

On 2026-12-03 it was reshaped in place (the Outhouse Framework's
`docs/migration/mpfreezer.md`, steps 1–3): the board-aware half moved into a
wrapper on the Outhouse side, the spec became any YAML file's `freezer:`
block with command-line overrides, and the per-port knowledge went into
`ports.py`, partly learned from mpbuild. It was then moved here with its
history (`git filter-repo`): `tools/freeze/` became `src/mpfreezer/`, its tests
`tests/mpfreezer/`, and `docs/todos/freeze-tool.md` became `docs/design.md`.
Commits before the move use the old paths.

## Why not build on mpbuild

[mpbuild](https://github.com/mattytrentini/mpbuild) 1.3.0 (checked
2026-12-03) could do the container half, but it mounts only the MicroPython
checkout (the manifest, marker and freeze tree would have to be copied in
before every build), is hard-coded to `docker` with `--user uid:gid` (under
rootless podman that leaves output owned by a mapped sub-uid), needs an
existing checkout rather than cloning a ref, and pulls in typer, rich and
textual. What it knows that we didn't (which image each port builds in, and
where MicroPython pins its esp-idf version) is in `ports.py`, credited.
