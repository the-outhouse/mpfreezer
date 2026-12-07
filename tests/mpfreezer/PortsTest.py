import unittest
from unittest import mock

from mpfreezer import ports

# Trimmed from micropython v1.28.0 ports/esp32/lockfiles/dependencies.lock.esp32.
# The `- name: idf` entries are other components' requirements, not the IDF pin.
_LOCKFILE = (
    "dependencies:\n"
    "  espressif/lan867x:\n"
    "    dependencies:\n"
    "    - name: idf\n"
    "      require: private\n"
    "      version: '>=5.3'\n"
    "    version: 1.0.3\n"
    "  idf:\n"
    "    source:\n"
    "      type: idf\n"
    "    version: 5.5.1\n"
    "direct_dependencies:\n"
    "- idf\n"
    "version: 2.0.0\n"
)

# From micropython v1.28.0 .github/workflows/ports_esp32.yml.
_CI = (
    "env:\n"
    "   IDF_OLDEST_VER: &oldest \"v5.3\"\n"
    "   IDF_NEWEST_VER: &newest \"v5.5.1\"\n"
)

_BOARD_JSON = '{\n    "mcu": "esp32",\n    "product": "ESP32"\n}\n'


class FakeFetch:
    """Serves repo files at a ref from a dict; records what was asked for."""

    def __init__(self, files):
        self.files = files
        self.calls = []

    def __call__(self, ref, path):
        self.calls.append((ref, path))
        return self.files.get(path)


class IdfFromLockfileTest(unittest.TestCase):

    def test_ReadsTheTopLevelIdfPin(self):
        # Act
        version = ports.idf_from_lockfile(_LOCKFILE)

        # Assert — not another component's '>=5.3' requirement
        self.assertEqual(version, "v5.5.1")

    def test_NoIdfEntry_ReturnsNone(self):
        # Arrange
        text = "dependencies:\n  espressif/mdns:\n    version: 1.1.0\n"

        # Act
        version = ports.idf_from_lockfile(text)

        # Assert
        self.assertIsNone(version)


class IdfFromCiTest(unittest.TestCase):

    def test_ReadsNewestVersionWithAnchor(self):
        # Act
        version = ports.idf_from_ci(_CI)

        # Assert
        self.assertEqual(version, "v5.5.1")

    def test_ReadsNewestVersionWithoutAnchor(self):
        # Arrange
        text = "env:\n  IDF_NEWEST_VER: 'v5.4.2'\n"

        # Act
        version = ports.idf_from_ci(text)

        # Assert
        self.assertEqual(version, "v5.4.2")

    def test_NoNewestVersion_ReturnsNone(self):
        # Act
        version = ports.idf_from_ci("env:\n  IDF_VER: v5.0\n")

        # Assert
        self.assertIsNone(version)


class McuTest(unittest.TestCase):

    def test_ReadsTheMcu(self):
        # Act
        mcu = ports.mcu_from_board_json(_BOARD_JSON)

        # Assert
        self.assertEqual(mcu, "esp32")

    def test_NoMcu_ReturnsNone(self):
        # Act
        mcu = ports.mcu_from_board_json('{"product": "x"}')

        # Assert
        self.assertIsNone(mcu)


class ResolveImageTest(unittest.TestCase):

    _ESP32_FILES = {
        "ports/esp32/boards/ESP32_GENERIC/board.json": _BOARD_JSON,
        "ports/esp32/lockfiles/dependencies.lock.esp32": _LOCKFILE,
        ".github/workflows/ports_esp32.yml": _CI.replace("v5.5.1", "v5.9.9"),
    }

    def test_ExplicitImage_WinsWithoutFetching(self):
        # Arrange
        fetch = FakeFetch({})

        # Act
        image, how = ports.resolve_image(
            "esp32", "ESP32_GENERIC", None, "v1.28.0", "my/idf:custom", fetch=fetch)

        # Assert
        self.assertEqual(image, "my/idf:custom")
        self.assertEqual(fetch.calls, [])

    def test_Esp32_UsesTheLockfileForTheBoardsMcu(self):
        # Arrange
        fetch = FakeFetch(self._ESP32_FILES)

        # Act
        image, how = ports.resolve_image(
            "esp32", "ESP32_GENERIC", None, "v1.28.0", None, fetch=fetch)

        # Assert — the lockfile wins over the CI workflow's newest version
        self.assertEqual(image, "docker.io/espressif/idf:v5.5.1")
        self.assertIn("dependencies.lock.esp32", how)
        self.assertIn(("v1.28.0", "ports/esp32/boards/ESP32_GENERIC/board.json"),
                      fetch.calls)

    def test_Esp32_NoLockfile_FallsBackToCi(self):
        # Arrange
        files = dict(self._ESP32_FILES)
        del files["ports/esp32/lockfiles/dependencies.lock.esp32"]
        fetch = FakeFetch(files)

        # Act
        image, how = ports.resolve_image(
            "esp32", "ESP32_GENERIC", None, "v1.27.0", None, fetch=fetch)

        # Assert
        self.assertEqual(image, "docker.io/espressif/idf:v5.9.9")
        self.assertIn("ports_esp32.yml", how)

    def test_Esp32_NeitherSource_RaisesAskingForImage(self):
        # Arrange — an older ref with no lockfiles and no IDF_NEWEST_VER
        fetch = FakeFetch({"ports/esp32/boards/ESP32_GENERIC/board.json": _BOARD_JSON})

        # Act / Assert
        with self.assertRaises(ports.PortError) as caught:
            ports.resolve_image("esp32", "ESP32_GENERIC", None, "v1.20.0", None,
                                fetch=fetch)
        self.assertIn("image:", str(caught.exception))
        self.assertIn("v1.20.0", str(caught.exception))

    def test_Esp32_UnknownBoard_RaisesNamingIt(self):
        # Arrange — no board.json at that ref
        fetch = FakeFetch({})

        # Act / Assert
        with self.assertRaises(ports.PortError) as caught:
            ports.resolve_image("esp32", "NOPE", None, "v1.28.0", None, fetch=fetch)
        self.assertIn("NOPE", str(caught.exception))

    def test_Rp2_UsesTheArmImageWithoutFetching(self):
        # Arrange
        fetch = FakeFetch({})

        # Act
        image, _ = ports.resolve_image("rp2", "RPI_PICO2", None, "v1.28.0", None,
                                       fetch=fetch)

        # Assert
        self.assertEqual(image, "docker.io/micropython/build-micropython-arm:trixie")
        self.assertEqual(fetch.calls, [])

    def test_Rp2RiscvVariant_UsesItsOwnImage(self):
        # Act
        image, _ = ports.resolve_image("rp2", "RPI_PICO2", "RISCV", "v1.28.0", None,
                                       fetch=FakeFetch({}))

        # Assert
        self.assertEqual(image, "docker.io/micropython/build-micropython-rp2350riscv:latest")

    def test_UnknownPort_Raises(self):
        # Act / Assert
        with self.assertRaises(ports.PortError):
            ports.resolve_image("nrf", "PCA10040", None, "v1.28.0", None,
                                fetch=FakeFetch({}))


class Esp32FlashTargetTest(unittest.TestCase):

    def test_ReadsTheMcuAndTheFlashOffset(self):
        # Arrange — as ESP32_GENERIC_C5's board.json has it
        fetch = FakeFetch({"ports/esp32/boards/ESP32_GENERIC_C5/board.json":
                           '{"mcu": "esp32c5", "deploy_options": {"flash_offset": "0x2000"}}'})

        # Act / Assert
        self.assertEqual(ports.esp32_flash_target("ESP32_GENERIC_C5", "v1.28.0", fetch),
                         ("esp32c5", "0x2000"))

    def test_ZeroOffset_IsSpelledAsHex(self):
        # Arrange — the S3's board.json says "0"
        fetch = FakeFetch({"ports/esp32/boards/ESP32_GENERIC_S3/board.json":
                           '{"mcu": "esp32s3", "deploy_options": {"flash_offset": "0"}}'})

        # Act / Assert
        self.assertEqual(ports.esp32_flash_target("ESP32_GENERIC_S3", "v1.28.0", fetch),
                         ("esp32s3", "0x0"))

    def test_NoOffset_IsNone(self):
        # Arrange
        fetch = FakeFetch({"ports/esp32/boards/X/board.json": '{"mcu": "esp32"}'})

        # Act / Assert
        self.assertEqual(ports.esp32_flash_target("X", "v1.28.0", fetch), ("esp32", None))


class Esp32McuTest(unittest.TestCase):

    def test_ReadsTheBoardJson(self):
        # Arrange
        fetch = FakeFetch({"ports/esp32/boards/ESP32_GENERIC_S3/board.json":
                           '{"mcu": "esp32s3"}'})

        # Act / Assert
        self.assertEqual(ports.esp32_mcu("ESP32_GENERIC_S3", "v1.28.0", fetch), "esp32s3")

    def test_NoBoard_Raises(self):
        # Act / Assert
        with self.assertRaises(ports.PortError):
            ports.esp32_mcu("NOPE", "v1.28.0", FakeFetch({}))


class ReadFromCheckoutTest(unittest.TestCase):

    def setUp(self):
        import tempfile
        self.tree = tempfile.mkdtemp(prefix="freeze-ports-test-")

    def test_ReadsAFileInTheTree(self):
        # Arrange
        import os
        os.makedirs(os.path.join(self.tree, "ports/esp32"))
        with open(os.path.join(self.tree, "ports/esp32/x.txt"), "w") as f:
            f.write("hi")

        # Act / Assert — the ref is ignored: the tree is what it is
        self.assertEqual(ports.read_from_checkout(self.tree)("any", "ports/esp32/x.txt"), "hi")

    def test_MissingFile_IsNone(self):
        # Act / Assert — like a 404 from GitHub
        self.assertIsNone(ports.read_from_checkout(self.tree)("any", "ports/nope/board.json"))


class RepoTest(unittest.TestCase):

    def test_UrlsAreNotLocal(self):
        # Act / Assert
        for repo in ("https://github.com/example/mp", "git@github.com:example/mp.git",
                     "ssh://git@example.org/mp", "file:///srv/mp", "host:mp"):
            self.assertFalse(ports.is_local_repo(repo), repo)

    def test_PathsAreLocal(self):
        # Act / Assert
        for repo in ("/home/u/mp", "../mp", "mp", "C:\\src\\mp"):
            self.assertTrue(ports.is_local_repo(repo), repo)

    def test_SshRepos(self):
        # Act / Assert
        for repo in ("git@github.com:example/mp.git", "ssh://git@example.org/mp",
                     "host:mp"):
            self.assertTrue(ports.is_ssh_repo(repo), repo)
        for repo in ("https://github.com/example/mp", "git://example.org/mp",
                     "file:///srv/mp", "/home/u/mp", "C:\\src\\mp"):
            self.assertFalse(ports.is_ssh_repo(repo), repo)

    def test_GithubRepo_HttpsAndSsh(self):
        # Act / Assert
        for repo in ("https://github.com/example/mp", "https://github.com/example/mp.git/",
                     "git@github.com:example/mp.git", "ssh://git@github.com/example/mp"):
            self.assertEqual(ports.github_repo(repo), ("example", "mp"), repo)

    def test_GithubRepo_ElsewhereIsNone(self):
        # Act / Assert
        for repo in ("https://gitlab.com/example/mp", "/home/u/mp",
                     "https://github.com/example"):
            self.assertIsNone(ports.github_repo(repo), repo)

    def test_FromRepo_Fork_ReadsItsRawFiles(self):
        # Arrange
        asked = []
        def fetch(ref, path, timeout=15, repo=("micropython", "micropython")):
            asked.append((repo, ref, path))
            return "x"

        # Act
        with mock.patch("mpfreezer.ports.fetch_from_github", fetch):
            text = ports.from_repo("https://github.com/example/mp")("fix", "a/b")

        # Assert
        self.assertEqual(text, "x")
        self.assertEqual(asked, [(("example", "mp"), "fix", "a/b")])

    def test_FromRepo_Upstream_IsTheUsualFetch(self):
        # Arrange — so a fetch_from_github(ref, path, timeout) mock still fits
        asked = []
        def fetch(ref, path, timeout=15):
            asked.append((ref, path))

        # Act
        with mock.patch("mpfreezer.ports.fetch_from_github", fetch):
            ports.from_repo(ports.MICROPYTHON_REPO)("v1.29.0", "a/b")

        # Assert
        self.assertEqual(asked, [("v1.29.0", "a/b")])

    def test_FromRepo_NotGithub_RefusesSayingWhatToDo(self):
        # Act / Assert
        with self.assertRaises(ports.PortError) as caught:
            ports.from_repo("/home/u/mp")("fix", "ports/esp32/boards/X/board.json")
        self.assertIn("set image:", str(caught.exception))

    def test_FetchFromGithub_BuildsTheRawUrlForTheRepo(self):
        # Arrange
        urls = []
        def urlopen(url, timeout):
            urls.append(url)
            raise ports.urllib.error.HTTPError(url, 404, "nope", None, None)

        # Act
        with mock.patch("urllib.request.urlopen", urlopen):
            result = ports.fetch_from_github("fix", "a/b", repo=("example", "mp"))

        # Assert
        self.assertIsNone(result)
        self.assertEqual(urls, ["https://raw.githubusercontent.com/example/mp/fix/a/b"])


class BaseManifestSourceTest(unittest.TestCase):

    def test_PrefersTheBoardManifestElseThePorts(self):
        # Act
        lines = ports.base_manifest_source("rp2", "RPI_PICO2_W", "/mpy")

        # Assert
        text = "\n".join(lines)
        self.assertIn("'/mpy/ports/rp2/boards/RPI_PICO2_W/manifest.py'", text)
        self.assertIn("'$(PORT_DIR)/boards/manifest.py'", text)
        self.assertIn("os.path.exists", text)

    def test_IsValidPython(self):
        # Act
        lines = ports.base_manifest_source("esp32", "ESP32_GENERIC", "/mpy")

        # Assert — the manifest is exec()d by MicroPython's makemanifest
        compile("\n".join(lines), "manifest.py", "exec")

    def test_UnknownPort_Raises(self):
        # Act / Assert — better to fail than freeze without the stock _boot.py
        with self.assertRaises(ports.PortError):
            ports.base_manifest_source("nrf", "PCA10040", "/mpy")


class ArtifactTest(unittest.TestCase):

    def test_KnownPorts(self):
        # Act / Assert
        self.assertEqual(ports.artifact("esp32"), "firmware.bin")
        self.assertEqual(ports.artifact("rp2"), "firmware.uf2")

    def test_UnknownPort_Raises(self):
        # Act / Assert
        with self.assertRaises(ports.PortError):
            ports.artifact("nrf")


if __name__ == "__main__":
    unittest.main()
