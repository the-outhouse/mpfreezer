import os
import tempfile
import unittest
from unittest import mock

from click.testing import CliRunner

from mpfreezer import cache, cli, ports

_FULL = (
    "id: x\n"
    "freezer:\n"
    "  micropython_ref: v1.28.0\n"
    "  port: esp32\n"
    "  board: ESP32_GENERIC\n"
    "  image: docker.io/espressif/idf:v5.5.1\n"
    "  root: ../src\n"
    "  out: fw/x.bin\n"
    "  freeze:\n"
    "    - microdot\n"
    "    - lib\n"
    "other: 1\n"
)

_FLAGS = ["--ref", "v1.28.0", "--port", "esp32", "--board", "ESP32_GENERIC",
          "--image", "docker.io/espressif/idf:v5.5.1"]


def _offline(ref, path, timeout=15):
    """fetch_from_github for tests: no file exists (so no network is touched)."""
    return None


@mock.patch("mpfreezer.build.container_runtime", lambda explicit=None: "podman")
class BuilderCliTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="freeze-cli-test-")
        self.configs = os.path.join(self.tmp, "configs")
        os.makedirs(self.configs)
        self.path = os.path.join(self.configs, "board.yaml")
        with open(self.path, "w") as f:
            f.write(_FULL)
        # An empty cache of our own, and no GitHub, unless a test says otherwise.
        self.cache = os.path.join(self.tmp, "cache")
        for patcher in (mock.patch.dict("os.environ", {"MPFREEZER_CACHE": self.cache}),
                        mock.patch("mpfreezer.ports.fetch_from_github", _offline)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run(self, *args):
        return CliRunner().invoke(cli.main, ["build"] + list(args) + ["--manifest-only"])

    def test_FileOnly_FreezesItsListFromItsRoot(self):
        # Act
        result = self._run(self.path)

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("freeze('/project/src', 'microdot')", result.output)
        self.assertIn("-v {}:/project/src:ro".format(os.path.join(self.tmp, "src")),
                      result.output)
        self.assertIn("-v {}:/project/out".format(os.path.join(self.configs, "fw")),
                      result.output)

    def test_FreezeFlag_ReplacesTheFileList(self):
        # Act
        result = self._run(self.path, "--freeze", "lib/net")

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("freeze('/project/src', 'lib/net')", result.output)
        self.assertNotIn("'microdot'", result.output)

    def test_RefFlag_OverridesTheFile(self):
        # Act
        result = self._run(self.path, "--ref", "v1.28.1", "--no-cache")

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("--branch v1.28.1", result.output)

    def test_Default_BuildsInTheCacheWithoutCloning(self):
        # Act
        result = self._run(self.path)

        # Assert — the cache root is mounted read-write at its own path
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("-v {0}:{0} ".format(self.cache), result.output)
        self.assertNotIn("git clone", result.output)
        self.assertIn("safe.directory", result.output)
        self.assertIn("not fetched yet", result.output)

    def test_Default_ManifestOnlyFetchesNothing(self):
        # Arrange
        def no_git(*args, **kwargs):
            raise AssertionError("git ran")

        # Act
        with mock.patch("mpfreezer.cache.run_git", no_git):
            result = self._run(self.path)

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertFalse(os.path.exists(self.cache))

    def test_Default_ManifestOnlyShowsAFetchedWorktree(self):
        # Arrange — the ref was fetched before and its worktree exists
        sha = "ab" * 20
        os.makedirs(os.path.join(cache.repo_dir(self.cache)))
        open(os.path.join(cache.repo_dir(self.cache), "HEAD"), "w").close()
        os.makedirs(cache.worktree_dir(self.cache, sha))

        # Act
        with mock.patch("mpfreezer.cache.run_git", lambda args, git_dir=None: sha + "\n"):
            result = self._run(self.path)

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("commit " + sha[:12], result.output)
        self.assertIn("make -C {}/mpy-cross".format(
            cache.worktree_dir(self.cache, sha)), result.output)

    def test_NoCache_ClonesInTheContainer(self):
        # Act
        result = self._run(self.path, "--no-cache")

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("git clone --depth 1 --branch v1.28.0", result.output)
        self.assertNotIn(self.cache, result.output)

    def test_Micropython_BuildsThatCheckoutAndReadsItsFiles(self):
        # Arrange — a checkout whose board is an S3, with no image: given
        tree = os.path.join(self.tmp, "mp")
        board = os.path.join(tree, "ports/esp32/boards/ESP32_GENERIC_S3")
        os.makedirs(board)
        with open(os.path.join(board, "board.json"), "w") as f:
            f.write('{"mcu": "esp32s3"}')
        os.makedirs(os.path.join(tree, "ports/esp32/lockfiles"))
        with open(os.path.join(tree, "ports/esp32/lockfiles/dependencies.lock.esp32s3"),
                  "w") as f:
            f.write("dependencies:\n  idf:\n    version: 5.4.2\n")

        # Act
        result = self._run("--ref", "v1.28.0", "--port", "esp32",
                           "--board", "ESP32_GENERIC_S3", "--root", self.tmp,
                           "--out", os.path.join(self.tmp, "s3.bin"), "--freeze", "lib",
                           "--micropython", tree)

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("-v {0}:{0} ".format(tree), result.output)
        self.assertIn("docker.io/espressif/idf:v5.4.2 bash", result.output)
        self.assertIn("esptool --chip esp32s3", result.output)
        self.assertIn("write-flash -z 0x0 ", result.output)

    def test_NoCacheWithMicropython_IsRefused(self):
        # Act
        result = self._run(self.path, "--no-cache", "--micropython", self.tmp)

        # Assert
        self.assertEqual(result.exit_code, 1)
        self.assertIn("don't go together", result.output)

    def test_VariantFlag_ReachesTheBuildScript(self):
        # Act
        result = self._run(self.path, "--variant", "SPIRAM")

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("BOARD_VARIANT=SPIRAM", result.output)

    def test_NoFile_EverythingFromFlags(self):
        # Arrange
        out = os.path.join(self.tmp, "fw.bin")

        # Act
        result = self._run(*_FLAGS, "--root", self.tmp, "--out", out,
                           "--freeze", "lib")

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("freeze('/project/src', 'lib')", result.output)
        self.assertIn("-v {}:/project/src:ro".format(self.tmp), result.output)
        self.assertIn("-v {}:/project/out".format(self.tmp), result.output)

    def test_Rp2WithoutImage_BuildsInTheArmImage(self):
        # Act
        result = self._run("--ref", "v1.28.0", "--port", "rp2", "--board", "RPI_PICO2_W",
                           "--root", self.tmp, "--out", os.path.join(self.tmp, "p.uf2"),
                           "--freeze", "lib", "--no-cache")

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("docker.io/micropython/build-micropython-arm:trixie bash", result.output)
        self.assertIn("ports/rp2/boards/RPI_PICO2_W/manifest.py", result.output)
        self.assertIn("cp build-RPI_PICO2_W/firmware.uf2", result.output)
        self.assertIn("BOOTSEL", result.output)

    def test_Esp32WithoutImage_LooksUpTheIdfVersionForTheRef(self):
        # Arrange
        files = {
            "ports/esp32/boards/ESP32_GENERIC/board.json": '{"mcu": "esp32"}',
            "ports/esp32/lockfiles/dependencies.lock.esp32":
                "dependencies:\n  idf:\n    source:\n      type: idf\n    version: 5.5.1\n",
        }
        fetch = lambda ref, path, timeout=15: files.get(path)

        # Act
        with mock.patch("mpfreezer.ports.fetch_from_github", fetch):
            result = self._run(*[a for a in _FLAGS if "espressif" not in a and a != "--image"],
                               "--root", self.tmp, "--out", os.path.join(self.tmp, "x.bin"),
                               "--freeze", "lib", "--no-cache")

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("docker.io/espressif/idf:v5.5.1 bash", result.output)
        self.assertIn("esptool --chip esp32 --port /dev/ttyUSB0 write-flash -z 0x1000",
                      result.output)
        self.assertIn("dependencies.lock.esp32 at v1.28.0", result.output)

    def test_LookupFailure_FailsReadably(self):
        # Arrange
        def offline(ref, path, timeout=15):
            raise ports.PortError("fetching x: no network (set image: to skip this lookup)")

        # Act
        with mock.patch("mpfreezer.ports.fetch_from_github", offline):
            result = self._run(*[a for a in _FLAGS if "espressif" not in a and a != "--image"],
                               "--root", self.tmp, "--out", os.path.join(self.tmp, "x.bin"),
                               "--freeze", "lib")

        # Assert
        self.assertEqual(result.exit_code, 1)
        self.assertIn("set image:", result.output)

    def test_MissingKeys_FailNamingThem(self):
        # Act
        result = self._run("--port", "esp32", "--freeze", "lib")

        # Assert
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("micropython_ref", result.output)
        self.assertIn("board", result.output)


    def test_EscapingFreezeEntry_FailsReadably(self):
        # Act
        result = self._run(self.path, "--freeze", "../escape")

        # Assert — a ClickException message, not a traceback
        self.assertEqual(result.exit_code, 1)
        self.assertIn("stay within the root", result.output)
        self.assertIsInstance(result.exception, SystemExit)


class CacheCliTest(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="freeze-cache-cli-test-")
        patcher = mock.patch.dict("os.environ", {"MPFREEZER_CACHE": self.root})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _worktree(self, sha, ref, last_used):
        os.makedirs(cache.worktree_dir(self.root, sha))
        cache.record_use(self.root, sha, ref, now=last_used)

    def test_List_ShowsEachWorktreeWithItsRefs(self):
        # Arrange
        self._worktree("a" * 40, "v1.29.0", 2000)
        self._worktree("b" * 40, "master", 1000)

        # Act
        result = CliRunner().invoke(cli.main, ["cache", "list"])

        # Assert — least recently used first
        self.assertEqual(result.exit_code, 0, result.output)
        lines = result.output.splitlines()
        self.assertEqual(lines[0], "Cache: " + self.root)
        self.assertTrue(lines[1].startswith("b" * 12) and lines[1].endswith("master"))
        self.assertTrue(lines[2].startswith("a" * 12) and lines[2].endswith("v1.29.0"))

    def test_Prune_NeedsOlderThanOrAll(self):
        # Act
        result = CliRunner().invoke(cli.main, ["cache", "prune"])

        # Assert
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--older-than DAYS or --all", result.output)

    def test_PruneAll_RemovesEveryWorktree(self):
        # Arrange
        self._worktree("a" * 40, "v1.29.0", 2000)

        # Act
        with mock.patch("mpfreezer.cache.run_git", lambda args, git_dir=None: ""):
            result = CliRunner().invoke(cli.main, ["cache", "prune", "--all"])

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Removed 1 worktree(s): " + "a" * 12, result.output)
        self.assertEqual(cache.entries(self.root), [])


if __name__ == "__main__":
    unittest.main()
