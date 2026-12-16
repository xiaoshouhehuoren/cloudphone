#!/usr/bin/env python3
"""Static contract for the non-production hidden-API image builder."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class HiddenApiBuilderTests(unittest.TestCase):
    def test_builder_is_offline_and_never_retargets_the_source_tag(self):
        text = (ROOT / "build" / "build_hiddenapi_enforced.sh").read_text(encoding="utf-8")
        self.assertIn("docker create", text)
        self.assertIn("docker cp", text)
        self.assertIn('hiddenapi_enforce.py" --root', text)
        self.assertIn('TARGET must differ from BASE', text)
        self.assertNotIn("docker run", text)
        self.assertNotIn("--entrypoint /init", text)
        self.assertIn("docker rm -f", text)
        for rel in ("system/build.prop", "vendor/build.prop", "odm/etc/build.prop",
                    "product/etc/build.prop", "system_ext/etc/build.prop",
                    "vendor_dlkm/etc/build.prop", "vendor/odm_dlkm/etc/build.prop"):
            self.assertIn(rel, text)

    def test_rt_builder_can_opt_in_without_overwriting_base(self):
        text = (ROOT / "build" / "build_rt_v89_image.sh").read_text(encoding="utf-8")
        self.assertIn('G98_ENFORCE_HIDDEN_API:-0', text)
        self.assertIn("build_hiddenapi_enforced.sh", text)
        self.assertIn("FROM $BASE_IMAGE", text)
        self.assertIn('BASE_IMAGE="${G98_BASE_IMAGE:', text)


if __name__ == "__main__":
    unittest.main()
