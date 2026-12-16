#!/usr/bin/env python3
"""Offline tests for build/hiddenapi_enforce.py."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

MODULE_PATH = Path(__file__).resolve().parents[1] / "build" / "hiddenapi_enforce.py"
SPEC = importlib.util.spec_from_file_location("hiddenapi_enforce", MODULE_PATH)
hiddenapi = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hiddenapi)


class HiddenApiEnforceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="g98-hiddenapi-")
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def put(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_only_test_override_is_removed(self):
        vendor = self.put("vendor/build.prop",
            "ro.product.device=rubens\n"
            "persist.debug.dalvik.vm.core_platform_api_policy=just-warn\n"
            "ro.secure=1\n")
        system = self.put("system/build.prop",
            "# keep this comment\n"
            "persist.debug.dalvik.vm.core_platform_api_policy = disabled\n")
        self.assertEqual(hiddenapi.process(self.root, True, False), 0)
        self.assertEqual(vendor.read_text(), "ro.product.device=rubens\nro.secure=1\n")
        self.assertEqual(system.read_text(), "# keep this comment\n")
        self.assertEqual(hiddenapi.process(self.root, True, False), 0)

    def test_check_and_dry_run_never_modify(self):
        target = self.put("product/build.prop",
            "persist.debug.dalvik.vm.core_platform_api_policy=off\n")
        before = target.read_bytes()
        self.assertEqual(hiddenapi.process(self.root, False, True), 0)
        self.assertEqual(hiddenapi.process(self.root, True, True), 0)
        self.assertEqual(target.read_bytes(), before)

    def test_symlink_is_not_followed(self):
        outside = self.put("outside.prop", "keep=1\n")
        link = self.root / "vendor" / "build.prop"
        link.parent.mkdir()
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is unavailable")
        self.assertEqual(hiddenapi.process(self.root, True, False), 0)
        self.assertEqual(outside.read_text(), "keep=1\n")
        self.assertTrue(link.is_symlink())

    def test_filesystem_root_is_refused(self):
        with self.assertRaises(ValueError):
            hiddenapi.process(Path(self.root.anchor), True, False)


if __name__ == "__main__":
    unittest.main()
