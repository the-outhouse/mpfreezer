import os
import tempfile
import unittest
from unittest import mock

from mpfreezer import cache

_SHA = "0123456789abcdef0123456789abcdef01234567"


class FakeGit:
    """Records git calls; answers rev-parse with a commit and cat-file -t with
    *kind* (what the fetched ref names); can fail a subcommand."""

    def __init__(self, sha=_SHA, fail=(), make_worktree=True, kind="commit"):
        self.sha = sha
        self.kind = kind
        self.fail = set(fail)
        self.make_worktree = make_worktree
        self.calls = []

    def __call__(self, args, git_dir=None):
        self.calls.append(list(args))
        if args[0] in self.fail:
            raise cache.CacheError("git {}: offline".format(args[0]))
        if args[0] == "init":
            os.makedirs(args[-1], exist_ok=True)
            open(os.path.join(args[-1], "HEAD"), "w").close()
        if args[:2] == ["worktree", "add"] and self.make_worktree:
            path = args[-2]
            os.makedirs(path)
            open(os.path.join(path, ".git"), "w").close()
        if args[0] == "rev-parse":
            return self.sha + "\n"
        if args[0] == "cat-file":
            return self.kind + "\n"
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
        self.assertEqual(git.ran("fetch")[0][-2:],
                         ["https://github.com/micropython/micropython",
                          "+v1.29.0:refs/mpfreezer/v1.29.0"])
        self.assertIn("--depth", git.ran("fetch")[0])
        self.assertEqual(git.ran("rev-parse")[0][-1], "refs/mpfreezer/v1.29.0^{commit}")

    def test_AnnotatedTag_IsKeptUnderRefsTagsForTheVersionBanner(self):
        # Arrange
        git = FakeGit(kind="tag")

        # Act
        cache.resolve_commit(self.root, "v1.29.0", git)

        # Assert — MicroPython's `git describe --tags` only looks in refs/tags/
        self.assertEqual(git.ran("cat-file")[0], ["cat-file", "-t", "refs/mpfreezer/v1.29.0"])
        self.assertEqual(git.ran("update-ref"),
                         [["update-ref", "refs/tags/v1.29.0", "refs/mpfreezer/v1.29.0"]])

    def test_Branch_IsNotMadeATag(self):
        # Arrange
        git = FakeGit(kind="commit")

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

    def test_OfflineAndNeverFetched_Raises(self):
        # Arrange
        git = FakeGit(fail={"fetch", "rev-parse"})

        # Act / Assert
        with self.assertRaises(cache.CacheError) as caught:
            cache.resolve_commit(self.root, "v1.29.0", git)
        self.assertIn("isn't cached", str(caught.exception))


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


class IndexTest(CacheTestCase):

    def test_Unrecorded_HasDefaults(self):
        # Act / Assert
        self.assertEqual(cache.read_index(self.root, _SHA), {"refs": [], "last_used": 0})

    def test_RecordUse_AddsEachRefOnceAndUpdatesTheTime(self):
        # Arrange
        os.makedirs(os.path.join(self.root, "worktrees"))

        # Act
        cache.record_use(self.root, _SHA, "v1.29.0", now=10)
        cache.record_use(self.root, _SHA, "master", now=20)
        cache.record_use(self.root, _SHA, "v1.29.0", now=30)

        # Assert
        self.assertEqual(cache.read_index(self.root, _SHA),
                         {"refs": ["v1.29.0", "master"], "last_used": 30})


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
        self.assertEqual(cache.read_index(self.root, _SHA)["refs"], ["v1.29.0"])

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
        self.assertEqual(found[0]["refs"], ["v1.28.0"])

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
