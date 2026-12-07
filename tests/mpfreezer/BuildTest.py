import unittest
from unittest import mock

from mpfreezer import build, ports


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

    def test_Esp32_SetsUpTheIdfEnvironmentFirst(self):
        # Act
        script = self._script()

        # Assert
        self.assertLess(script.index('. "$IDF_PATH/export.sh"'), script.index("git clone"))

    def test_Esp32_UpgradesTheComponentManagerWithoutFailingOnIt(self):
        # Act
        script = self._script()

        # Assert — the image's 2.4.x can't resolve esp_hosted 2.7.0 (the P4)
        line = next(l for l in script.splitlines() if "idf-component-manager" in l)
        self.assertIn('pip install -q -U "idf-component-manager>=2.5,<3"', line)
        self.assertIn(" || ", line)  # offline, the build goes on with the image's
        self.assertLess(script.index("export.sh"), script.index("idf-component-manager"))
        self.assertLess(script.index("idf-component-manager"), script.index("submodules"))

    def test_SubmodulesAreFetchedForTheBoard(self):
        # Act / Assert — rp2's submodules target configures cmake for BOARD
        self.assertIn("make BOARD=ESP32_GENERIC submodules", self._script())

    def test_Rp2_HasNoIdfSetupAndCopiesTheUf2(self):
        # Act
        script = build.render_build_script("rp2", "RPI_PICO2_W", "v1.28.0", "pico.uf2")

        # Assert
        self.assertNotIn("IDF_PATH", script)
        self.assertIn("cd " + build.CONTAINER_MPY + "/ports/rp2", script)
        self.assertIn("make BOARD=RPI_PICO2_W submodules", script)
        self.assertIn("cp build-RPI_PICO2_W/firmware.uf2 " + build.CONTAINER_OUT
                      + "/pico.uf2", script)

    def test_UnsupportedPort_Raises(self):
        # Act / Assert
        with self.assertRaises(ports.PortError):
            build.render_build_script("nrf", "PCA10040", "v1.28.0", "x.hex")

    def test_MountedCheckout_SkipsTheCloneAndBuildsThere(self):
        # Arrange
        tree = "/home/u/.cache/mpfreezer/worktrees/abc"

        # Act
        script = build.render_build_script(
            "rp2", "RPI_PICO", "v1.29.0", "p.uf2", micropython_dir=tree, clone=False)

        # Assert — files in the mount may be another uid's inside the container
        self.assertNotIn("git clone", script)
        self.assertIn("safe.directory", script)
        self.assertIn("make -C {}/mpy-cross".format(tree), script)
        self.assertIn("cd {}/ports/rp2".format(tree), script)
        self.assertLess(script.index("safe.directory"), script.index("submodules"))

    def test_Repo_IsClonedFromIt(self):
        # Act
        script = build.render_build_script("rp2", "RPI_PICO", "fix", "p.uf2",
                                           repo="https://github.com/example/mp")

        # Assert
        self.assertIn("git clone --depth 1 --branch fix https://github.com/example/mp ",
                      script)

    def test_OddRef_IsQuotedForTheShell(self):
        # Act
        script = build.render_build_script("rp2", "RPI_PICO", "v1; rm -rf x", "p.uf2")

        # Assert
        self.assertIn("--branch 'v1; rm -rf x' ", script)


class ContainerRuntimeTest(unittest.TestCase):

    def test_ExplicitRuntime_IsUsedWhenOnPath(self):
        # Arrange — the --runtime flag names podman, and it's installed
        with mock.patch("mpfreezer.build.shutil.which",
                        side_effect=lambda name: name == "podman"):
            # Act / Assert
            self.assertEqual(build.container_runtime("podman"), "podman")

    def test_ExplicitRuntime_AbsentOnPath_Raises(self):
        # Arrange — asked for docker but it isn't installed; don't silently swap
        with mock.patch("mpfreezer.build.shutil.which", return_value=None):
            # Act / Assert
            with self.assertRaises(build.FreezeBuildError):
                build.container_runtime("docker")

    def test_EnvVarOverride_IsHonoured(self):
        # Arrange
        with mock.patch("mpfreezer.build.shutil.which",
                        side_effect=lambda name: name == "docker"), \
             mock.patch.dict("os.environ", {"MPFREEZER_RUNTIME": "docker"}):
            # Act / Assert
            self.assertEqual(build.container_runtime(), "docker")

    def test_AutoDetect_PrefersPodman(self):
        # Arrange — both installed, no explicit choice
        with mock.patch("mpfreezer.build.shutil.which", return_value="/usr/bin/x"), \
             mock.patch.dict("os.environ", {}, clear=True):
            # Act / Assert — podman is first in the candidate order
            self.assertEqual(build.container_runtime(), "podman")

    def test_NoneAvailable_Raises(self):
        # Arrange
        with mock.patch("mpfreezer.build.shutil.which", return_value=None), \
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

    def test_DisablesSelinuxLabelsRatherThanRelabellingTheHost(self):
        # Act
        argv = self._argv()

        # Assert — an enforcing host can't read unlabelled mounts otherwise
        self.assertIn("label=disable", argv)
        self.assertEqual(argv[argv.index("label=disable") - 1], "--security-opt")
        self.assertFalse(any(a.endswith((":z", ":Z", ":ro,z", ":ro,Z")) for a in argv))

    def test_RunsTheGeneratedBuildScript(self):
        # Act / Assert
        argv = self._argv()
        self.assertEqual(argv[1], "run")
        self.assertEqual(argv[-2:], ["bash", build.CONTAINER_GEN + "/build.sh"])

    def test_HasAnInitSoSignalsReachTheBuild(self):
        # Act / Assert — bash as PID 1 ignores SIGTERM
        self.assertIn("--init", self._argv())

    def test_Name_IsPassedForCleanup(self):
        # Act
        argv = build.container_argv("podman", "img", "/s", "/g", "/o", name="mpfreezer-1-ab")

        # Assert
        self.assertEqual(argv[argv.index("--name") + 1], "mpfreezer-1-ab")

    def test_Micropython_MountsReadWriteAtItsOwnPath(self):
        # Act
        argv = build.container_argv("podman", "img", "/s", "/g", "/o",
                                    micropython="/home/u/.cache/mpfreezer")

        # Assert — a worktree's .git names its repo by absolute path
        self.assertIn("/home/u/.cache/mpfreezer:/home/u/.cache/mpfreezer", argv)
        self.assertLess(argv.index("/home/u/.cache/mpfreezer:/home/u/.cache/mpfreezer"),
                        argv.index("img"))

    def test_User_RunsAsItWithAWritableHome(self):
        # Act
        argv = build.container_argv("docker", "img", "/s", "/g", "/o", user="1000:1000")

        # Assert
        self.assertEqual(argv[argv.index("--user") + 1], "1000:1000")
        self.assertEqual(argv[argv.index("-e") + 1], "HOME=/tmp")

    def test_NoUser_RunsAsTheImageDefault(self):
        # Act / Assert
        self.assertNotIn("--user", self._argv())


class ContainerUserTest(unittest.TestCase):

    def test_Podman_NeedsNone(self):
        # Act / Assert — rootless podman already maps root to the user
        self.assertIsNone(build.container_user("podman"))

    def test_Docker_RunsAsTheInvokingUser(self):
        # Arrange
        with mock.patch("os.getuid", return_value=1234, create=True), \
             mock.patch("os.getgid", return_value=567, create=True):
            # Act / Assert
            self.assertEqual(build.container_user("docker"), "1234:567")


class ContainerNameTest(unittest.TestCase):

    def test_IsUniquePerCall(self):
        # Act / Assert
        self.assertNotEqual(build.container_name(), build.container_name())
        self.assertTrue(build.container_name().startswith("mpfreezer-"))


class RunTest(unittest.TestCase):

    def test_Interrupted_RemovesTheContainerAndRaises(self):
        # Arrange — the build is Ctrl-C'd while it runs
        process = mock.Mock()
        process.wait.side_effect = [KeyboardInterrupt, 130]
        cleanup = ["podman", "rm", "-f", "mpfreezer-1-ab"]

        # Act
        with mock.patch("subprocess.Popen", return_value=process), \
             mock.patch("subprocess.run") as run:
            with self.assertRaises(build.FreezeBuildError) as caught:
                build.run(["podman", "run"], log=lambda line: None, on_interrupt=cleanup)

        # Assert
        run.assert_called_once()
        self.assertEqual(run.call_args[0][0], cleanup)
        self.assertIn("interrupted", str(caught.exception))

    def test_Failure_RaisesWithTheExitCode(self):
        # Arrange
        process = mock.Mock()
        process.wait.return_value = 2

        # Act / Assert
        with mock.patch("subprocess.Popen", return_value=process):
            with self.assertRaises(build.FreezeBuildError) as caught:
                build.run(["podman", "run"], log=lambda line: None)
        self.assertIn("exited 2", str(caught.exception))

    def test_Success_RestoresTheSigtermHandler(self):
        # Arrange
        import signal
        before = signal.getsignal(signal.SIGTERM)
        process = mock.Mock()
        process.wait.return_value = 0

        # Act
        with mock.patch("subprocess.Popen", return_value=process):
            build.run(["podman", "run"], log=lambda line: None)

        # Assert
        self.assertEqual(signal.getsignal(signal.SIGTERM), before)


class FlashHintTest(unittest.TestCase):

    def test_Esp32_TheBoardsOffsetWins(self):
        # Act / Assert — board.json's flash_offset, over the table
        self.assertIn("-z 0x8000 ", build.flash_hint("esp32", "f.bin", "esp32s3", "0x8000"))

    def test_Esp32c5_FlashesAt0x2000(self):
        # Act / Assert — the fallback, for a board.json that doesn't say
        self.assertIn("--chip esp32c5 ", build.flash_hint("esp32", "f.bin", "esp32c5"))
        self.assertIn("-z 0x2000 ", build.flash_hint("esp32", "f.bin", "esp32c5"))

    def test_Esp32_FlashesAt0x1000(self):
        # Act / Assert
        self.assertEqual(
            build.flash_hint("esp32", "/out/fw.bin", "esp32"),
            "esptool --chip esp32 --port /dev/ttyUSB0 write-flash -z 0x1000 /out/fw.bin")

    def test_Esp32s3_FlashesAt0x0(self):
        # Act / Assert
        self.assertEqual(
            build.flash_hint("esp32", "/out/fw.bin", "esp32s3"),
            "esptool --chip esp32s3 --port /dev/ttyUSB0 write-flash -z 0x0 /out/fw.bin")

    def test_Esp32s2AndP4_HaveTheirOwnOffsets(self):
        # Act / Assert
        self.assertIn("-z 0x1000 ", build.flash_hint("esp32", "f.bin", "esp32s2"))
        self.assertIn("-z 0x2000 ", build.flash_hint("esp32", "f.bin", "esp32p4"))

    def test_Esp32UnknownMcu_SaysWhatToFillIn(self):
        # Act
        hint = build.flash_hint("esp32", "/out/fw.bin")

        # Assert
        self.assertIn("--chip <mcu>", hint)
        self.assertIn("<offset>", hint)
        self.assertIn("/out/fw.bin", hint)

    def test_Rp2_DescribesBootselCopy(self):
        # Act / Assert
        self.assertIn("BOOTSEL", build.flash_hint("rp2", "/out/fw.uf2"))


if __name__ == "__main__":
    unittest.main()
