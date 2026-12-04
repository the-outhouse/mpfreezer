# Build cache: a host-side clone with a worktree per ref

**Status:** idea (2026-12-03). An optimisation; the in-container clone works.

Every build clones MicroPython at the ref inside the container and fetches the
port's submodules, which takes minutes and the network each time. Keep one
clone on the host (under the user's cache dir), add a `git worktree` per ref,
and mount the worktree into the container instead of cloning. The build script
then skips the clone when the mount is present.

Open questions: where the cache lives and how it's pruned; whether the
in-container build may write into the worktree (mpy-cross and port build dirs)
or needs an overlay; and keeping the esp-idf detection on the same ref the
worktree holds (it could read the worktree instead of fetching from GitHub).
