#!/usr/bin/env python3
"""v1.1.12 Regression: issue #46 remove comments from public key comparison / #48 summon old 1000m compatibility / #47 sentinel stack cleanup."""
import os
import sys
import unittest
from contextlib import ExitStack
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAC_DIR = os.path.join(ROOT, "mac")
WIN_DIR = os.path.join(ROOT, "win", "scripts")
if MAC_DIR not in sys.path:
    sys.path.insert(0, MAC_DIR)

import car_patch  # noqa: E402
import mcu_mod  # noqa: E402


class _FakeDevice(object):
    """Offline simulation of in-vehicle unit duplicate bytes (when summon old version 1000m / new version 10000m are mixed)."""

    def __init__(self, profile="default"):
        self.profile = profile
        self.overlay = {}
        self.cmds = []
        self.enabled = set()
        self.umount_calls = []

    def seed_legacy(self):
        eff = car_patch._eff_patches("summon", self.profile)
        for p in eff[:2]:
            self.overlay[(p["var"], int(p["off"]))] = p["legacy_new"][0].lower()
        return eff

    def probe(self, ids, profile=None):
        bt = {}
        for gid in ids:
            if car_patch.KINDS[gid] != "lib":
                continue
            for i, p in enumerate(car_patch._eff_patches(gid, self.profile)):
                k = (p["var"], int(p["off"]))
                bt["%s_%d" % (gid, i)] = self.overlay.get(k, p["old"]).lower()
        return {"bt": bt, "sz": {}, "og": {}, "om": {}, "mt": {}, "no": {},
                "meta": {}, "legacy_mounts": [], "legacy_dir": False}, ""

    def ssh(self, cmd, timeout=90):
        self.cmds.append(cmd)
        import re
        for m in re.finditer(
                r"printf '((?:\\x[0-9a-fA-F]{2})*)' \| dd of=(\S+) bs=1 seek=(\d+) conv=notrunc",
                cmd):
            data = bytes.fromhex(m.group(1).replace("\\x", ""))
            path, off = m.group(2), int(m.group(3))
            var = next(v for v, f in car_patch.FILES.items() if f["copy"] == path)
            self.overlay[(var, off)] = data.hex()
        if "echo cleaned" in cmd:
            return True, "cleaned\n", ""
        if "sv restart" in cmd or "sv status" in cmd or cmd.startswith("sv stop"):
            return True, "run: svc: (pid 200) 10s\nrun: svc: (pid 200) 15s\nSERVICE_STABLE\n", ""
        if "mount --bind" in cmd:
            return True, "mounted\n", ""
        return True, "ok\n", ""

    def umount(self, target):
        self.umount_calls.append(target)
        return True, "left=0"

    def note(self, gid, on):
        if on:
            self.enabled.add(gid)
        else:
            self.enabled.discard(gid)


def _ctx(dev):
    return [
        mock.patch.object(car_patch, "_layout", return_value={}),
        mock.patch.object(car_patch, "_probe", side_effect=dev.probe),
        mock.patch.object(car_patch, "ssh_ok", side_effect=dev.ssh),
        mock.patch.object(car_patch, "_enabled_groups_state", side_effect=lambda: dev.enabled),
        mock.patch.object(car_patch, "_refresh_profile", side_effect=lambda _v=None: dev.profile),
        mock.patch.object(car_patch.mcu_mod, "xpin_off", return_value=(True, "ok", [])),
        mock.patch.object(car_patch.mcu_mod, "legacy_cleanup", return_value={
            "ok": True, "mounts": [], "removed": False, "detail": ""}),
        mock.patch.object(car_patch.mcu_mod, "sync_copies", return_value={
            "ok": True, "stale": [], "mounted": [], "fp": {}, "meta": {}, "detail": ""}),
        mock.patch.object(car_patch.mcu_mod, "record_copy_meta", return_value=True),
        mock.patch.object(car_patch.mcu_mod, "gui_guard_active", return_value=False),
        mock.patch.object(car_patch.mcu_mod, "webcam_full_active", return_value=False),
        mock.patch.object(car_patch.mcu_mod, "_umount_all", side_effect=dev.umount),
        mock.patch.object(car_patch.mcu_mod, "_service_health_command", return_value="sv status x"),
        mock.patch.object(car_patch.mcu_mod, "_service_is_running", return_value=True),
        mock.patch.object(car_patch, "_conflicting_other_entry", return_value=None),
        mock.patch.object(car_patch, "status", return_value={
            "ok": True, "groups": {"summon": {"state": "on", "mounted": True}}}),
        mock.patch.object(car_patch, "_note_group", side_effect=dev.note),
    ]


def _with_ctx(ctxs, fn):
    with ExitStack() as stack:
        for c in ctxs:
            stack.enter_context(c)
        return fn()


class TestSummonLegacy1000m(unittest.TestCase):
    def test_classify_accepts_legacy_1000m_as_on(self):
        eff = car_patch._eff_patches("summon", "default")
        bt = {"summon_0": eff[0]["legacy_new"][0], "summon_1": eff[1]["legacy_new"][0],
              "summon_2": eff[2]["new"]}
        st = car_patch._classify(car_patch.BY_ID["summon"], {"bt": bt})
        self.assertEqual(st, "on")

    def test_classify_fsd_cn_legacy_1000m_as_on(self):
        eff = car_patch._eff_patches("summon", "fsd-cn")
        bt = {"summon_0": eff[0]["legacy_new"][0], "summon_1": eff[1]["legacy_new"][0],
              "summon_2": eff[2]["new"]}
        with mock.patch.object(car_patch, "_PROFILE", "fsd-cn"):
            st = car_patch._classify(car_patch.BY_ID["summon"], {"bt": bt})
        self.assertEqual(st, "on")

    def test_classify_mixed_legacy_and_new_still_on(self):
        eff = car_patch._eff_patches("summon", "default")
        bt = {"summon_0": eff[0]["legacy_new"][0], "summon_1": eff[1]["new"],
              "summon_2": eff[2]["new"]}
        self.assertEqual(car_patch._classify(car_patch.BY_ID["summon"], {"bt": bt}), "on")

    def test_classify_other_bytes_still_unknown(self):
        eff = car_patch._eff_patches("summon", "default")
        bt = {"summon_0": "deadbeef", "summon_1": eff[1]["old"], "summon_2": eff[2]["old"]}
        self.assertEqual(car_patch._classify(car_patch.BY_ID["summon"], {"bt": bt}), "unknown")

    def test_apply_lib_upgrades_legacy_1000m_to_10000m_in_place(self):
        dev = _FakeDevice("default")
        eff = dev.seed_legacy()
        res = _with_ctx(_ctx(dev), lambda: car_patch.apply_lib("summon"))
        self.assertTrue(res["ok"], res)
        for p in eff:
            self.assertEqual(dev.overlay[(p["var"], int(p["off"]))], p["new"].lower())
        self.assertIn("summon", dev.enabled)

    def test_revert_lib_restores_old_from_legacy_bytes(self):
        dev = _FakeDevice("default")
        eff = dev.seed_legacy()
        dev.overlay[(eff[2]["var"], int(eff[2]["off"]))] = eff[2]["new"].lower()
        res = _with_ctx(_ctx(dev), lambda: car_patch.revert_lib("summon"))
        self.assertTrue(res["ok"], res)
        for p in eff:
            self.assertEqual(dev.overlay[(p["var"], int(p["off"]))], p["old"].lower())

    def test_hit_poisoned_flags_legacy_target_as_old(self):
        eff = car_patch._eff_patches("summon", "default")
        p = eff[0]
        hit = {"off": p["off"], "old": p["legacy_new"][0]}
        self.assertTrue(car_patch._hit_poisoned(p, hit, "default", "summon"))
        hit2 = {"off": p["off"], "old": p["old"]}
        self.assertFalse(car_patch._hit_poisoned(p, hit2, "default", "summon"))


class TestRevSshPublicKeyCompare(unittest.TestCase):
    def test_uses_public_data_not_exported_text(self):
        for d in (MAC_DIR, WIN_DIR):
            with open(os.path.join(d, "rev_ssh_server.py"), encoding="utf-8") as f:
                src = f.read()
            self.assertIn("import_public_key(_f.read()).public_data", src, d)
            self.assertIn("key.public_data == AUTHORIZED_PUB", src, d)
            self.assertNotIn(".export_public_key() == AUTHORIZED_PUB", src, d)


class TestApplyLiveLayers(unittest.TestCase):
    def test_unmounts_old_layers_before_backup_and_checks_awk_rc(self):
        order = []

        def fake_ssh_ok(cmd, timeout=90):
            order.append(cmd)
            if "orig=" in cmd and "awk=" in cmd:
                return True, "orig=yes awk=0 left=0\n", ""
            if "RunSandbox" in cmd:
                return True, "0\n3\n", ""
            if "mount --bind" in cmd or "remount,bind,exec" in cmd:
                return True, "mounted\n", ""
            if "live_keepalive_ready" in cmd or "nohup" in cmd:
                return True, "live_keepalive_ready\n", ""
            return True, "ok\n", ""

        calls = []

        def fake_umount(target, tries=8):
            calls.append(("umount", target, len(order)))
            return True, "left=0"

        def fake_ismounted(target):
            calls.append(("mounted", target, len(order)))
            return True

        with mock.patch.object(mcu_mod, "ssh_ok", side_effect=fake_ssh_ok), \
                mock.patch.object(mcu_mod, "_is_mounted", side_effect=fake_ismounted), \
                mock.patch.object(mcu_mod, "_umount_all", side_effect=fake_umount), \
                mock.patch.object(mcu_mod, "_live_keepalive_setup_cmd", return_value="echo live_keepalive_ready"), \
                mock.patch.object(mcu_mod, "note_state"):
            steps, ok = mcu_mod.apply_live(do_restart=False, defer_restart=True)
        self.assertTrue(ok, steps)
        self.assertEqual(calls[0][0], "mounted")
        self.assertEqual(calls[0][1], mcu_mod.HERMES_RUN)
        self.assertEqual(calls[1], ("umount", mcu_mod.HERMES_RUN, 0))
        self.assertTrue(any("cleanup" in s["step"] and s["ok"] for s in steps), steps)
        # First unmount, then backup/generate replica: umount happens before any ssh command
        self.assertLess(order.index(next(c for c in order if "orig=" in c)), len(order))

    def test_awk_failure_is_not_green(self):
        def fake_ssh_ok(cmd, timeout=90):
            if "orig=" in cmd and "awk=" in cmd:
                return True, "orig=yes awk=1 left=2\n", ""
            return True, "ok\n", ""
        with mock.patch.object(mcu_mod, "ssh_ok", side_effect=fake_ssh_ok), \
                mock.patch.object(mcu_mod, "_is_mounted", return_value=False):
            steps, ok = mcu_mod.apply_live(do_restart=False, defer_restart=True)
        self.assertFalse(ok)
        self.assertFalse(steps[-1]["ok"])
        self.assertIn("awk=1", steps[-1]["detail"])

    def test_missing_copy_reports_instead_of_minus_one(self):
        seen = []

        def fake_ssh_ok(cmd, timeout=90):
            seen.append(cmd)
            if "orig=" in cmd and "awk=" in cmd:
                return True, "orig=yes awk=0 left=0\n", ""
            if "MISSING" in cmd:
                return True, "MISSING\n", ""
            return True, "ok\n", ""
        with mock.patch.object(mcu_mod, "ssh_ok", side_effect=fake_ssh_ok), \
                mock.patch.object(mcu_mod, "_is_mounted", return_value=False):
            steps, ok = mcu_mod.apply_live(do_restart=False, defer_restart=True)
        self.assertFalse(ok)
        self.assertIn("does not exist", steps[-1]["detail"])
        self.assertNotIn("-1", steps[-1]["detail"])


class TestNoelonLegacyHermes(unittest.TestCase):
    def test_revert_noelon_unmounts_legacy_hermes_with_layers(self):
        cmds = []

        def fake_ssh_ok(cmd, timeout=90):
            cmds.append(cmd)
            return True, "done\n", ""

        with mock.patch.object(car_patch, "ssh_ok", side_effect=fake_ssh_ok), \
                mock.patch.object(car_patch, "_note_group"):
            res = car_patch.revert_noelon()
        self.assertTrue(res["ok"], res)
        self.assertIn("hermes-livestream", cmds[0])
        self.assertIn("umount -l", cmds[0])

    def test_apply_noelon_cleans_legacy_hermes_stub_layers(self):
        cmds = []

        def fake_ssh_ok(cmd, timeout=90):
            cmds.append(cmd)
            if "__NE__" in cmd:
                return True, "__NE__ 16 16\n", ""
            if "legacy_done" in cmd:
                return True, "legacy_done\n", ""
            return True, "ok\n", ""

        with mock.patch.object(car_patch, "ssh_ok", side_effect=fake_ssh_ok), \
                mock.patch.object(car_patch, "status", return_value={
                    "ok": True, "groups": {"noelon": {"state": "on"}}}), \
                mock.patch.object(car_patch, "_note_group"):
            res = car_patch.apply_noelon()
        self.assertTrue(res["ok"], res)
        self.assertTrue(any("legacy_done" in c and "hermes-livestream" in c for c in cmds), cmds)
        self.assertTrue(any("Clean up old version noelon" in s["step"] for s in res["steps"]))
        self.assertIn(car_patch.NOELON_LEGACY_SVCS, [["hermes-livestream"]])


if __name__ == "__main__":
    unittest.main()
