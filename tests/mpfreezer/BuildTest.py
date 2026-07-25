import unittest

from tools.freeze import build


class DefaultImageTest(unittest.TestCase):

    def test_Esp32_HasAnImage(self):
        # Act / Assert — the d1mini's port is wired
        self.assertTrue(build.default_image("esp32").startswith("espressif/idf"))

    def test_UnsupportedPort_Raises(self):
        # Act / Assert — rp2 needs a different toolchain, not silently mis-built
        with self.assertRaises(build.FreezeBuildError):
            build.default_image("rp2")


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

    def test_UnsupportedPort_Raises(self):
        # Act / Assert
        with self.assertRaises(build.FreezeBuildError):
            build.render_build_script("rp2", "RPI_PICO2", "v1.28.0", "x.uf2")


class DockerArgvTest(unittest.TestCase):

    def _argv(self):
        return build.docker_argv(
            "espressif/idf:v5.2.3", "/repo/src", "/tmp/gen", "/repo/out")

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
        self.assertEqual(argv[0], "docker")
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
