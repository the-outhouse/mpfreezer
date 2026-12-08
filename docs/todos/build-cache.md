# Build cache: a host-side clone with a worktree per commit

**Status:** DONE (built 2026-12-04, closed 2026-12-07), the default build
path. Agreed: keep the in-container clone as `--no-cache`. Decided
2026-12-07: `_frozen` stays as it is, and shared submodules are deferred
(below).

## Why

Every build cloned MicroPython at the ref inside the container, fetched the
port's submodules and built mpy-cross, then threw it all away (`--rm`). An rp2
build at v1.29.0 took 1m37s on 2026-12-04, nearly all of it clone, submodules
and a cold `make`. It also needs the network every time, and the build tree
can't be inspected afterwards.

Moving the checkout to the host changes what a build does, so it lands before
any more boards are flashed: hardware verification is per build path
(`hardware-verification.md`).

## The plan

**One clone, a worktree per commit.** Under the cache dir
(`$MPFREEZER_CACHE`, else `$XDG_CACHE_HOME/mpfreezer`, else
`~/.cache/mpfreezer`):

```
micropython.git/          bare repo; fetches name the GitHub URL (no remote to break)
worktrees/<sha>/          one checkout per commit, build dirs and submodules inside
worktrees/<sha>.json      {"refs": [...], "last_used": ...} for `cache list`/`prune`
lock                      held while fetching / adding a worktree
worktrees/<sha>.lock      held for the whole build in that worktree
```

- The ref is resolved by `git fetch --depth 1 <url> +<ref>:refs/mpfreezer/<ref>`,
  then peeled to a commit. Keyed by commit, not ref: a tag is fixed, but
  `master` moves, and a ref-keyed worktree would quietly reuse an old one.
- A tag is also stored as `refs/tags/<ref>`. MicroPython's build
  names itself with `git describe --tags`, which only looks there: the first
  cached rp2 build (2026-12-04) booted as `MicroPython 0fd6c573ea`, not
  `v1.29.0`. Fixed the same day; `makeversionhdr.py` in a fresh worktree now
  gives `v1.29.0`, and a branch isn't made a tag. Until 2026-12-07 only
  annotated tags were kept, which missed a fork's lightweight ones
  (`fork-builds.md`); a tag is now told from a branch by FETCH_HEAD.
- A branch or commit is fetched back to a release tag. With depth 1 it has
  no history, so `git describe` found no tag and the banner showed the bare
  commit (`develop-1.29` booted as `c117addbaa`, 2026-12-08). Now the
  repo's `v[1-9].*` tags (upstream's too, for a fork) are listed with
  `git ls-remote`, the history is deepened (50, 200, 1000) until it holds one,
  and that tag goes into `refs/tags/` unless a tag of that name is there.
  `rp2-mpexec-mark` now describes as `v1.29.0-1-g0bf8f64669` and upstream
  `master` as `v1.30.0-preview-386-ge7aa3ab1ab`. No tag in reach, or
  offline: the bare commit, with a note.
- Offline, a ref fetched before is used from `refs/mpfreezer/<ref>`, with a
  warning (it may be stale for a branch).
- `git worktree add --detach worktrees/<sha> <sha>` the first time; reused
  after.

**Mounted read-write at its own host path.** A worktree's `.git` is a file
pointing at `micropython.git/worktrees/<sha>` by absolute path, so the cache
dir is mounted at the same path inside the container and git works there
unchanged. The build writes into it (`mpy-cross/build`,
`ports/<port>/build-<BOARD>[-<VARIANT>]`, the submodules), which is the point:
the next build of the same commit is incremental. The frozen content is
regenerated every build, so a changed `freeze:` list or source still lands.
The build script skips the clone, marks the tree `safe.directory` (its files
may belong to a different uid inside the container), and runs `make
submodules` as before; it's a no-op once they're fetched.

**The esp-idf lookup reads the worktree.** `resolve_image` already takes a
`fetch(ref, path)`; for a cached build it reads the checkout instead of
GitHub, so the image matches the tree exactly. The same read gives the MCU for
the flash hint. `--manifest-only` prepares nothing: it uses the worktree if
it's already there, else GitHub as before, and shows where the worktree would
be.

**`--micropython PATH`** builds an existing checkout as-is (someone working
on MicroPython itself). Mounted at its own path read-write; mpfreezer doesn't
fetch, check out or prune it. `micropython_ref` is still required by the spec
and only used in names. It must be an ordinary clone, not a worktree (its
gitdir wouldn't be mounted).

**`--no-cache`** is the old path, unchanged: clone in the container, discard
it. It's the clean-room build, and it's what passed on the D1 mini.

**Locks.** `fcntl.flock` (no-op where it's missing). Two builds of the same
commit queue; different commits build in parallel. `prune` skips a worktree
whose lock is held.

**`mpfreezer cache list` / `cache prune [--older-than DAYS | --all]`** show
and remove worktrees (`git worktree remove --force`, then `worktree prune`).
An esp32 worktree with its build dir is several hundred MB.

**docker.** Rootless podman maps the container's root to the user, so the
cache stays theirs. Rootful docker would leave root-owned files in it, so a
cached build under docker runs as `--user <uid>:<gid>` with `HOME=/tmp`.
Untested, and not going to be (2026-12-04: podman is what we use): the
esp-idf image may need more than that. `--no-cache` keeps running as root, as
before.

## Measured (2026-12-04, rootless podman, Fedora)

| Build | in-container clone | cache, cold | cache, warm |
|---|---|---|---|
| rp2 RPI_PICO, v1.29.0 | 1m37s | 1m53s | 2.7s |
| esp32 ESP32_GENERIC_S3, v1.28.0 | — | 2m06s | 37s |

- The warm rp2 image was byte-identical to the cold one. An edited frozen
  source landed in the next warm build, and reverting it gave the original
  bytes back.
- The cold RPI_PICO2_W (v1.28.0) build fetched its own worktree and built.
- esp32's component manager writes `ports/esp32/managed_components/` in the
  worktree, as expected; it's shared by that commit's esp32 boards. `git
  status` in the worktree stays clean (build output is ignored), and every
  file belongs to the user.
- 77 MB for the bare repo; about 230 MB for the two rp2 worktrees with their
  build dirs.
- Ctrl-C (SIGINT to the process group) and SIGTERM to mpfreezer each removed
  the container. Only SIGKILL can still leave one running.

## The seams

`git` on the host (`cache.run_git`) joins `build.run` and
`ports.fetch_from_github` as a seam that's mocked in tests. Paths, argv,
the index files, the worktree file reader and the lock are plain code, tested
against temp dirs.

## Decided after the build

- **Record the commit in `_frozen`?** No (decided 2026-12-07): `_frozen`
  stays `MODULES` only. `os.uname().version` already names the build.
- **Submodules per worktree.** MicroPython keeps its third-party code in git
  submodules under `lib/` (pico-sdk, tinyusb, mbedtls, micropython-lib,
  berkeley-db, ...), and `build.sh`'s `make submodules` fetches the ones the
  port and board need into the worktree. Each new worktree fetches its own
  again. Measured 2026-12-07: the v1.29.0 rp2 worktree holds 100 MB of
  submodule checkouts and 67 MB of their git objects (in
  `micropython.git/worktrees/<sha>/modules`). Fork builds make this matter
  more, since every fork tag is a new commit. `git submodule update
  --reference` against a shared store would stop the re-fetch. **Deferred**
  (2026-12-07): the container's `make submodules` keeps handling them, and
  the cost is disk and download time, which `cache prune` deals with.
  Revisit if it starts to hurt.
- **Hardware.** Both ports passed on the cached path (2026-12-04: rp2 on a
  Pico, esp32 on a C5 and a P4; `hardware-verification.md`).
