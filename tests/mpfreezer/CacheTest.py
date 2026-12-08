import os
import tempfile
import unittest
from unittest import mock

from mpfreezer import cache

_SHA = "0123456789abcdef0123456789abcdef01234567"
_UPSTREAM = "https://github.com/micropython/micropython"
_FORK = "https://github.com/example/micropython"
_KEY = cache.repo_key(_UPSTREAM)


class FakeGit:
    """Records git calls; answers rev-parse with a commit and status with
    *status*; can fail a subcommand. A fetch writes FETCH_HEAD naming the ref
    as a *kind* ("tag" or "branch"). With *refs* ({ref: sha}), rev-parse knows
    only those. ls-remote answers from *remote_tags* ({repo: listing}).
    rev-list gives the fetched history, *histories[n]* after n `--deepen`
    fetches (the last one after that); just the commit by default."""

    def __init__(self, sha=_SHA, fail=(), make_worktree=True, kind="branch",
                 refs=None, status="", remote_tags=None, histories=None):
        self.sha = sha
        self.kind = kind
        self.refs = refs
        self.status = status
        self.fail = set(fail)
        self.make_worktree = make_worktree
        self.remote_tags = remote_tags or {}
        self.histories = histories or [[sha]]
        self.deepened = 0
        self.calls = []

    def __call__(self, args, git_dir=None):
        self.calls.append(list(args))
        if args[0] == "-C":  # git -C <worktree> <subcommand>
            args = args[2:]
        if args[0] in self.fail:
            raise cache.CacheError("git {}: offline".format(args[0]))
        if args[0] == "status":
            return self.status
        if args[0] == "ls-remote":
            return self.remote_tags.get(args[2], "")
        if args[0] == "rev-list":
            history = self.histories[min(self.deepened, len(self.histories) - 1)]
            return "".join(sha + "\n" for sha in history)
        if args[0] == "fetch":
            if "--deepen" in args:
                if "deepen" in self.fail:
                    raise cache.CacheError("git fetch --deepen: offline")
                self.deepened += 1
            ref = args[-1][1:].split(":")[0]
            os.makedirs(git_dir, exist_ok=True)
            with open(os.path.join(git_dir, "FETCH_HEAD"), "w") as f:
                f.write("{}\t\t{} '{}' of {}\n".format(self.sha, self.kind, ref, args[-2]))
        if args[0] == "init":
            os.makedirs(args[-1], exist_ok=True)
            open(os.path.join(args[-1], "HEAD"), "w").close()
        if args[:2] == ["worktree", "add"] and self.make_worktree:
            path = args[-2]
            os.makedirs(path)
            open(os.path.join(path, ".git"), "w").close()
        if args[0] == "rev-parse":
            if self.refs is None:
                return self.sha + "\n"
            ref = args[-1][:-len("^{commit}")]
            if ref not in self.refs:
                raise cache.CacheError("git rev-parse: no {}".format(ref))
            return self.refs[ref] + "\n"
        if args[0] == "update-ref" and self.refs is not None:
            self.refs[args[1]] = self.refs.get(args[2], args[2])
        return ""

    def ran(self, *prefix):
        return [c for c in self.calls if c[:len(prefix)] == list(prefix)]


class CacheTestCase(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="freeze-cache-test-")
        self.log = []


class CacheDirTest(unittest.TestCase):

    def test_EnvVar_Wins(self):
        # Act / Assert
        self.assertEqual(cache.cache_dir({"MPFREEZER_CACHE": "/c", "XDG_CACHE_HOME": "/x"}),
                         "/c")

    def test_XdgCacheHome(self):
        # Act / Assert
        self.assertEqual(cache.cache_dir({"XDG_CACHE_HOME": "/x"}), "/x/mpfreezer")

    def test_DefaultsUnderHome(self):
        # Arrange
        with mock.patch("os.path.expanduser", lambda p: p.replace("~", "/home/u")):
            # Act / Assert
            self.assertEqual(cache.cache_dir({}), "/home/u/.cache/mpfreezer")


class CheckRefTest(unittest.TestCase):

    def test_TagsBranchesAndCommits_Pass(self):
        # Act / Assert — no exception
        for ref in ("v1.29.0", "master", "feature/x-y", _SHA):
            cache.check_ref(ref)

    def test_OddRefs_AreRefused(self):
        # Act / Assert — they'd be handed to git and used in a ref name
        for ref in ("-v", "a..b", "x:y", "a b", "x/", "x.lock", ""):
            with self.assertRaises(cache.CacheError, msg=ref):
                cache.check_ref(ref)


class RepoKeyTest(unittest.TestCase):

    def test_SameRepoSpelledDifferently_IsOneKey(self):
        # Act / Assert
        self.assertEqual(cache.repo_key(_FORK + ".git"), cache.repo_key(_FORK))
        self.assertEqual(cache.repo_key(_FORK + "/"), cache.repo_key(_FORK))

    def test_DifferentRepos_DifferentKeys(self):
        # Act / Assert
        self.assertNotEqual(cache.repo_key(_FORK), cache.repo_key(_UPSTREAM))

    def test_FetchedRef_IsUnderTheRepoKey(self):
        # Act / Assert
        self.assertEqual(cache.fetched_ref(_FORK, "master"),
                         "refs/mpfreezer/{}/master".format(cache.repo_key(_FORK)))


class EnsureRepoTest(CacheTestCase):

    def test_New_InitsABareRepo(self):
        # Arrange
        git = FakeGit()

        # Act
        repo = cache.ensure_repo(self.root, git)

        # Assert
        self.assertEqual(repo, os.path.join(self.root, "micropython.git"))
        self.assertEqual(git.calls, [["init", "--bare", "--quiet", repo]])

    def test_Existing_IsLeftAlone(self):
        # Arrange
        cache.ensure_repo(self.root, FakeGit())
        git = FakeGit()

        # Act
        cache.ensure_repo(self.root, git)

        # Assert
        self.assertEqual(git.calls, [])


class ResolveCommitTest(CacheTestCase):

    def test_FetchesTheRefIntoItsOwnLocalRefAndPeelsIt(self):
        # Arrange
        git = FakeGit()

        # Act
        sha = cache.resolve_commit(self.root, "v1.29.0", git)

        # Assert
        self.assertEqual(sha, _SHA)
        local = "refs/mpfreezer/{}/v1.29.0".format(_KEY)
        self.assertEqual(git.ran("fetch")[0][-2:], [_UPSTREAM, "+v1.29.0:" + local])
        self.assertIn("--depth", git.ran("fetch")[0])
        self.assertEqual(git.ran("rev-parse")[0][-1], local + "^{commit}")

    def test_Fork_IsFetchedFromItsUrlIntoItsOwnRefs(self):
        # Arrange
        git = FakeGit()

        # Act
        cache.resolve_commit(self.root, "master", git, source=_FORK)

        # Assert — upstream's master doesn't land on the same ref
        self.assertEqual(git.ran("fetch")[0][-2:],
                         [_FORK, "+master:" + cache.fetched_ref(_FORK, "master")])

    def test_Tag_IsKeptUnderRefsTagsForTheVersionBanner(self):
        # Arrange — annotated or lightweight, FETCH_HEAD says "tag"
        git = FakeGit(kind="tag")

        # Act
        cache.resolve_commit(self.root, "v1.29.0-fix.3", git, source=_FORK)

        # Assert — MicroPython's `git describe --tags` only looks in refs/tags/
        local = cache.fetched_ref(_FORK, "v1.29.0-fix.3")
        self.assertEqual(git.ran("update-ref"),
                         [["update-ref", "refs/tags/v1.29.0-fix.3", local]])

    def test_TagMovedByAnotherRepo_Warns(self):
        # Arrange — upstream's v1.29.0 is already in refs/tags; the fork's differs
        local = cache.fetched_ref(_FORK, "v1.29.0")
        git = FakeGit(kind="tag", refs={"refs/tags/v1.29.0": "a" * 40, local: "b" * 40})

        # Act
        cache.resolve_commit(self.root, "v1.29.0", git, log=self.log.append, source=_FORK)

        # Assert — the build of the moment still gets its tag
        self.assertEqual(len(self.log), 1)
        self.assertIn("moved from aaaaaaaaaaaa to bbbbbbbbbbbb", self.log[0])
        self.assertEqual(git.refs["refs/tags/v1.29.0"], "b" * 40)

    def test_TagFetchedAgainUnmoved_IsQuiet(self):
        # Arrange
        local = cache.fetched_ref(_UPSTREAM, "v1.29.0")
        git = FakeGit(kind="tag", refs={"refs/tags/v1.29.0": _SHA, local: _SHA})

        # Act
        cache.resolve_commit(self.root, "v1.29.0", git, log=self.log.append)

        # Assert
        self.assertEqual(self.log, [])

    def test_Branch_IsNotMadeATag(self):
        # Arrange
        git = FakeGit(kind="branch")

        # Act
        cache.resolve_commit(self.root, "master", git)

        # Assert
        self.assertEqual(git.ran("update-ref"), [])

    def test_Offline_UsesTheRefFetchedBeforeAndWarns(self):
        # Arrange
        git = FakeGit(fail={"fetch"})

        # Act
        sha = cache.resolve_commit(self.root, "v1.29.0", git, log=self.log.append)

        # Assert
        self.assertEqual(sha, _SHA)
        self.assertEqual(len(self.log), 1)
        self.assertIn("fetched before", self.log[0])

    def test_OfflineWithARefFromBeforeForks_UsesItForUpstream(self):
        # Arrange — fetched before refs were keyed by repo
        git = FakeGit(fail={"fetch"}, refs={"refs/mpfreezer/v1.29.0": _SHA})

        # Act
        sha = cache.resolve_commit(self.root, "v1.29.0", git, log=self.log.append)

        # Assert
        self.assertEqual(sha, _SHA)

    def test_OfflineWithARefFromBeforeForks_IsNotAFork(self):
        # Arrange — that ref was upstream's
        git = FakeGit(fail={"fetch"}, refs={"refs/mpfreezer/v1.29.0": _SHA})

        # Act / Assert
        with self.assertRaises(cache.CacheError) as caught:
            cache.resolve_commit(self.root, "v1.29.0", git, source=_FORK)
        self.assertIn("from " + _FORK, str(caught.exception))

    def test_OfflineAndNeverFetched_Raises(self):
        # Arrange
        git = FakeGit(fail={"fetch", "rev-parse"})

        # Act / Assert
        with self.assertRaises(cache.CacheError) as caught:
            cache.resolve_commit(self.root, "v1.29.0", git)
        self.assertIn("isn't cached", str(caught.exception))


_TIP = "1" * 40
_MID = "2" * 40
_REL = "3" * 40


def _listing(*pairs):
    """ls-remote output for (sha, refname) pairs."""
    return "".join("{}\t{}\n".format(sha, name) for sha, name in pairs)


class ReachATagTest(CacheTestCase):
    """A branch or commit is fetched back to a release tag, so the banner names
    a version (v1.29.0-7.g<hash>), not a bare commit."""

    def _git(self, histories, remote_tags=None, refs=None, fail=(), ref="master",
             source=_UPSTREAM):
        # rev-parse knows only *refs*: the fetched branch, and no tags unless given
        refs = refs if refs is not None else {cache.fetched_ref(source, ref): _TIP}
        return FakeGit(sha=_TIP, kind="branch", histories=histories, refs=refs, fail=fail,
                       remote_tags=remote_tags if remote_tags is not None else
                       {_UPSTREAM: _listing((_REL, "refs/tags/v1.29.0"))})

    def test_TagInTheFirstFetch_IsKeptWithoutDeepening(self):
        # Arrange
        git = self._git([[_TIP, _REL]])

        # Act
        cache.resolve_commit(self.root, "master", git, log=self.log.append)

        # Assert
        self.assertEqual(git.deepened, 0)
        self.assertEqual(git.ran("update-ref"), [["update-ref", "refs/tags/v1.29.0", _REL]])

    def test_TagFurtherBack_DeepensUntilItsThere(self):
        # Arrange
        git = self._git([[_TIP], [_TIP, _MID], [_TIP, _MID, _REL]])

        # Act
        sha = cache.resolve_commit(self.root, "master", git, log=self.log.append)

        # Assert
        self.assertEqual(sha, _TIP)
        self.assertEqual(git.deepened, 2)
        self.assertEqual([c[c.index("--deepen") + 1] for c in git.ran("fetch") if "--deepen" in c],
                         ["50", "200"])
        self.assertEqual(git.ran("update-ref"), [["update-ref", "refs/tags/v1.29.0", _REL]])
        self.assertEqual(self.log, [])

    def test_AskedForReleaseTagsOnly(self):
        # Arrange
        git = self._git([[_TIP, _REL]])

        # Act
        cache.resolve_commit(self.root, "master", git, log=self.log.append)

        # Assert — the tags makeversionhdr.py's `git describe --match` takes
        self.assertEqual(git.ran("ls-remote"), [["ls-remote", "--tags", _UPSTREAM, "v[1-9].*"]])

    def test_AnnotatedTag_UsesItsPeeledCommit(self):
        # Arrange — the tag object's sha first, then the commit it names
        tags = {_UPSTREAM: _listing(("a" * 40, "refs/tags/v1.29.0"),
                                    (_REL, "refs/tags/v1.29.0^{}"))}
        git = self._git([[_TIP, _REL]], remote_tags=tags)

        # Act
        cache.resolve_commit(self.root, "master", git, log=self.log.append)

        # Assert
        self.assertEqual(git.ran("update-ref"), [["update-ref", "refs/tags/v1.29.0", _REL]])

    def test_Fork_ListsUpstreamToo_AndItsOwnTagWins(self):
        # Arrange — a fork may not carry upstream's tags; on one commit, its own wins
        tags = {_FORK: _listing((_TIP, "refs/tags/v1.29.0-outhouse.1")),
                _UPSTREAM: _listing((_TIP, "refs/tags/v1.29.0-other"),
                                    (_REL, "refs/tags/v1.29.0"))}
        git = self._git([[_TIP, _MID, _REL]], remote_tags=tags, ref="develop-1.29",
                        source=_FORK)

        # Act
        cache.resolve_commit(self.root, "develop-1.29", git, log=self.log.append, source=_FORK)

        # Assert
        self.assertEqual([c[2] for c in git.ran("ls-remote")], [_UPSTREAM, _FORK])
        self.assertEqual(git.ran("update-ref"),
                         [["update-ref", "refs/tags/v1.29.0-outhouse.1", _TIP],
                          ["update-ref", "refs/tags/v1.29.0", _REL]])

    def test_TagAlreadyInRefsTags_IsNotMoved(self):
        # Arrange
        local = cache.fetched_ref(_UPSTREAM, "master")
        git = self._git([[_TIP, _REL]], refs={local: _TIP, "refs/tags/v1.29.0": _REL})

        # Act
        cache.resolve_commit(self.root, "master", git, log=self.log.append)

        # Assert
        self.assertEqual(git.ran("update-ref"), [])

    def test_NoTagWithinReach_NotesItAndBuildsAnyway(self):
        # Arrange
        git = self._git([[_TIP], [_TIP, _MID]])

        # Act
        sha = cache.resolve_commit(self.root, "master", git, log=self.log.append)

        # Assert — every step tried, then the bare commit, as before
        self.assertEqual(sha, _TIP)
        self.assertEqual(git.deepened, 3)
        self.assertEqual(git.ran("update-ref"), [])
        self.assertEqual(len(self.log), 1)
        self.assertIn("No release tag within 1251 commits", self.log[0])

    def test_NoTagsListed_DeepensNothing(self):
        # Arrange
        git = self._git([[_TIP]], remote_tags={})

        # Act
        cache.resolve_commit(self.root, "master", git, log=self.log.append)

        # Assert
        self.assertEqual(git.ran("rev-list"), [])
        self.assertEqual(git.deepened, 0)

    def test_TagsCantBeListed_WarnsAndBuildsAnyway(self):
        # Arrange
        git = self._git([[_TIP]], fail={"ls-remote"})

        # Act
        sha = cache.resolve_commit(self.root, "master", git, log=self.log.append)

        # Assert
        self.assertEqual(sha, _TIP)
        self.assertEqual(git.deepened, 0)
        self.assertIn("couldn't list", self.log[0])

    def test_DeepenFails_WarnsAndBuildsAnyway(self):
        # Arrange
        git = self._git([[_TIP]], fail={"deepen"})

        # Act
        sha = cache.resolve_commit(self.root, "master", git, log=self.log.append)

        # Assert
        self.assertEqual(sha, _TIP)
        self.assertEqual(git.ran("update-ref"), [])
        self.assertIn("couldn't fetch", self.log[0])

    def test_Tag_IsNotReachedFor(self):
        # Arrange
        git = FakeGit(kind="tag")

        # Act
        cache.resolve_commit(self.root, "v1.29.0", git, log=self.log.append)

        # Assert — a tag names itself
        self.assertEqual(git.ran("ls-remote"), [])


class FetchedATagTest(CacheTestCase):

    def _fetch_head(self, text):
        with open(os.path.join(self.root, "FETCH_HEAD"), "w") as f:
            f.write(text)

    def test_TagLine_IsATag(self):
        # Arrange — as git wrote it for the fork's lightweight tag
        self._fetch_head(_SHA + "\t\ttag 'v1.29.0-fix.3' of " + _FORK + "\n")

        # Act / Assert
        self.assertTrue(cache.fetched_a_tag(self.root, "v1.29.0-fix.3"))

    def test_BranchLine_IsNot(self):
        # Arrange
        self._fetch_head(_SHA + "\t\tbranch 'master' of " + _FORK + "\n")

        # Act / Assert
        self.assertFalse(cache.fetched_a_tag(self.root, "master"))

    def test_AnotherRefsTag_IsNot(self):
        # Arrange
        self._fetch_head(_SHA + "\t\ttag 'v1.29.0-fix.3' of " + _FORK + "\n")

        # Act / Assert
        self.assertFalse(cache.fetched_a_tag(self.root, "v1.29.0"))

    def test_NoFetchHead_IsNot(self):
        # Act / Assert
        self.assertFalse(cache.fetched_a_tag(self.root, "v1.29.0"))


class CachedCommitTest(CacheTestCase):

    def test_NoRepo_IsNoneWithoutRunningGit(self):
        # Arrange
        git = FakeGit()

        # Act / Assert
        self.assertIsNone(cache.cached_commit(self.root, "v1.29.0", git))
        self.assertEqual(git.calls, [])

    def test_FetchedBefore_IsItsCommit(self):
        # Arrange
        cache.ensure_repo(self.root, FakeGit())

        # Act / Assert
        self.assertEqual(cache.cached_commit(self.root, "v1.29.0", FakeGit()), _SHA)

    def test_NeverFetched_IsNone(self):
        # Arrange
        cache.ensure_repo(self.root, FakeGit())

        # Act / Assert
        self.assertIsNone(cache.cached_commit(self.root, "v1.29.0",
                                              FakeGit(fail={"rev-parse"})))


class EnsureWorktreeTest(CacheTestCase):

    def test_New_AddsADetachedWorktreeNamedByCommit(self):
        # Arrange
        git = FakeGit()

        # Act
        path = cache.ensure_worktree(self.root, _SHA, git)

        # Assert
        self.assertEqual(path, os.path.join(self.root, "worktrees", _SHA))
        self.assertEqual(git.ran("worktree", "add")[0],
                         ["worktree", "add", "--quiet", "--detach", path, _SHA])

    def test_Existing_IsReused(self):
        # Arrange
        cache.ensure_worktree(self.root, _SHA, FakeGit())
        git = FakeGit()

        # Act
        cache.ensure_worktree(self.root, _SHA, git)

        # Assert
        self.assertEqual(git.calls, [])

    def test_HalfMade_IsReplaced(self):
        # Arrange — a dir with no .git, left by an interrupted add
        path = cache.worktree_dir(self.root, _SHA)
        os.makedirs(os.path.join(path, "py"))
        git = FakeGit()

        # Act
        cache.ensure_worktree(self.root, _SHA, git)

        # Assert
        self.assertFalse(os.path.exists(os.path.join(path, "py")))
        self.assertEqual(len(git.ran("worktree", "add")), 1)


class CleanWorktreeTest(CacheTestCase):

    def test_Clean_RunsNoReset(self):
        # Arrange
        git = FakeGit(status="")

        # Act
        changed = cache.clean_worktree("/w", git, log=self.log.append)

        # Assert
        self.assertEqual(changed, [])
        self.assertEqual(git.ran("-C", "/w", "reset"), [])
        self.assertEqual(self.log, [])

    def test_ModifiedTrackedFile_IsRestoredAndNamed(self):
        # Arrange — what a failed esp32 configure leaves behind
        git = FakeGit(status=" M ports/esp32/lockfiles/dependencies.lock.esp32p4\n")

        # Act
        changed = cache.clean_worktree("/w", git, log=self.log.append)

        # Assert
        self.assertEqual(changed, ["ports/esp32/lockfiles/dependencies.lock.esp32p4"])
        self.assertEqual(git.ran("-C", "/w", "reset"),
                         [["-C", "/w", "reset", "--hard", "--quiet", "HEAD"]])
        self.assertIn("dependencies.lock.esp32p4", self.log[0])

    def test_StatusLooksOnlyAtTrackedFiles(self):
        # Arrange
        git = FakeGit()

        # Act
        cache.clean_worktree("/w", git, log=self.log.append)

        # Assert — build dirs and submodules aren't the version's business
        status = git.ran("-C", "/w", "status")[0]
        self.assertIn("--untracked-files=no", status)
        self.assertIn("--ignore-submodules=all", status)


class IndexTest(CacheTestCase):

    def test_Unrecorded_HasDefaults(self):
        # Act / Assert
        self.assertEqual(cache.read_index(self.root, _SHA), {"refs": [], "last_used": 0})

    def test_RecordUse_AddsEachRepoAndRefOnceAndUpdatesTheTime(self):
        # Arrange
        os.makedirs(os.path.join(self.root, "worktrees"))

        # Act
        cache.record_use(self.root, _SHA, "v1.29.0", now=10)
        cache.record_use(self.root, _SHA, "master", now=20, source=_FORK)
        cache.record_use(self.root, _SHA, "v1.29.0", now=30)

        # Assert
        self.assertEqual(cache.read_index(self.root, _SHA),
                         {"refs": [{"repo": _UPSTREAM, "ref": "v1.29.0"},
                                   {"repo": _FORK, "ref": "master"}],
                          "last_used": 30})

    def test_RefsRecordedBeforeForks_AreUpstreams(self):
        # Arrange
        os.makedirs(os.path.join(self.root, "worktrees"))
        with open(cache.worktree_dir(self.root, _SHA) + ".json", "w") as f:
            f.write('{"refs": ["v1.29.0"], "last_used": 5}')

        # Act / Assert
        self.assertEqual(cache.read_index(self.root, _SHA)["refs"],
                         [{"repo": _UPSTREAM, "ref": "v1.29.0"}])

    def test_DescribeRef_NamesTheRepoUnlessUpstream(self):
        # Act / Assert
        self.assertEqual(cache.describe_ref({"repo": _UPSTREAM + ".git", "ref": "v1.29.0"}),
                         "v1.29.0")
        self.assertEqual(cache.describe_ref({"repo": _FORK, "ref": "fix"}),
                         "fix ({})".format(_FORK))


class LockedTest(CacheTestCase):

    @unittest.skipUnless(cache.fcntl, "needs fcntl")
    def test_HeldLock_IsBusyWithoutBlocking(self):
        # Arrange
        path = os.path.join(self.root, "x.lock")

        # Act / Assert
        with cache.locked(path):
            with self.assertRaises(cache.CacheBusy):
                with cache.locked(path, blocking=False):
                    pass

    def test_ReleasedLock_CanBeTakenAgain(self):
        # Arrange
        path = os.path.join(self.root, "x.lock")
        with cache.locked(path):
            pass

        # Act / Assert — no exception
        with cache.locked(path, blocking=False):
            pass


class CheckoutTest(CacheTestCase):

    def test_YieldsTheWorktreeAndRecordsTheRef(self):
        # Arrange
        git = FakeGit()

        # Act
        with cache.checkout(self.root, "v1.29.0", git, log=self.log.append) as (sha, path):
            seen = (sha, path, os.path.exists(os.path.join(path, ".git")))

        # Assert
        self.assertEqual(seen, (_SHA, cache.worktree_dir(self.root, _SHA), True))
        self.assertEqual(cache.read_index(self.root, _SHA)["refs"],
                         [{"repo": _UPSTREAM, "ref": "v1.29.0"}])

    def test_RestoresADirtyWorktreeBeforeTheBuild(self):
        # Arrange
        git = FakeGit(status=" M py/x.c\n")

        # Act
        with cache.checkout(self.root, "v1.29.0", git, log=self.log.append) as (_, path):
            resets = git.ran("-C", path, "reset")

        # Assert
        self.assertEqual(len(resets), 1)

    def test_Fork_RecordsItsRepo(self):
        # Act
        with cache.checkout(self.root, "fix", FakeGit(), log=self.log.append, source=_FORK):
            pass

        # Assert
        self.assertEqual(cache.read_index(self.root, _SHA)["refs"],
                         [{"repo": _FORK, "ref": "fix"}])

    @unittest.skipUnless(cache.fcntl, "needs fcntl")
    def test_HoldsTheWorktreeLockForTheBuild(self):
        # Act / Assert — prune can't take it while the build runs
        with cache.checkout(self.root, "v1.29.0", FakeGit(), log=self.log.append):
            with self.assertRaises(cache.CacheBusy):
                with cache.locked(cache.worktree_dir(self.root, _SHA) + ".lock",
                                  blocking=False):
                    pass


class EntriesAndPruneTest(CacheTestCase):

    def _worktree(self, sha, ref, last_used):
        os.makedirs(cache.worktree_dir(self.root, sha))
        cache.record_use(self.root, sha, ref, now=last_used)

    def test_Entries_LeastRecentlyUsedFirst(self):
        # Arrange
        self._worktree("a" * 40, "v1.29.0", 200)
        self._worktree("b" * 40, "v1.28.0", 100)

        # Act
        found = cache.entries(self.root)

        # Assert — index and lock files aren't entries
        self.assertEqual([e["sha"] for e in found], ["b" * 40, "a" * 40])
        self.assertEqual(found[0]["refs"], [{"repo": _UPSTREAM, "ref": "v1.28.0"}])

    def test_Entries_NoCache_IsEmpty(self):
        # Act / Assert
        self.assertEqual(cache.entries(os.path.join(self.root, "nope")), [])

    def test_PruneOlderThan_RemovesOnlyTheStaleOnes(self):
        # Arrange
        self._worktree("a" * 40, "v1.29.0", 1000)
        self._worktree("b" * 40, "v1.28.0", 100)
        git = FakeGit()

        # Act
        removed = cache.prune(self.root, older_than=500, git=git, now=1100)

        # Assert
        self.assertEqual(removed, ["b" * 40])
        self.assertEqual([e["sha"] for e in cache.entries(self.root)], ["a" * 40])
        self.assertEqual(git.ran("worktree", "remove")[0][-1],
                         cache.worktree_dir(self.root, "b" * 40))
        self.assertFalse(os.path.exists(cache.worktree_dir(self.root, "b" * 40) + ".json"))

    def test_PruneAll_RemovesEverything(self):
        # Arrange
        self._worktree("a" * 40, "v1.29.0", 1000)

        # Act
        removed = cache.prune(self.root, git=FakeGit())

        # Assert
        self.assertEqual(removed, ["a" * 40])
        self.assertEqual(cache.entries(self.root), [])

    @unittest.skipUnless(cache.fcntl, "needs fcntl")
    def test_Prune_SkipsAWorktreeInUse(self):
        # Arrange
        self._worktree("a" * 40, "v1.29.0", 1000)
        log = []

        # Act
        with cache.locked(cache.worktree_dir(self.root, "a" * 40) + ".lock"):
            removed = cache.prune(self.root, git=FakeGit(), log=log.append)

        # Assert
        self.assertEqual(removed, [])
        self.assertEqual(len(cache.entries(self.root)), 1)
        self.assertIn("a build is using it", log[0])


if __name__ == "__main__":
    unittest.main()
