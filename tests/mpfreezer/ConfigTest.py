import os
import tempfile
import unittest

from tools.freeze import config as freeze_config
from tools.freeze import paths


def _write(tmp, name, text):
    path = os.path.join(tmp, name)
    with open(path, "w") as f:
        f.write(text)
    return path


_D1MINI_FREEZER = (
    "id: \"0123456789ab\"\n"
    "freezer:\n"
    "  micropython_ref: v1.28.0\n"
    "  port: esp32\n"
    "  board: ESP32_GENERIC\n"
    "  out: micropython/1.28/OUTHOUSE_ESP32_GENERIC-v1.28.0.bin\n"
    "  freeze:\n"
    "    - microdot\n"
    "    - utemplate\n"
    "    - lib/yaml.py\n"
    "    - lib/crypto\n"
    "    - lib/net\n"
    "server:\n"
    "  active: false\n"
)


class LoadTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="freeze-config-test-")

    def test_ParsesConfigIntoDict(self):
        # Arrange
        path = _write(self.tmp, "d1mini.yaml", _D1MINI_FREEZER)

        # Act
        data = freeze_config.load(path)

        # Assert
        self.assertEqual(data["id"], "0123456789ab")
        self.assertEqual(data["freezer"]["board"], "ESP32_GENERIC")

    def test_EmptyFile_YieldsEmptyDict(self):
        # Arrange
        path = _write(self.tmp, "blank.yaml", "")

        # Act / Assert — no crash, just an empty mapping
        self.assertEqual(freeze_config.load(path), {})


class FreezerTest(unittest.TestCase):

    def test_ReturnsTheBlock(self):
        # Arrange
        config = {"freezer": {"port": "esp32", "freeze": ["microdot"]}}

        # Act
        block = freeze_config.freezer(config)

        # Assert
        self.assertEqual(block["port"], "esp32")

    def test_NoBlock_ReturnsEmptyDict(self):
        # Act / Assert — an ordinary filesystem board
        self.assertEqual(freeze_config.freezer({"id": "x"}), {})

    def test_NonMappingBlock_ReturnsEmptyDict(self):
        # Arrange — a malformed scalar where the block should be
        # Act / Assert
        self.assertEqual(freeze_config.freezer({"freezer": "oops"}), {})


class FrozenPathsTest(unittest.TestCase):

    def test_ReturnsTheFreezeList_InOrder(self):
        # Arrange — the parsed d1mini config
        config = {"freezer": {"freeze": ["microdot", "lib/yaml.py", "lib/net"]}}

        # Act
        result = paths.frozen_paths(config)

        # Assert — a tuple, order preserved
        self.assertEqual(result, ("microdot", "lib/yaml.py", "lib/net"))

    def test_NoFreezerBlock_ReturnsEmptyTuple(self):
        # Act / Assert — "not frozen" and "froze nothing" look alike to callers
        self.assertEqual(paths.frozen_paths({"id": "x"}), ())

    def test_FreezerWithoutFreezeKey_ReturnsEmptyTuple(self):
        # Act / Assert
        self.assertEqual(paths.frozen_paths({"freezer": {"port": "esp32"}}), ())

    def test_NoneConfig_ReturnsEmptyTuple(self):
        # Act / Assert
        self.assertEqual(paths.frozen_paths(None), ())

    def test_IntegratesWithLoad(self):
        # Arrange — parse a real config file, then read its frozen paths
        tmp = tempfile.mkdtemp(prefix="frozen-paths-test-")
        path = _write(tmp, "d1mini.yaml", _D1MINI_FREEZER)

        # Act
        result = paths.frozen_paths(freeze_config.load(path))

        # Assert
        self.assertEqual(
            result, ("microdot", "utemplate", "lib/yaml.py", "lib/crypto", "lib/net"))


if __name__ == "__main__":
    unittest.main()
