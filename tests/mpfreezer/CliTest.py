import os
import tempfile
import unittest
from unittest import mock

from click.testing import CliRunner

from mpfreezer import cli, ports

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


@mock.patch("mpfreezer.build.container_runtime", lambda explicit=None: "podman")
class BuilderCliTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="freeze-cli-test-")
        self.configs = os.path.join(self.tmp, "configs")
        os.makedirs(self.configs)
        self.path = os.path.join(self.configs, "board.yaml")
        with open(self.path, "w") as f:
            f.write(_FULL)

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
        result = self._run(self.path, "--ref", "v1.28.1")

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("--branch v1.28.1", result.output)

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
                           "--freeze", "lib")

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
                               "--freeze", "lib")

        # Assert
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("docker.io/espressif/idf:v5.5.1 bash", result.output)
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


if __name__ == "__main__":
    unittest.main()
