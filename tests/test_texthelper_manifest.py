#!/usr/bin/env python3
"""Static regression checks for the signature-guarded clipboard helper."""
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "build" / "texthelper" / "AndroidManifest.xml"
ANDROID = "{http://schemas.android.com/apk/res/android}"
PERMISSION = "com.g98.texthelper.permission.SET_CLIPBOARD"


class TextHelperManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = ET.parse(MANIFEST).getroot()

    def test_version_three_or_later(self):
        self.assertGreaterEqual(int(self.root.get(ANDROID + "versionCode")), 3)

    def test_receiver_requires_signature_permission(self):
        permissions = [
            node for node in self.root.findall("permission")
            if node.get(ANDROID + "name") == PERMISSION
        ]
        self.assertEqual(len(permissions), 1)
        self.assertEqual(permissions[0].get(ANDROID + "protectionLevel"),
                         "signature")
        receiver = self.root.find("application/receiver")
        self.assertIsNotNone(receiver)
        self.assertEqual(receiver.get(ANDROID + "permission"), PERMISSION)
        self.assertEqual(receiver.get(ANDROID + "exported"), "true")
        actions = [
            node.get(ANDROID + "name")
            for node in receiver.findall("intent-filter/action")
        ]
        self.assertEqual(actions, ["com.g98.texthelper.action.SET_CLIPBOARD"])


if __name__ == "__main__":
    unittest.main()
