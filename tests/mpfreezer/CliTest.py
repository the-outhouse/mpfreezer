import os
import tempfile
import unittest

import freeze as freeze_wrapper
from tools.freeze.cli import resolve_paths


class ResolvePathsTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="freeze-cli-test-")
        self.config_file = os.path.join(self.tmp, "configs", "board.yaml")

    def test_NoFlags_RootAndOutAreRelativeToTheYamlFile(self):
        # Arrange
        configs = os.path.join(self.tmp, "configs")

        # Act
        root, out_path = resolve_paths(self.config_file, None, None, "fw/x.bin")

        # Assert
        self.assertEqual(root, configs)
        self.assertEqual(out_path, os.path.join(configs, "fw", "x.bin"))

    def test_OutUpALevel_IsNormalised(self):
        # Act
        _, out_path = resolve_paths(self.config_file, None, None, "../fw/x.bin")

        # Assert
        self.assertEqual(out_path, os.path.join(self.tmp, "fw", "x.bin"))

    def test_Flags_AreRelativeToTheCurrentDirectory(self):
        # Arrange
        cwd = os.getcwd()

        # Act
        root, out_path = resolve_paths(self.config_file, "tree", "out/x.bin", "ignored.bin")

        # Assert
        self.assertEqual(root, os.path.join(cwd, "tree"))
        self.assertEqual(out_path, os.path.join(cwd, "out", "x.bin"))

    def test_AbsoluteFlags_AreKept(self):
        # Arrange
        root_dir = os.path.join(self.tmp, "staged")
        out_file = os.path.join(self.tmp, "fw.bin")

        # Act
        root, out_path = resolve_paths(self.config_file, root_dir, out_file, "ignored.bin")

        # Assert
        self.assertEqual(root, root_dir)
        self.assertEqual(out_path, out_file)


class BoardOutTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="freeze-wrapper-test-")

    def _config(self, text):
        path = os.path.join(self.tmp, "board.yaml")
        with open(path, "w") as f:
            f.write(text)
        return path

    def test_OutIsRelativeToTheRepoRoot(self):
        # Arrange — a board config's out: names a path under the repo
        path = self._config("freezer:\n  out: micropython/1.28/X.bin\n")

        # Act
        out = freeze_wrapper.board_out(path)

        # Assert
        self.assertEqual(
            out, os.path.join(freeze_wrapper._REPO_ROOT, "micropython", "1.28", "X.bin"))

    def test_NoOut_ReturnsNone(self):
        # Arrange — left for the builder's own validation to report
        path = self._config("freezer:\n  port: esp32\n")

        # Act
        out = freeze_wrapper.board_out(path)

        # Assert
        self.assertIsNone(out)

    def test_NoFreezerBlock_ReturnsNone(self):
        # Arrange
        path = self._config("id: abc\n")

        # Act
        out = freeze_wrapper.board_out(path)

        # Assert
        self.assertIsNone(out)


if __name__ == "__main__":
    unittest.main()
