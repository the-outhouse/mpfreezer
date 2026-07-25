import unittest

from tools.freeze import manifest


class RenderManifestTest(unittest.TestCase):

    def test_EmitsOneFreezeCallPerEntry(self):
        # Arrange — the d1mini freeze list (dirs + a single file)
        entries = ["microdot", "utemplate", "lib/yaml.py", "lib/crypto", "lib/net"]

        # Act
        text = manifest.render_manifest("/build/src", entries)

        # Assert — each entry becomes a freeze(base, entry) call, base pinned to src/
        self.assertIn("freeze('/build/src', 'microdot')", text)
        self.assertIn("freeze('/build/src', 'lib/yaml.py')", text)
        self.assertIn("freeze('/build/src', 'lib/net')", text)
        self.assertEqual(text.count("freeze("), len(entries))

    def test_PreservesEntryOrder(self):
        # Arrange
        entries = ["utemplate", "microdot"]

        # Act
        text = manifest.render_manifest("/src", entries)

        # Assert — order is preserved (utemplate before microdot)
        self.assertLess(text.index("utemplate"), text.index("microdot"))

    def test_CarriesAGeneratedHeaderAndTrailingNewline(self):
        # Act
        text = manifest.render_manifest("/src", ["microdot"])

        # Assert — a do-not-edit header marks it as generated; file ends clean
        self.assertTrue(text.startswith("# GENERATED"))
        self.assertTrue(text.endswith("\n"))

    def test_EmptyList_Raises(self):
        # Act / Assert — a freezer: block with no payload is a mistake, not a no-op
        with self.assertRaises(ValueError):
            manifest.render_manifest("/src", [])


class ValidateEntriesTest(unittest.TestCase):

    def test_AcceptsRelativeFilesAndDirs(self):
        # Act / Assert — the normal case does not raise
        manifest.validate_entries(["microdot", "lib/yaml.py"])

    def test_RejectsTemplatesTree(self):
        # Arrange — templates/ holds on-device caches, not freezable source
        # Act / Assert
        with self.assertRaises(ValueError):
            manifest.validate_entries(["templates/foo_html.py"])

    def test_RejectsBareTemplatesDir(self):
        # Act / Assert
        with self.assertRaises(ValueError):
            manifest.validate_entries(["templates"])

    def test_RejectsAbsolutePath(self):
        # Arrange — entries are relative to src/; an absolute path escapes the base
        # Act / Assert
        with self.assertRaises(ValueError):
            manifest.validate_entries(["/lib/net"])

    def test_RejectsParentEscape(self):
        # Act / Assert — must stay within src/
        with self.assertRaises(ValueError):
            manifest.validate_entries(["../secrets"])

    def test_RejectsNonStringOrBlankEntry(self):
        # Act / Assert
        with self.assertRaises(ValueError):
            manifest.validate_entries([""])
        with self.assertRaises(ValueError):
            manifest.validate_entries([None])


if __name__ == "__main__":
    unittest.main()
