"""The host-side MicroPython cache: one bare clone, a worktree per commit.

    cache_dir()                 -> where the cache lives
    checkout(root, ref)         -> context manager: (sha, worktree) ready to mount,
                                   locked for the build
    cached_commit(root, ref)    -> the commit a ref was last fetched at, or None
    entries(root) / prune(...)  -> what `mpfreezer cache list` / `prune` show and remove

Layout under the cache dir:

    micropython.git/          bare repo; fetches name MicroPython's GitHub URL
    refs/mpfreezer/<ref>      (in it) each ref as last fetched, for offline reuse
    refs/tags/<ref>           (in it) the same, when the ref is an annotated tag
    worktrees/<sha>/          one checkout per commit; build dirs and submodules inside
    worktrees/<sha>.json      {"refs": [...], "last_used": <epoch>}
    worktrees/<sha>.lock      held for the whole build in that worktree
    lock                      held while fetching, adding or removing worktrees

Keyed by commit, not ref: a tag is fixed, but a branch moves, and a ref-keyed
worktree would quietly build an old commit. The worktree is mounted into the
container at its own host path (its `.git` file names the repo by absolute
path), so the build writes into it and the next build of that commit is
incremental. See docs/todos/build-cache.md.

`run_git()` is the seam that shells out; every function that runs git takes a
`git` parameter defaulting to it, so tests pass a fake (or patch run_git).
Everything else is file handling, tested against temp dirs.
"""

import contextlib
import json
import os
import re
import shutil
import subprocess
import time

try:
    import fcntl
except ImportError:  # not POSIX: no locking, builds of one commit mustn't overlap
    fcntl = None

from . import ports

# A ref we'll hand to git and use in a ref name: a tag, branch or commit.
# Stricter than git-check-ref-format, which is fine for MicroPython's refs.
_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


class CacheError(RuntimeError):
    """The cache couldn't be prepared: git failed, or the ref can't be found."""


class CacheBusy(CacheError):
    """A lock is held by another build."""


def cache_dir(environ=None):
    """The cache root: $MPFREEZER_CACHE, else $XDG_CACHE_HOME/mpfreezer, else ~/.cache/mpfreezer."""
    env = os.environ if environ is None else environ
    if env.get("MPFREEZER_CACHE"):
        return os.path.abspath(os.path.expanduser(env["MPFREEZER_CACHE"]))
    base = env.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(os.path.abspath(base), "mpfreezer")


def repo_dir(root):
    return os.path.join(root, "micropython.git")


def worktree_dir(root, sha):
    return os.path.join(root, "worktrees", sha)


def fetched_ref(ref):
    """The local ref a fetch of *ref* is stored under."""
    return "refs/mpfreezer/" + ref


def check_ref(ref):
    """Raise CacheError unless *ref* is a plain tag, branch or commit name."""
    if (not _REF.match(ref) or ".." in ref or "//" in ref
            or ref.endswith(("/", ".", ".lock"))):
        raise CacheError("micropython_ref {!r} isn't a tag, branch or commit name".format(ref))


def run_git(args, git_dir=None):
    """Run git on the host and return its stdout. Raises CacheError on failure.

    The one place the cache shells out.
    """
    argv = ["git"] + (["--git-dir", git_dir] if git_dir else []) + list(args)
    try:
        result = subprocess.run(argv, capture_output=True, text=True)
    except FileNotFoundError:
        raise CacheError("git isn't on PATH; the build cache needs it (or use --no-cache)")
    if result.returncode != 0:
        detail = result.stderr.strip() or "exit {}".format(result.returncode)
        raise CacheError("git {}: {}".format(" ".join(args), detail))
    return result.stdout


@contextlib.contextmanager
def locked(path, blocking=True):
    """Hold an exclusive flock on *path* (created if needed) for the block.

    Non-blocking, a held lock raises CacheBusy. Without fcntl it locks nothing.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        if fcntl:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:
                raise CacheBusy("{} is locked by another build".format(path))
        yield


def ensure_repo(root, git=None):
    """Create the bare repo, if it isn't there yet.

    It has no remote: fetches name the URL, so an init interrupted halfway
    leaves nothing to repair.
    """
    git = git or run_git
    repo = repo_dir(root)
    if not os.path.exists(os.path.join(repo, "HEAD")):
        os.makedirs(repo, exist_ok=True)
        git(["init", "--bare", "--quiet", repo])
    return repo


def _peel(git, repo, ref):
    return git(["rev-parse", "--verify", "--quiet", ref + "^{commit}"],
               git_dir=repo).strip()


def _keep_tag(git, repo, ref, local):
    """If *ref* fetched an annotated tag, store it as refs/tags/<ref> too.

    MicroPython's build names itself with `git describe --tags`, which only
    looks in refs/tags/: without this, a cached v1.29.0 calls itself by its
    commit hash. Worktrees share the bare repo's refs, so they see it.
    """
    if git(["cat-file", "-t", local], git_dir=repo).strip() == "tag":
        git(["update-ref", "refs/tags/" + ref, local], git_dir=repo)


def resolve_commit(root, ref, git=None, log=print):
    """Fetch *ref* (depth 1) and return its commit.

    If the fetch fails (offline, say) but the ref was fetched before, warns and
    uses that: right for a tag, possibly stale for a branch.
    """
    git = git or run_git
    check_ref(ref)
    repo = repo_dir(root)
    local = fetched_ref(ref)
    try:
        git(["fetch", "--quiet", "--depth", "1", "--no-tags", ports.MICROPYTHON_REPO,
             "+{}:{}".format(ref, local)], git_dir=repo)
    except CacheError as e:
        try:
            sha = _peel(git, repo, local)
        except CacheError:
            raise CacheError("can't fetch micropython {}, and it isn't cached: {}".format(ref, e))
        log("Warning: couldn't fetch micropython {}; building the copy fetched "
            "before, {} ({})".format(ref, sha[:12], e))
        return sha
    _keep_tag(git, repo, ref, local)
    return _peel(git, repo, local)


def cached_commit(root, ref, git=None):
    """The commit *ref* was last fetched at, or None. No network."""
    git = git or run_git
    check_ref(ref)
    repo = repo_dir(root)
    if not os.path.exists(os.path.join(repo, "HEAD")):
        return None
    try:
        return _peel(git, repo, fetched_ref(ref)) or None
    except CacheError:
        return None


def ensure_worktree(root, sha, git=None):
    """Check *sha* out in its worktree, if it isn't already. Returns the path."""
    git = git or run_git
    path = worktree_dir(root, sha)
    if not os.path.exists(os.path.join(path, ".git")):
        repo = repo_dir(root)
        if os.path.isdir(path):  # a half-made one from an interrupted add
            shutil.rmtree(path)
        git(["worktree", "prune"], git_dir=repo)
        git(["worktree", "add", "--quiet", "--detach", path, sha], git_dir=repo)
    return path


def _index_path(root, sha):
    return worktree_dir(root, sha) + ".json"


def read_index(root, sha):
    """The worktree's {"refs": [...], "last_used": epoch}, or defaults if unrecorded."""
    try:
        with open(_index_path(root, sha)) as f:
            info = json.load(f)
    except (FileNotFoundError, ValueError):
        info = {}
    return {"refs": list(info.get("refs", [])), "last_used": info.get("last_used", 0)}


def record_use(root, sha, ref, now=None):
    """Note that *ref* was built from *sha*'s worktree, now."""
    info = read_index(root, sha)
    if ref not in info["refs"]:
        info["refs"].append(ref)
    info["last_used"] = time.time() if now is None else now
    path = _index_path(root, sha)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(info, f)
    os.replace(tmp, path)


@contextlib.contextmanager
def checkout(root, ref, git=None, log=print):
    """Yield (sha, worktree) for *ref*, fetched and checked out, locked for the build.

    The cache lock covers fetching and adding the worktree; the worktree's own
    lock covers the build, so two builds of one commit queue rather than share
    a build dir, and prune leaves it alone.
    """
    git = git or run_git
    cache_lock = os.path.join(root, "lock")
    with locked(cache_lock):
        ensure_repo(root, git)
        sha = resolve_commit(root, ref, git, log)
    tree_lock = worktree_dir(root, sha) + ".lock"
    try:
        held = locked(tree_lock, blocking=False)
        held.__enter__()
    except CacheBusy:
        log("Waiting for another build of {} to finish...".format(sha[:12]))
        held = locked(tree_lock)
        held.__enter__()
    try:
        with locked(cache_lock):  # prune may have removed it while we waited
            path = ensure_worktree(root, sha, git)
        record_use(root, sha, ref)
        yield sha, path
    finally:
        held.__exit__(None, None, None)


def entries(root):
    """The cached worktrees, least recently used first: dicts of sha, path, refs, last_used."""
    found = []
    base = os.path.join(root, "worktrees")
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        path = os.path.join(base, name)
        if os.path.isdir(path):
            info = read_index(root, name)
            found.append({"sha": name, "path": path, "refs": info["refs"],
                          "last_used": info["last_used"]})
    return sorted(found, key=lambda e: e["last_used"])


def prune(root, older_than=None, git=None, now=None, log=print):
    """Remove worktrees last used more than *older_than* seconds ago (all if None).

    Skips any whose lock is held (a build is running in it). Returns the shas
    removed.
    """
    git = git or run_git
    now = time.time() if now is None else now
    removed = []
    with locked(os.path.join(root, "lock")):
        for entry in entries(root):
            if older_than is not None and now - entry["last_used"] <= older_than:
                continue
            sha = entry["sha"]
            try:
                with locked(worktree_dir(root, sha) + ".lock", blocking=False):
                    try:
                        git(["worktree", "remove", "--force", entry["path"]],
                            git_dir=repo_dir(root))
                    except CacheError:
                        pass  # not registered (a half-made one): just delete it
                    shutil.rmtree(entry["path"], ignore_errors=True)
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(_index_path(root, sha))
                removed.append(sha)
            except CacheBusy:
                log("Skipping {}: a build is using it.".format(sha[:12]))
        if os.path.exists(os.path.join(repo_dir(root), "HEAD")):
            git(["worktree", "prune"], git_dir=repo_dir(root))
    return removed
