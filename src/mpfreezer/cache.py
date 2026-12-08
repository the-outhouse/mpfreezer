"""The host-side MicroPython cache: one bare clone, a worktree per commit.

    cache_dir()                 -> where the cache lives
    checkout(root, ref, repo=)  -> context manager: (sha, worktree) ready to mount,
                                   clean and locked for the build
    cached_commit(root, repo, ref) -> the commit a ref was last fetched at, or None
    entries(root) / prune(...)  -> what `mpfreezer cache list` / `prune` show and remove

Layout under the cache dir:

    micropython.git/          bare repo; fetches name the repo's URL (or path)
    refs/mpfreezer/<key>/<ref> (in it) each ref as last fetched, for offline
                              reuse; <key> is a short hash of the repo
    refs/tags/<ref>           (in it) the same, when the ref is a tag; for a
                              branch, the release tag its history reaches
    worktrees/<sha>/          one checkout per commit; build dirs and submodules inside
    worktrees/<sha>.json      {"refs": [{"repo", "ref"}...], "last_used": <epoch>}
    worktrees/<sha>.lock      held for the whole build in that worktree
    lock                      held while fetching, adding or removing worktrees

Keyed by commit, not ref: a tag is fixed, but a branch moves, and a ref-keyed
worktree would quietly build an old commit. Keyed by commit, not repo, too:
a commit that's in upstream and a fork is one worktree. The worktree is mounted into the
container at its own host path (its `.git` file names the repo by absolute
path), so the build writes into it and the next build of that commit is
incremental. Each build starts by restoring the worktree's tracked files,
so MicroPython's version isn't `-dirty`. See docs/todos/build-cache.md and
fork-builds.md.

`run_git()` is the seam that shells out; every function that runs git takes a
`git` parameter defaulting to it, so tests pass a fake (or patch run_git).
Everything else is file handling, tested against temp dirs.
"""

import contextlib
import hashlib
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


def repo_key(repo):
    """A short, stable name for *repo* (a URL or an absolute path) in ref names.

    A trailing `/` or `.git` doesn't make a different repo.
    """
    normal = repo.strip().rstrip("/")
    if normal.endswith(".git"):
        normal = normal[:-4]
    return hashlib.sha1(normal.encode("utf-8")).hexdigest()[:12]


def fetched_ref(repo, ref):
    """The local ref a fetch of *ref* from *repo* is stored under.

    Per repo, so `master` from upstream and from a fork don't land on one ref.
    """
    return "refs/mpfreezer/{}/{}".format(repo_key(repo), ref)


def _fetched_refs(repo, ref):
    """Where *ref* from *repo* may have been stored, newest scheme first.

    Before fork builds (2026-12-07) refs went to refs/mpfreezer/<ref>, and
    they were all upstream's.
    """
    found = [fetched_ref(repo, ref)]
    if repo_key(repo) == repo_key(ports.MICROPYTHON_REPO):
        found.append("refs/mpfreezer/" + ref)
    return found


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


def _peel_any(git, repo, refs):
    """The commit of the first of *refs* that exists. Raises CacheError if none."""
    error = None
    for ref in refs:
        try:
            sha = _peel(git, repo, ref)
        except CacheError as e:
            error = e
            continue
        if sha:
            return sha
    raise error or CacheError("none of {} exists".format(", ".join(refs)))


def fetched_a_tag(repo, ref):
    """Whether the last fetch into *repo* resolved *ref* as a tag, from its FETCH_HEAD.

    Git writes `<sha>\t\ttag '<ref>' of <url>` there for a tag, annotated or
    lightweight, and `branch '<ref>'` for a branch. The object type alone
    can't tell a lightweight tag (a fork's, say) from a branch.
    """
    try:
        with open(os.path.join(repo, "FETCH_HEAD")) as f:
            return any("\ttag '{}' of ".format(ref) in line for line in f)
    except FileNotFoundError:
        return False


def _keep_tag(git, repo, ref, local, log=print):
    """*ref* fetched a tag: store it as refs/tags/<ref> too.

    MicroPython's build names itself with `git describe --tags`, which only
    looks in refs/tags/: without this, a cached v1.29.0 calls itself by its
    commit hash. Worktrees share the bare repo's refs, so they see it. Upstream
    tags its releases with annotated tags; a fork may use lightweight ones
    (the first fork build, 2026-12-07, booted as its hash), so both count.

    Tags are shared by every repo, so two repos with a tag of the same name on
    different commits move it back and forth. The build of the moment wins,
    and its worktree is at the right commit either way; only the banner of
    another build of the other one could be off. Warns when that happens.
    """
    tag = "refs/tags/" + ref
    try:
        before = _peel(git, repo, tag)
    except CacheError:
        before = ""
    after = _peel(git, repo, local)
    if before and before != after:
        log("Warning: tag {} moved from {} to {}: another repo has a tag of that "
            "name.".format(ref, before[:12], after[:12]))
    git(["update-ref", tag, local], git_dir=repo)


# The tags MicroPython's makeversionhdr.py names a build by (`git describe
# --match`), and how far back to look for one, in deepening steps.
_RELEASE_TAGS = "v[1-9].*"
_DEEPEN_STEPS = (50, 200, 1000)


def _release_tags(git, source, log=print):
    """{commit: tag} for *source*'s release tags, and upstream's for a fork.

    From `git ls-remote`, so nothing is fetched. An annotated tag's peeled
    `^{}` line gives its commit. A fork's tag wins over upstream's on the same
    commit. A repo that can't be listed is skipped.
    """
    sources = [source]
    if repo_key(source) != repo_key(ports.MICROPYTHON_REPO):
        sources.append(ports.MICROPYTHON_REPO)
    found = {}
    for repo in reversed(sources):
        try:
            listing = git(["ls-remote", "--tags", repo, _RELEASE_TAGS])
        except CacheError as e:
            log("Warning: couldn't list {}'s tags, so the banner may show a bare "
                "commit: {}".format(repo, e))
            continue
        tags = {}
        for line in listing.splitlines():
            sha, _, name = line.partition("\t")
            if not name.startswith("refs/tags/"):
                continue
            name = name[len("refs/tags/"):]
            if name.endswith("^{}"):
                tags[name[:-3]] = sha
            else:
                tags.setdefault(name, sha)
        found.update({sha: name for name, sha in sorted(tags.items())})
    return found


def _tags_in_history(git, repo, local, tags):
    """The (commit, tag) pairs of *tags* in the fetched history of *local*."""
    history = git(["rev-list", local], git_dir=repo).split()
    return [(sha, tags[sha]) for sha in history if sha in tags]


def _reach_a_tag(git, repo, source, ref, local, log=print):
    """For a branch or commit, fetch back to a release tag and keep it in refs/tags.

    A depth-1 fetch has no history, so MicroPython's `git describe` finds no
    tag and the build names itself by its bare commit. This deepens *ref*'s
    history in steps until it holds a commit one of the release tags names,
    and stores that tag, so the build reads `v1.29.0-7.g<hash>`. A tag already
    in refs/tags stays where it is. No tag within reach: the bare commit, as
    before, with a note.
    """
    tags = _release_tags(git, source, log)
    if not tags:
        return
    found = _tags_in_history(git, repo, local, tags)
    for step in _DEEPEN_STEPS:
        if found:
            break
        try:
            git(["fetch", "--quiet", "--deepen", str(step), "--no-tags", source,
                 "+{}:{}".format(ref, local)], git_dir=repo)
        except CacheError as e:
            log("Warning: couldn't fetch {}'s history, so the banner will show its "
                "commit: {}".format(_name(source, ref), e))
            return
        found = _tags_in_history(git, repo, local, tags)
    if not found:
        log("No release tag within {} commits of {}; the banner will show its "
            "commit.".format(1 + sum(_DEEPEN_STEPS), _name(source, ref)))
        return
    for sha, name in found:
        try:
            _peel(git, repo, "refs/tags/" + name)
        except CacheError:
            git(["update-ref", "refs/tags/" + name, sha], git_dir=repo)


def _name(source, ref):
    """micropython <ref>, saying where from unless it's upstream."""
    if repo_key(source) == repo_key(ports.MICROPYTHON_REPO):
        return "micropython " + ref
    return "micropython {} from {}".format(ref, source)


def resolve_commit(root, ref, git=None, log=print, source=ports.MICROPYTHON_REPO):
    """Fetch *ref* (depth 1) from the repo *source* and return its commit.

    A tag is kept in refs/tags; a branch or commit is fetched back to a release
    tag (_reach_a_tag), so either build names itself by a version. If the fetch
    fails (offline, say) but the ref was fetched before, warns and uses that:
    right for a tag, possibly stale for a branch.
    """
    git = git or run_git
    check_ref(ref)
    repo = repo_dir(root)
    local = fetched_ref(source, ref)
    try:
        git(["fetch", "--quiet", "--depth", "1", "--no-tags", source,
             "+{}:{}".format(ref, local)], git_dir=repo)
    except CacheError as e:
        try:
            sha = _peel_any(git, repo, _fetched_refs(source, ref))
        except CacheError:
            raise CacheError("can't fetch {}, and it isn't cached: {}".format(
                _name(source, ref), e))
        log("Warning: couldn't fetch {}; building the copy fetched before, {} "
            "({})".format(_name(source, ref), sha[:12], e))
        return sha
    if fetched_a_tag(repo, ref):
        _keep_tag(git, repo, ref, local, log)
    else:
        _reach_a_tag(git, repo, source, ref, local, log)
    return _peel(git, repo, local)


def cached_commit(root, ref, git=None, source=ports.MICROPYTHON_REPO):
    """The commit *ref* from *source* was last fetched at, or None. No network."""
    git = git or run_git
    check_ref(ref)
    repo = repo_dir(root)
    if not os.path.exists(os.path.join(repo, "HEAD")):
        return None
    try:
        return _peel_any(git, repo, _fetched_refs(source, ref)) or None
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


def clean_worktree(path, git=None, log=print):
    """Put the worktree's tracked files back as committed. Returns the paths restored.

    MicroPython names its build with `git describe --dirty`, so one modified
    tracked file makes the banner `<tag>-dirty`, 6 bytes longer, and the
    version read as custom. A failed esp32 configure leaves one behind (a
    rewritten `ports/esp32/lockfiles/dependencies.lock.<mcu>`). Build dirs,
    `managed_components/` and the submodules are ignored or untracked, so
    they stay. Only for the cache's worktrees, never someone's own checkout.
    """
    git = git or run_git
    status = git(["-C", path, "status", "--porcelain", "--untracked-files=no",
                  "--ignore-submodules=all"])
    changed = [line[3:] for line in status.splitlines() if line.strip()]
    if changed:
        git(["-C", path, "reset", "--hard", "--quiet", "HEAD"])
        log("Restored {} modified file(s) in the worktree, so the build isn't "
            "-dirty: {}".format(len(changed), ", ".join(changed)))
    return changed


def _index_path(root, sha):
    return worktree_dir(root, sha) + ".json"


def read_index(root, sha):
    """The worktree's {"refs": [{"repo", "ref"}...], "last_used": epoch}.

    Defaults if unrecorded. A ref recorded as a bare string (before fork
    builds) was upstream's.
    """
    try:
        with open(_index_path(root, sha)) as f:
            info = json.load(f)
    except (FileNotFoundError, ValueError):
        info = {}
    refs = [r if isinstance(r, dict) else {"repo": ports.MICROPYTHON_REPO, "ref": r}
            for r in info.get("refs", [])]
    return {"refs": refs, "last_used": info.get("last_used", 0)}


def describe_ref(entry):
    """A recorded ref for `cache list`: the ref, with its repo unless it's upstream."""
    if repo_key(entry["repo"]) == repo_key(ports.MICROPYTHON_REPO):
        return entry["ref"]
    return "{} ({})".format(entry["ref"], entry["repo"])


def record_use(root, sha, ref, now=None, source=ports.MICROPYTHON_REPO):
    """Note that *ref* from *source* was built from *sha*'s worktree, now."""
    info = read_index(root, sha)
    entry = {"repo": source, "ref": ref}
    if entry not in info["refs"]:
        info["refs"].append(entry)
    info["last_used"] = time.time() if now is None else now
    path = _index_path(root, sha)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(info, f)
    os.replace(tmp, path)


@contextlib.contextmanager
def checkout(root, ref, git=None, log=print, source=ports.MICROPYTHON_REPO):
    """Yield (sha, worktree) for *ref* from the repo *source*, fetched, checked
    out and clean, locked for the build.

    The cache lock covers fetching and adding the worktree; the worktree's own
    lock covers the build, so two builds of one commit queue rather than share
    a build dir, and prune leaves it alone.
    """
    git = git or run_git
    cache_lock = os.path.join(root, "lock")
    with locked(cache_lock):
        ensure_repo(root, git)
        sha = resolve_commit(root, ref, git, log, source)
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
        clean_worktree(path, git, log)
        record_use(root, sha, ref, source=source)
        yield sha, path
    finally:
        held.__exit__(None, None, None)


def entries(root):
    """The cached worktrees, least recently used first: dicts of sha, path, refs, last_used.

    *refs* as read_index gives them.
    """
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
