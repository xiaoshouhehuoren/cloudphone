#!/usr/bin/env python3
"""Offline regressions for personalized home SSIDs and the richer neighbor set."""
from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "host"
sys.path.insert(0, str(HOST))
import persona  # noqa: E402
import wifi_world  # noqa: E402


def read(name):
    return (HOST / name).read_text(encoding="utf-8")


GEO_CN = {"cc": "CN", "region": "浙江", "city": "杭州", "isp": "中国移动",
          "asn": "AS56048", "mobile": True}
GEO_US = {"cc": "US", "region": "California", "city": "Los Angeles", "isp": "T-Mobile",
          "asn": "AS21928", "mobile": True}


class PersonalSsidTests(unittest.TestCase):
    def test_pool_is_350_safe_unique_names_with_five_disjoint_groups(self):
        names = list(persona.PERSONAL_WIFI_SSIDS)
        self.assertEqual(len(names), 350)
        self.assertEqual(len(set(names)), 350)
        self.assertTrue(all(persona.valid_wifi_ssid(x) for x in names))
        groups = [set(names[i:i + 70]) for i in range(0, 350, 70)]
        self.assertTrue(all(len(g) == 70 for g in groups))
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                self.assertFalse(groups[i] & groups[j])
        # 旧 50 个名字保留在前，新扩的 300 个不与邻居广播撞名。
        self.assertEqual(tuple(names[:50]), wifi_world._BASE_PERSONAL_WIFI_SSIDS)
        generated = set(names[50:])
        self.assertTrue(generated)
        self.assertFalse(generated & set(wifi_world.ASSIGNED_NEIGHBOR_NAMES))

    def test_valid_ssid_rejects_separator_or_oversize(self):
        self.assertTrue(persona.valid_wifi_ssid("A" * 32))
        self.assertTrue(persona.valid_wifi_ssid("猫" * 10))
        for bad in ("", " leading", "trailing ", "A" * 33, "猫" * 11, "a|b",
                    "line\nbreak", "tab\tinside", "nul\x00byte"):
            self.assertFalse(persona.valid_wifi_ssid(bad), repr(bad))

    def test_derive_is_deterministic_and_mixes_personal_names(self):
        seen = set()
        picks = 0
        for i in range(600):
            secret = ("seed-%04d" % i).encode()
            got = persona.derive("wx1", GEO_CN, 1, secret, index=1)
            again = persona.derive("wx1", GEO_CN, 1, secret, index=1)
            self.assertEqual(got, again)
            ssid = got["wifi"]["ssid"]
            self.assertTrue(persona.valid_wifi_ssid(ssid))
            seen.add(ssid)
            picks += ssid in persona.PERSONAL_WIFI_SSIDS
        # The intended mix is 55% personal / 45% router-model names. Keep a wide
        # deterministic band so drift in unrelated RNG consumption is still caught.
        self.assertGreater(picks, 290)
        self.assertLess(picks, 370)
        self.assertGreaterEqual(len(seen), 15)

    def test_derive_generation_rotates_within_wx1_group(self):
        personal_generations = set()
        for i in range(20):
            secret = ("rotate-%04d" % i).encode()
            a = persona.derive("wx1", GEO_CN, 1, secret, index=1)["wifi"]["ssid"]
            b = persona.derive("wx1", GEO_CN, 2, secret, index=1)["wifi"]["ssid"]
            if a in persona.PERSONAL_WIFI_SSIDS and b in persona.PERSONAL_WIFI_SSIDS:
                self.assertNotEqual(a, b)
                self.assertTrue(set((a, b)) <= set(persona.PERSONAL_WIFI_SSIDS[:70]))
                personal_generations.add((a, b))
        self.assertTrue(personal_generations)

    def test_derive_personal_choice_changes_only_ssid(self):
        checked = 0
        for i in range(100):
            secret = ("only-ssid-%04d" % i).encode()
            custom = persona.derive("wx2", GEO_CN, 3, secret, index=2)
            with patch.object(persona, "PERSONAL_SSID_PERMILLE", 0):
                model_only = persona.derive("wx2", GEO_CN, 3, secret, index=2)
            if custom["wifi"]["ssid"] in persona.PERSONAL_WIFI_SSIDS:
                a = copy.deepcopy(custom)
                b = copy.deepcopy(model_only)
                a["wifi"].pop("ssid")
                b["wifi"].pop("ssid")
                self.assertEqual(a, b)
                checked += 1
        self.assertGreater(checked, 30)

    def test_derive_non_cn_never_selects_personal_pool(self):
        for i in range(200):
            got = persona.derive("wx1", GEO_US, 1, ("us-%04d" % i).encode(), index=1)
            self.assertNotIn(got["wifi"]["ssid"], persona.PERSONAL_WIFI_SSIDS)

    def test_next_personal_ssid_stays_in_own_group_and_skips_used(self):
        wx1 = list(persona.PERSONAL_WIFI_SSIDS[:70])
        wx2 = list(persona.PERSONAL_WIFI_SSIDS[70:140])
        reg = {"personas": {"wx2": {"ssid": wx1[0]}}}
        self.assertEqual(persona.next_personal_ssid(reg, "wx1"), wx1[1])
        reg = {"personas": {"wx2": {"ssid": wx2[0]}}}
        self.assertEqual(persona.next_personal_ssid(reg, "wx1"), wx1[0])
        decided = wx1[:3] + wx2[:2]
        reg = {"personas": {"other%d" % i: {"ssid": x} for i, x in enumerate(decided)}}
        self.assertEqual(persona.next_personal_ssid(reg, "wx1"), wx1[3])
        self.assertNotIn(persona.next_personal_ssid(reg, "wx1"), decided)

    def test_next_personal_ssid_exhausted_returns_none(self):
        reg = {"personas": {"wx%d" % (i + 1): {"ssid": name}
                            for i, name in enumerate(persona.PERSONAL_WIFI_SSIDS)}}
        self.assertIsNone(persona.next_personal_ssid(reg, "wx1"))

    def test_cli_exposes_restyle_wifi(self):
        called = []

        def fake(args):
            called.append(args)
            return persona.EXIT_OK

        with patch.object(persona, "cmd_restyle_wifi", side_effect=fake):
            rc = persona.main(["restyle-wifi", "--dry-run", "wx1", "wx2"])
        self.assertEqual(rc, persona.EXIT_OK)
        self.assertEqual(called[0].containers, ["wx1", "wx2"])
        self.assertTrue(called[0].dry_run)


class RestyleWifiCommandTests(unittest.TestCase):
    def args(self, **overrides):
        base = dict(containers=["wx1"], ssid="小橘子的窝", force=False,
                    dry_run=False, json=False, no_apply=False, no_restart=False,
                    all=False)
        base.update(overrides)
        return SimpleNamespace(**base)

    def make_persona(self):
        return {
            "wifi": {"ssid": "old-ssid", "psk": "unchanged", "bssid": "unchanged"},
            "sim": {"iccid": "89860000000000000000"},
            "updated_at": "old-time",
        }

    def test_conflict_with_other_container_refuses_without_writing(self):
        p = self.make_persona()
        reg = {"personas": {"wx2": {"ssid": "小橘子的窝"}}}
        with patch.object(persona, "containers", return_value=["wx1"]), \
             patch.object(persona, "lock_acquire", return_value=None), \
             patch.object(persona, "load_registry", return_value=reg), \
             patch.object(persona, "load_persona", return_value=p), \
             patch.object(persona, "save_persona") as save, \
             patch.object(persona, "save_registry") as save_registry, \
             patch.object(persona, "apply_persona") as apply:
            rc = persona.cmd_restyle_wifi(self.args())
        self.assertEqual(rc, persona.EXIT_CONSISTENCY)
        save.assert_not_called()
        save_registry.assert_not_called()
        apply.assert_not_called()

    def test_dry_run_changes_nothing(self):
        with patch.object(persona, "containers", return_value=["wx1"]), \
             patch.object(persona, "lock_acquire", return_value=None), \
             patch.object(persona, "load_registry", return_value={"personas": {}}), \
             patch.object(persona, "load_persona", return_value=self.make_persona()), \
             patch.object(persona, "save_persona") as save, \
             patch.object(persona, "save_registry") as save_registry, \
             patch.object(persona, "apply_persona") as apply:
            rc = persona.cmd_restyle_wifi(self.args(dry_run=True))
        self.assertEqual(rc, persona.EXIT_OK)
        save.assert_not_called()
        save_registry.assert_not_called()
        apply.assert_not_called()

    def test_real_apply_keeps_other_identity_fields_and_supports_no_restart(self):
        p = self.make_persona()
        lock = unittest.mock.MagicMock()
        with (unittest.mock.patch.object(persona, "containers", return_value=["wx1"]),
              unittest.mock.patch.object(persona, "lock_acquire", return_value=lock),
              unittest.mock.patch.object(persona, "load_registry", return_value={"personas": {}}),
              unittest.mock.patch.object(persona, "load_persona", return_value=p),
              unittest.mock.patch.object(persona, "save_persona") as save,
              unittest.mock.patch.object(persona, "registry_upsert", return_value={"personas": {}}),
              unittest.mock.patch.object(persona, "save_registry") as save_registry,
              unittest.mock.patch.object(persona, "apply_persona", return_value=["rebuild wifi"]) as apply):
            rc = persona.cmd_restyle_wifi(self.args(no_restart=True))
        self.assertEqual(rc, persona.EXIT_OK)
        saved = save.call_args.args[1]
        self.assertEqual(save.call_args.args[0], "wx1")
        self.assertEqual(saved["wifi"]["ssid"], "小橘子的窝")
        self.assertEqual(saved["sim"], p["sim"])
        self.assertEqual(saved["wifi"]["psk"], "unchanged")
        self.assertEqual(saved["wifi"]["bssid"], "unchanged")
        self.assertNotEqual(saved["updated_at"], p["updated_at"])
        self.assertEqual(p["wifi"]["ssid"], "old-ssid")
        self.assertEqual(apply.call_args.args, ("wx1", saved, "wifi"))
        self.assertFalse(apply.call_args.kwargs["restart_container"])
        self.assertTrue(apply.call_args.kwargs["no_restart"])
        save_registry.assert_called_once()
        lock.close.assert_called_once_with()

    def test_no_apply_writes_persona_but_skips_device(self):
        with (unittest.mock.patch.object(persona, "containers", return_value=["wx1"]),
              unittest.mock.patch.object(persona, "lock_acquire", return_value=None),
              unittest.mock.patch.object(persona, "load_registry", return_value={"personas": {}}),
              unittest.mock.patch.object(persona, "load_persona", return_value=self.make_persona()),
              unittest.mock.patch.object(persona, "save_persona") as save,
              unittest.mock.patch.object(persona, "registry_upsert", return_value={"personas": {}}),
              unittest.mock.patch.object(persona, "save_registry") as save_registry,
              unittest.mock.patch.object(persona, "apply_persona") as apply):
            rc = persona.cmd_restyle_wifi(self.args(no_apply=True))
        self.assertEqual(rc, persona.EXIT_OK)
        save.assert_called_once()
        save_registry.assert_called_once()
        apply.assert_not_called()


class WorldModelTests(unittest.TestCase):
    def test_sites_plan_55_radios_and_165_unique_bssids(self):
        self.assertEqual(wifi_world.NEIGHBOR_SITE_COUNT, 55)
        self.assertEqual(wifi_world.TOTAL_HWSIM_RADIOS, 67)
        self.assertEqual(len(wifi_world.SITES), 55)
        self.assertEqual([s.hwsim for s in wifi_world.SITES], list(range(7, 62)))
        all_ssids = []
        all_bssids = []
        for site in wifi_world.SITES:
            names = (site.ssid,) + tuple(x[1] for x in site.backend)
            bssids = (site.bssid,) + site.extras
            self.assertEqual(len(names), 3)
            self.assertEqual(len(set(names)), 3)
            self.assertEqual(len(set(bssids)), 3)
            self.assertTrue(all(persona.valid_wifi_ssid(n) for n in names))
            self.assertEqual(len(site.extra_interfaces), 2)
            all_ssids.extend(names)
            all_bssids.extend(bssids)
        self.assertEqual(len(all_ssids), 165)
        self.assertEqual(len(set(all_ssids)), 165)
        self.assertEqual(len(set(all_bssids)), 165)
        self.assertEqual(wifi_world.NEIGHBOR_SSID_CATALOG, tuple(wifi_world.NEIGHBOR_SSID_CATALOG))
        self.assertEqual(len(wifi_world.NEIGHBOR_SSID_CATALOG), 420)

    def test_home_bits_are_55_to_59_and_neighbor_bits_are_0_to_54(self):
        self.assertEqual(wifi_world.HOME_GROUP["wx1"], 1 << 55)
        self.assertEqual(wifi_world.HOME_GROUP["wx5"], 1 << 59)
        for site in wifi_world.SITES:
            self.assertEqual(site.group, 1 << site.index)
        union = 0
        for site in wifi_world.SITES:
            union |= site.group
        self.assertEqual(union, (1 << 55) - 1)

    def test_visibility_changes_over_a_walk_and_keeps_home_bits(self):
        start = 1797660000
        for c in wifi_world.CONTAINERS:
            masks = set()
            counts = []
            for i in range(48):
                now = start + i * 300
                visible = wifi_world.visible_sites(c, now, "/nonexistent")
                mask = wifi_world.visibility_mask(c, now, "/nonexistent")
                self.assertTrue(mask & wifi_world.HOME_GROUP[c])
                self.assertEqual(mask & ((1 << 55) - 1),
                                 sum(s.group for s in visible))
                masks.add(mask)
                counts.append(len(visible))
            self.assertGreater(len(masks), 1, c)
            self.assertGreaterEqual(min(counts), 5, c)
            self.assertLessEqual(max(counts), 45, c)
            self.assertLessEqual(max(counts) - min(counts), 25, c)

    def test_distance_driven_rssi_changes_and_owner_visibility_agrees(self):
        site = wifi_world.SITES[0]
        samples = [wifi_world.neighbor_primary_rssi(site, "/nonexistent", 1797660000 + i * 20)
                   for i in range(90)]
        self.assertGreater(len(set(samples)), 3)
        for now in (1797660000, 1797663600):
            for c in wifi_world.CONTAINERS:
                seen = {s.index for s in wifi_world.visible_sites(c, now, "/nonexistent")}
                for s in wifi_world.SITES:
                    visible, _rssi = wifi_world.site_view(c, s, now, "/nonexistent")
                    self.assertEqual(visible, s.index in seen)

    def test_real_persona_geo_moves_anchor_but_fallback_is_deterministic(self):
        a1 = wifi_world.anchor_position("wx1", "/nonexistent")
        a1b = wifi_world.anchor_position("wx1", "/nonexistent")
        self.assertEqual(a1, a1b)
        self.assertLessEqual(wifi_world.distance_m(a1, (0, 0)),
                             wifi_world.FALLBACK_ANCHOR_RADIUS_M + 1e-6)
        with __import__("tempfile").TemporaryDirectory() as td:
            os_dir = Path(td) / "wx1"
            os_dir.mkdir()
            (os_dir / "persona.json").write_text(
                json.dumps({"geo": {"lat": 30.291668, "lon": 120.172156}}), encoding="utf-8")
            got = wifi_world.anchor_position("wx1", td)
        self.assertNotEqual(a1, got)
        self.assertAlmostEqual(got[0], (120.172156 - wifi_world.CENTER_LON)
                               * wifi_world.METERS_PER_DEG_LON, places=5)
        self.assertAlmostEqual(got[1], (30.291668 - wifi_world.CENTER_LAT)
                               * wifi_world.METERS_PER_DEG_LAT, places=5)

    def test_cli_masks_and_targets_read_the_runtime_tables(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            (run / "homes.table").write_text("wx1|g98h1|phy1|1|SSID|psk|bssid|g|1|\n", encoding="utf-8")
            neighbors, extras = wifi_world.plan_rows(td, 1797660000)
            rows = []
            for hw, ssid, band, ch, bssid, group, rssi, tx in neighbors:
                ifname = "wlan7" if hw == 7 else "missing"
                rows.append("|".join(map(str, (ifname, ssid, band, ch, rssi, bssid,
                                                "wpa2", group, hw, tx))))
            (run / "neighbors.table").write_text("\n".join(rows) + "\n", encoding="utf-8")
            masks = subprocess.run([sys.executable, str(HOST / "wifi_world.py"), "masks",
                                    "--serve-root", "/nonexistent", "--run-dir", td,
                                    "--now", "1797660000"],
                                   capture_output=True, text=True, check=True).stdout
            self.assertEqual([ln.split("|")[0] for ln in masks.splitlines()], ["wx1"])
            targets = subprocess.run([sys.executable, str(HOST / "wifi_world.py"), "targets",
                                      "--serve-root", "/nonexistent", "--run-dir", td,
                                      "--now", "1797660000"],
                                     capture_output=True, text=True, check=True).stdout
            self.assertEqual(targets.strip().split("|")[0], "wlan7")

    def test_home_ssid_cli_uses_70_name_groups(self):
        for group in range(5):
            got = subprocess.run([sys.executable, str(HOST / "wifi_world.py"), "home-ssids",
                                  "--group", str(group), "--pick", "0"],
                                 capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(got, wifi_world.PERSONAL_WIFI_SSIDS[group * 70])


class ShellWifiAssetTests(unittest.TestCase):
    def test_fallback_pool_is_the_legacy_50_and_helper_supplies_350(self):
        src = read("g98-wifi-identity.sh")
        match = re.search(r"^PERSONAL_SSIDS=\(\n(.*?)^\)", src, re.M | re.S)
        self.assertIsNotNone(match)
        names = re.findall(r'"([^"]+)"', match.group(1))
        self.assertEqual(names, list(wifi_world._BASE_PERSONAL_WIFI_SSIDS))
        self.assertIn("home-ssids", src)
        self.assertIn("--pick", src)

    def test_ap_uses_dynamic_world_plan_not_embedded_names(self):
        src = read("g98-wifi-ap.sh")
        self.assertIn("RADIOS=${G98_WIFI_RADIOS:-67}", src)
        self.assertIn('WORLD_HELPER=${G98_WIFI_WORLD:-/root/wifi_world.py}', src)
        self.assertIn('"$PYTHON3" "$WORLD_HELPER" plan', src)
        self.assertIn('while IFS=\'|\' read -r N_HW N_SSID N_BAND N_CH N_BSSID N_GROUP N_RSSI N_TXP', src)
        self.assertIn('done < "$NEIGHBOR_PLAN"', src)
        self.assertIn('while IFS=\'|\' read -r X_IF X_HW X_SSID X_BAND X_CH X_BSSID X_TX', src)
        self.assertIn('done < "$NEIGHBOR_EXTRAS_PLAN"', src)
        self.assertIn('done < "$NEIGHBOR_EXTRAS_PENDING"', src)
        self.assertNotIn("NEIGHBORS <<'EOF'", src)
        self.assertNotIn("NEIGHBOR_EXTRAS <<'EOF'", src)
        self.assertNotIn("NEIGHBOR_BITS", src)
        self.assertIn("neighbors.table", src)
        self.assertIn("hwsim 序号与初始 txpower", src)

    def test_extra_bss_created_before_any_hostapd_starts(self):
        src = read("g98-wifi-ap.sh")
        marker = 'done < "$NEIGHBOR_EXTRAS_PLAN"'
        create_end = src.rindex(marker)
        create_start = src.rindex('while IFS=\'|\' read -r X_IF X_HW X_SSID', 0, create_end)
        create_block = src[create_start:create_end]
        # All extra vifs on one phy must be created while down before any of
        # their hostapd instances starts. Starting one first turns a later
        # interface-add into a phy state reset and the earlier BSS disconnects.
        self.assertNotIn("hostapd -B", create_block)
        self.assertNotIn('ip link set "$X_IF" up', create_block)
        startup_block = src[create_end:]
        up_pos = startup_block.index('ip link set "$X_IF" up')
        hostapd_pos = startup_block.index("hostapd -B")
        self.assertLess(up_pos, hostapd_pos)
        self.assertIn('done < "$NEIGHBOR_EXTRAS_PENDING"', startup_block)

    def test_scripts_delegate_world_and_bump_mac_wrap(self):
        visible = read("g98-wifi-visible.sh")
        drift = read("g98-wifi-drift.sh")
        self.assertIn('WORLD_HELPER=${G98_WIFI_WORLD:-/root/wifi_world.py}', visible)
        self.assertIn('"$PYTHON3" "$WORLD_HELPER" masks', visible)
        self.assertNotIn("128 <<", visible)
        self.assertIn('WORLD_HELPER=${G98_WIFI_WORLD:-/root/wifi_world.py}', drift)
        self.assertIn('"$PYTHON3" "$WORLD_HELPER" targets', drift)
        self.assertIn('/root/g98-wifi-visible.sh', drift)
        self.assertIn("g98-wifi-rebuild.sh",
                      (ROOT / "deploy/hwsim/install-hwsim.sh").read_text(encoding="utf-8"))
        self.assertIn("wifi_world.py",
                      (ROOT / "repro/export-golden.sh").read_text(encoding="utf-8"))

    def test_bash_syntax_and_bump_mac_wrap(self):
        for name in ("g98-wifi-ap.sh", "g98-wifi-identity.sh"):
            rc = subprocess.run(["bash", "-n", str(HOST / name)], capture_output=True)
            self.assertEqual(rc.returncode, 0, rc.stderr.decode("utf-8", "replace"))
        src = read("g98-wifi-ap.sh")
        match = re.search(r"^bump_mac\(\) \{.*?^\}", src, re.M | re.S)
        self.assertIsNotNone(match)
        cmd = match.group(0) + '\nbump_mac "02:fe:11:22:33:55" 2'
        rc = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
        self.assertEqual(rc.returncode, 0, rc.stderr)
        self.assertEqual(rc.stdout.strip(), "02:fe:11:22:33:57")


if __name__ == "__main__":
    unittest.main(verbosity=2)
