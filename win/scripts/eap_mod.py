#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Intel MCU2 without an EAP module -> enable EAP via car-side DataValue toggles (per the user-provided
"EAP without module implementation notes", 2026-12-27, firmware 2026.26.200.11).

No certificate / .so / Secured Config changes at all:
  1) sdv VAPI_autopilot 2 (Enhanced, the key value when there is no module)
  2) Set a group of EAP FEATURE_* toggles
  3) Resident keepalive checks and writes back every 5 seconds (gateway reports fall back to Basic)
  4) Boot autostart: hooked at the end of /home/tesla/fixip.sh (/home persists after car reboot)

Deliberately does not touch FSD-only toggles such as FEATURE_fullSelfDriving (observed to cause DAS_autopilotState=Unavailable).

Subcommands:
  --status / --apply / --revert / --install-autostart / --remove-autostart
"""
import os
import sys
import json
import argparse
import base64
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mcu_mod  # noqa: E402

EAP_DIR = "/home/thirdparty/eap-patch"
EAP_SH = EAP_DIR + "/eap-keepalive.sh"
EAP_CONF = EAP_DIR + "/eap.conf"
EAP_ORIG = EAP_DIR + "/original.properties"
EAP_LOG = EAP_DIR + "/eap.log"
EAP_PID = "/tmp/eap-keepalive.pid"
EAP_DISABLED = EAP_DIR + "/disabled"
FIXIP = "/home/tesla/fixip.sh"
HOOK_BEGIN = "# === eap-keepalive autostart (tesla-rootssh) ==="
HOOK_END = "# === end eap-keepalive autostart ==="
SDV = "/usr/local/bin/sdv"
LDVS = "/usr/local/bin/ldvs"

# AMD 2026.26.300.12: writing VAPI_autopilot triggers CarConfigChangeProcessRestarter.
# Patch only the exact known build; the library is stripped and exports restartProcess.
AMD30012_LIB = "/usr/tesla/UI/lib/libQtCarUtils.so.1.0.0"
# Standalone copy: not shared with the Zone B summon group's /home/tesla/car-menu/libUtils.patch
# (the summon group's whole-file cp reset/rollback deleting its copy would touch that file; the EAP patch is just restartProcess first byte c3)
AMD30012_COPY = "/home/tesla/car-menu/libUtils.eap.patch"
AMD30012_ORIG_SHA = "0f23fb29509982e93ddf5154e62deef08fbb36fe612ca1d5972e29c869e6d849"
AMD30012_PATCHED_SHA = "677d92e1b98523e7076478f5a71621f867171877a432b98a476e2fa6ad6d1fa1"
AMD30012_RESTART_OFF = 4704928  # 0x47caa0; symbol CarConfigChangeProcessRestarter::restartProcess at VMA 0x47daa0

# EAP toggles that must be maintained (true/false decided by value)
EAP_FEATURES = [
    ("FEATURE_dasLaneSupportSystemEnabled", "true"),
    ("FEATURE_dasDriveOnNavEnabled", "true"),
    ("FEATURE_dasDriveOnNavMapsOkay", "true"),
    ("FEATURE_enableTeslaLanePositionAlgo", "true"),
    ("FEATURE_useWayLaneProb", "true"),
    ("FEATURE_actuallySmartSummonEnabled", "true"),
    ("FEATURE_teslaAutoparkDisabled", "false"),
]
# Only needed on AMD 300.12: on 200.11 the car entitlement is Basic (ldvs reads VAPI_autopilotBase,Basic),
# writing Enhanced gets reverted by the gateway and triggers CarConfigChangeProcessRestarter -- exactly the
# restart loop PR40 fixed; and apply's read-back check would always fail on 200.11 and roll back all of EAP. Only included on the 300.12 path.
EAP_FEATURES_AMD30012 = [
    ("VAPI_autopilotBase", "Enhanced"),
]
# Optional toggles (maintained only if enabled in eap.conf; off by default)
EAP_OPTIONAL = [
    ("no_confirm_ulc", "FEATURE_dasNoConfirmULCEnabled", "true"),
    ("speed_limit_from_signs", "FEATURE_enableSpeedLimitFromSigns", "true"),
]

# keepalive script (pure /bin/sh, no bash-isms; the car's /bin/sh is busybox)
KEEPALIVE = """#!/bin/sh
# eap-keepalive.sh -- check and maintain EAP toggles / VAPI_autopilot every 5 seconds (used when there is no module)
# Deployed by tesla-rootssh; does not touch FSD-only toggles or modify any /usr files.
D="%EAP_DIR%"
LOG="$D/eap.log"
CONF="$D/eap.conf"
ORIG="$D/original.properties"
PIDF="%EAP_PID%"
SDV="/usr/local/bin/sdv"
LDVS="/usr/local/bin/ldvs"
[ -f "$D/disabled" ] && exit 0

trim() {
  [ -f "$LOG" ] || return 0
  [ "$(wc -c < "$LOG" 2>/dev/null || echo 0)" -gt 200000 ] || return 0
  tail -200 "$LOG" > /tmp/eap.log.trim 2>/dev/null && cat /tmp/eap.log.trim > "$LOG" 2>/dev/null
}

record_orig() {
  [ -f "$ORIG" ] && return 0
  # Write to a temp file first; only persist when content was actually read (an empty ldvs read must not leave a 0-byte original.properties,
  # otherwise revert cannot restore the original values, and the 5-second keepalive would keep writing pointlessly)
  _tmp="$ORIG.tmp"
  "$LDVS" 2>/dev/null | grep -E '^(VAPI_autopilot|FEATURE_[A-Za-z0-9_]+|GUI_actuallySmartSummonAvailable|GUI_useAutopark2),' \
      | while IFS=, read -r k v; do echo "$k=$v"; done > "$_tmp" 2>/dev/null
  if [ -s "$_tmp" ]; then mv "$_tmp" "$ORIG"; log "recorded original -> $ORIG ($(wc -l < "$ORIG") lines)"
  else rm -f "$_tmp" "$ORIG"; fi
}

log() { echo "$(date '+%m-%d %H:%M:%S') $*" >> "$LOG"; }

setdv() {  # key value
  cur=$("$LDVS" 2>/dev/null | grep -E "^$1," | head -1 | cut -d, -f2)
  [ "$cur" = "$2" ] && return 0
  "$SDV" "$1" "$2" >/dev/null 2>&1
}

# Writing VAPI_autopilot Enhanced triggers libQtCarUtils' "config change -> restart process"
# (CarConfigChangeProcessRestarter). When the car's own entitlement is Basic (VAPI_autopilotBase=Basic),
# the write gets reverted, keepalive writes again 5 seconds later -> infinite restart loop (issue #16: ~19 seconds per cycle,
# 16 times in 4m52s). So retry with backoff here, and stop after 5 consecutive reverts, leaving a log.
VAPI_N="$D/.vapi.retry"     # writes so far (consecutive reverts)
VAPI_NEXT="$D/.vapi.next"   # next time a rewrite is allowed (epoch seconds)
VAPI_GAVEUP="$D/.vapi.gaveup"

vapi_guard() {  # $1 = currently read VAPI_autopilot value
  v=$1; n=$(cat "$VAPI_N" 2>/dev/null || echo 0); now=$(date +%s)
  next=$(cat "$VAPI_NEXT" 2>/dev/null || echo 0)
  case "$v" in
    Enhanced|SelfDriving|2|3)
      # Enhanced held and backoff window passed -> clear the retry count (only true stability counts, not the moment right after writing)
      if [ "$n" -gt 0 ] && [ "$now" -ge "$next" ]; then
        echo 0 > "$VAPI_N"; rm -f "$VAPI_NEXT" "$VAPI_GAVEUP"
        log "VAPI_autopilot held Enhanced, clearing retry count"
      fi
      return 0 ;;
  esac
  [ -f "$VAPI_GAVEUP" ] && return 0
  [ "$now" -lt "$next" ] && return 0    # inside the backoff window: do not write yet, avoid triggering another restart
  # Already written once and still reverted: no more automatic rewrites. On unknown firmware, repeated writes repeatedly trigger
  # CarConfigChangeProcessRestarter; a human must check firmware adaptation before re-applying.
  if [ "$n" -ge 1 ]; then
    : > "$VAPI_GAVEUP"
    log "VAPI_autopilot still reverted to $v after first write: stopping, no automatic rewrite to avoid a QtCar restart loop"
    return 0
  fi
  "$SDV" VAPI_autopilot 2 >/dev/null 2>&1
  n=$((n + 1)); echo "$n" > "$VAPI_N"
  case "$n" in
    1) dly=30;; 2) dly=60;; 3) dly=120;; *) dly=300;;
  esac
  echo $((now + dly)) > "$VAPI_NEXT"
  log "set VAPI_autopilot 2 (was $v); attempt $n, retry in ${dly}s"
}

once() {
  record_orig
  # 1) VAPI_autopilot: leave Enhanced / SelfDriving alone, write Enhanced(2) for anything else (with backoff)
  v=$("$LDVS" 2>/dev/null | grep -E '^VAPI_autopilot,' | head -1 | cut -d, -f2)
  vapi_guard "$v"
  # 2) Required EAP toggles
  for kv in %EAP_FEATURES%; do
    k=${kv%%=*}; val=${kv#*=}
    setdv "$k" "$val"
  done
  # 3) Optional toggles (applied only if =true in eap.conf)
  if [ -f "$CONF" ]; then
    while IFS='=' read -r ck cv; do
      [ "$cv" = "true" ] || continue
      case "$ck" in
        no_confirm_ulc) setdv FEATURE_dasNoConfirmULCEnabled true;;
        speed_limit_from_signs) setdv FEATURE_enableSpeedLimitFromSigns true;;
      esac
    done < "$CONF"
  fi
  trim
}

case "$1" in
  --once) once ;;
  *)
    if [ -f "$PIDF" ]; then
      P=$(cat "$PIDF" 2>/dev/null)
      if [ -n "$P" ] && kill -0 "$P" 2>/dev/null; then exit 0; fi
    fi
    echo $$ > "$PIDF"
    while true; do
      [ -f "$D/disabled" ] && exit 0
      once
      sleep 5
    done ;;
esac
"""


def emit(o):
    print(json.dumps(o, ensure_ascii=False))


def ssh_ok(cmd, timeout=90):
    return mcu_mod.ssh_ok(cmd, timeout)


def tunnel_up():
    return mcu_mod.tunnel_up()


def _q(s):
    return "'" + s.replace("'", "'\\''") + "'"


def _b64(s):
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


def _amd30012_prepare():
    """Patch and mount only the exact AMD 300.12 library; verify every stage."""
    xpin_state = EAP_DIR + "/.amd30012.xpin"
    cmd = (
        "H=$(sha256sum %s 2>/dev/null | awk '{print $1}'); "
        "if [ \"$H\" = '%s' ]; then "
        "mkdir -p /home/tesla/car-menu %s || exit 10; "
        "if [ \"$(sha256sum %s 2>/dev/null | awk '{print $1}')\" != '%s' ]; then "
        "cp -f %s %s || exit 11; "
        "printf '\\303' | dd of=%s bs=1 seek=%d conv=notrunc 2>/dev/null || exit 12; "
        "fi; "
        "elif [ \"$H\" != '%s' ]; then echo OTHER; exit 0; fi; "
        "C=$(sha256sum %s 2>/dev/null | awk '{print $1}'); "
        "[ \"$C\" = '%s' ] || { echo PATCH_COPY_BAD; exit 13; }; "
        "chmod 755 %s || exit 14; "
        "if [ ! -f %s ]; then X=$(cat /sys/kernel/security/xpin/enforce 2>/dev/null); "
        "case \"$X\" in 0|1) echo \"$X\" > %s;; esac; fi; "
        "echo 0 > /sys/kernel/security/xpin/enforce 2>/dev/null || exit 15; "
        "if ! awk -v t='%s' '$2==t{found=1} END{exit !found}' /proc/mounts; then "
        "mount --bind %s %s || exit 16; "
        "mount -o remount,bind,exec,nosuid,nodev %s 2>/dev/null || exit 17; fi; "
        "M=$(awk -v t='%s' '$2==t{print $1}' /proc/mounts); "
        "[ \"$M\" = '%s' ] || { echo MOUNT_VERIFY_FAILED; exit 18; }; "
        "T=$(sha256sum %s 2>/dev/null | awk '{print $1}'); "
        "[ \"$T\" = '%s' ] || { echo TARGET_HASH_BAD; exit 19; }; echo AMD30012"
    ) % (AMD30012_LIB, AMD30012_ORIG_SHA, EAP_DIR, AMD30012_COPY, AMD30012_PATCHED_SHA,
         AMD30012_LIB, AMD30012_COPY, AMD30012_COPY, AMD30012_RESTART_OFF,
         AMD30012_PATCHED_SHA, AMD30012_COPY, AMD30012_PATCHED_SHA, AMD30012_COPY,
         xpin_state, xpin_state, AMD30012_LIB, AMD30012_COPY, AMD30012_LIB, AMD30012_LIB,
         AMD30012_LIB, AMD30012_COPY, AMD30012_LIB, AMD30012_PATCHED_SHA)
    ok, out, err = ssh_ok(cmd, timeout=60)
    return ok and (out or '').strip().endswith("AMD30012"), (out or err).strip()


def _amd30012_abort_prepare():
    """Undo a partial prepare: unmount only our copy and restore saved xpin state."""
    xpin_state = EAP_DIR + "/.amd30012.xpin"
    cmd = (
        "SRC=$(awk -v t='%s' '$2==t{print $1}' /proc/mounts); "
        "if [ \"$SRC\" = '%s' ]; then umount '%s' 2>/dev/null || umount -l '%s' 2>/dev/null || exit 24; fi; "
        "X=$(cat %s 2>/dev/null); case \"$X\" in 0|1) echo \"$X\" > /sys/kernel/security/xpin/enforce 2>/dev/null || exit 25;; esac; "
        "rm -f %s; R=$(sha256sum %s 2>/dev/null | awk '{print $1}'); "
        "[ \"$R\" = '%s' ] || { echo PREPARE_CLEANUP_VERIFY_FAILED; exit 26; }; echo PREPARE_CLEANUP_OK"
    ) % (AMD30012_LIB, AMD30012_COPY, AMD30012_LIB, AMD30012_LIB, xpin_state,
         xpin_state, AMD30012_LIB, AMD30012_ORIG_SHA)
    ok, out, err = ssh_ok(cmd, timeout=60)
    return ok and "PREPARE_CLEANUP_OK" in (out or ""), (out or err).strip()


def _amd30012_restore():
    """Remove the AMD restartProcess bind mount, restoring xpin only for AMD30012."""
    cmd = (
        "H=$(sha256sum %s 2>/dev/null | awk '{print $1}'); "
        "if [ \"$H\" = '%s' ]; then "
        "n=0; while awk -v t='%s' '$2==t{found=1} END{exit !found}' /proc/mounts; do "
        "umount '%s' 2>/dev/null || umount -l '%s' 2>/dev/null || break; "
        "n=$((n+1)); [ \"$n\" -gt 10 ] && break; done; "
        "rm -f %s; X=$(cat %s 2>/dev/null); case \"$X\" in 0|1) echo \"$X\" > /sys/kernel/security/xpin/enforce 2>/dev/null;; esac; rm -f %s; "
        "R=$(sha256sum %s 2>/dev/null | awk '{print $1}'); [ \"$R\" = '%s' ] || { echo RESTORE_VERIFY_FAILED; exit 20; }; "
        "echo AMD30012; else echo OTHER; fi"
    ) % (AMD30012_LIB, AMD30012_PATCHED_SHA, AMD30012_LIB, AMD30012_LIB, AMD30012_LIB, AMD30012_COPY,
         EAP_DIR + "/.amd30012.xpin", EAP_DIR + "/.amd30012.xpin", AMD30012_LIB, AMD30012_ORIG_SHA)
    ok, out, err = ssh_ok(cmd, timeout=60)
    return ok, (out or err).strip()


def _features_list(is_amd30012=False):
    return EAP_FEATURES + (EAP_FEATURES_AMD30012 if is_amd30012 else [])


def _features_str(is_amd30012=False):
    return " ".join("%s=%s" % (k, v) for k, v in _features_list(is_amd30012))


def _keepalive_rendered(is_amd30012=False):
    return (KEEPALIVE.replace("%EAP_DIR%", EAP_DIR)
            .replace("%EAP_PID%", EAP_PID)
            .replace("%EAP_FEATURES%", _features_str(is_amd30012)))


def status():
    if not tunnel_up():
        return {"ok": False, "msg": "SSH tunnel not connected (first do step 1 USB Root, then start the service)"}
    cmd = (
        "echo __B__;"
        "echo \"eapdir=$([ -d %s ] && echo yes || echo no)\";"
        "echo \"ka=$([ -f %s ] && echo yes || echo no)\";"
        "echo \"dis=$([ -f %s ] && echo yes || echo no)\";"
        "echo \"hook=$(grep -c '%s' %s 2>/dev/null || echo 0)\";"
        "echo \"pid=$(cat %s 2>/dev/null)\";"
        "P=$(cat %s 2>/dev/null); [ -n \"$P\" ] && kill -0 \"$P\" 2>/dev/null && echo running=yes || echo running=no;"
        "echo \"vapi=$(%s 2>/dev/null | grep -E '^VAPI_autopilot,' | head -1 | cut -d, -f2)\";"
        "echo \"summon=$(%s 2>/dev/null | grep -E '^GUI_actuallySmartSummonAvailable,' | head -1 | cut -d, -f2)\";"
        "echo \"autopark=$(%s 2>/dev/null | grep -E '^GUI_useAutopark2,' | head -1 | cut -d, -f2)\";"
        "echo \"vretry=$(cat %s/.vapi.retry 2>/dev/null)\";"
        "echo \"vgaveup=$([ -f %s/.vapi.gaveup ] && echo yes || echo no)\";"
        "echo \"vbase=$(%s 2>/dev/null | grep -E '^VAPI_autopilotBase,' | head -1 | cut -d, -f2)\";"
        "echo __E__"
    ) % (EAP_DIR, EAP_SH, EAP_DISABLED, "eap-keepalive", FIXIP,
         EAP_PID, EAP_PID, LDVS, LDVS, LDVS, EAP_DIR, EAP_DIR, LDVS)
    ok, o, e = ssh_ok(cmd, timeout=40)
    if not ok or "__B__" not in (o or ""):
        return {"ok": False, "msg": "failed to read car state: %s" % (e or "no output")}
    body = o.split("__B__", 1)[1].split("__E__", 1)[0]
    d = {}
    for line in body.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            d[k.strip()] = v.strip()
    vapi = (d.get("vapi") or "").strip()
    nretry = (d.get("vretry") or "").strip()
    flags = {
        "eap_dir": d.get("eapdir") == "yes",
        "eap_installed": d.get("ka") == "yes",
        "eap_running": d.get("running") == "yes",
        "eap_hook": (d.get("hook") or "0").strip() not in ("", "0"),
        "eap_disabled": d.get("dis") == "yes",
        "eap_enhanced": vapi in ("Enhanced", "SelfDriving", "2", "3"),
        "eap_summon": (d.get("summon") or "") == "true",
        "eap_autopark": (d.get("autopark") or "") == "true",
        # VAPI_autopilot repeatedly reverted by the gateway -> keepalive stopped per backoff (avoiding a QtCar restart loop)
        "eap_vapi_gaveup": (d.get("vgaveup") or "") == "yes",
        "eap_vapi_retry": int(nretry) if nretry.isdigit() else 0,
    }
    out = {"ok": True, "flags": flags, "raw": d}
    if flags["eap_vapi_gaveup"]:
        out["msg"] = ("VAPI_autopilot is repeatedly reverted to Basic by the gateway; keepalive has stopped per backoff (each write triggers a "
                      "QtCar restart, so this avoids a restart loop). To fix it properly: first enable the Zone B summon 'no auto-restart on config change' "
                      "patch, then re-enable EAP, or just disable EAP.")
    return out


def _install_autostart_hook():
    """Ensure the EAP keepalive startup block exists in /home/tesla/fixip.sh (idempotent).

    Note: fixip.sh's last line is `exit 0` -- appending with `>>` would land after exit 0 and never run;
    it must be inserted before the last `exit 0` (one awk insertion).
    """
    block = (
        "%s\n"
        "# start eap-keepalive unless disabled is present (no EAP module -> sdv toggle method)\n"
        "if [ ! -f %s/disabled ] && [ -f %s ]; then\n"
        "  PID=$(cat %s 2>/dev/null)\n"
        "  if [ -z \"$PID\" ] || ! kill -0 \"$PID\" 2>/dev/null; then\n"
        "    setsid /bin/sh %s >>%s 2>&1 </dev/null &\n"
        "  fi\n"
        "fi\n"
        "%s"
        % (HOOK_BEGIN, EAP_DIR, EAP_SH, EAP_PID, EAP_SH, EAP_LOG, HOOK_END)
    )
    # awk: find the last exit 0 line and insert block before it (block passed via -v, newlines escaped as \n)
    esc = block.replace("\\", "\\\\").replace("\n", "\\n").replace("'", "'\\''")
    cmd = (
        "if [ -f %s ] && grep -q '%s' %s; then echo already; "
        "else awk -v blk=%s '"
        "{ lines[NR]=$0; if ($0 ~ /^[ \\t]*exit 0[ \\t]*$/) last=NR } "
        "END { for(i=1;i<=NR;i++){ if(i==last) printf \"%%s\\n\", blk; print lines[i] } "
        "if(last==0) printf \"%%s\\n\", blk }' %s > /tmp/fixip.sh.new "
        "&& cat /tmp/fixip.sh.new > %s && rm -f /tmp/fixip.sh.new && echo inserted; fi"
        % (FIXIP, HOOK_BEGIN, FIXIP, _q(esc), FIXIP, FIXIP))
    ok, o, e = ssh_ok(cmd, timeout=30)
    return ok, (o or e).strip()


def _remove_autostart_hook():
    ok, o, e = ssh_ok(
        "if [ -f %s ]; then awk -v b='%s' -v e='%s' "
        "'$0==b{st=1;next} $0==e{st=0;next} st==0{print}' %s > /tmp/fixip.sh.tmp "
        "&& cat /tmp/fixip.sh.tmp > %s && rm -f /tmp/fixip.sh.tmp && echo removed; fi"
        % (FIXIP, HOOK_BEGIN, HOOK_END, FIXIP, FIXIP), timeout=30)
    return ok, (o or e).strip()


def apply(do_autostart=True):
    if not tunnel_up():
        return {"ok": False, "msg": "SSH tunnel not connected"}
    steps = []

    # Detect the exact 300.12 library before any DataValue write. Other builds
    # require the separately validated summon no-restart patch as a prerequisite.
    is_amd30012, amd_detail = _amd30012_prepare()
    if not is_amd30012 and amd_detail != "OTHER":
        clean_ok, clean_detail = _amd30012_abort_prepare()
        return {"ok": False, "msg": "AMD 300.12 adaptation preparation/verification failed, EAP not written: %s" % amd_detail,
                "steps": [{"step": "AMD 300.12 patch verification", "ok": False, "detail": amd_detail},
                          {"step": "Restore partial prepare state", "ok": clean_ok, "detail": clean_detail}]}
    if not is_amd30012:
        try:
            import car_patch
            guard = car_patch.status(["summon"])
            summon = guard.get("groups", {}).get("summon", {}) if guard.get("ok") else {}
        except Exception as exc:
            summon = {}
            guard_error = str(exc)
        else:
            guard_error = "cannot read summon state"
        if summon.get("state") != "on" or not summon.get("mounted"):
            return {"ok": False,
                    "msg": "EAP not enabled: on non-AMD 300.12 builds, first confirm the summon 'no auto-restart on config change' patch is matched and mounted",
                    "steps": [{"step": "summon restart-protection precheck", "ok": False,
                               "detail": guard_error if not summon else
                                        "state=%s mounted=%s" % (summon.get("state"), summon.get("mounted"))}]}
        steps.append({"step": "summon restart-protection precheck", "ok": True, "detail": "matched and mounted"})
    else:
        steps.append({"step": "AMD 300.12 restart patch precheck", "ok": True, "detail": "exact SHA-256 and mount read-back passed"})

    ka = _keepalive_rendered(is_amd30012)
    cmd = ("mkdir -p %s && printf '%%s' %s | base64 -d > %s && chmod 755 %s && "
           "rm -f %s %s/.vapi.retry %s/.vapi.next %s/.vapi.gaveup && "
           "printf '%%s' %s | base64 -d > %s && echo ok"
           % (EAP_DIR, _q(_b64(ka)), EAP_SH, EAP_SH, EAP_DISABLED,
              EAP_DIR, EAP_DIR, EAP_DIR,
              _q(_b64("# no_confirm_ulc=false\nspeed_limit_from_signs=false\n")), EAP_CONF))
    ok, o, e = ssh_ok(cmd, timeout=60)
    steps.append({"step": "Write eap-keepalive.sh / eap.conf", "ok": ok and "ok" in (o or ""),
                  "detail": (o or e).strip()[-200:]})
    if not ok:
        if is_amd30012:
            _amd30012_restore()
            ssh_ok("sv start qtcar 2>/dev/null; sv start qtcar-vehicle 2>/dev/null", timeout=30)
        return {"ok": False, "msg": "failed to write keepalive: %s" % e, "steps": steps}

    if is_amd30012:
        ok, o, e = ssh_ok("sv stop qtcar 2>/dev/null; sv stop qtcar-vehicle 2>/dev/null; "
                          "sv force-stop qtcar 2>/dev/null; sv force-stop qtcar-vehicle 2>/dev/null; "
                          "sleep 2; echo stopped", timeout=30)
        steps.append({"step": "Pause QtCar/QtCarVehicle", "ok": ok,
                      "detail": (o or e).strip()[-200:]})
        if not ok:
            _amd30012_restore()
            ssh_ok("sv start qtcar 2>/dev/null; sv start qtcar-vehicle 2>/dev/null", timeout=30)
            return {"ok": False, "msg": "failed to pause QtCar services; AMD adaptation revoked and service restore attempted", "steps": steps}

    # First run one manual once pass (without starting the resident loop) so it takes effect immediately
    ok, o, e = ssh_ok(
        "/bin/sh %s --once >/dev/null 2>&1; "
        "%s 2>/dev/null | grep -E '^(VAPI_autopilot|VAPI_autopilotBase|FEATURE_dasLaneSupportSystemEnabled|"
        "FEATURE_dasDriveOnNavEnabled|FEATURE_dasDriveOnNavMapsOkay|FEATURE_enableTeslaLanePositionAlgo|"
        "FEATURE_useWayLaneProb|FEATURE_actuallySmartSummonEnabled|FEATURE_teslaAutoparkDisabled),' "
        % (EAP_SH, LDVS), timeout=90)
    got = {}
    for line in (o or "").splitlines():
        if "," in line:
            k, _, v = line.partition(",")
            got[k.strip()] = v.strip()
    expected = dict(_features_list(is_amd30012))
    expected["VAPI_autopilot"] = "Enhanced"
    applied_ok = all(got.get(k) == v for k, v in expected.items())
    steps.append({"step": "Apply one round immediately (VAPI_autopilot / EAP toggles)", "ok": applied_ok,
                  "detail": "; ".join("%s=%s%s" % (k, got.get(k, "<missing>"),
                      " (expected %s)" % expected[k] if got.get(k) != expected[k] else "")
                      for k in sorted(expected))[-500:]})

    if not applied_ok:
        rollback = revert()
        return {"ok": False,
                "msg": "EAP DataValue read-back did not reach target values; keepalive startup stopped and rollback executed",
                "steps": steps, "rollback": rollback}

    # Start the resident process (setsid, does not hold the ssh session).
    # A new script was just written above, but the resident process started by the old script still has the old logic in memory (e.g. no VAPI backoff);
    # on "process still alive" do not just say already -- kill the old process first, then start it, or the new version never takes effect.
    ok, o, e = ssh_ok(
        "if [ -f %s ]; then echo disabled; exit 0; fi; "
        "P=$(cat %s 2>/dev/null); "
        "if [ -n \"$P\" ] && kill -0 \"$P\" 2>/dev/null; then kill \"$P\" 2>/dev/null; sleep 1; fi; "
        "rm -f %s; setsid /bin/sh %s >>%s 2>&1 </dev/null & sleep 1; "
        "P=$(cat %s 2>/dev/null); [ -n \"$P\" ] && kill -0 \"$P\" 2>/dev/null && echo launched || { echo launch_failed; exit 21; }"
        % (EAP_DISABLED, EAP_PID, EAP_PID, EAP_SH, EAP_LOG, EAP_PID), timeout=60)
    steps.append({"step": "Restart eap-keepalive resident (load new script)",
                  "ok": "launched" in (o or ""),
                  "detail": (o or e).strip()[-200:]})

    if is_amd30012:
        import mcu_mod
        for svc in ("qtcar", "qtcar-vehicle"):
            ok, o, e = ssh_ok(("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; " % (svc, svc)) +
                              mcu_mod._service_health_command(svc, initial_wait=3), timeout=60)
            healthy = ok and mcu_mod._service_is_running(o)
            steps.append({"step": "Start and stability-verify %s" % svc, "ok": healthy,
                          "detail": (o or e).strip()[-200:] or "service did not report a stable run state"})

    if do_autostart:
        hok, hdet = _install_autostart_hook()
        steps.append({"step": "Write boot autostart hook (fixip.sh)", "ok": hok,
                      "detail": hdet[:200]})

    ok2, o2, e2 = ssh_ok("%s 2>/dev/null | grep -E '^(VAPI_autopilot|GUI_actuallySmartSummonAvailable|GUI_useAutopark2),'"
                         % LDVS, timeout=40)
    steps.append({"step": "Read back VAPI/GUI", "ok": bool((o2 or "").strip()),
                  "detail": (o2 or e2).strip()[-200:]})

    bad = [s for s in steps if not s["ok"]]
    if bad:
        rollback = revert()
        return {"ok": False, "msg": "EAP enable/service stability verification failed, rollback executed: %s"
                % ", ".join(s["step"] for s in bad), "steps": steps, "rollback": rollback}
    try:
        import trs_state
        trs_state.set_flag("eap", True)
    except Exception:
        pass
    return {"ok": True,
            "msg": "EAP enabled (no module, sdv toggle method). keepalive maintains it every 5 seconds; after a car reboot fixip.sh starts it automatically.",
            "steps": steps}


def revert():
    """Stop keepalive, restore per original.properties, delete the startup hook, leave disabled."""
    if not tunnel_up():
        return {"ok": False, "msg": "SSH tunnel not connected"}
    steps = []

    ok, o, e = ssh_ok(
        "P=$(cat %s 2>/dev/null); [ -n \"$P\" ] && kill \"$P\" 2>/dev/null; rm -f %s; echo stopped"
        % (EAP_PID, EAP_PID), timeout=30)
    steps.append({"step": "Stop eap-keepalive", "ok": ok, "detail": (o or e).strip()})

    # Restore original values (ldvs reads VAPI_autopilot as an enum name; sdv needs a number to write back: Basic=4/Enhanced=2/SelfDriving=3)
    restore_sh = (
        "while IFS='=' read -r k v; do [ -n \"$k\" ] || continue; "
        "if [ \"$k\" = VAPI_autopilot ]; then case \"$v\" in "
        "Basic) v=4;; Enhanced) v=2;; SelfDriving) v=3;; esac; fi; "
        "%s \"$k\" \"$v\" >/dev/null 2>&1 || exit 23; done < %s; echo restored"
        % (SDV, EAP_ORIG))
    ok, o, e = ssh_ok(
        "if [ -s %s ]; then %s; else echo NO_ORIG; exit 22; fi" % (EAP_ORIG, restore_sh), timeout=90)
    steps.append({"step": "Restore original.properties values", "ok": ok and "restored" in (o or ""), "detail": (o or e).strip()[-300:]})

    hok, hdet = _remove_autostart_hook()
    steps.append({"step": "Remove boot autostart hook", "ok": hok, "detail": hdet[:200]})

    ok, o, e = ssh_ok("mkdir -p %s && : > %s && rm -f %s/.vapi.retry %s/.vapi.next %s/.vapi.gaveup "
                      "&& echo done" % (EAP_DIR, EAP_DISABLED, EAP_DIR, EAP_DIR, EAP_DIR), timeout=30)
    steps.append({"step": "Set disabled (sentinel)", "ok": ok, "detail": (o or e).strip()})

    rok, rdet = _amd30012_restore()
    steps.append({"step": "Restore AMD 300.12 QtCar restart patch", "ok": rok,
                  "detail": rdet[:200]})
    if "AMD30012" in rdet:
        ssh_ok("sv restart qtcar 2>/dev/null; sv restart qtcar-vehicle 2>/dev/null; echo restarted", timeout=30)

    bad = [s for s in steps if not s["ok"]]
    if not bad:
        try:
            import trs_state
            trs_state.set_flag("eap", False)
        except Exception:
            pass
    return {"ok": not bad,
            "msg": "EAP keepalive stopped and original values restored" if not bad else "some steps failed: %s" % ", ".join(s["step"] for s in bad),
            "steps": steps}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--revert", action="store_true")
    a = ap.parse_args()
    if a.status:
        emit(status())
    elif a.apply:
        emit(apply())
    elif a.revert:
        emit(revert())
    else:
        emit({"ok": False, "msg": "one of --status / --apply / --revert is required"})


if __name__ == "__main__":
    main()
