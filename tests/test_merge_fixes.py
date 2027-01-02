#!/usr/bin/env python3
"""Unit tests covering merge fixes related to the fsd-cn adaptation."""
import contextlib
import importlib.util
import os
from pathlib import Path
import re
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAC_DIR = os.path.join(ROOT, "mac")
WIN_DIR = os.path.join(ROOT, "win", "scripts")
if MAC_DIR not in sys.path:
    sys.path.insert(0, MAC_DIR)

import mcu_mod  # noqa: E402
import car_patch  # noqa: E402
import car_config  # noqa: E402
import restore  # noqa: E402


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestB1B2WebcamFull(unittest.TestCase):
    def test_apply_webcam_full_no_typeerror_no_xpin_and_abs_sdv(self):
        cmds = []

        def fake_ssh_ok(cmd, timeout=90):
            cmds.append(cmd)
            if "echo __NO_XPIN__" in cmd:
                return True, "__NO_XPIN__\n", ""
            if cmd.startswith("test -f "):
                return True, "ok\n", ""
            if "awk -v t=" in cmd and "{print 1}" in cmd:
                # _is_mounted -> BINPATH is mounted to trigger sv stop
                return True, ("1\n" if mcu_mod.BINPATH in cmd else ""), ""
            if "sv status " in cmd and "sv start" not in cmd and "sv restart" not in cmd:
                return True, "run: qtcar-carserver: (pid 123) 10s\nrun: qtcar-carserver: (pid 123) 15s\nSERVICE_STABLE\n", ""
            if "sv stop " in cmd:
                return True, "stopped\n", ""
            if "mkdir -p /home/tesla/car-menu" in cmd:
                return True, "exists\n", ""
            if "awk -v t=" in cmd and '{print "m"}' in cmd:
                return True, "", ""
            if "mount --bind" in cmd:
                return True, "mounted\n", ""
            if "sv start " in cmd or "sv restart " in cmd:
                return True, "run: svc: (pid 200) 10s\nrun: svc: (pid 200) 15s\nSERVICE_STABLE\n", ""
            if "remote_photobooth_enabled" in cmd:
                return True, "created\n", ""
            if "/usr/local/bin/sdv FEATURE_CamViewerServiceEnabled true" in cmd:
                return True, "sdv_ok\n", ""
            return True, "ok\n", ""

        patch_calls = []

        def fake_patch(copy, syms, skip_names=frozenset(), false_names=frozenset()):
            patch_calls.append((copy, len(cmds)))
            return {"ok": True, "written": [{"name": "x", "off": 0, "ok": True, "bytes": "b001c39090"}], "skipped": []}, None

        with mock.patch.object(mcu_mod, "tunnel_up", return_value=True), \
                mock.patch.object(mcu_mod, "ssh_ok", side_effect=fake_ssh_ok), \
                mock.patch.object(mcu_mod, "_patch_sym_entries", side_effect=fake_patch), \
                mock.patch.object(mcu_mod, "note_state"):
            res = mcu_mod.apply_webcam_full(do_restart=True)

        self.assertTrue(res["ok"], res)
        # B1: xpin tolerant (upstream xpin_off(): returns __NO_XPIN__ when the module is absent, treated as success)
        self.assertTrue(any("else echo __NO_XPIN__" in c for c in cmds))
        # B1: absolute path /usr/local/bin/sdv with &&
        sdv_cmds = [c for c in cmds if "FEATURE_CamViewerServiceEnabled" in c]
        self.assertEqual(len(sdv_cmds), 1)
        self.assertIn("/usr/local/bin/sdv FEATURE_CamViewerServiceEnabled true && /usr/local/bin/sdv GUI_CamViewerServiceEnabled true && echo sdv_ok", sdv_cmds[0])
        # B2: QtCarServer chmod 755, shared libs chmod 644
        qcs_cp = [c for c in cmds if mcu_mod.PATCHED in c and "chmod " in c]
        self.assertEqual(len(qcs_cp), 1)
        self.assertIn("chmod 755 " + mcu_mod.PATCHED, qcs_cp[0])
        lib_cps = [c for c in cmds if (mcu_mod.GUI_COPY in c or mcu_mod.VAPI_COPY in c) and "chmod " in c]
        self.assertEqual(len(lib_cps), 2)
        for c in lib_cps:
            self.assertIn("chmod 644 ", c)
        # B2: sv stop qtcar-carserver happens BEFORE _patch_sym_entries(PATCHED)
        stop_idx = next(i for i, c in enumerate(cmds) if "sv stop qtcar-carserver" in c)
        qcs_patch_idx = next(idx for copy, idx in patch_calls if copy == mcu_mod.PATCHED)
        self.assertLess(stop_idx, qcs_patch_idx)
        # B2: sv start/restart runs after mount
        start_idx = next(i for i, c in enumerate(cmds) if "sv start qtcar-carserver" in c)
        self.assertGreater(start_idx, qcs_patch_idx)

    def test_apply_webcam_full_sdv_failure_reported(self):
        def fake_ssh_ok(cmd, timeout=90):
            if "echo __NO_XPIN__" in cmd:
                return True, "0\n", ""
            if cmd.startswith("test -f "):
                return False, "", "rc=1"
            if "remote_photobooth_enabled" in cmd:
                return True, "created\n", ""
            if "/usr/local/bin/sdv" in cmd:
                return False, "", "sdv not found"
            return True, "ok\n", ""

        with mock.patch.object(mcu_mod, "tunnel_up", return_value=True), \
                mock.patch.object(mcu_mod, "ssh_ok", side_effect=fake_ssh_ok), \
                mock.patch.object(mcu_mod, "note_state"):
            res = mcu_mod.apply_webcam_full(do_restart=True)
        self.assertFalse(res["ok"])
        sdv_step = [s for s in res["steps"] if "Persistent switch" in s["step"]][0]
        self.assertFalse(sdv_step["ok"])


class TestB3RevertMounts(unittest.TestCase):
    def test_revert_webcam_full_requires_tunnel(self):
        with mock.patch.object(mcu_mod, "tunnel_up", return_value=False):
            res = mcu_mod.revert_webcam_full()
        self.assertFalse(res["ok"])
        self.assertIn("tunnel is not connected", res["msg"])

    def test_revert_webcam_full_restarts_vapi_when_unused(self):
        cmds = []

        def fake_ssh_ok(cmd, timeout=90):
            cmds.append(cmd)
            return True, "ok\n", ""

        with mock.patch.object(mcu_mod, "tunnel_up", return_value=True), \
                mock.patch.object(mcu_mod, "_cv_patches_in_use", return_value=False), \
                mock.patch.object(mcu_mod, "_lib_in_use_by_groups", return_value=False), \
                mock.patch.object(mcu_mod, "_is_mounted", return_value=True), \
                mock.patch.object(mcu_mod, "_umount_all", return_value=(True, "left=0")), \
                mock.patch.object(mcu_mod, "ssh_ok", side_effect=fake_ssh_ok), \
                mock.patch.object(mcu_mod, "revert", return_value={"ok": True, "steps": []}), \
                mock.patch.object(mcu_mod, "note_state"):
            res = mcu_mod.revert_webcam_full()

        self.assertTrue(res["ok"], res)
        self.assertTrue(any("sv stop qtcar-vehicle" in c for c in cmds))
        self.assertTrue(any("rm -f " + mcu_mod.VAPI_COPY in c for c in cmds))
        self.assertTrue(any("sv start qtcar-vehicle" in c and "sv restart qtcar-vehicle" in c for c in cmds))

    def test_revert_webcam_full_preserves_vapi_when_b_uses_cv(self):
        cmds = []

        with mock.patch.object(mcu_mod, "tunnel_up", return_value=True), \
                mock.patch.object(mcu_mod, "_cv_patches_in_use", return_value=True), \
                mock.patch.object(mcu_mod, "_lib_in_use_by_groups", return_value=True), \
                mock.patch.object(mcu_mod, "_umount_all") as mock_umount, \
                mock.patch.object(mcu_mod, "ssh_ok", side_effect=lambda c, timeout=90: (cmds.append(c) or (True, "ok", ""))), \
                mock.patch.object(mcu_mod, "revert", return_value={"ok": True, "steps": []}), \
                mock.patch.object(mcu_mod, "note_state"):
            res = mcu_mod.revert_webcam_full()

        self.assertTrue(res["ok"], res)
        mock_umount.assert_not_called()
        self.assertFalse(any(mcu_mod.VAPI_COPY in c for c in cmds))
        self.assertTrue(any("Keep libQtCarVAPI mount" in s["step"] for s in res["steps"]))

    def test_car_patch_revert_lib_preserves_cg_cv_when_webcam_full_active(self):
        gid = "fsd"
        fake_d = {"bt": {f"{gid}_{i}": p["new"] for i, p in enumerate(car_patch.BY_ID[gid]["patches"])}}
        with mock.patch.object(car_patch, "_probe", side_effect=[
                (fake_d, ""), ({"bt": {}}, ""), ({"bt": {}}, "")]), \
                mock.patch.object(car_patch, "ssh_ok", side_effect=lambda c, timeout=90: (
                    True, "run: svc: (pid 9) 10s\nrun: svc: (pid 9) 15s\nSERVICE_STABLE\n"
                    if "S1=$(sv status" in c else "ok", "")), \
                mock.patch.object(car_patch, "_enabled_groups_state", return_value=set()), \
                mock.patch.object(car_patch.mcu_mod, "gui_guard_active", return_value=False), \
                mock.patch.object(car_patch.mcu_mod, "webcam_full_active", return_value=True), \
                mock.patch.object(car_patch.mcu_mod, "_umount_all") as mock_umount, \
                mock.patch.object(car_patch, "_note_group"):
            res = car_patch.revert_lib(gid)

        self.assertTrue(res["ok"], res)
        mock_umount.assert_not_called()
        kept = [s["step"] for s in res["steps"] if "Keep" in s["step"]]
        self.assertTrue(any("CG" in k for k in kept))
        self.assertTrue(any("CV" in k for k in kept))

    def test_revert_gui_unmounts_residual_mount_without_guard_file(self):
        cmds = []

        def fake_ssh_ok(cmd, timeout=90):
            cmds.append(cmd)
            return True, "ok\n", ""

        with mock.patch.object(mcu_mod, "_gui_meta", return_value=None), \
                mock.patch.object(mcu_mod, "_is_mounted", return_value=True), \
                mock.patch.object(mcu_mod, "_cg_patches_in_use", return_value=False), \
                mock.patch.object(mcu_mod, "_umount_all", return_value=(True, "left=0")) as mock_umount, \
                mock.patch.object(mcu_mod, "ssh_ok", side_effect=fake_ssh_ok):
            steps = mcu_mod.revert_gui()

        mock_umount.assert_called_once_with(mcu_mod.GUI_LIB)
        self.assertTrue(any("sv stop qtcar" in c for c in cmds))
        self.assertTrue(any("rm -f " + mcu_mod.GUI_COPY in c for c in cmds))
        self.assertTrue(any("sv start qtcar" in c for c in cmds))
        self.assertTrue(all(s["ok"] for s in steps))



class TestB5ParityAndBoolSame(unittest.TestCase):
    def test_mac_win_scripts_parity(self):
        for fname in ("mcu_mod.py", "car_patch.py", "eap_mod.py", "tesla_groups.py",
                      "fixip.template.sh", "restore.py", "agent_server.py"):
            with open(os.path.join(MAC_DIR, fname), "rb") as fm, \
                    open(os.path.join(WIN_DIR, fname), "rb") as fw:
                self.assertEqual(fm.read(), fw.read(), f"mismatch in {fname}")

    def test_car_config_parse_ldvs_and_bool_same_both_platforms(self):
        win_cc = _load_module("win_car_config", os.path.join(WIN_DIR, "car_config.py"))
        sample = "Name,Value\nVAPI_autopilot,Enhanced\nFEATURE_foo,true\nLEGACY_key=42\n"
        for mod in (car_config, win_cc):
            parsed = mod.parse_ldvs(sample)
            self.assertEqual(parsed["VAPI_autopilot"], "Enhanced")
            self.assertEqual(parsed["FEATURE_foo"], "true")
            self.assertEqual(parsed["LEGACY_key"], "42")
            self.assertNotIn("Name", parsed)
            # Bool comparisons
            self.assertTrue(mod._bool_same("true", "1"))
            self.assertTrue(mod._bool_same("false", "0"))
            self.assertFalse(mod._bool_same("true", "false"))
            # Non-bool comparisons must NOT false-positive
            self.assertFalse(mod._bool_same("2", "3"))
            self.assertFalse(mod._bool_same("Basic", "Enhanced"))
            self.assertFalse(mod._bool_same("", "false"))
            self.assertFalse(mod._bool_same("1", "2"))
            self.assertTrue(mod._bool_same("Enhanced", "Enhanced"))
            self.assertTrue(mod._bool_same("2", "2"))


class TestM2M3M6Fixes(unittest.TestCase):
    def test_restore_skips_duplicate_live_and_warns_noelon_conflict(self):
        called = []
        fake_state = {"mcu": 1, "live": 1, "groups": ["noelon"]}
        with mock.patch.object(restore.trs_state, "get", return_value=fake_state), \
                mock.patch.object(restore.mcu_mod, "tunnel_up", return_value=True), \
                mock.patch.object(restore.mcu_mod, "apply", side_effect=lambda **kw: (called.append("mcu") or {"ok": True, "msg": "ok"})), \
                mock.patch.object(restore, "_live", side_effect=lambda **kw: (called.append("live") or {"ok": True, "msg": "ok"})), \
                mock.patch.object(restore.car_patch, "apply_noelon", side_effect=lambda: (called.append("noelon") or {"ok": True, "msg": "ok"})), \
                mock.patch.object(restore, "_restart_services_once", return_value={"ok": True, "msg": "ok"}), \
                mock.patch.object(restore, "_restore_post_restart", return_value={"ok": True, "msg": "ok"}):
            res = restore.restore()

        self.assertEqual(called, ["mcu", "noelon"])
        self.assertTrue(res["ok"])
        self.assertTrue(res.get("warnings"))
        self.assertIn("Conflict notice", res["msg"])

    def _sym_lay(self):
        return {
            "segs": [(0x1000, 0x0, 0x2000)],
            "secs": {
                ".dynstr": {"off": 100, "size": 200},
                ".dynsym": {"off": 400, "size": 48},
            },
        }

    def test_sym_off_pulls_dynsym_base64_once_and_indexes_locally(self):
        import base64
        import struct
        mcu_mod._DYN_CACHE.clear()
        rec = struct.pack("<IBBHQQ", 5, 0, 0, 1, 0x1020, 16)
        blob = rec + b"\x00" * 24
        cmds = []

        def fake_ssh_ok(cmd, timeout=90):
            cmds.append(cmd)
            if "base64" in cmd:
                return True, base64.b64encode(blob).decode(), ""
            return True, "0\n", ""

        with mock.patch.object(mcu_mod, "_sym_stname", return_value=(5, None)), \
                mock.patch.object(mcu_mod, "ssh_ok", side_effect=fake_ssh_ok), \
                mock.patch.object(mcu_mod, "_rd", return_value=b"\x55\x48\x89\xe5\x90\x90"):
            r, err = mcu_mod._sym_off("/fake", self._sym_lay(), "_Z3foov")
            r2, err2 = mcu_mod._sym_off("/fake", self._sym_lay(), "_Z3foov")

        self.assertIsNone(err)
        self.assertEqual(r["off"], 0x20)
        self.assertIsNone(err2)
        self.assertEqual(r2["off"], 0x20)
        # .dynsym is pulled only once (base64); the second symbol uses the local index (_DYN_CACHE)
        pulls = [c for c in cmds if "base64" in c]
        self.assertEqual(len(pulls), 1, cmds)
        self.assertIn("tail -c +401 /fake", pulls[0])
        self.assertIn("head -c 48", pulls[0])
        self.assertFalse(any("dd if=" in c for c in cmds))
        mcu_mod._DYN_CACHE.clear()

    def test_sym_off_fallback_uses_tail_head_not_dd(self):
        import struct
        mcu_mod._DYN_CACHE.clear()
        rec = struct.pack("<IBBHQQ", 5, 0, 0, 1, 0x1020, 16)
        cmds = []

        def fake_ssh_ok(cmd, timeout=90):
            cmds.append(cmd)
            if "base64" in cmd:
                return False, "", "timeout"
            return True, "0\n", ""

        with mock.patch.object(mcu_mod, "_sym_stname", return_value=(5, None)), \
                mock.patch.object(mcu_mod, "ssh_ok", side_effect=fake_ssh_ok), \
                mock.patch.object(mcu_mod, "_rd", side_effect=[rec, b"\x55\x48\x89\xe5\x90\x90"]):
            r, err = mcu_mod._sym_off("/fake", self._sym_lay(), "_Z3foov")

        self.assertIsNone(err)
        self.assertEqual(r["off"], 0x20)
        self.assertFalse(any("dd if=" in c for c in cmds))
        self.assertTrue(any("tail -c +401 /fake" in c and "head -c 48" in c for c in cmds))
        mcu_mod._DYN_CACHE.clear()

    def test_xpin_off_skips_missing_module_and_noflash_helpers(self):
        cmds = []

        def fake_ssh_ok(cmd, timeout=90):
            cmds.append(cmd)
            if "else echo __NO_XPIN__" in cmd:
                return True, "__NO_XPIN__\n", ""
            return True, "ok\n", ""

        with mock.patch.object(mcu_mod, "ssh_ok", side_effect=fake_ssh_ok):
            ok, det, skipped = mcu_mod.xpin_off()
            ok2, det2 = mcu_mod.xpin_on()
        self.assertTrue(ok)
        self.assertTrue(skipped)
        self.assertIn("SKIP_NO_XPIN", det)
        self.assertTrue(ok2)
        self.assertIn("__NO_XPIN__", det2)
        self.assertEqual(mcu_mod.HEADLIGHT_OLD, "415741")
        self.assertEqual(mcu_mod.HEADLIGHT_NEW, "31c0c3")
        self.assertEqual(mcu_mod.SYM_HEADLIGHT, "_ZN20WebcamCommandHandler18headlightTimerTickEv")

    def test_tesla_groups_keep_fsd_cn_offsets_and_sym_names(self):
        import tesla_groups
        by_id = {g["id"]: g for g in tesla_groups.GROUPS}
        self.assertEqual(list(by_id), ["vent", "theater", "drivemodes",
                                       "drivemodes30012", "theater30012", "summon30012",
                                       "otahide", "summon", "fsd"])
        fsd = by_id["fsd"]["patches"]
        # B2: base off/old stay on the stock build; measured fsd-cn offsets go in per_build (with symbol names for relocation across builds)
        has = [p for p in fsd if p["var"] == "CG" and "hasFSDControl" in p["sub"]][0]
        self.assertEqual(has["off"], 63995552)
        self.assertEqual(has.get("sym"), "_ZN12VehicleUtils13hasFSDControlEv")
        self.assertEqual(has["per_build"]["fsd-cn"]["off"], 57967088)
        self.assertEqual(car_patch._eff_patches("fsd", "default")[0]["off"], 63995552)
        self.assertEqual(car_patch._eff_patches("fsd", "fsd-cn")[0]["off"], 57967088)
        for g in ("vent", "theater", "otahide", "fsd"):
            for p in by_id[g]["patches"]:
                if "sym" in p:
                    self.assertTrue(p["sym"].startswith("_Z"))

class TestAgyReviewFixes(unittest.TestCase):
    """Regression: 4 blockers found in agy's review of f71f0f1 + 2 small drive-by fixes."""

    def test_tesla_groups_sym_unique_and_theater_second_entry(self):
        import tesla_groups
        by_id = {g["id"]: g for g in tesla_groups.GROUPS}
        for g in tesla_groups.GROUPS:
            seen = {}
            for p in g["patches"]:
                sym = p.get("sym")
                if not sym:
                    continue
                key = (p["var"], sym)
                self.assertNotIn(key, seen, "duplicate (var, sym) in %s @off %s" % (g["id"], p["off"]))
                seen[key] = p
        self.assertEqual(by_id["theater"]["patches"][1]["sym"],
                         "_ZN12VideoManager28allowVideoPlaybackInAllGearsEv")
        self.assertEqual(by_id["theater"]["patches"][1]["off"], 53530928)
        with open(os.path.join(MAC_DIR, "tesla_groups.py"), "rb") as fm, \
                open(os.path.join(WIN_DIR, "tesla_groups.py"), "rb") as fw:
            self.assertEqual(fm.read(), fw.read())

    def test_apply_4b_writes_noflash_offset_when_reapplied(self):
        cmds = []
        loc = {"off": 4660, "old3": mcu_mod.HEADLIGHT_OLD, "size": 64}

        def fake_ssh_ok(cmd, timeout=90):
            cmds.append(cmd)
            if "od -An -v -tx1 -j 4660 -N 3" in cmd:
                return True, mcu_mod.HEADLIGHT_NEW, ""
            if cmd.startswith("dd if="):
                return True, "b001c39090\n", ""
            if "mount --bind" in cmd:
                return True, "mounted\n", ""
            if "FEATURE_CamViewerServiceEnabled" in cmd:
                return True, "sdv_ok\n", ""
            if "sv status qtcar-carserver" in cmd:
                return True, "run: qtcar-carserver: (pid 123) 10s\nrun: qtcar-carserver: (pid 123) 15s\nSERVICE_STABLE\n", ""
            if "created" in cmd:
                return True, "created\n", ""
            return True, "ok\n", ""

        patches = [{"id": 1, "offset": 16, "new": "b001c39090"}]
        with mock.patch.object(mcu_mod, "tunnel_up", return_value=True), \
                mock.patch.object(mcu_mod, "xpin_off", return_value=(True, "ok", False)), \
                mock.patch.object(mcu_mod, "_state_flag", side_effect=lambda k: k == "noflash"), \
                mock.patch.object(mcu_mod, "_hl_locate", return_value=(loc, None)), \
                mock.patch.object(mcu_mod, "_is_mounted", return_value=False), \
                mock.patch.object(mcu_mod, "apply_gui", return_value=([], [], True)), \
                mock.patch.object(mcu_mod, "apply_live", return_value=([], True)), \
                mock.patch.object(mcu_mod, "ssh_ok", side_effect=fake_ssh_ok), \
                mock.patch.object(mcu_mod, "note_state"):
            res = mcu_mod.apply(patches=patches)

        self.assertTrue(res["ok"], res)
        want = "mkdir -p /home/tesla/car-menu && printf '%%s' '4660' > %s" % mcu_mod.NOFLASH_OFF
        self.assertTrue(any(want in c for c in cmds), cmds)

    def test_reloc_if_unknown_skips_missing_copy_and_hits_cache(self):
        # Missing copy (a library absent from d["sz"]) -> do not call _ensure_layout and do not write an empty cache
        d_missing = {"sz": {"CG": "100"}, "bt": {}, "og": {}, "mt": {}, "no": {}}
        with mock.patch.object(car_patch, "_layout", return_value={}), \
                mock.patch.object(car_patch, "_classify", return_value="unknown"), \
                mock.patch.object(car_patch, "_ensure_layout") as mock_ens, \
                mock.patch.object(car_patch, "_save_layout") as mock_save, \
                mock.patch.object(car_patch, "_probe", return_value=(d_missing, "")) as mock_probe:
            d2, notes = car_patch._reloc_if_unknown(["fsd"], d_missing)
        self.assertIs(d2, d_missing)
        self.assertEqual(notes, [])
        mock_ens.assert_not_called()
        mock_save.assert_not_called()
        mock_probe.assert_not_called()

        # Single-library and multi-library groups coexisting: cache hit, .dynsym is not pulled again (vent has CG+CV under fsd-cn, only CG on stock)
        d_both = {"sz": {"CG": "100", "CV": "200"}, "bt": {}, "og": {}, "mt": {}, "no": {}}
        lay = {
            "vent": {"sz": {v: d_both["sz"][v] for v in car_patch._group_vars("vent")},
                     "n": 2, "map": {}},
            "fsd": {"sz": {v: d_both["sz"][v] for v in car_patch._group_vars("fsd")},
                    "n": 4, "map": {}},
        }
        with mock.patch.object(car_patch, "_layout", return_value=lay), \
                mock.patch.object(car_patch, "_classify", return_value="unknown"), \
                mock.patch.object(car_patch, "_ensure_layout") as mock_ens, \
                mock.patch.object(car_patch, "_probe", return_value=(d_both, "")) as mock_probe:
            d3, notes3 = car_patch._reloc_if_unknown(["vent", "fsd"], d_both)
        self.assertIs(d3, d_both)
        self.assertEqual(notes3, [])
        mock_ens.assert_not_called()
        mock_probe.assert_not_called()

        # Only a size mismatch (build changed) triggers recomputation
        d_changed = {"sz": {"CG": "999", "CV": "200"}, "bt": {}, "og": {}, "mt": {}, "no": {}}
        with mock.patch.object(car_patch, "_layout", return_value=lay), \
                mock.patch.object(car_patch, "_classify", return_value="unknown"), \
                mock.patch.object(car_patch, "_ensure_layout", return_value=(1, [])) as mock_ens, \
                mock.patch.object(car_patch, "_probe", return_value=(d_changed, "")):
            d4, notes4 = car_patch._reloc_if_unknown(["vent"], d_changed)
        mock_ens.assert_called_once()
        self.assertEqual(len(notes4), 1)

    def test_swift_noflash_methods_preserve_result_and_servicemgr_checks_exe(self):
        with open(os.path.join(MAC_DIR, "app", "RootSSH", "main.swift"), encoding="utf-8") as f:
            sw = f.read()
        for script in ("--noflash", "--noflash-revert"):
            call = 'pyScript("mcu_mod.py", ["%s"])' % script
            i = sw.index(call)
            tail = sw[i:i + 260]
            self.assertIn("let result = Backend.mcuFriendly(o)", tail, script)
            self.assertLess(tail.index("await mcuRefresh()"), tail.index("mcuMsg = result"), script)
        with open(os.path.join(ROOT, "win", "ServiceMgr.cs"), encoding="utf-8") as f:
            cs = f.read()
        self.assertIn("p.MainModule", cs)
        self.assertIn("Backend.PythonExe", cs)
        self.assertIn("StringComparison.OrdinalIgnoreCase", cs)



class TestSync5e2e086(unittest.TestCase):
    """Regression: merging upstream 5e2e086 (issues #15 #16 #17 #18) with the local fsd-cn adaptation."""

    def test_otahide_entry_new_and_reloc_merges_with_fsd_cn(self):
        otahide = car_patch.BY_ID["otahide"]["patches"]
        self.assertEqual(otahide[1]["sym"], "_ZN21ScheduleStatusBarItem22updateAvailableChangedEv")
        self.assertEqual(otahide[1]["entry_new"], "c3909090")
        self.assertEqual(otahide[2]["sym"], "_ZN24SoftwareUpdateStatusItem10updateIconEv")
        self.assertEqual(otahide[2]["entry_new"], "c3909090")
        self.assertEqual(otahide[3]["sym"], "_ZN21SoftwareUpdateManager11gearChangedEv")
        self.assertEqual(otahide[3]["new"], "c3909090")

        p = otahide[1]
        key = car_patch._pkey(p)
        lay = {"otahide": {"sz": {"CG": "1"}, "n": 1,
                           "map": {key: {"off": 12345, "old": "41574156", "new": "c3909090"}}}}
        with mock.patch.object(car_patch, "_layout", return_value=lay):
            eff = car_patch._eff_patches("otahide")
        hit = [x for x in eff if x["off"] == 12345][0]
        self.assertEqual(hit["old"], "41574156")
        self.assertEqual(hit["new"], "c3909090")
        self.assertTrue(hit.get("reloc"))

        # _ensure_layout entry_new branch: built-in offset does not match -> use the symbol entry ret instead;
        # built-in offset already matches (this build) -> behavior unchanged
        saved = {}

        def fake_save(lay_):
            saved.update(lay_)
            return True

        fake_group = {"id": "otahide", "patches": [p]}
        common = dict(
            _layout={},
            _file_sizes={"CG": "123"},
            _sym_off=({"off": 500, "old": "41574156aabb", "size": 10}, None),
            _elf_layout={},
        )
        with mock.patch.dict(car_patch.BY_ID, {"otahide": fake_group}), \
                mock.patch.object(car_patch, "_layout", return_value=common["_layout"]), \
                mock.patch.object(car_patch, "_file_sizes", return_value=common["_file_sizes"]), \
                mock.patch.object(car_patch.mcu_mod, "_elf_layout", return_value=common["_elf_layout"]), \
                mock.patch.object(car_patch.mcu_mod, "_sym_off", return_value=common["_sym_off"]), \
                mock.patch.object(car_patch.mcu_mod, "_rd", return_value=b"\x90\x90\x90"), \
                mock.patch.object(car_patch, "_save_layout", side_effect=fake_save):
            n, notes = car_patch._ensure_layout("otahide", ["CG"], force=True)
        self.assertEqual(n, 1)
        self.assertEqual(saved["otahide"]["map"][key],
                         {"off": 500, "old": "41574156", "new": "c3909090"})

        saved.clear()
        with mock.patch.dict(car_patch.BY_ID, {"otahide": fake_group}), \
                mock.patch.object(car_patch, "_layout", return_value={}), \
                mock.patch.object(car_patch, "_file_sizes", return_value={"CG": "123"}), \
                mock.patch.object(car_patch.mcu_mod, "_elf_layout", return_value={}), \
                mock.patch.object(car_patch.mcu_mod, "_sym_off", return_value=common["_sym_off"]), \
                mock.patch.object(car_patch.mcu_mod, "_rd", return_value=b"\x0f\x95\xc2"), \
                mock.patch.object(car_patch, "_save_layout", side_effect=fake_save):
            n2, notes2 = car_patch._ensure_layout("otahide", ["CG"], force=True)
        self.assertEqual(n2, 0)
        self.assertEqual(saved["otahide"]["map"], {})

        # Also skip relocation when the built-in offset matches p["new"]
        saved.clear()
        with mock.patch.dict(car_patch.BY_ID, {"otahide": fake_group}), \
                mock.patch.object(car_patch, "_layout", return_value={}), \
                mock.patch.object(car_patch, "_file_sizes", return_value={"CG": "123"}), \
                mock.patch.object(car_patch.mcu_mod, "_elf_layout", return_value={}), \
                mock.patch.object(car_patch.mcu_mod, "_sym_off", return_value=common["_sym_off"]), \
                mock.patch.object(car_patch.mcu_mod, "_rd", return_value=b"\x31\xd2\x90"), \
                mock.patch.object(car_patch, "_save_layout", side_effect=fake_save):
            n3, notes3 = car_patch._ensure_layout("otahide", ["CG"], force=True)
        self.assertEqual(n3, 0)
        self.assertEqual(saved["otahide"]["map"], {})

        # entry_new entry bytes are not long enough -> record a note and skip
        saved.clear()
        short_sym = ({"off": 500, "old": "415741", "size": 10}, None)
        with mock.patch.dict(car_patch.BY_ID, {"otahide": fake_group}), \
                mock.patch.object(car_patch, "_layout", return_value={}), \
                mock.patch.object(car_patch, "_file_sizes", return_value={"CG": "123"}), \
                mock.patch.object(car_patch.mcu_mod, "_elf_layout", return_value={}), \
                mock.patch.object(car_patch.mcu_mod, "_sym_off", return_value=short_sym), \
                mock.patch.object(car_patch.mcu_mod, "_rd", return_value=b"\x90\x90\x90"), \
                mock.patch.object(car_patch, "_save_layout", side_effect=fake_save):
            n4, notes4 = car_patch._ensure_layout("otahide", ["CG"], force=True)
        self.assertEqual(n4, 0)
        self.assertEqual(saved["otahide"]["map"], {})
        self.assertTrue(any("entry bytes are not long enough" in x for x in notes4), notes4)

    def _fsdcn_layout(self):
        ot = car_patch.BY_ID["otahide"]["patches"]
        hits = {
            car_patch._pkey(ot[0]): {"off": 37540960, "old": "41564155"},
            car_patch._pkey(ot[1]): {"off": 38158704, "old": "41574156", "new": "c3909090"},
            car_patch._pkey(ot[2]): {"off": 50403312, "old": "55534889", "new": "c3909090"},
            car_patch._pkey(ot[3]): {"off": 41744304, "old": "41554154"},
        }
        return {"otahide": {"sz": {"CG": "100"}, "n": 4, "map": hits}}

    @contextlib.contextmanager
    def _lib_env(self, layout, enabled=None):
        mem = {}
        enabled = set(enabled or [])
        calls = []
        layout = layout or {}

        def cur(p):
            return mem.get((p["var"], int(p["off"])), (p.get("old") or "").lower())

        def fake_probe(ids):
            bt = {}
            sz = {"CG": "100", "CV": "200", "CU": "300"}
            for gid in ids:
                if car_patch.KINDS.get(gid) != "lib":
                    continue
                for i, p in enumerate(car_patch._eff_patches(gid)):
                    bt["%s_%d" % (gid, i)] = cur(p)
            return {"sz": sz, "og": dict(sz), "mt": {"CG": "1", "CV": "1", "CU": "1"},
                    "bt": bt, "no": {}}, ""

        def fake_ssh(cmd, timeout=90):
            calls.append(cmd)
            for m in re.finditer(r"printf '((?:\\x[0-9a-fA-F]{2})*)' \| dd of=(\S+) bs=1 seek=(\d+)", cmd):
                esc, path, off = m.group(1), m.group(2), int(m.group(3))
                hx = "".join(re.findall(r"\\x([0-9a-fA-F]{2})", esc)).lower()
                var = next(v for v, f in car_patch.FILES.items() if f["copy"] == path)
                mem[(var, off)] = hx
            if "mount --bind" in cmd or ("awk -v t=" in cmd and "mounted" in cmd):
                return True, "mounted\n", ""
            if "sv stop " in cmd:
                return True, "stopped\n", ""
            if "sv restart " in cmd:
                return True, "run: svc: (pid 200) 10s\nrun: svc: (pid 200) 15s\nSERVICE_STABLE\n", ""
            if "echo cleaned" in cmd:
                return True, "cleaned\n", ""
            return True, "ok\n", ""

        def note(gid, on):
            if on:
                enabled.add(gid)
            else:
                enabled.discard(gid)

        with mock.patch.object(car_patch, "_layout", return_value=layout), \
                mock.patch.object(car_patch, "_probe", side_effect=fake_probe), \
                mock.patch.object(car_patch, "ssh_ok", side_effect=fake_ssh), \
                mock.patch.object(car_patch, "tunnel_up", return_value=True), \
                mock.patch.object(car_patch, "_note_group", side_effect=note), \
                mock.patch.object(car_patch, "_enabled_groups_state", side_effect=lambda: set(enabled)), \
                mock.patch.object(car_patch.mcu_mod, "xpin_off", return_value=(True, "ok", False)), \
                mock.patch.object(car_patch.mcu_mod, "gui_guard_active", return_value=False), \
                mock.patch.object(car_patch.mcu_mod, "webcam_full_active", return_value=False), \
                mock.patch.object(car_patch.mcu_mod, "_umount_all", return_value=(True, "left=0")):
            yield mem, enabled, calls

    def test_layout_old_new_poison_is_avoided_and_poisoned_cache_ignored(self):
        ot = car_patch.BY_ID["otahide"]["patches"]
        saved = {}

        def fake_save(lay_):
            saved.update(lay_)
            return True

        sym_map = {
            "_ZN20SoftwareInstallPopup9canUpdateEv": {"off": 37540960, "old": "41564155", "size": 10},
            "_ZN21ScheduleStatusBarItem22updateAvailableChangedEv": {"off": 38158704, "old": "c3909090", "size": 10},
            "_ZN24SoftwareUpdateStatusItem10updateIconEv": {"off": 50403312, "old": "c3909090", "size": 10},
            "_ZN21SoftwareUpdateManager11gearChangedEv": {"off": 41744304, "old": "c3909090", "size": 10},
        }

        def fake_sym(path, lay, sym, n=None):
            return sym_map[sym], None

        # The old read back is already the target/entry patch bytes and no other group can supply the stock old -> prefer not to write to disk
        with mock.patch.object(car_patch, "_layout", return_value={}), \
                mock.patch.object(car_patch, "_file_sizes", return_value={"CG": "100"}), \
                mock.patch.object(car_patch.mcu_mod, "_elf_layout", return_value={}), \
                mock.patch.object(car_patch.mcu_mod, "_sym_off", side_effect=fake_sym), \
                mock.patch.object(car_patch.mcu_mod, "_rd", return_value=b"\x00\x00\x00"), \
                mock.patch.object(car_patch, "_save_layout", side_effect=fake_save):
            n, notes = car_patch._ensure_layout("otahide", ["CG"], force=True)
        self.assertEqual(n, 1, (n, notes))
        m = saved["otahide"]["map"]
        # Only canUpdate (old != target) may be written safely; the other 3 entries are already patched and must not be written with old==new
        self.assertEqual(list(m.keys()), [car_patch._pkey(ot[0])])
        self.assertEqual(m[car_patch._pkey(ot[0])]["old"], "41564155")
        for key, hit in m.items():
            target = hit.get("new") or next(p["new"] for p in ot if car_patch._pkey(p) == key)
            self.assertNotEqual(hit["old"].lower(), target.lower(), key)
        self.assertTrue(any("not cached" in x for x in notes), notes)
        # Conflicting targets of differing lengths for the same symbol (e.g. 4B/5B/6B) likewise must not be written as the stock old
        saved.clear()
        fake_b = {"var": "CG", "off": 100, "old": "488d6424f8", "sym": "_Zfoo",
                  "new": "b001c39090"}
        fake_group2 = {"id": "otahide", "patches": [fake_b]}
        with mock.patch.dict(car_patch.BY_ID, {"otahide": fake_group2}), \
                mock.patch.object(car_patch, "GROUPS", [fake_group2]), \
                mock.patch.object(car_patch, "KINDS", {"otahide": "lib"}), \
                mock.patch.object(car_patch, "_layout", return_value={}), \
                mock.patch.object(car_patch, "_file_sizes", return_value={"CG": "100"}), \
                mock.patch.object(car_patch.mcu_mod, "_elf_layout", return_value={}), \
                mock.patch.object(car_patch.mcu_mod, "_sym_off",
                                  return_value=({"off": 500, "old": "b001c39090", "size": 10}, None)), \
                mock.patch.object(car_patch.mcu_mod, "_rd", return_value=b"\x00"), \
                mock.patch.object(car_patch, "_save_layout", side_effect=fake_save):
            nb, notesb = car_patch._ensure_layout("otahide", ["CG"], force=True)
        self.assertEqual(nb, 0)
        self.assertEqual(saved["otahide"]["map"], {})
        self.assertTrue(any("not cached" in x for x in notesb), notesb)

        # With no other group to look back at, prefer not to write (never write old == new)
        saved.clear()
        fake_p = {"var": "CG", "off": 100, "old": "01020304", "sym": "_Zdead",
                  "entry_new": "deadbeef", "new": "01020304"}
        fake_group = {"id": "otahide", "patches": [fake_p]}
        with mock.patch.dict(car_patch.BY_ID, {"otahide": fake_group}), \
                mock.patch.object(car_patch, "_layout", return_value={}), \
                mock.patch.object(car_patch, "_file_sizes", return_value={"CG": "100"}), \
                mock.patch.object(car_patch.mcu_mod, "_elf_layout", return_value={}), \
                mock.patch.object(car_patch.mcu_mod, "_sym_off",
                                  return_value=({"off": 500, "old": "deadbeef", "size": 10}, None)), \
                mock.patch.object(car_patch.mcu_mod, "_rd", return_value=b"\x00\x00\x00\x00"), \
                mock.patch.object(car_patch, "_save_layout", side_effect=fake_save):
            n2, notes2 = car_patch._ensure_layout("otahide", ["CG"], force=True)
        self.assertEqual(n2, 0)
        self.assertEqual(saved["otahide"]["map"], {})
        self.assertTrue(any("not cached" in x for x in notes2), notes2)

        # Poisoned layout.json: _eff_patches ignores that hit and _reloc_if_unknown triggers recomputation
        p = ot[1]
        key = car_patch._pkey(p)
        poisoned = {"otahide": {"sz": {"CG": "100"}, "n": 4,
                                 "map": {key: {"off": 38158704, "old": "c3909090", "new": "c3909090"}}}}
        with mock.patch.object(car_patch, "_layout", return_value=poisoned):
            eff = car_patch._eff_patches("otahide")
        hit = [x for x in eff if x["off"] == p["off"]][0]
        self.assertEqual(hit["old"], p["old"])
        self.assertFalse(hit.get("reloc"))

        d = {"sz": {"CG": "100"}, "bt": {}, "og": {}, "mt": {}, "no": {}}
        with mock.patch.object(car_patch, "_layout", return_value=poisoned), \
                mock.patch.object(car_patch, "_classify", return_value="unknown"), \
                mock.patch.object(car_patch, "_ensure_layout", return_value=(1, [])) as ens, \
                mock.patch.object(car_patch, "_probe", return_value=(d, "")):
            car_patch._reloc_if_unknown(["otahide"], d)
        ens.assert_called_once()

    def test_base_build_states_unchanged_without_shared_offsets(self):
        with self._lib_env({}, []) as (mem, enabled, calls):
            r = car_patch.apply_lib("otahide")
            self.assertTrue(r["ok"], r)
            st = car_patch.status(["otahide"])
            self.assertEqual(st["groups"]["otahide"]["state"], "on")
            self.assertTrue(car_patch.revert_lib("otahide")["ok"])
            st2 = car_patch.status(["otahide"])
            self.assertEqual(st2["groups"]["otahide"]["state"], "off")

    def test_fixip_cgroup_migration_and_gaveup_ui(self):
        block = ('if [ -d /sys/fs/cgroup/memory/apps ]; then\n'
                 '  echo $$ > /sys/fs/cgroup/memory/apps/cgroup.procs 2>/dev/null || true\n'
                 '  log "cgroup=$(cat /proc/self/cgroup 2>/dev/null | grep memory: )"\n'
                 'fi')
        for p in (os.path.join(MAC_DIR, "fixip.template.sh"),
                  os.path.join(WIN_DIR, "fixip.template.sh")):
            with open(p, encoding="utf-8") as f:
                txt = f.read()
            self.assertIn(block, txt, p)
            self.assertLess(txt.index("memory/apps/cgroup.procs"),
                            txt.index("mkdir -p /home/tesla/.ssh /root/.ssh"), p)
        with open(os.path.join(MAC_DIR, "app", "RootSSH", "main.swift"), encoding="utf-8") as f:
            sw = f.read()
        self.assertIn('eflags["eap_vapi_gaveup"]', sw)
        self.assertIn("VAPI keeps being wiped back", sw)
        with open(os.path.join(ROOT, "win", "PageMcu.cs"), encoding="utf-8") as f:
            cs = f.read()
        self.assertIn("eap_vapi_gaveup", cs)
        self.assertIn("VAPI wiped back - writes stopped", cs)



class TestEapAmd30012Path(unittest.TestCase):
    """The PR#27 AMD30012 EAP patch copy must live on the persistent /home path and must not share a name with the zone B shared copy.

    mcu_mod.legacy_cleanup() unmounts /var/car-menu and rm -rf's the whole directory every round,
    so putting it in /var would let it delete itself (breaking the EAP restart-loop protection).
    """

    def test_amd30012_uses_home_copy_and_not_legacy_dir(self):
        import eap_mod
        cmds = []

        def fake(cmd, timeout=60):
            cmds.append(cmd)
            return True, "AMD30012", ""

        with mock.patch.object(eap_mod, "ssh_ok", side_effect=fake):
            ok, det = eap_mod._amd30012_prepare()
        self.assertTrue(ok)
        self.assertEqual(len(cmds), 1)
        c = cmds[0]
        self.assertNotIn("/var/car-menu", c)
        self.assertIn(eap_mod.AMD30012_COPY, c)
        self.assertTrue(eap_mod.AMD30012_COPY.startswith("/home/tesla/car-menu/"))
        self.assertNotEqual(eap_mod.AMD30012_COPY,
                            car_patch.FILES["CU"]["copy"])  # must not share a name with the summon group's shared copy
        self.assertIn("mkdir -p /home/tesla/car-menu", c)
        self.assertIn("mount --bind", c)

        cmds2 = []

        def fake2(cmd, timeout=60):
            cmds2.append(cmd)
            return True, "AMD30012", ""

        with mock.patch.object(eap_mod, "ssh_ok", side_effect=fake2):
            eap_mod._amd30012_restore()
        self.assertNotIn("/var/car-menu", cmds2[0])
        self.assertIn(eap_mod.AMD30012_COPY, cmds2[0])


class TestEapFailClosedHardening(unittest.TestCase):
    def test_amd_prepare_requires_verified_copy_mount_and_target_hash(self):
        import eap_mod
        cmds = []
        def fake(cmd, timeout=60):
            cmds.append(cmd)
            return True, "MOUNT_VERIFY_FAILED", ""
        with mock.patch.object(eap_mod, "ssh_ok", side_effect=fake):
            ok, detail = eap_mod._amd30012_prepare()
        self.assertFalse(ok)
        self.assertIn("MOUNT_VERIFY_FAILED", detail)
        self.assertIn("PATCH_COPY_BAD", cmds[0])
        self.assertIn("TARGET_HASH_BAD", cmds[0])
        self.assertIn("mount --bind", cmds[0])

    def test_vapi_rejection_stops_after_first_write(self):
        import eap_mod
        script = eap_mod._keepalive_rendered()
        self.assertIn('if [ "$n" -ge 1 ]; then', script)
        self.assertIn("no longer rewritten automatically", script)

    def test_restore_runs_summon_before_drivemodes_and_allows_noelon_with_a_zone(self):
        # After PR40, drivemodes/EAP both require summon mounted; trs_state group order is untrustworthy, so replay summon first
        import restore
        import car_patch
        order = []
        fake_state = {"groups": ["drivemodes", "noelon", "summon", "vent"]}
        with mock.patch.object(restore.trs_state, "get", return_value=fake_state), \
                mock.patch.object(restore.mcu_mod, "tunnel_up", return_value=True), \
                mock.patch.object(restore.car_patch, "apply_lib",
                                  side_effect=lambda g, restart=False: (order.append(g) or {"ok": True, "msg": "ok"})), \
                mock.patch.object(restore.car_patch, "apply_noelon",
                                  side_effect=lambda: (order.append("noelon") or {"ok": True, "msg": "ok"})), \
                mock.patch.object(restore, "_restart_services_once", return_value={"ok": True, "msg": "ok"}):
            restore.restore()
        self.assertEqual(order[0], "summon")
        self.assertLess(order.index("summon"), order.index("drivemodes"))
        # The current noelon keeps hermes-livestream: zone A is no longer blocked by it
        self.assertNotIn(car_patch.mcu_mod.HERMES_SVC, car_patch.NOELON_SVCS)

    def test_eap_apply_readback_includes_vapi_autopilotbase(self):
        # EAP_FEATURES includes VAPI_autopilotBase, so apply's read-back grep list must include it too, otherwise applied_ok is always false
        import eap_mod
        seen = []

        def fake(cmd, timeout=90):
            seen.append(cmd)
            if "base64 -d" in cmd:
                return True, "ok\n", ""
            if "sv stop" in cmd:
                return True, "stopped\n", ""
            return True, "run: x: (pid 1) 1s\nrun: x: (pid 1) 2s\nSERVICE_STABLE\n", ""
        with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                mock.patch.object(eap_mod, "ssh_ok", side_effect=fake), \
                mock.patch.object(eap_mod, "_amd30012_prepare", return_value=(True, "AMD30012")), \
                mock.patch.object(eap_mod, "_install_autostart_hook", return_value=(True, "")), \
                mock.patch.object(eap_mod, "revert", return_value={"ok": True}):
            eap_mod.apply(do_autostart=False)
        self.assertTrue(any("VAPI_autopilotBase" in c for c in seen))
        # On 200.11 (not 300.12), VAPI_autopilotBase must not be written into keepalive: it is Basic on this car,
        # and writing Enhanced would trigger a config restart loop (fixed by PR40); read-back would also always fail and roll back all of EAP
        self.assertNotIn("VAPI_autopilotBase", eap_mod._features_str(False))
        self.assertIn("VAPI_autopilotBase", eap_mod._features_str(True))
        kv_false = [l for l in eap_mod._keepalive_rendered(False).splitlines()
                    if "for kv in" in l][0]
        kv_true = [l for l in eap_mod._keepalive_rendered(True).splitlines()
                   if "for kv in" in l][0]
        self.assertNotIn("VAPI_autopilotBase", kv_false)
        self.assertIn("VAPI_autopilotBase=Enhanced", kv_true)

    def test_mac_windows_eap_scripts_stay_identical(self):
        mac = Path(ROOT, "mac", "eap_mod.py").read_bytes()
        win = Path(ROOT, "win", "scripts", "eap_mod.py").read_bytes()
        self.assertEqual(mac, win)


class TestCameraAndServiceRecovery(unittest.TestCase):
    def test_service_health_requires_same_pid_across_samples(self):
        self.assertTrue(mcu_mod._service_is_running(
            "run: q: (pid 7) 10s\nrun: q: (pid 7) 15s\nSERVICE_STABLE\n"))
        self.assertFalse(mcu_mod._service_is_running(
            "run: q: (pid 7) 10s\nrun: q: (pid 8) 1s\nSERVICE_UNSTABLE\n"))
        cmd = mcu_mod._service_health_command("qtcar-carserver")
        self.assertIn("P1=", cmd)
        self.assertIn("P2=", cmd)
        self.assertIn("SERVICE_UNSTABLE", cmd)

    def test_camera_patch_unstable_qtcar_triggers_rollback(self):
        commands = []
        def fake_ssh(cmd, timeout=90):
            commands.append(cmd)
            if "mount --bind" in cmd:
                return True, "mounted\n", ""
            if "S1=$(sv status" in cmd:
                return False, "down: qtcar-carserver\nSERVICE_UNSTABLE\n", "unstable"
            if cmd.startswith("dd if="):
                return True, "b001c39090\n", ""
            return True, "ok\n", ""
        patches = [{"id": 1, "offset": 0, "new": "b001c39090"}]
        with mock.patch.object(mcu_mod, "tunnel_up", return_value=True), \
                mock.patch.object(mcu_mod, "legacy_cleanup", return_value={"ok": True}), \
                mock.patch.object(mcu_mod, "xpin_off", return_value=(True, "ok", False)), \
                mock.patch.object(mcu_mod, "_is_mounted", return_value=False), \
                mock.patch.object(mcu_mod, "ssh_ok", side_effect=fake_ssh), \
                mock.patch.object(mcu_mod, "revert", return_value={"ok": True}) as rollback:
            result = mcu_mod.apply(patches=patches)
        self.assertFalse(result["ok"])
        self.assertIn("did not run stably", result["msg"])
        rollback.assert_called_once()
        self.assertIn("SERVICE_UNSTABLE", commands[-1])


class TestRestartGuardPreconditions(unittest.TestCase):
    def test_camera_apply_aborts_before_remote_writes_without_summon_guard(self):
        import car_patch
        with mock.patch.object(mcu_mod, "tunnel_up", return_value=True), \
                mock.patch.object(car_patch, "status", return_value={"ok": True, "groups": {
                    "summon": {"state": "off", "mounted": False},
                    "noelon": {"state": "off"}}}), \
                mock.patch.object(mcu_mod, "ssh_ok") as remote:
            result = mcu_mod.apply()
        self.assertFalse(result["ok"])
        self.assertIn("please enable", result["msg"])
        remote.assert_not_called()

    def test_eap_apply_aborts_before_data_values_without_summon_guard(self):
        import car_patch
        import eap_mod
        with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                mock.patch.object(eap_mod, "_amd30012_prepare", return_value=(False, "OTHER")), \
                mock.patch.object(eap_mod, "_atom30012_prepare", return_value=(False, "OTHER")), \
                mock.patch.object(car_patch, "status", return_value={"ok": True, "groups": {
                    "summon": {"state": "off", "mounted": False}}}), \
                mock.patch.object(eap_mod, "ssh_ok") as remote:
            result = eap_mod.apply()
        self.assertFalse(result["ok"])
        self.assertIn("confirm summon", result["msg"])
        remote.assert_not_called()


if __name__ == "__main__":
    unittest.main()
