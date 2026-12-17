#!/usr/bin/env python3
"""Static regression checks for the controlled-IME text helper."""
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "build" / "texthelper" / "AndroidManifest.xml"
ANDROID = "{http://schemas.android.com/apk/res/android}"
PERMISSION = "com.g98.texthelper.permission.BIND_TEXT_GATEWAY"


class TextHelperManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = ET.parse(MANIFEST).getroot()

    def test_version_four_or_later(self):
        self.assertGreaterEqual(int(self.root.get(ANDROID + "versionCode")), 4)

    def test_gateway_permission_is_signature(self):
        permissions = [
            node for node in self.root.findall("permission")
            if node.get(ANDROID + "name") == PERMISSION
        ]
        self.assertEqual(len(permissions), 1)
        self.assertEqual(permissions[0].get(ANDROID + "protectionLevel"),
                         "signature")
    def test_no_exported_broadcast_receiver_remains(self):
        self.assertIsNone(self.root.find("application/receiver"))

    def test_provider_is_narrow_binder_and_signature_guarded(self):
        provider = self.root.find("application/provider")
        self.assertIsNotNone(provider)
        self.assertEqual(
            provider.get(ANDROID + "name"), ".G98TextGatewayProvider")
        self.assertEqual(
            provider.get(ANDROID + "authorities"),
            "com.g98.texthelper.textgateway")
        self.assertEqual(provider.get(ANDROID + "permission"), PERMISSION)
        self.assertEqual(provider.get(ANDROID + "exported"), "true")

    def test_controlled_ime_service_is_system_bound(self):
        service = self.root.find("application/service")
        self.assertIsNotNone(service)
        self.assertEqual(
            service.get(ANDROID + "name"), ".G98InputMethodService")
        self.assertEqual(
            service.get(ANDROID + "permission"),
            "android.permission.BIND_INPUT_METHOD")
        self.assertEqual(service.get(ANDROID + "exported"), "true")
        actions = [
            node.get(ANDROID + "name")
            for node in service.findall("intent-filter/action")
        ]
        self.assertEqual(actions, ["android.view.InputMethod"])


if __name__ == "__main__":
    unittest.main()
