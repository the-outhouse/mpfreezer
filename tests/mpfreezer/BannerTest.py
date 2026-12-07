import struct
import unittest

from mpfreezer import banner

_VERSION = b"MicroPython v1.29.0 on 2026-12-04\x00"
_MACHINE = b"; Generic ESP32 module with ESP32\x00"
_HELP = b'Type "help()" for more information.\r\n\x00'


def _bin(version=_VERSION, machine=_MACHINE, help_line=_HELP):
    """A fake firmware.bin: the strings among other bytes, as in .rodata."""
    return (b"\xe9\x03\x02\x20" + b"\x00" * 60 + b"; not a banner\x00" + version
            + b"\x00\x00\x00" + machine + b"\xff" * 40 + help_line + b"\x00" * 100)


def _uf2(data, flags=0x2000, payload=256):
    """*data* cut into UF2 blocks of *payload* bytes, as rp2's firmware.uf2 is."""
    chunks = [data[i:i + payload] for i in range(0, len(data), payload)]
    blocks = []
    for n, chunk in enumerate(chunks):
        header = struct.pack("<8I", 0x0A324655, 0x9E5D5157, flags, 0x10000000 + n * payload,
                             len(chunk), n, len(chunks), 0xE48BFF56)
        body = chunk.ljust(476, b"\x00")
        blocks.append(header + body + struct.pack("<I", 0x0AB16F30))
    return b"".join(blocks)


class FindTest(unittest.TestCase):

    def test_Bin_FindsBothHalvesAndTheHelpLine(self):
        # Act
        found = banner.find(_bin())

        # Assert
        self.assertEqual(found, banner.Banner("v1.29.0 on 2026-12-04",
                                              "Generic ESP32 module with ESP32", True))

    def test_NoVersion_IsNone(self):
        # Act / Assert
        self.assertIsNone(banner.find(b"\x00" * 64 + _MACHINE))

    def test_NoMachine_IsNone(self):
        # Act / Assert
        self.assertIsNone(banner.find(_VERSION + b"\x00" * 64))

    def test_SeveralMachineLookalikes_TakesTheNearest(self):
        # Arrange
        data = (b"; a thing with another\x00" + b"\x00" * 500 + _VERSION
                + b"\x00" + _MACHINE)

        # Act / Assert
        self.assertEqual(banner.find(data).machine, "Generic ESP32 module with ESP32")

    def test_ForkTagAndMarkedMcu(self):
        # Arrange
        data = _bin(b"MicroPython v1.29.0-mpexec.3 on 2026-12-04\x00",
                    b"; Generic ESP32 module with ESP32, mpexec\x00")

        # Act
        found = banner.find(data)

        # Assert
        self.assertEqual(found.version, "v1.29.0-mpexec.3 on 2026-12-04")
        self.assertEqual(found.machine, "Generic ESP32 module with ESP32, mpexec")


class ImageBytesTest(unittest.TestCase):

    def test_Bin_IsAsItIs(self):
        # Arrange
        data = _bin()

        # Act / Assert
        self.assertIs(banner.image_bytes(data), data)

    def test_Uf2_JoinsThePayloadsSoAStraddlingStringIsWhole(self):
        # Arrange — padded so the version half starts 7 bytes before a block ends
        data = b"\x00" * 170 + _bin()
        self.assertEqual(data.index(b"MicroPython"), 249)
        image = _uf2(data)
        self.assertIsNone(banner.find(image))

        # Act
        joined = banner.image_bytes(image)

        # Assert
        self.assertEqual(joined, data)
        self.assertEqual(banner.find(joined).version, "v1.29.0 on 2026-12-04")

    def test_Uf2_SkipsBlocksNotForMainFlash(self):
        # Arrange
        image = _uf2(b"x" * 10, flags=0x2001) + _uf2(b"y" * 10)

        # Act / Assert
        self.assertEqual(banner.image_bytes(image), b"y" * 10)

    def test_MultipleOf512ButNotUf2_IsAsItIs(self):
        # Arrange
        data = b"\x00" * 1024

        # Act / Assert
        self.assertIs(banner.image_bytes(data), data)


class ReportTest(unittest.TestCase):

    def test_StockV1290_Is109BytesLikeMpexecMeasured(self):
        # Act
        lines = banner.report(_bin(), "esp32")

        # Assert
        self.assertEqual(lines, [
            "Banner (109 bytes to the prompt): MicroPython v1.29.0 on 2026-12-04; "
            "Generic ESP32 module with ESP32",
            "os.uname().machine: Generic ESP32 module with ESP32",
        ])

    def test_Mpexec3_Is126AndPasses(self):
        # Arrange — 9 more in the tag, 8 more in the MCU name
        data = _bin(b"MicroPython v1.29.0-mpexec.3 on 2026-12-04\x00",
                    b"; Generic ESP32 module with ESP32, mpexec\x00")

        # Act
        lines = banner.report(data, "esp32")

        # Assert
        self.assertIn("(126 bytes", lines[0])
        self.assertEqual(len(lines), 2)

    def test_Over130OnABridgedEsp32_WarnsAboutTheTag(self):
        # Arrange — a dirty branch build: tag, -dirty, and a long board name
        data = _bin(b"MicroPython v1.29.0-12.g0123456789.dirty on 2026-12-04\x00",
                    b"; Generic ESP32 module, mpexec parallel with ESP32, mpexec\x00")

        # Act
        lines = banner.report(data, "esp32")

        # Assert
        self.assertGreater(int(lines[0].split("(")[1].split()[0]), 130)
        self.assertIn("Warning", lines[2])
        self.assertIn("(v1.29.0-12.g0123456789.dirty) is the part mpfreezer can shorten",
                      lines[2])

    def test_Over130WithAReleaseTag_DoesNotBlameTheTag(self):
        # Arrange
        data = _bin(machine=b"; Generic ESP32 module, a very long variant name, really "
                            b"with ESP32\x00")

        # Act
        lines = banner.report(data, "esp32")

        # Assert
        self.assertIn("(v1.29.0) is as short as it gets", lines[2])

    def test_Over130OnNativeUsb_DoesNotWarn(self):
        # Arrange
        data = _bin(b"MicroPython v1.29.0-12.g0123456789.dirty on 2026-12-04\x00",
                    b"; Generic ESP32S3 module, mpexec parallel with ESP32S3, mpexec\x00")

        # Act
        lines = banner.report(data, "esp32s3")

        # Assert — the length is still shown
        self.assertEqual(len(lines), 2)

    def test_NoHelpLine_IsNotCounted(self):
        # Act
        lines = banner.report(_bin(help_line=b""), "esp32")

        # Assert — 109 less the 37 of the help line and its \r\n
        self.assertIn("(72 bytes", lines[0])

    def test_NotFound_SaysSo(self):
        # Act / Assert
        self.assertEqual(banner.report(b"\x00" * 100),
                         ["Couldn't find the REPL banner in the image."])


if __name__ == "__main__":
    unittest.main()
