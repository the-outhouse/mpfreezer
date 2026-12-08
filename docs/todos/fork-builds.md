# Fork builds: MicroPython from another repo

**Status:** DONE (2026-12-07): built from the real fork and passed on a D1
mini (CP2102). Done as planned below, with these decisions:

- `micropython_repo:` / `--repo`, a URL or a path; a path is relative like
  the other paths. Fetched refs are `refs/mpfreezer/<repo-key>/<ref>`;
  upstream's `refs/mpfreezer/<ref>` from before are still read, offline and
  by `--manifest-only`. `cache list` shows `<ref> (<repo>)` for anything not
  upstream; `.json` index files now hold `{"repo", "ref"}` (old bare strings
  read as upstream's).
- `--no-cache` with a path is **refused** rather than mounted: a cached build
  covers it. So is an SSH URL (2026-12-07): the container has no keys, and
  the cache fetches SSH with the host's.
- The tag-move warning compares the commits `refs/tags/<ref>` peels to,
  before and after.
- Clean worktrees use `git reset --hard HEAD` (index too, not only the
  files), after `status --untracked-files=no --ignore-submodules=all` says
  something changed, and name what was restored.
- The banner report is `banner.py`, printed after every build (cache,
  `--no-cache` and `--micropython`). It warns above 130 bytes for esp32 and
  esp32s2, and says the tag is already as short as it gets when it's a
  release tag. Against the 2026-12-04 images it found all five banners (both
  `.uf2`s once joined); the P4's is 132 bytes, no warning on native USB.
- A real rp2 build (2026-12-07) from the cache gave `v1.29.0` in the banner,
  107 bytes, and a clean worktree; a second build was byte-identical in 3.3s.

- **The real fork** (2026-12-07, `examples/demo/esp32-fork.yaml`):
  the-outhouse/micropython at `v1.29.0-mpexec.3`, ESP32_GENERIC variant
  MPEXEC, `docker.io/espressif/idf:v5.5.2` read from the fork through GitHub,
  2m09s cold. The first build's banner was `MicroPython 95d64b63ea`: the
  fork's tags are lightweight, and only annotated tags were being kept in
  `refs/tags/`. Fixed by reading the fetch's FETCH_HEAD, which says `tag`
  for both; the rebuild (27s) gave `v1.29.0-mpexec.3`, 126 bytes, with
  `machine` `Generic ESP32 module with ESP32, mpexec`, matching mpexec's own
  `.3` image.

- **On hardware** (2026-12-07): that image on a D1 mini (ESP32_GENERIC,
  CP2102 console). Erased, then written at 0x1000. `os.uname()` gave
  `v1.29.0-mpexec.3` and `Generic ESP32 module with ESP32, mpexec`, as the
  report said; a filesystem, `_frozen.MODULES` matched, `greet` and `where`
  came from flash. mpexec's `tests/ad-hoc/repl-hang-host.py --rounds 40`
  gave `HANGS 0 / 40`: 126 bytes stays clear of the CP2102 replay.

## Why

Some fixes aren't upstream yet, or never will be. The Outhouse Framework
keeps them in a fork of MicroPython, one branch per fix, merged into
integration branches that boards run, and tagged when released
(`v1.29.0-mpexec.3`). mpexec builds from that fork with its own script. To
freeze modules into those builds, mpfreezer has to fetch from the fork too.

mpfreezer still knows nothing about which fork or why: the repo is a URL in
the spec, like the ref.

## The plan

**A `micropython_repo:` spec key** (and `--repo` flag), a git URL or a local
path. Default: `https://github.com/micropython/micropython`. With it:

```yaml
freezer:
  micropython_repo: https://github.com/example/micropython
  micropython_ref: v1.29.0-fix.3
  port: esp32
  board: ESP32_GENERIC
  variant: FIX
```

A local path builds a branch that hasn't been pushed. Like other paths in a
file, it's relative to the file.

**The cache: one bare repo, many repos.** Fetches already name a URL rather
than a remote, and worktrees are keyed by commit, so a fork's commits get
their own worktrees and a commit in both repos is shared. What changes:

- The fetched-ref namespace takes the repo:
  `refs/mpfreezer/<repo-key>/<ref>`, where `<repo-key>` is a short hash of
  the normalised URL. Today `master` from two repos would land on the same
  `refs/mpfreezer/master` and the offline fallback would pick the wrong one.
  Refs fetched before the change (`refs/mpfreezer/<ref>`) are upstream's;
  read them as such, or let them be fetched again.
- Tags still go to `refs/tags/<ref>`, shared, so `git describe` finds them.
  Two repos with the same tag name on different commits would fight over it.
  Since the tag is updated on every fetch, the build of the moment wins, and
  the worktree is already at the right commit. Only the banner could be off.
  Worth a warning when an update moves a tag.
- `cache list` shows the repo with each ref.

**`--no-cache`** clones the spec's repo, not the hard-coded upstream. A local
path can't be cloned inside the container (it isn't mounted): refuse it there,
or mount it read-only.

**The esp-idf lookup.** A cached build reads its worktree, so any repo works.
`--no-cache`, and `--manifest-only` before the ref has been fetched, read the
files from GitHub's raw URLs: that works for a GitHub repo
(`raw.githubusercontent.com/<owner>/<repo>/<ref>/...`). For anything else,
say to set `image:` or run a cached build first.

**Not doing: patches applied by mpfreezer.** A `patches:` list cherry-picked
onto an upstream tag would duplicate what the fork's branches already do, and
git resolves conflicts there better than a build tool would. Nor a fallback
to upstream for a ref the fork lacks (mpexec's script does): name the repo
that has the ref.

## The banner: keep it under 130 bytes

A D1 mini's CP2102 USB-serial link (or Linux's `cp210x` driver) replays data
over and over when more than 130 bytes arrive while the port is closed.
mpremote closes the port right after its final Ctrl-B, so the board's
friendly banner arrives on a closed port. Stock v1.29.0's banner is 109 bytes
and fine; mpexec's `.1` and `.2` builds (129 and 135 bytes) hung mpremote
every few commands. mpexec's `docs/todos/esp32-repl-hang.md` has the
measurements. Native USB consoles (S3, C3, C5, C6, P4, rp2) aren't affected.

The banner is `MicroPython <tag> on <date>; <board> with <mcu>`, then
`Type "help()" for more information.` (`py/mpconfig.h`,
`shared/runtime/pyexec.c`). `<tag>` is MicroPython's `git describe --tags
--dirty --always --abbrev=10`, so a fork build gets longer in three ways:

- **A longer tag.** `v1.29.0-mpexec.3` is 9 bytes more than `v1.29.0`.
- **No tag at all.** A branch build shows the commit (`0fd6c573ea`, 10) and
  a commit after a tag in history shows `v1.29.0-12.g<10 hex>`, 14 more.
  The cache's depth-1 fetch meant the bare commit, until it learned to
  fetch a branch back to its release tag (2026-12-08, `build-cache.md`).
- **`-dirty` (6 more).** Any modified tracked file in the worktree. A failed
  esp32 configure leaves a rewritten `lockfiles/dependencies.lock.<mcu>`
  (seen 2026-12-04 with the P4), so the next build of that commit would
  be dirty.

A variant's board name counts too: `.2`'s `, mpexec parallel` in the board
name was 17 of its extra bytes.

What mpfreezer can do, all without a board:

1. **Keep cache worktrees clean.** Before each build, restore tracked files
   in the worktree (`git checkout -- .`; build dirs, submodules and
   `managed_components/` are untracked or ignored, so they stay). Never for
   `--micropython DIR`: that's the user's tree.
2. **Report the banner after the build.** The compiler joins each half into
   one string literal, so the image holds `MicroPython v1.29.0 on 2026-12-04`
   and `; Generic ESP32 module with ESP32` whole. Find them in
   `firmware.bin` (a `.uf2` needs its 256-byte payload blocks joined first),
   print the banner and its length, and warn above a threshold. Measured
   against today's images: found in all three `.bin`s; in the `.uf2`s only
   the machine half, as expected before unpacking.
3. **Count what mpexec counted.** The two halves, `\r\n`, the help line
   (with its `\r\n`) and `>>> ` give 109 bytes for stock v1.29.0 on
   ESP32_GENERIC, matching mpexec's table. Check `.3` (126) the same way,
   then warn above 130, the measured limit. A lower threshold would warn on
   `.3`, which passed 40 rounds clean.

**Warn only for `mcu: esp32` and `esp32s2`** (agreed 2026-12-04): those are
the chips whose boards have a USB-serial bridge. Native USB boards (S3, C3,
C5, C6, P4, rp2) get the length printed and no warning. The MCU is already
read from `board.json` for the flash hint.

## mpexec reads the banner's machine half

mpexec decides its threading model from the same strings (its
`src/lib/mpexec/caps.py`, checked 2026-12-04). `os.uname().machine` is
`<board> with <mcu>`, the banner's second half without the `; `, and
`os.uname().version` is `<tag> on <date>`, its first half without
`MicroPython `.

- **`machine` decides threading on esp32.** The fork's mpexec variants set
  `MICROPY_HW_MCU_NAME` to `"ESP32, mpexec"` (or `"ESP32-P4, mpexec"`) with
  the GIL off and `_thread` pinned to core 0. `caps.py` looks for `mpexec`
  in `machine`: with it, threads run in parallel with the loop; without it,
  esp32 counts as timesliced even with the GIL off. On rp2 parallel doesn't
  need the marker.
- **`version` decides `Capabilities.firmware`**, stock or custom: a release
  tag is stock; `-dirty`, `-12.gHASH` or a bare hash is custom. Only reported
  (`probe-caps`), not acted on.

So, for mpfreezer:

- **Never touch the board or MCU name.** It doesn't today (both come from
  the tree's board and variant). The banner warning must not suggest
  shortening them: on an mpexec build, the MCU name holds the marker. The
  warning names the tag as what mpfreezer controls, and the variant's names
  as the fork's business.
- **Print `machine` in the report** (the second half, as found in the image).
  A fork build can then be checked for what the board will report, without
  mpfreezer knowing what to look for.
- **Clean worktrees and the tag fix matter here too.** A `-dirty` or
  bare-hash `version` makes a stock build read as custom. Before
  2026-12-04's tag fix, every cached build did.

This is the one library known to read these strings. Others might; mpfreezer
stays generic and only reports them.

## Tests

The same seams: `run_git` (fetch argv per repo, the ref namespace, tag moves),
`fetch_from_github` (the raw URL per GitHub repo, refusal otherwise), and the
banner finder against small fake `.bin`/`.uf2` bytes. No real fork in tests:
invent a URL.
