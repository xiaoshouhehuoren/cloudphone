#!/usr/bin/env python3
"""Offline regressions for personalized home SSIDs and the richer neighbor set."""
from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
import tempfile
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
        names_by_site = wifi_world.site_ssids("/nonexistent", 1797660000)
        all_ssids = []
        all_bssids = []
        for site in wifi_world.SITES:
            names = names_by_site[site.index]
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


class GeoSsidPoolTests(unittest.TestCase):
    CELL_A = (3024, 12013)
    CELL_B = (3025, 12013)

    @staticmethod
    def write_geo(root, container, lat, lon):
        folder = Path(root) / container
        folder.mkdir(exist_ok=True)
        (folder / "persona.json").write_text(
            json.dumps({"geo": {"lat": lat, "lon": lon}}), encoding="utf-8")

    def test_pool_has_4096_safe_unique_names_and_natural_mix(self):
        pool = wifi_world.geo_ssid_pool(self.CELL_A)
        self.assertEqual(len(pool), wifi_world.GEO_SSID_POOL_SIZE)
        self.assertEqual(len(pool), 4096)
        self.assertEqual(len(set(pool)), 4096)
        self.assertTrue(all(persona.valid_wifi_ssid(n) for n in pool))
        self.assertFalse(set(pool) & set(persona.PERSONAL_WIFI_SSIDS))
        self.assertFalse(set(pool) & set(wifi_world.NEIGHBOR_SSID_CATALOG))
        chinese = [n for n in pool if any(ord(ch) > 127 for ch in n)]
        self.assertGreaterEqual(len(chinese), 2800)
        self.assertTrue(any(n.endswith("有限公司") for n in chinese))
        self.assertTrue(any("工作室" in n for n in chinese))
        self.assertTrue(any("的猫" in n or "的咖啡" in n for n in chinese))
        for prefix in ("TP-LINK", "HUAWEI", "ChinaNet", "CMCC", "Xiaomi", "Tenda"):
            share = sum(1 for n in pool if n.startswith(prefix)) / float(len(pool))
            self.assertLess(share, 0.03, prefix)
        # 别名池不再用字典序当扫描顺序。
        self.assertNotEqual(list(pool), sorted(pool))

    def test_pool_is_location_seeded_and_cached(self):
        first = wifi_world.geo_ssid_pool(self.CELL_A)
        self.assertIs(first, wifi_world.geo_ssid_pool(self.CELL_A))
        other = wifi_world.geo_ssid_pool(self.CELL_B)
        self.assertNotEqual(first, other)
        self.assertNotEqual(set(first), set(other))
        self.assertLess(len(set(first) & set(other)), 800)
        self.assertGreater(len(set(first) - set(other)), 3000)

    def test_active_bss_rotate_on_a_staggered_six_hour_schedule(self):
        now = 1797660000
        period = wifi_world.NEIGHBOR_ROTATE_SECONDS
        self.assertEqual(period, 21600)
        a = wifi_world.site_ssids("/nonexistent", now)
        self.assertEqual(a, wifi_world.site_ssids("/nonexistent", now))
        names = [name for site_index in sorted(a) for name in a[site_index]]
        self.assertEqual(len(names), 165)
        self.assertEqual(len(set(names)), 165)
        for site_names in a.values():
            self.assertEqual(len(site_names), 3)
            self.assertEqual(len(set(site_names)), 3)
            self.assertTrue(all(persona.valid_wifi_ssid(n) for n in site_names))
        b = wifi_world.site_ssids("/nonexistent", now + period)
        changed = sum(a[i][j] != b[i][j] for i in a for j in range(3))
        self.assertEqual(changed, 165)
        half = wifi_world.site_ssids("/nonexistent", now + period // 2)
        half_changed = sum(a[i][j] != half[i][j] for i in a for j in range(3))
        self.assertGreater(half_changed, 0)
        self.assertLess(half_changed, 165)
        self.assertEqual(wifi_world.site_ssids("/nonexistent", now + 1), a)

    def test_geographic_cells_avoid_cross_cell_collisions_and_drive_cli(self):
        with tempfile.TemporaryDirectory() as td:
            geos = {
                "wx1": (30.241, 120.131), "wx2": (30.251, 120.131),
                "wx3": (30.241, 120.141), "wx4": (30.251, 120.141),
                "wx5": (30.261, 120.161),
            }
            for c, (lat, lon) in geos.items():
                self.write_geo(td, c, lat, lon)
            cells = {wifi_world.anchor_cell(c, td) for c in wifi_world.CONTAINERS}
            self.assertEqual(len(cells), 5)
            now = 1797660000
            active = wifi_world.site_ssids(td, now)
            all_names = [name for names in active.values() for name in names]
            self.assertEqual(len(all_names), 165)
            self.assertEqual(len(set(all_names)), 165)
            # 同一 0.01° 格子里移动不换池，越界才换邻域。
            self.write_geo(td, "wx1", 30.245, 120.135)
            self.assertEqual(wifi_world.site_ssids(td, now), active)

            def run_cli(command):
                return subprocess.run(
                    [sys.executable, str(HOST / "wifi_world.py"), command,
                     "--serve-root", td, "--now", str(now)],
                    capture_output=True, text=True, check=True).stdout

            stats = run_cli("pool-stats").splitlines()
            self.assertEqual(stats[0], "cell|phones|pool|active_bss|currently_unseen|rotate_seconds")
            self.assertEqual(len(stats), 6)
            for line in stats[1:]:
                cell, phones, pool, active_count, unseen, rotate = line.split("|")
                self.assertEqual(pool, "4096")
                self.assertEqual(active_count, "33")
                self.assertEqual(unseen, "4063")
                self.assertEqual(rotate, "21600")
            listed = run_cli("ssids").splitlines()
            self.assertEqual(len(listed), 165)
            self.assertEqual(len({line.split("|", 2)[2] for line in listed}), 165)
            self.assertEqual({line.split("|", 2)[2] for line in listed}, set(all_names))

            # 越过网格边界后，wx1 所在格子的 33 个活跃名字应该换掉大部分。
            self.write_geo(td, "wx1", 30.261, 120.131)
            moved = wifi_world.site_ssids(td, now)
            changed = sum(active[i][j] != moved[i][j]
                          for i in range(11) for j in range(3))
            self.assertGreater(changed, 25)

    def test_rotation_cli_maps_configured_neighbor_bss_to_current_names(self):
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td)
            (run_dir / "neighbors.table").write_text(
                "wlan7|old|g|1|-80|aa|wpa2|1|7|12\n"
                "wlan8|old|g|6|-78|bb|wpa2|2|8|12\n", encoding="utf-8")
            # wlan8 的 neighbors.table 行存在但配置缺失；g98h08b 配置也缺失。
            (run_dir / "home_g98h1.conf").write_text(
                "interface=g98h1\nssid=home-old\nwpa_passphrase=test\n",
                encoding="utf-8")
            (run_dir / "nb_wlan7.conf").write_text(
                "interface=wlan7\nssid=old\nwpa_passphrase=test\n",
                encoding="utf-8")
            for iface in ("g98h07a", "g98h07b", "g98h08a"):
                (run_dir / ("nb_%s.conf" % iface)).write_text(
                    "interface=%s\nssid=old\nwpa_passphrase=test\n" % iface,
                    encoding="utf-8")
            now = 1797660000
            names = wifi_world.site_ssids("/nonexistent", now)
            expected = {
                ("wlan7", 0, 0, names[0][0]),
                ("g98h07a", 0, 1, names[0][1]),
                ("g98h07b", 0, 2, names[0][2]),
                ("g98h08a", 1, 1, names[1][1]),
            }
            got = set(wifi_world.rotation_rows("/nonexistent", td, now))
            self.assertEqual(got, expected)
            out = subprocess.run(
                [sys.executable, str(HOST / "wifi_world.py"), "rotation",
                 "--serve-root", "/nonexistent", "--run-dir", td,
                 "--now", str(now)],
                capture_output=True, text=True, check=True).stdout.splitlines()
            self.assertEqual(
                {tuple(line.split("|", 3)[:3]) + (line.split("|", 3)[3],)
                 for line in out}, {(i, str(s), str(b), n)
                                    for i, s, b, n in expected})
            self.assertFalse(any(line.startswith("home_") for line in out))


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
        self.assertIn('/root/g98-wifi-rotate.sh', drift)
        self.assertIn('ROTATE_SCRIPT=${G98_WIFI_ROTATE_SCRIPT:-/root/g98-wifi-rotate.sh}', drift)
        rotation = read("g98-wifi-rotate.sh")
        self.assertIn('nb_${IF}.conf', rotation)
        self.assertIn('hostapd -B', rotation)
        self.assertIn('iw dev "$1" info', rotation)
        self.assertIn("g98-wifi-rotate.sh",
                      (ROOT / "repro/export-golden.sh").read_text(encoding="utf-8"))
        self.assertIn("g98-wifi-rebuild.sh",
                      (ROOT / "deploy/hwsim/install-hwsim.sh").read_text(encoding="utf-8"))
        self.assertIn("wifi_world.py",
                      (ROOT / "repro/export-golden.sh").read_text(encoding="utf-8"))

    def test_bash_syntax_and_bump_mac_wrap(self):
        for name in ("g98-wifi-ap.sh", "g98-wifi-identity.sh",
                     "g98-wifi-drift.sh", "g98-wifi-rotate.sh"):
            rc = subprocess.run(["bash", "-n", str(HOST / name)], capture_output=True)
            self.assertEqual(rc.returncode, 0, rc.stderr.decode("utf-8", "replace"))
        src = read("g98-wifi-ap.sh")
        match = re.search(r"^bump_mac\(\) \{.*?^\}", src, re.M | re.S)
        self.assertIsNotNone(match)
        cmd = match.group(0) + '\nbump_mac "02:fe:11:22:33:55" 2'
        rc = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
        self.assertEqual(rc.returncode, 0, rc.stderr)
        self.assertEqual(rc.stdout.strip(), "02:fe:11:22:33:57")

    def test_rotate_matches_iw_hex_escaped_chinese_ssid(self):
        rotation = read("g98-wifi-rotate.sh")
        self.assertIn("ssid_matches", rotation)
        match = re.search(r"^ssid_display\(\) \{.*?^\}", rotation, re.M | re.S)
        self.assertIsNotNone(match)
        function = match.group(0)
        for name in ("小樱桃的狗", "Home-5G"):
            expected = "".join(
                chr(b) if 0x20 <= b <= 0x7e and b != 0x5c else "\\x%02x" % b
                for b in name.encode("utf-8")
            )
            rc = subprocess.run(
                ["bash", "-c", "PYTHON3=python3\n" + function + '\nssid_display "$1"', "_", name],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(rc.stdout, expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
