#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One-click restore of installed patches after a car reboot (bind-mounts / xpin / flag files all lost).

Read /home/tesla/.trs_state.json (/home survives reboot) and replay the recorded enabled modules in order:
  0) Clean up the old path /var/car-menu (old-version copies and old mount sources)
  1) Zone B library patch groups (each lib group in groups) -- first only write patches/mount, no restart
  2) Zone A sentry replay (mcu or live), full camera capability unlock (webcam_full),
     no-flash (noflash; Zone A apply already re-applies it on the shared copy, so it only runs standalone when enabled alone)
  3) Zone C SR enhancement (sr threshold value)
  4) After all QtCar patches are written, restart the services actually written/mounted this round once, together (no longer per group)
  5) Rebuild recording flag files / refresh camera toggles (after service restart)
  6) EAP without module (eap)
  7) Zone B noelon (must come after Zone A: avoid the sleep stub polluting the /tmp/hl_run.orig stock backup)
"""
import os
import sys
import argparse
import json

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mcu_mod  # noqa: E402
import car_patch  # noqa: E402
import sr_enhance  # noqa: E402
import eap_mod  # noqa: E402
import trs_state  # noqa: E402

STEP_TIMEOUT_MS = None
SERVICE_ORDER = ["qtcar-carserver", "qtcar-vehicle", "qtcar", "hermes-livestream"]


def emit(o):
    print(json.dumps(o, ensure_ascii=False))


def _flat_steps(res):
    return [{"step": s.get("step", ""), "ok": bool(s.get("ok"))} for s in (res.get("steps") or [])]


def _tail(out, err, n=180):
    s = (out or err or "").strip()
    return s[-n:] if s else ""


def _ordered_services(services):
    s = set(services)
    return [x for x in SERVICE_ORDER if x in s] + sorted(s - set(SERVICE_ORDER))


def _restart_services_once(services):
    """After all patches are written/mounted, restart the QtCar-related services once, together."""
    svcs = _ordered_services(services)
    if not svcs:
        return {"ok": True, "msg": "no restart needed", "steps": []}
    slist = " ".join(svcs)
    cmd = (
        "for s in %s; do sv restart $s 2>/dev/null || sv start $s 2>/dev/null; sleep 1; done; "
        "sleep 8; "
        "for s in %s; do printf 'SR %%s ' $s; sv status $s 2>/dev/null | head -1; done"
    ) % (slist, slist)
    _rc, out, err = mcu_mod.ssh(cmd, timeout=120)
    by = {}
    for line in (out or "").splitlines():
        if line.startswith("SR "):
            parts = line.split(None, 2)
            if len(parts) >= 3:
                by[parts[1]] = parts[2].strip()
    ok = True
    details = []
    for s in svcs:
        line = by.get(s, "")
        ok = ok and line.startswith("run:")
        details.append("%s=%s" % (s, line[:80] or "no status"))
    steps = [{"step": "Restart QtCar services together (once only)", "ok": ok, "detail": "; ".join(details)[:400]}]
    if ok and "qtcar" in svcs:
        ready, det = _wait_qtcar_ready(45)
        steps.append({"step": "Wait for QtCar display ready", "ok": ready, "detail": det})
        ok = ok and ready
    return {"ok": ok, "msg": "services restarted together and recovered" if ok else "service status abnormal after joint restart: " + "; ".join(details)[:300],
            "steps": steps}


def _post_restart_cmd(has_mcu, has_live, webcam_full):
    """Assemble the car command for _restore_post_restart. Returns (command segment list, {expected output marker: meaning})."""
    flags = []
    if has_mcu or webcam_full:
        flags.append(mcu_mod.FLAG)
    if webcam_full:
        flags.append(mcu_mod.FLAG_PHOTO)
    parts = []
    wants = []
    if flags:
        fl = " ".join(flags)
        # If writing a flag file fails it short-circuits before FLAGS_OK; chown/chmod use || true so they do not short-circuit later toggle writes
        mk = ["mkdir -p /tmp/dashcam"] + ["printf '\\n' > %s" % f for f in flags]
        parts.append(" && ".join(mk) + " && echo FLAGS_OK")
        parts.append("chown tesla:tesla %s 2>/dev/null || true" % fl)
        parts.append("chmod 770 %s 2>/dev/null || true" % fl)
        wants.append(("FLAGS_OK", "flag files"))
    if has_mcu or webcam_full:
        parts.append("i=0; m=0; while [ $i -lt 5 ]; do "
                     "/usr/local/bin/sdv FEATURE_CamViewerServiceEnabled true >/dev/null 2>&1 && "
                     "/usr/local/bin/sdv GUI_CamViewerServiceEnabled true >/dev/null 2>&1 "
                     "&& { m=1; break; }; sleep 1; i=$((i+1)); done; echo \"MSG=$m\"")
        wants.append(("MSG=1", "sdv persistent toggle"))
    if has_mcu or has_live:
        # CAM_DV reuses mcu_mod.apply_live's retry + lv read-back logic (the Debug service may have just started)
        parts.append("i=0; c=0; while [ $i -lt 10 ]; do "
                     "/usr/local/bin/sdv %s true >/dev/null 2>&1; sleep 1; "
                     "v=$(/usr/local/bin/ldvs 2>/dev/null | awk -F, -v k=%s '$1==k{print $2; exit}'); "
                     "case \"$v\" in *true*) c=1; break;; esac; i=$((i+1)); done; "
                     "echo \"CAM=$c\"" % (mcu_mod.CAM_DV, mcu_mod.CAM_DV))
        wants.append(("CAM=1", "CAM_DV read-back"))
    return parts, wants


def _restore_post_restart(has_mcu, has_live, webcam_full):
    """Write the recording flag files and camera DataValues again after the service restart, so the restart does not clean them up.

    - sdv (including CAM_DV) with retry + lv read-back verification;
    - chown/chmod do not short-circuit later toggle writes (|| true);
    - every segment runs; missing any expected marker counts as failure and names which one is missing.
    """
    parts, wants = _post_restart_cmd(has_mcu, has_live, webcam_full)
    if not parts:
        return {"ok": True, "msg": "no camera flag refresh needed", "steps": []}
    cmd = "; ".join(parts + ["echo POST_OK"])
    ok, out, err = mcu_mod.ssh_ok(cmd, timeout=150)
    text = out or ""
    missing = [label for tag, label in wants if tag not in text]
    good = bool(ok and "POST_OK" in text and not missing)
    detail = _tail(out, err)
    if missing:
        detail = ("failed: %s; " % ", ".join(missing) + detail)[-200:]
    steps = [{"step": "Refresh camera flags/toggles (with retry and read-back)", "ok": good, "detail": detail}]
    return {"ok": good,
            "msg": "camera flag files and toggles refreshed (with read-back verification)" if good
                   else "camera flag/toggle refresh failed: " + detail,
            "steps": steps}


def _wait_qtcar_ready(timeout=60):
    """Wait until QtCar's X display is truly usable and the PID is stable for 2 consecutive seconds, then proceed to model/fullscreen restore.

    - time by real elapsed time (date +%s), so 60 rounds do not exceed the ssh timeout when each xwininfo slows down;
    - without xwininfo, degrade to pidof QtCar + /tmp/.X11-unix/X0 socket detection;
    - support BusyBox `timeout` needing `-t`; without timeout, run xwininfo directly.
    """
    cmd = r'''
end=$(( $(date +%%s) + %d ))
last=""; stable=0
HAVE_X=0; command -v xwininfo >/dev/null 2>&1 && HAVE_X=1
TO=""
if command -v timeout >/dev/null 2>&1; then
  if timeout 1 true >/dev/null 2>&1; then TO="timeout 1";
  elif timeout -t 1 true >/dev/null 2>&1; then TO="timeout -t 1"; fi
fi
while [ "$(date +%%s)" -lt "$end" ]; do
  p=$(pidof QtCar 2>/dev/null | awk '{print $1}')
  if [ -n "$p" ] && [ "$p" = "$last" ] && [ -S /tmp/.X11-unix/X0 ]; then
    if [ "$HAVE_X" = 1 ]; then
      if DISPLAY=:0.0 $TO xwininfo -root >/dev/null 2>&1; then
        stable=$((stable+1))
      else
        stable=0
      fi
    else
      stable=$((stable+1))
    fi
  else
    stable=0
  fi
  if [ "$stable" -ge 2 ]; then echo "QTCAR_READY pid=$p"; exit 0; fi
  last=$p
  sleep 1
done
echo QTCAR_TIMEOUT
exit 1
''' % int(timeout)
    rc, out, err = mcu_mod.ssh(cmd, timeout=int(timeout) + 20)
    return (rc == 0 and "QTCAR_READY" in (out or "")), _tail(out, err)


def restore():
    st = trs_state.get()
    steps = []
    if not st:
        return {"ok": False, "msg": "no installed record (/home/tesla/.trs_state.json does not exist)", "steps": steps}
    if not mcu_mod.tunnel_up():
        return {"ok": False, "msg": "SSH tunnel not connected (first do USB Root + start the service)"}

    groups = st.get("groups") or []
    has_mcu = bool(st.get("mcu"))
    has_live = bool(st.get("live"))
    has_noelon = ("noelon" in groups) or bool(st.get("noelon"))

    # Clean up the old path /var/car-menu (old-version copies + old mount sources), freeing /var space and avoiding mount misalignment
    try:
        lg = mcu_mod.legacy_cleanup()
    except Exception as e:  # noqa: BLE001
        lg = {"ok": False, "mounts": [], "removed": False, "detail": str(e)}
    if lg.get("mounts") or lg.get("removed") or not lg.get("ok"):
        steps.append({"step": "Clean up old path /var/car-menu", "ok": bool(lg.get("ok")),
                      "detail": (lg.get("detail") or "")[:200]})

    warnings = []
    if has_noelon and (has_mcu or has_live):
        warn = ("Conflict warning: state records both noelon (which disables hermes-livestream) and "
                "sentry replay/live sentry; the live view may be blocked by the noelon stub script, so pick one of the two.")
        warnings.append(warn)
        steps.append({"step": "Conflict check (noelon vs live sentry)", "ok": True, "detail": warn})

    results = []
    modules = []
    need_services = set()

    def run_step(name, fn):
        try:
            r = fn()
        except Exception as e:  # noqa: BLE001
            r = {"ok": False, "msg": str(e)}
        ok = bool(r.get("ok"))
        d = r.get("msg") or ""
        # A whole group safely skipped on this build (e.g. all fsd-cn summon entries unadapted) does not count as a restore failure
        if not ok and r.get("all_skipped"):
            steps.append({"step": name, "ok": True, "detail": ("safely skipped on this build: " + d)[:200]})
            warnings.append("%s safely skipped on the current build (not written)" % name)
            results.append(r)
            return r
        if r.get("skipped"):
            subs = car_patch._skipped_summary(r["skipped"])
            warnings.append("%s safely skipped %d items: %s" % (name, len(r["skipped"]), subs))
        modules.append(name)
        # Dynamically collect affected services from modules actually written/mounted (unmounted/not-stopped ones do not trigger a restart)
        for s in (r.get("services") or []):
            if s:
                need_services.add(s)
        steps.append({"step": name, "ok": ok, "detail": d[:200]})
        results.append(r)
        return r

    # 1) Zone B library patch groups (batch: first only write/mount, no restart; one joint restart for the whole round)
    #    Order: non-Microsoft first / summon first -- after PR40, drivemodes (writes FEATURE_autoshiftDREnabled)
    #    and EAP both require summon's "no auto-restart on config change" to be mounted; the trs_state record order may put
    #    drivemodes before summon, and replaying as recorded would be blocked by the precheck, so summon is always moved first.
    _order = sorted([g for g in groups if g != "noelon" and g in car_patch.KINDS],
                    key=lambda g: (0 if g == "summon" else 1, groups.index(g)))
    for gid in _order:
        run_step("Zone B " + (_title(gid)), (lambda g=gid: car_patch.apply_lib(g, restart=False)))
    # 2) Zone A (defer_restart delays sdv / CAM_DV etc. until after the joint restart, avoiding false alarms while services are down)
    if has_mcu:
        # mcu_mod.apply() step 9 already calls apply_live(), so live does not need a separate run
        run_step("Zone A sentry replay",
                 lambda: mcu_mod.apply(do_restart=False, defer_restart=True))
    elif has_live:
        run_step("Zone A live sentry", lambda: _live(do_restart=False, defer_restart=True))
    if st.get("webcam_full"):
        run_step("Full camera capability unlock",
                 lambda: mcu_mod.apply_webcam_full(do_restart=False, defer_restart=True))
    if st.get("noflash") and not has_mcu:
        # Zone A apply() re-applies the no-flash bytes itself when the shared copy is reset (step 4b), so with mcu present no standalone run is needed;
        # when only "full capability unlock" / only no-flash is enabled alone, the shared copy is freshly created and must be patched once separately.
        run_step("No-flash",
                 lambda: mcu_mod.apply_noflash(do_restart=False, defer_restart=True))
    if st.get("sr"):
        run_step("Zone C SR enhancement", lambda: sr_enhance.apply(side=int(st["sr"])))
    # 3) One joint restart: only restart services with modules actually written/mounted this round
    if need_services:
        run_step("Restart QtCar services together", lambda: _restart_services_once(need_services))
    # 4) After the service restart, write recording flags and camera toggles again (deferred sdv / CAM_DV)
    post_needed = has_mcu or has_live or bool(st.get("webcam_full"))
    if post_needed:
        run_step("Refresh camera flags/toggles",
                 lambda: _restore_post_restart(has_mcu, has_live, bool(st.get("webcam_full"))))
    if st.get("eap"):
        run_step("EAP without module", lambda: eap_mod.apply())
    # 5) noelon must come after Zone A (mcu/live): apply_live first backs up
    #    /etc/sv/hermes-livestream/run to /tmp/hl_run.orig; if noelon mounts the sleep stub first,
    #    it would be taken as the stock backup and Zone A RunSandbox verification would fail.
    if has_noelon:
        run_step("Zone B disable background services", lambda: car_patch.apply_noelon())

    bad = [s["step"] for s in steps if not s["ok"]]
    msg = ("restored %d modules" % len(modules) if not bad
           else "%d modules failed: %s" % (len(bad), ", ".join(bad)))
    if warnings:
        msg += "；" + " ".join(warnings)
    return {"ok": not bad, "steps": steps, "msg": msg,
            "modules": modules, "warnings": warnings}


def _live(do_restart=True, defer_restart=False):
    st, ok = mcu_mod.apply_live(do_restart=do_restart, defer_restart=defer_restart)
    return {"ok": ok, "steps": st, "msg": "live sentry restored" if ok else "live sentry restore failed",
            "services": [mcu_mod.HERMES_SVC] if ok else []}


def _title(gid):
    return car_patch.TITLES.get(gid, gid)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--restore", action="store_true")
    a = ap.parse_args()
    if a.status:
        emit({"ok": True, "state": trs_state.summary(), "raw": trs_state.get()})
    elif a.restore:
        emit(restore())
    else:
        emit({"ok": False, "msg": "one of --status / --restore is required"})


if __name__ == "__main__":
    main()
