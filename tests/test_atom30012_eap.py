#!/usr/bin/env python3
"""Atom 300.12 EAP offline adaptation: exact guard, post-reboot keepalive protection, rollback path."""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAC_DIR = os.path.join(ROOT, "mac")
if MAC_DIR not in sys.path:
    sys.path.insert(0, MAC_DIR)

import car_patch  # noqa: E402
import eap_mod  # noqa: E402
import trs_state  # noqa: E402


class TestAtomGuard(unittest.TestCase):
    def test_constants_are_distinct_from_amd_and_b_group(self):
        self.assertEqual(len(eap_mod.ATOM30012_ORIG_SHA), 64)
        self.assertEqual(len(eap_mod.ATOM30012_PATCHED_SHA), 64)
        self.assertEqual(eap_mod.ATOM30012_RESTART_OFF, 0x4756e0)
        self.assertNotEqual(eap_mod.ATOM30012_ORIG_SHA, eap_mod.AMD30012_ORIG_SHA)
        self.assertNotEqual(eap_mod.ATOM30012_COPY, eap_mod.AMD30012_COPY)
        self.assertNotEqual(eap_mod.ATOM30012_COPY, car_patch.FILES["CU"]["copy"])
        self.assertTrue(eap_mod.ATOM30012_COPY.startswith("/home/tesla/car-menu/"))

    def test_atom_prepare_command_targets_exact_build_and_hashes(self):
        cmds = []

        def fake(cmd, timeout=60):
            cmds.append(cmd)
            return True, "ATOM30012", ""

        with mock.patch.object(eap_mod, "ssh_ok", side_effect=fake):
            ok, detail = eap_mod._atom30012_prepare()
        self.assertTrue(ok)
        self.assertEqual(detail, "ATOM30012")
        cmd = cmds[0]
        self.assertIn(eap_mod.ATOM30012_ORIG_SHA, cmd)
        self.assertIn(eap_mod.ATOM30012_PATCHED_SHA, cmd)
        self.assertIn(eap_mod.ATOM30012_COPY, cmd)
        self.assertIn(str(eap_mod.ATOM30012_RESTART_OFF), cmd)
        self.assertIn("mount --bind", cmd)
        self.assertIn("PATCH_COPY_BAD", cmd)
        self.assertIn("TARGET_HASH_BAD", cmd)
        self.assertIn("MOUNT_VERIFY_FAILED", cmd)
        self.assertIn("if [ -e /sys/kernel/security/xpin/enforce ]; then", cmd)
        # The source column of /proc/mounts is the underlying block device, not the bind source path; cannot judge with $M == copy
        self.assertNotIn("$M", cmd)
        self.assertNotIn("/var/car-menu", cmd)

    def test_atom_abort_unmounts_by_mountpoint_not_mount_source(self):
        cmds = []

        def fake(cmd, timeout=60):
            cmds.append(cmd)
            return True, "PREPARE_CLEANUP_OK", ""

        with mock.patch.object(eap_mod, "ssh_ok", side_effect=fake):
            ok, detail = eap_mod._atom30012_abort_prepare()
        self.assertTrue(ok)
        self.assertIn("PREPARE_CLEANUP_OK", detail)
        cmd = cmds[0]
        self.assertNotIn("$SRC", cmd)
        self.assertIn("$2==t", cmd)
        self.assertIn("umount", cmd)
        self.assertIn(eap_mod.ATOM30012_COPY, cmd)
        self.assertIn("rm -f", cmd)

    def test_atom_restore_targets_atom_copy_and_xpin(self):
        cmds = []

        def fake(cmd, timeout=60):
            cmds.append(cmd)
            return True, "ATOM30012", ""

        with mock.patch.object(eap_mod, "ssh_ok", side_effect=fake):
            ok, detail = eap_mod._atom30012_restore()
        self.assertTrue(ok)
        self.assertIn("ATOM30012", detail)
        cmd = cmds[0]
        self.assertIn(eap_mod.ATOM30012_COPY, cmd)
        self.assertIn(eap_mod.ATOM30012_PATCHED_SHA, cmd)
        self.assertIn("/home/thirdparty/eap-patch/.atom30012.xpin", cmd)

    def test_libcheck_reports_unknown_file(self):
        fd, path = tempfile.mkstemp()
        os.write(fd, b"not a tesla library")
        os.close(fd)
        try:
            r = eap_mod.libcheck(path)
            self.assertFalse(r["ok"])
            self.assertEqual(r["state"], "unknown")
        finally:
            os.unlink(path)


class TestAtomKeepaliveAndApply(unittest.TestCase):
    def test_atom_keepalive_has_guard_hash_selfcheck_and_30012_features(self):
        script = eap_mod._keepalive_rendered(True, eap_mod.ATOM30012_PATCHED_SHA)
        self.assertIn("sha256sum /usr/tesla/UI/lib/libQtCarUtils.so.1.0.0", script)
        self.assertIn(eap_mod.ATOM30012_PATCHED_SHA, script)
        self.assertIn(".guard.missing", script)
        self.assertIn("skipping write", script)
        self.assertIn("guard not active", script)
        self.assertIn("VAPI_autopilotBase=Enhanced", script)
        # record_orig only records the keys EAP writes; AMD/guard builds include Base, it must not record all FEATURE_*
        self.assertIn("VAPI_autopilotBase", script)
        self.assertIn("FEATURE_dasLaneSupportSystemEnabled", script)
        self.assertNotIn("FEATURE_[A-Za-z0-9_]+", script)
        legacy = eap_mod._keepalive_rendered(
            True, eap_mod.ATOM30012_PATCHED_SHA, include_base=False, vapi_max=2)
        feature_line = next(l for l in legacy.splitlines() if "for kv in" in l)
        self.assertNotIn("VAPI_autopilotBase", feature_line)
        self.assertIn('if [ "$n" -ge 2 ]', legacy)
        grep_line = next(l for l in legacy.splitlines()
                         if "$LDVS" in l and "grep -E '^(" in l)
        self.assertNotIn("VAPI_autopilotBase", grep_line)
        self.assertNotIn("VAPI_autopilotBase", eap_mod._features_str(True, False))
        self.assertIn("VAPI_autopilotBase", eap_mod._features_str(True, True))
        # the guard check must come before the record_orig / vapi_guard writes
        once_pos = script.index("once() {")
        self.assertLess(script.index(".guard.missing", once_pos),
                        script.index("record_orig", once_pos))
        # non-guard builds do not inject this check; behavior stays as before
        self.assertNotIn(".guard.missing", eap_mod._keepalive_rendered(False))
        # the AMD path still defaults to the old behavior (no guard_sha passed)
        self.assertNotIn(".guard.missing", eap_mod._keepalive_rendered(True))

    def test_apply_atom_uses_guard_without_summon_precondition(self):
        seen = []

        def fake(cmd, timeout=90):
            seen.append(cmd)
            if "base64 -d" in cmd:
                return True, "ok\n", ""
            if "sv stop" in cmd:
                return True, "stopped\n", ""
            if "FEATURE_dasLaneSupportSystemEnabled" in cmd:
                return True, "\n".join([
                    "VAPI_autopilot,Enhanced",
                    "VAPI_autopilotBase,Enhanced",
                    "FEATURE_dasLaneSupportSystemEnabled,true",
                    "FEATURE_dasDriveOnNavEnabled,true",
                    "FEATURE_dasDriveOnNavMapsOkay,true",
                    "FEATURE_enableTeslaLanePositionAlgo,true",
                    "FEATURE_useWayLaneProb,true",
                    "FEATURE_actuallySmartSummonEnabled,true",
                    "FEATURE_teslaAutoparkDisabled,false",
                ]) + "\n", ""
            if "SERVICE_STABLE" in cmd:
                return True, "run: qtcar: (pid 10) 1s\nrun: qtcar: (pid 10) 2s\nSERVICE_STABLE\n", ""
            if "setsid" in cmd:
                return True, "launched\n", ""
            return True, ("VAPI_autopilot,Enhanced\nVAPI_autopilotBase,Enhanced\n"
                          "GUI_actuallySmartSummonAvailable,true\nGUI_useAutopark2,true\n"), ""

        with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                mock.patch.object(eap_mod, "_amd30012_prepare", return_value=(False, "OTHER")), \
                mock.patch.object(eap_mod, "_atom30012_prepare", return_value=(True, "ATOM30012")), \
                mock.patch.object(eap_mod, "ssh_ok", side_effect=fake), \
                mock.patch.object(eap_mod.time, "sleep", return_value=None) as sleepm, \
                mock.patch.object(car_patch, "status", side_effect=AssertionError("Atom should no longer check summon")), \
                mock.patch.object(trs_state, "set_flag", return_value=True) as setf:
            result = eap_mod.apply(do_autostart=False)
        self.assertTrue(result["ok"], result)
        self.assertIn("Atom 300.12", result["msg"])
        setf.assert_called_once_with("eap", True)
        self.assertTrue(any("sv stop qtcar" in c for c in seen))
        self.assertTrue(any("sv start qtcar" in c for c in seen))
        self.assertTrue(any("VAPI_autopilotBase" in c for c in seen))
        # the command writing keepalive should carry the guard-hash self-check script; base64-decode it and check
        import base64
        import re
        ka = None
        for c in seen:
            m = re.search(r"printf '%s' '([A-Za-z0-9+/=]+)' \| base64 -d > " + re.escape(eap_mod.EAP_SH), c)
            if m:
                ka = base64.b64decode(m.group(1)).decode("utf-8")
                break
        self.assertIsNotNone(ka)
        self.assertIn(eap_mod.ATOM30012_PATCHED_SHA, ka)
        self.assertIn(".guard.missing", ka)
        self.assertIn('if [ "$n" -ge 2 ]', ka)
        feature_line = next(l for l in ka.splitlines() if "for kv in" in l)
        self.assertNotIn("VAPI_autopilotBase", feature_line)
        sleepm.assert_any_call(36)

    def test_apply_atom_rolls_back_if_final_vapi_falls_back(self):
        seen = []

        def fake(cmd, timeout=90):
            seen.append(cmd)
            if "base64 -d" in cmd:
                return True, "ok\n", ""
            if "sv stop" in cmd:
                return True, "stopped\n", ""
            if "FEATURE_dasLaneSupportSystemEnabled" in cmd:
                return True, "\n".join([
                    "VAPI_autopilot,Enhanced",
                    "VAPI_autopilotBase,Enhanced",
                    "FEATURE_dasLaneSupportSystemEnabled,true",
                    "FEATURE_dasDriveOnNavEnabled,true",
                    "FEATURE_dasDriveOnNavMapsOkay,true",
                    "FEATURE_enableTeslaLanePositionAlgo,true",
                    "FEATURE_useWayLaneProb,true",
                    "FEATURE_actuallySmartSummonEnabled,true",
                    "FEATURE_teslaAutoparkDisabled,false",
                ]) + "\n", ""
            if "SERVICE_STABLE" in cmd:
                return True, "run: qtcar: (pid 10) 1s\nrun: qtcar: (pid 10) 2s\nSERVICE_STABLE\n", ""
            if "setsid" in cmd:
                return True, "launched\n", ""
            if cmd.startswith("sleep 2;"):
                # simulate VAPI / Base being wiped back to Basic by the gateway after QtCar starts (issue #64)
                return True, ("VAPI_autopilot,Basic\nVAPI_autopilotBase,Basic\n"
                              "GUI_actuallySmartSummonAvailable,false\nGUI_useAutopark2,false\n"), ""
            return True, "ok\n", ""

        with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                mock.patch.object(eap_mod, "_amd30012_prepare", return_value=(False, "OTHER")), \
                mock.patch.object(eap_mod, "_atom30012_prepare", return_value=(True, "ATOM30012")), \
                mock.patch.object(eap_mod, "ssh_ok", side_effect=fake), \
                mock.patch.object(eap_mod.time, "sleep", return_value=None), \
                mock.patch.object(eap_mod, "revert", return_value={"ok": True}) as rev, \
                mock.patch.object(trs_state, "set_flag", return_value=True) as setf:
            result = eap_mod.apply(do_autostart=False)
        self.assertFalse(result["ok"])
        self.assertIn("Final read-back of VAPI/GUI", result["msg"])
        rev.assert_called_once()
        setf.assert_not_called()
        self.assertEqual(sum(1 for c in seen if c.startswith("sleep 2;")), 3)

    def test_apply_atom_guard_failure_aborts_before_writes(self):
        with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                mock.patch.object(eap_mod, "_amd30012_prepare", return_value=(False, "OTHER")), \
                mock.patch.object(eap_mod, "_atom30012_prepare", return_value=(False, "TARGET_HASH_BAD")), \
                mock.patch.object(eap_mod, "_atom30012_abort_prepare", return_value=(True, "PREPARE_CLEANUP_OK")), \
                mock.patch.object(eap_mod, "ssh_ok") as remote:
            result = eap_mod.apply(do_autostart=False)
        self.assertFalse(result["ok"])
        self.assertIn("Atom 300.12 adaptation prepare/verify failed", result["msg"])
        remote.assert_not_called()

    def test_apply_unknown_build_still_requires_summon(self):
        with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                mock.patch.object(eap_mod, "_amd30012_prepare", return_value=(False, "OTHER")), \
                mock.patch.object(eap_mod, "_atom30012_prepare", return_value=(False, "OTHER")), \
                mock.patch.object(car_patch, "status", return_value={"ok": True, "groups": {
                    "summon": {"state": "off", "mounted": False}}}), \
                mock.patch.object(eap_mod, "ssh_ok") as remote:
            result = eap_mod.apply(do_autostart=False)
        self.assertFalse(result["ok"])
        self.assertIn("first confirm the summon", result["msg"])
        remote.assert_not_called()


class TestAtomRevertAndStatus(unittest.TestCase):
    def test_revert_runs_both_guards_and_clears_eap_state(self):
        cmds = []

        def fake(cmd, timeout=90):
            cmds.append(cmd)
            return True, "restored\n", ""

        with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                mock.patch.object(eap_mod, "ssh_ok", side_effect=fake), \
                mock.patch.object(eap_mod, "_remove_autostart_hook", return_value=(True, "removed")), \
                mock.patch.object(eap_mod, "_amd30012_restore", return_value=(True, "OTHER")), \
                mock.patch.object(eap_mod, "_atom30012_restore", return_value=(True, "ATOM30012")), \
                mock.patch.object(trs_state, "set_flag", return_value=True) as setf:
            result = eap_mod.revert()
        self.assertTrue(result["ok"], result)
        names = [s["step"] for s in result["steps"]]
        self.assertIn("Restore AMD 300.12 QtCar restart patch", names)
        self.assertIn("Restore Atom 300.12 QtCar restart patch", names)
        setf.assert_called_once_with("eap", False)
        # the restore loop must continue on a single-key failure and report the total/failed counts
        restore_cmt = next(c for c in cmds if "RESTORE_TOTAL" in c)
        self.assertIn("FAIL:$k", restore_cmt)
        self.assertIn("[ \"$FAIL\" -eq 0 ] && echo restored", restore_cmt)
        self.assertNotIn("exit 23", restore_cmt)

    def _status(self, libhash):
        base = ("__B__\n"
                "eapdir=no\nka=yes\ndis=no\nhook=1\npid=\nrunning=no\n"
                "vapi=Enhanced\nsummon=false\nautopark=true\nvretry=\nvgaveup=no\nvbase=Enhanced\n"
                "__E__\n")

        def fake(cmd, timeout=40):
            if cmd.strip().startswith("sha256sum "):
                return True, libhash + "\n", ""
            return True, base, ""

        with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                mock.patch.object(eap_mod, "ssh_ok", side_effect=fake):
            return eap_mod.status()

    def test_status_reports_guard_missing_after_reboot(self):
        r = self._status(eap_mod.ATOM30012_ORIG_SHA)
        self.assertEqual(r["guard"], "none")
        self.assertFalse(r["flags"]["eap_guard_active"])
        self.assertIn("guard", r.get("msg", ""))

    def test_status_reports_atom_guard_active(self):
        r = self._status(eap_mod.ATOM30012_PATCHED_SHA)
        self.assertEqual(r["guard"], "atom30012")
        self.assertTrue(r["flags"]["eap_guard_active"])


class TestAtomGuardOnly(unittest.TestCase):
    def _st(self, guard="none", **flags):
        base = {
            "eap_dir": False, "eap_installed": False, "eap_running": False,
            "eap_hook": False, "eap_disabled": False, "eap_enhanced": False,
            "eap_summon": False, "eap_autopark": False, "eap_vapi_gaveup": False,
            "eap_vapi_retry": 0, "eap_guard_active": guard == "atom30012",
        }
        base.update(flags)
        return {"ok": True, "guard": guard, "flags": base, "raw": {}}

    def test_guard_only_refuses_eap_active_or_guard_present(self):
        for st in (self._st("none", eap_installed=True),
                   self._st("atom30012"),
                   self._st("unknown")):
            with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                    mock.patch.object(eap_mod, "status", return_value=st), \
                    mock.patch.object(eap_mod, "_atom30012_prepare") as prep:
                r = eap_mod.guard_only()
            self.assertFalse(r["ok"])
            prep.assert_not_called()

    def test_guard_only_mounts_and_restarts_without_any_eap_write(self):
        cmds = []
        states = [self._st("none"), self._st("atom30012")]

        def fake(cmd, timeout=90):
            cmds.append(cmd)
            if "SERVICE_STABLE" in cmd or "sv restart" in cmd:
                return True, "run: x: (pid 10) 1s\nrun: x: (pid 10) 2s\nSERVICE_STABLE\n", ""
            return True, "ok\n", ""

        with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                mock.patch.object(eap_mod, "status", side_effect=states) as st, \
                mock.patch.object(eap_mod, "_atom30012_prepare", return_value=(True, "ATOM30012")) as prep, \
                mock.patch.object(eap_mod, "ssh_ok", side_effect=fake), \
                mock.patch.object(trs_state, "set_flag", return_value=True) as setf:
            r = eap_mod.guard_only()
        self.assertTrue(r["ok"], r)
        prep.assert_called_once_with()
        self.assertEqual(st.call_count, 2)
        setf.assert_not_called()
        self.assertTrue(any("sv restart qtcar " in c for c in cmds))
        self.assertTrue(any("sv restart qtcar-vehicle " in c for c in cmds))
        # guard only: must not write VAPI config, and must not generate/start the eap keepalive
        self.assertFalse(any("VAPI_autopilot" in c for c in cmds))
        self.assertFalse(any("base64 -d" in c for c in cmds))
        self.assertFalse(any("eap-keepalive.sh" in c for c in cmds))

    def test_guard_only_prepare_failure_cleans_without_restart(self):
        with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                mock.patch.object(eap_mod, "status", return_value=self._st("none")), \
                mock.patch.object(eap_mod, "_atom30012_prepare", return_value=(False, "TARGET_HASH_BAD")), \
                mock.patch.object(eap_mod, "_atom30012_abort_prepare", return_value=(True, "PREPARE_CLEANUP_OK")) as clean, \
                mock.patch.object(eap_mod, "ssh_ok") as remote:
            r = eap_mod.guard_only()
        self.assertFalse(r["ok"])
        clean.assert_called_once_with()
        remote.assert_not_called()
        self.assertTrue(any(s["step"].startswith("Failure cleanup") for s in r["steps"]))

    def test_guard_only_service_failure_restores_guard(self):
        with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                mock.patch.object(eap_mod, "status", return_value=self._st("none")), \
                mock.patch.object(eap_mod, "_atom30012_prepare", return_value=(True, "ATOM30012")), \
                mock.patch.object(eap_mod, "_atom30012_restore", return_value=(True, "ATOM30012")) as rest, \
                mock.patch.object(eap_mod, "ssh_ok", return_value=(True, "down: qtcar\nSERVICE_UNSTABLE\n", "")):
            r = eap_mod.guard_only()
        self.assertFalse(r["ok"])
        rest.assert_called_once_with()
        self.assertIn("tried reverting", r["msg"])

    def test_guard_only_revert_unmounts_and_restarts_original(self):
        states = [self._st("atom30012"), self._st("none")]

        def fake(cmd, timeout=90):
            if "SERVICE_STABLE" in cmd or "sv restart" in cmd:
                return True, "run: x: (pid 11) 1s\nrun: x: (pid 11) 2s\nSERVICE_STABLE\n", ""
            return True, "ok\n", ""

        with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                mock.patch.object(eap_mod, "status", side_effect=states) as st, \
                mock.patch.object(eap_mod, "_atom30012_restore", return_value=(True, "ATOM30012")) as rest, \
                mock.patch.object(eap_mod, "ssh_ok", side_effect=fake):
            r = eap_mod.guard_only_revert()
        self.assertTrue(r["ok"], r)
        rest.assert_called_once_with()
        self.assertEqual(st.call_count, 2)
        self.assertTrue(r["was_active"])

    def test_guard_only_revert_refuses_when_eap_still_active(self):
        with mock.patch.object(eap_mod, "tunnel_up", return_value=True), \
                mock.patch.object(eap_mod, "status", return_value=self._st("atom30012", eap_running=True)), \
                mock.patch.object(eap_mod, "_atom30012_restore") as rest:
            r = eap_mod.guard_only_revert()
        self.assertFalse(r["ok"])
        rest.assert_not_called()
        self.assertIn("atom30012_eap_rollback.sh", r["msg"])


if __name__ == "__main__":
    unittest.main()
