import unittest
from unittest import mock

from tools.freeze import build


class ArtifactNameTest(unittest.TestCase):

    def test_Esp32_IsFirmwareBin(self):
        # Act / Assert
        self.assertEqual(build.artifact_name("esp32"), "firmware.bin")

    def test_Rp2_IsUf2(self):
        # Act / Assert — the port map knows rp2's artifact even if the image doesn't
        self.assertEqual(build.artifact_name("rp2"), "firmware.uf2")

    def test_UnknownPort_Raises(self):
        # Act / Assert
        with self.assertRaises(build.FreezeBuildError):
            build.artifact_name("nrf")


class BaseManifestTest(unittest.TestCase):

    def test_Esp32_IsThePortStockManifest(self):
        # Act / Assert — the include target that keeps _boot.py (a filesystem)
        self.assertEqual(
            build.base_manifest("esp32"), "$(PORT_DIR)/boards/manifest.py")

    def test_UnknownPort_Raises(self):
        # Act / Assert — better to fail than freeze without the stock _boot.py
        with self.assertRaises(build.FreezeBuildError):
            build.base_manifest("rp2")


class RenderBuildScriptTest(unittest.TestCase):

    def _script(self):
        return build.render_build_script(
            "esp32", "ESP32_GENERIC", "v1.28.0", "OUTHOUSE.bin")

    def test_ChecksOutTheRequestedRefAndBoard(self):
        # Act
        script = self._script()

        # Assert — the git ref and BOARD are pinned from the spec
        self.assertIn("--branch v1.28.0", script)
        self.assertIn("BOARD=ESP32_GENERIC", script)

    def test_UsesTheGeneratedFrozenManifest(self):
        # Act / Assert — FROZEN_MANIFEST points at the mounted gen dir
        self.assertIn(
            "FROZEN_MANIFEST=" + build.CONTAINER_GEN + "/manifest.py", self._script())

    def test_BuildsMpyCrossBeforeThePort(self):
        # Act
        script = self._script()

        # Assert — mpy-cross must exist before the port build freezes anything
        self.assertLess(script.index("mpy-cross"), script.index("ports/esp32"))

    def test_CopiesArtifactToOutUnderTheExactBasename(self):
        # Act / Assert — lands as the config's out: filename, no host rename
        self.assertIn(
            "cp build-ESP32_GENERIC/firmware.bin " + build.CONTAINER_OUT
            + "/OUTHOUSE.bin", self._script())

    def test_NoVariant_PassesNoBoardVariant(self):
        # Act / Assert
        self.assertNotIn("BOARD_VARIANT", self._script())

    def test_Variant_IsPassedToMake(self):
        # Act
        script = build.render_build_script(
            "esp32", "ESP32_GENERIC", "v1.28.0", "OUTHOUSE.bin", variant="SPIRAM")

        # Assert
        self.assertIn("make BOARD=ESP32_GENERIC BOARD_VARIANT=SPIRAM FROZEN_MANIFEST=", script)

    def test_Variant_CopiesFromTheVariantBuildDir(self):
        # Arrange — ports/esp32/Makefile: BUILD ?= build-$(BOARD)-$(BOARD_VARIANT)
        expected = "cp build-ESP32_GENERIC-SPIRAM/firmware.bin " + build.CONTAINER_OUT

        # Act
        script = build.render_build_script(
            "esp32", "ESP32_GENERIC", "v1.28.0", "OUTHOUSE.bin", variant="SPIRAM")

        # Assert
        self.assertIn(expected, script)

    def test_UnsupportedPort_Raises(self):
        # Act / Assert
        with self.assertRaises(build.FreezeBuildError):
            build.render_build_script("rp2", "RPI_PICO2", "v1.28.0", "x.uf2")


class ContainerRuntimeTest(unittest.TestCase):

    def test_ExplicitRuntime_IsUsedWhenOnPath(self):
        # Arrange — the --runtime flag names podman, and it's installed
        with mock.patch("tools.freeze.build.shutil.which",
                        side_effect=lambda name: name == "podman"):
            # Act / Assert
            self.assertEqual(build.container_runtime("podman"), "podman")

    def test_ExplicitRuntime_AbsentOnPath_Raises(self):
        # Arrange — asked for docker but it isn't installed; don't silently swap
        with mock.patch("tools.freeze.build.shutil.which", return_value=None):
            # Act / Assert
            with self.assertRaises(build.FreezeBuildError):
                build.container_runtime("docker")

    def test_EnvVarOverride_IsHonoured(self):
        # Arrange
        with mock.patch("tools.freeze.build.shutil.which",
                        side_effect=lambda name: name == "docker"), \
             mock.patch.dict("os.environ", {"FREEZE_RUNTIME": "docker"}):
            # Act / Assert
            self.assertEqual(build.container_runtime(), "docker")

    def test_AutoDetect_PrefersPodman(self):
        # Arrange — both installed, no explicit choice
        with mock.patch("tools.freeze.build.shutil.which", return_value="/usr/bin/x"), \
             mock.patch.dict("os.environ", {}, clear=True):
            # Act / Assert — podman is first in the candidate order
            self.assertEqual(build.container_runtime(), "podman")

    def test_NoneAvailable_Raises(self):
        # Arrange
        with mock.patch("tools.freeze.build.shutil.which", return_value=None), \
             mock.patch.dict("os.environ", {}, clear=True):
            # Act / Assert
            with self.assertRaises(build.FreezeBuildError):
                build.container_runtime()


class ContainerArgvTest(unittest.TestCase):

    def _argv(self, runtime="podman"):
        return build.container_argv(
            runtime, "espressif/idf:v5.2.3", "/repo/src", "/tmp/gen", "/repo/out")

    def test_LeadsWithTheChosenRuntime(self):
        # Act / Assert — podman or docker, whatever was resolved
        self.assertEqual(self._argv("podman")[0], "podman")
        self.assertEqual(self._argv("docker")[0], "docker")

    def test_MountsSourceAndGenReadOnly(self):
        # Act
        argv = " ".join(self._argv())

        # Assert — inputs must not be mutated by the build
        self.assertIn("/repo/src:" + build.CONTAINER_SRC + ":ro", argv)
        self.assertIn("/tmp/gen:" + build.CONTAINER_GEN + ":ro", argv)

    def test_MountsOutputWritable(self):
        # Act
        argv = " ".join(self._argv())

        # Assert — the out mount has no :ro suffix
        self.assertIn("/repo/out:" + build.CONTAINER_OUT, argv)
        self.assertNotIn("/repo/out:" + build.CONTAINER_OUT + ":ro", argv)

    def test_RunsTheGeneratedBuildScript(self):
        # Act / Assert
        argv = self._argv()
        self.assertEqual(argv[1], "run")
        self.assertEqual(argv[-2:], ["bash", build.CONTAINER_GEN + "/build.sh"])


class FlashHintTest(unittest.TestCase):

    def test_Esp32_IsAnEsptoolCommand(self):
        # Act / Assert
        hint = build.flash_hint("esp32", "/out/fw.bin")
        self.assertIn("esptool.py", hint)
        self.assertIn("/out/fw.bin", hint)

    def test_Rp2_DescribesBootselCopy(self):
        # Act / Assert
        self.assertIn("BOOTSEL", build.flash_hint("rp2", "/out/fw.uf2"))


if __name__ == "__main__":
    unittest.main()
