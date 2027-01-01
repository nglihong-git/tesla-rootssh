#!/usr/bin/env python3
"""Remote sentry recording playback (mcu-mods) backend.

Root cause: hasMobileDashcamViewer() / mobileDashcamViewerEnabled() in QtCarServer
hardcode 'country code CN -> return false', so the head unit does not report mobile_dashcam_viewer_*,
and the China-region app does not show the 'dashcam viewer' entry.

Approach: patch three byte sites -> bind-mount over -> restart qtcar-carserver -> create the flag file.
There is also a libQtCarGUI guard: the GUI has another copy of mobileDashcamViewerEnabled(),
and when DashCamManager::remoteFeaturesChanged() sees it false, it clearSentinels and deletes
/tmp/dashcam/remote_dashcam_enabled (the flag file greys out after a while).
So on the same copy (/home/tesla/car-menu/libGUI.patch), also patch the GUI's two function entries to
'always true', so the GUI takes the writeSentinel path, write-only, never delete.
All executed over the reverse SSH tunnel; lost on head-unit reboot and must be re-run (the sdv config switch persists).

Subcommands:
  --status              head-unit-side current state (patch/mount/xpin/flag file/switch)
  --apply               enable in one go
  --revert              revert
  --locate --bin PATH   locate offsets in a local binary (across firmware versions)
"""
import os
import sys
import json
import base64
import struct
import subprocess
import tempfile
import argparse
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
import sshkey  # noqa: E402  (local key, see sshkey.py)


def _key_path():
    """id_tesla for head-unit root login (generated locally, not in the repo)."""
    return sshkey.ensure() and sshkey.path("id_tesla")


SSH_PORT = "2200"
TARGET = "root@127.0.0.1"

# Windows OpenSSH has no /dev/null; use NUL
KNOWN_HOSTS = "NUL" if os.name == "nt" else "/dev/null"


def _ssh_exe():
    """Windows' bundled OpenSSH is in System32\\OpenSSH; macOS/Linux use ssh from PATH directly."""
    if os.name == "nt":
        p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                         "System32", "OpenSSH", "ssh.exe")
        if os.path.exists(p):
            return p
    return "ssh"


def _scp_exe():
    if os.name == "nt":
        p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                         "System32", "OpenSSH", "scp.exe")
        if os.path.exists(p):
            return p
    return "scp"

BINPATH = "/usr/tesla/UI/bin/QtCarServer"
PATCHED = "/tmp/QtCarServer.patched"
XPIN = "/sys/kernel/security/xpin/enforce"
FLAG = "/tmp/dashcam/remote_dashcam_enabled"
SVC = "qtcar-carserver"

# Offsets measured on 2026.26.200.11; on new firmware, re-locate with --locate first, then change here
DEFAULT_PATCHES = [
    {"id": 1, "what": "hasMobileDashcamViewer's CN check",
     "offset": 0xC183F7, "old": "75", "new": "eb"},
    {"id": 2, "what": "mobileDashcamViewerEnabled's CN check",
     "offset": 0xC1852C, "old": "75", "new": "eb"},
    {"id": 3, "what": "mobileDashcamViewerEnabled entry",
     "offset": 0xC184F0, "old": "5553488d35c7", "new": "b801000000c3"},
]

# GUI guard: libQtCarGUI holds a third copy of VehicleUtils::hasMobileDashcamViewer /
# mobileDashcamViewerEnabled (same source as the QtCarServer copy, different build artifact).
# When DashCamManager::remoteFeaturesChanged() sees it false, it calls clearSentinel()
# and deletes /tmp/dashcam/remote_dashcam_enabled -- the flag file greys out after a while.
# On the same shared copy /home/tesla/car-menu/libGUI.patch (shared with the Zone B library patch groups), patch two more sites to
# always true, so the GUI takes writeSentinel, write-only, never delete.
GUI_LIB = "/usr/tesla/UI/lib/libQtCarGUI.so.1.0.0"
GUI_COPY = "/home/tesla/car-menu/libGUI.patch"
GUI_SVC = "qtcar"
GUI_GUARD = "/home/tesla/car-menu/gui_guard.json"   # guard state (offsets/original bytes), kept with the copy (still usable for restore after reboot)
SYM_GUI_HAS = "_ZN12VehicleUtils22hasMobileDashcamViewerEv"
SYM_GUI_EN = "_ZN12VehicleUtils26mobileDashcamViewerEnabledEv"
SYM_GUI_WS = "_ZN12WebcamSwitch12updateSwitchEv"   # live view: premium gate disables/zeroes the switch
SYM_BIN_WEBCAM = "_ZN12VehicleUtils16hasWebcamFeatureEv"   # QtCarServer reports webcam_supported
GUI_ENTRY_NEW = "b801000000c3"   # mov eax,1; ret

# Live view (Live Camera / sentry live view) needs two more things:
#   1) hermes-livestream's run has an `is-factory-gated` gate (cars with unburned eom fuse are blocked,
#      the service exits outright -> nobody takes the cloud streaming command). Remove that if...fi block, bind-mount over run, then sv up.
#   2) The GUI_mobileCameraAccessEnabled DataValue must be true (the switch WebcamSwitch turns on).
HERMES_SVC = "hermes-livestream"
HERMES_RUN = "/etc/sv/hermes-livestream/run"
HL_ORIG = "/tmp/hl_run.orig"
HL_PATCHED = "/tmp/hl_run.patched"
CAM_DV = "GUI_mobileCameraAccessEnabled"
LIVE_KA = "/home/tesla/live-keepalive.sh"
LIVE_PID = "/home/tesla/.live-keepalive.pid"

# -- Full camera capability unlock (see ZZctines/tesla-infoz-webcam-unlock)--
# Each of the three libraries has its own independent camera-capability check, none shared:
#   QtCarServer  = phone-request allow (WebcamCommandHandler::checkWebcamAllowed)
#   libQtCarGUI  = head-unit UI switch/copy/sentry preview
#   libQtCarVAPI = capability values reported to the phone (webcam_supported etc.) -- changing only the first two leaves the phone showing 'vehicle disabled remote camera access'
# All located dynamically by 'symbol name' (works on other firmware, no hard-coded offsets). Entry always-true:
#   b0 01 c3 90 90 = mov al,1; ret; nop;nop
#   b0 00 c3 90 90 = mov al,0; ret; nop;nop (webcamInteriorOnlyMode must be false, otherwise it degrades to 'interior view only')
VAPI_LIB = "/usr/tesla/UI/lib/libQtCarVAPI.so.1.0.0"
VAPI_COPY = "/home/tesla/car-menu/libVAPI.patch"
VAPI_SVC = "qtcar-vehicle"
FLAG_PHOTO = "/tmp/dashcam/remote_photobooth_enabled"
ENTRY_TRUE5 = "b001c39090"
ENTRY_FALSE5 = "b000c39090"

# QtCarServer's three telemetry recording-playback sites (Zone A one-click enable), located by symbol name:
QCS_SYMS = [
    ("hasMobileDashcamViewer", "_ZN12VehicleUtils22hasMobileDashcamViewerEv"),
    ("mobileDashcamViewerEnabled", "_ZN12VehicleUtils26mobileDashcamViewerEnabledEv"),
    ("hasWebcamFeature", "_ZN12VehicleUtils16hasWebcamFeatureEv"),
]
# Full unlock: the 10 VehicleUtils::* boolean capability functions common to all three libraries (entry always-true)
WEBCAM_SYMS = [
    ("hasWebcamCapabilities", "_ZN12VehicleUtils21hasWebcamCapabilitiesEv"),
    ("hasWebcamFeature", "_ZN12VehicleUtils16hasWebcamFeatureEv"),
    ("hasMobileDashcamViewer", "_ZN12VehicleUtils22hasMobileDashcamViewerEv"),
    ("mobileDashcamViewerEnabled", "_ZN12VehicleUtils26mobileDashcamViewerEnabledEv"),
    ("webcamSupportsSummon", "_ZN12VehicleUtils20webcamSupportsSummonEv"),
    ("hasSentryPreviewsFeature", "_ZN12VehicleUtils24hasSentryPreviewsFeatureEv"),
    ("hasSentryPreviewsEnabled", "_ZN12VehicleUtils24hasSentryPreviewsEnabledEv"),
    ("webcamSupportsSelfie", "_ZN12VehicleUtils20webcamSupportsSelfieEv"),
    ("isCabinCameraEnabled", "_ZN12VehicleUtils20isCabinCameraEnabledEv"),
    ("remotePhotoboothEnabled", "_ZN12VehicleUtils23remotePhotoboothEnabledEv"),
]
# Settings-page availability checks that only the GUI has
GUI_EXTRA_SYMS = [("WebCamSettings::isAvailable", "_ZN14WebCamSettings11isAvailableEv")]


def emit(o):
    print(json.dumps(o, ensure_ascii=False))


def note_state(key, on=True):
    """Record 'modules that have been enabled' so restore.py can replay them in one go after a head-unit reboot. Failure does not block the main flow."""
    try:
        import trs_state
        trs_state.set_flag(key, on)
    except Exception:
        pass



def _service_health_command(service, initial_wait=8, sample_wait=5):
    """Wait for startup, then require the same runit PID across two samples."""
    return (
        "sleep %d; S1=$(sv status %s 2>/dev/null); "
        "P1=$(printf '%%s\n' \"$S1\" | sed -n 's/.*(pid \([0-9][0-9]*\)).*/\\1/p'); "
        "sleep %d; S2=$(sv status %s 2>/dev/null); "
        "P2=$(printf '%%s\n' \"$S2\" | sed -n 's/.*(pid \([0-9][0-9]*\)).*/\\1/p'); "
        "printf '%%s\n%%s\n' \"$S1\" \"$S2\"; "
        "[ -n \"$P1\" ] && [ \"$P1\" = \"$P2\" ] && echo SERVICE_STABLE "
        "|| { echo SERVICE_UNSTABLE; exit 41; }"
    ) % (initial_wait, service, sample_wait, service)


def _service_is_running(output):
    """Require runit's explicit run state and stable PID; command success alone is not health."""
    lines = [line.strip().lower() for line in (output or "").splitlines()]
    return "service_stable" in lines and sum(1 for line in lines if line.startswith("run:")) >= 2


def _state_flag(key):
    """Read whether a module is enabled in trs_state (False if unreadable)."""
    try:
        import trs_state
        return bool(trs_state.get().get(key))
    except Exception:
        return False


# Non-interactive SSH PATH is /bin:/sbin:/usr/bin:/usr/sbin, without /usr/local/bin --
# plain `sdv` / `lv` / `ldvs` gives command not found (measured on 2026.26.200.11 fsd-cn).
# Prefix every ssh command with a PATH fix; all modules (mcu/car_patch/eap/restore) benefit.
_PATH_PREFIX = "export PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH; "


def ssh(cmd, timeout=90):
    args = [_ssh_exe(), "-i", _key_path(), "-p", SSH_PORT,
            "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=" + KNOWN_HOSTS,
            "-o", "ConnectTimeout=8", "-o", "BatchMode=yes",
            TARGET, _PATH_PREFIX + cmd]
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout %ss" % timeout
    except Exception as e:
        return 1, "", str(e)


def ssh_ok(cmd, timeout=90):
    """Execute and require return code 0; return (ok, out, err)."""
    rc, o, e = ssh(cmd, timeout)
    return rc == 0, o, (e.strip() or "rc=%d" % rc)


def tunnel_up():
    ok, o, _ = ssh_ok("echo __TRS_OK__", timeout=10)
    return ok and "__TRS_OK__" in o


def xpin_off():
    """Turn off xpin; with no xpin module (/sys/kernel/security/xpin/enforce absent,
    as on 2026.26.200.11 fsd-cn) count it as success directly (bind-mount works fine without xpin).
    Return (ok, detail, skipped)."""
    ok, o, e = ssh_ok(
        "if [ -e %s ]; then echo 0 > %s && cat %s; else echo __NO_XPIN__; fi"
        % (XPIN, XPIN, XPIN), timeout=20)
    if not ok:
        return False, (e or "").strip(), False
    if "__NO_XPIN__" in (o or ""):
        return True, "No xpin module, skipping (SKIP_NO_XPIN)", True
    return True, (o or "").strip(), False


def xpin_on():
    """Restore xpin on revert; skip if there is no module (no error)."""
    ok, o, e = ssh_ok(
        "if [ -e %s ]; then echo 1 > %s; cat %s; else echo __NO_XPIN__; fi"
        % (XPIN, XPIN, XPIN), timeout=20)
    return ok, (o or e).strip()


def hexdd(offset, hexbytes):
    """Write bytes with dd on the head-unit side; offset is a decimal file offset."""
    esc = "".join("\\x" + hexbytes[i:i + 2] for i in range(0, len(hexbytes), 2))
    return "printf '%s' | dd of=%s bs=1 seek=%d conv=notrunc 2>/dev/null" % (esc, PATCHED, offset)


def hexdd_at(path, offset, hexbytes):
    """Like hexdd, but writes to a specified file (for the GUI copy)."""
    esc = "".join("\\x" + hexbytes[i:i + 2] for i in range(0, len(hexbytes), 2))
    return "printf '%s' | dd of=%s bs=1 seek=%d conv=notrunc 2>/dev/null" % (esc, path, offset)


# ---------------------------------------------------------------- GUI guard
#
# Why the GUI must also be patched: the GUI has a third copy of VehicleUtils::mobileDashcamViewerEnabled(),
# and when DashCamManager::remoteFeaturesChanged() gets false it clearSentinel()s and deletes
# /tmp/dashcam/remote_dashcam_enabled (true takes writeSentinel, write-only, never delete).
# Patching only QtCarServer means the GUI deletes it after a while on some signal -- the flag file greys out.
#
# The head unit has no readelf/python, so compute on the head-unit side by symbol name with dd/od/grep/awk/fold only:
#   1. Read ELF header / program headers / section headers (a few dd|base64)
#   2. grep -aboF finds the mangled symbol name's offset in .dynstr -> st_name
#   3. od|tr|fold lays .dynsym out as one 24-byte record per 48-hex line; awk finds first field == st_name
#   4. That record's st_value converts via PT_LOAD to a file offset -> function entry
#   5. hasMobileDashcamViewer: the jcc right after `cmp ..., 0x434e` in the function body becomes jmp (same as upstream r211)
#      mobileDashcamViewerEnabled: entry 6 bytes -> b801000000c3 (mov eax,1; ret)

def _rd(path, off, n, timeout=90):
    """Read bytes [off, off+n) of path on the head unit (tail -c +N | head -c M | base64)."""
    cmd = "tail -c +%d %s 2>/dev/null | head -c %d | base64 | tr -d '\\n'" % (off + 1, path, n)
    ok, o, e = ssh_ok(cmd, timeout=timeout)
    if not ok:
        return None
    try:
        return base64.b64decode((o or "").strip() or b"")
    except Exception:
        return None


def _elf_layout(path=None):
    """ELF header / program headers / section headers -> dict; None if unreadable."""
    path = path or GUI_LIB
    h = _rd(path, 0, 64)
    if not h or len(h) < 64 or h[:4] != b"\x7fELF" or h[4] != 2:
        return None
    try:
        phoff = struct.unpack_from("<Q", h, 0x20)[0]
        shoff = struct.unpack_from("<Q", h, 0x28)[0]
        phentsize = struct.unpack_from("<H", h, 0x36)[0]
        phnum = struct.unpack_from("<H", h, 0x38)[0]
        shentsize = struct.unpack_from("<H", h, 0x3A)[0]
        shnum = struct.unpack_from("<H", h, 0x3C)[0]
        shstrndx = struct.unpack_from("<H", h, 0x3E)[0]
    except Exception:
        return None
    if not (0 < phentsize <= 128 and 0 < shentsize <= 128 and shnum):
        return None
    ph = _rd(path, phoff, phentsize * phnum) or b""
    segs = []
    for i in range(phnum):
        b = ph[i * phentsize:(i + 1) * phentsize]
        if len(b) < 56:
            continue
        if struct.unpack_from("<I", b, 0)[0] != 1:   # PT_LOAD
            continue
        p_offset, p_vaddr, _p, p_filesz = struct.unpack_from("<QQQQ", b, 8)
        if p_filesz:
            segs.append((p_vaddr, p_offset, p_filesz))
    sh = _rd(path, shoff, shentsize * shnum) or b""
    secs = []
    for i in range(shnum):
        b = sh[i * shentsize:(i + 1) * shentsize]
        if len(b) < 64:
            continue
        nm = struct.unpack_from("<I", b, 0)[0]
        addr, off, size = struct.unpack_from("<QQQ", b, 16)
        secs.append({"nameoff": nm, "addr": addr, "off": off, "size": size})
    if not (0 <= shstrndx < len(secs)):
        return None
    st = secs[shstrndx]
    names = _rd(path, st["off"], st["size"]) or b""
    byname = {}
    for s in secs:
        i = s["nameoff"]
        j = names.find(b"\0", i) if i < len(names) else -1
        if 0 <= i < len(names) and j > i:
            s["name"] = names[i:j].decode("utf-8", "replace")
            byname[s["name"]] = s
    return {"segs": segs, "secs": byname}


def _v2f(layout, va):
    for vaddr, off, filesz in layout["segs"]:
        if vaddr <= va < vaddr + filesz:
            return off + (va - vaddr)
    return None


def _sym_stname(path, dynstr, sym):
    """Find the symbol name's offset in .dynstr (st_name).

    /bin/grep in the head-unit PATH is busybox: no -b (only GNU grep has it). So the order is:
      1. /usr/bin/grep (GNU grep, has -a -b -o -F -m1) -> byte offset directly
      2. Head-unit busybox strings -t d -n N, awk exact-matches the name for the offset
      3. od the whole section as hex + awk index finds the name's hex (last resort, slow but always works)
    Return (st_name, err).
    """
    q = sym
    ok, o, _ = ssh_ok("if [ -x /usr/bin/grep ] && /usr/bin/grep --version 2>/dev/null | grep -q GNU; "
                      "then /usr/bin/grep -a -b -o -F -m1 '%s' %s 2>/dev/null | head -1; fi"
                      % (q, path), timeout=120)
    line = (o or "").strip()
    if line and ":" in line:
        try:
            hit = int(line.split(":", 1)[0])
            if dynstr["off"] <= hit < dynstr["off"] + dynstr["size"]:
                return hit - dynstr["off"], None
        except ValueError:
            pass
    # busybox strings: scan .dynstr (name length = len(sym)+1, so longer same-name strings elsewhere are skipped)
    n = max(len(q), 8)
    cmd = ("tail -c +%d %s 2>/dev/null | head -c %d | LC_ALL=C strings -t d -n %d "
           "| awk -v s='%s' '$2==s{print $1; exit}'"
           % (dynstr["off"] + 1, path, dynstr["size"], n, q))
    ok, o, _ = ssh_ok(cmd, timeout=180)
    s = (o or "").strip()
    if s.isdigit() and int(s) < dynstr["size"]:
        return int(s), None
    # Last resort: od the whole section as hex -> find the symbol name's ASCII hex
    hexpat = q.encode().hex()
    cmd = ("tail -c +%d %s 2>/dev/null | head -c %d | od -An -v -tx1 | tr -d ' \\n' "
           "| awk -v p=%s '{i=index($0,p); if(i>0){print int((i-1)/2); exit}}'"
           % (dynstr["off"] + 1, path, dynstr["size"], hexpat))
    ok, o, _ = ssh_ok(cmd, timeout=180)
    s = (o or "").strip()
    if s.isdigit() and int(s) < dynstr["size"]:
        return int(s), None
    return None, "Cannot find symbol name %s in %s's .dynstr" % (path, sym)


_DYN_CACHE = {}


def _dynsym_blob(path, lay):
    """Pull .dynsym back locally in one go (base64), cached in-process.

    Previously every symbol lookup ran `od .dynsym | tr | fold | awk` once on the head unit --
    10 symbols in one library meant 10 passes of a multi-MB text pipeline, tens of seconds on MCU2.
    Now .dynsym is fetched once (~3MB) and every symbol index lookup after that is local.
    Return (bytes, err).
    """
    dynsym = lay["secs"].get(".dynsym")
    if not dynsym:
        return None, "%s has no .dynsym (stripped?)" % path
    key = (path, dynsym["off"], dynsym["size"])
    hit = _DYN_CACHE.get(key)
    if hit is not None:
        return hit, None
    cmd = ("tail -c +%d %s 2>/dev/null | head -c %d | base64 | tr -d '\\n'"
           % (dynsym["off"] + 1, path, dynsym["size"]))
    ok, o, _ = ssh_ok(cmd, timeout=300)
    if not ok:
        return None, "%s failed to read .dynsym" % path
    try:
        ds = base64.b64decode((o or "").strip() or b"")
    except Exception:
        return None, "%s's .dynsym base64 decode failed" % path
    if len(ds) < 24:
        return None, "%s's .dynsym is empty" % path
    _DYN_CACHE[key] = ds
    return ds, None


def _sym_index(ds, st_name):
    """Find the st_name index in .dynsym (compare the first 4 bytes of each 24-byte record). None if not found."""
    pat = struct.pack("<I", st_name)
    i = ds.find(pat, 0)
    while i >= 0:
        if i % 24 == 0:
            return i // 24
        i = ds.find(pat, i + 1)
    return None


def _sym_off(path, lay, sym, n=32):
    """Symbol name -> entry address as file offset + first n entry bytes (default 32 bytes).

    Previously it always read only 6 bytes, so a 12-byte old (e.g. theater[0]) could never be relocated;
    now it reads enough on demand and the caller truncates to its patch's old length.
    Return (dict, err). dict = {'off', 'old', 'size', 'vaddr', 'sym'}; old is the hex string actually read
    (may be shorter than n; caller must validate length itself).
    """
    dynstr = lay["secs"].get(".dynstr")
    dynsym = lay["secs"].get(".dynsym")
    if not dynstr or not dynsym:
        return None, "%s has no .dynstr / .dynsym (stripped?)" % path
    st_name, err = _sym_stname(path, dynstr, sym)
    if st_name is None:
        return None, err
    ds, derr = _dynsym_blob(path, lay)
    if ds is not None:
        i = _sym_index(ds, st_name)
        if i is None:
            return None, "%s has no matching symbol record in %s's .dynsym" % (sym, path)
        rec = ds[i * 24:(i + 1) * 24]
    else:
        # .dynsym cannot be pulled back (timeout/memory) -> fall back to the old on-head-unit grep path
        pat = struct.pack("<I", st_name).hex()
        cmd = ("tail -c +%d %s 2>/dev/null | head -c %d | od -An -v -tx1 "
               "| tr -d ' \\n' | fold -w 48 "
               "| awk -v p=%s 'index($0,p)==1{print NR-1; exit}'"
               % (dynsym["off"] + 1, path, dynsym["size"], pat))
        ok, o, _ = ssh_ok(cmd, timeout=180)
        idx_s = (o or "").strip()
        if not idx_s.isdigit():
            return None, "%s has no matching symbol record in %s's .dynsym" % (sym, path)
        rec = _rd(path, dynsym["off"] + int(idx_s) * 24, 24)
    if not rec or len(rec) < 24:
        return None, "Failed to read .dynsym record (%s)" % sym
    st_shndx = struct.unpack_from("<H", rec, 6)[0]
    st_value, st_size = struct.unpack_from("<QQ", rec, 8)
    if st_shndx == 0 or not st_value:
        return None, "%s is an undefined symbol (not defined in this file)" % sym
    off = _v2f(lay, st_value)
    if off is None:
        return None, "%s's address 0x%X is not in any PT_LOAD segment" % (sym, st_value)
    try:
        n = int(n)
    except Exception:
        n = 32
    n = max(1, n)
    old = _rd(path, off, n)
    if old is None or len(old) < 1:
        return None, "Failed to read %s entry bytes" % sym
    return {"off": off, "old": old.hex(), "size": st_size, "vaddr": st_value,
            "sym": sym}, None


def _gui_locate(syms=None, path=None):
    """Locate function entries by dynamic symbol name (file offsets).

    By default locates has / enabled / webs in the GUI (WebcamSwitch::updateSwitch);
    syms is [(key, mangled)]; path can point at another binary (QtCarServer etc.).
    """
    path = path or GUI_LIB
    lay = _elf_layout(path)
    if lay is None:
        return {"ok": False, "msg": "Failed to read %s's ELF header/section table (file missing or bad format)" % path}
    syms = syms or [("has", SYM_GUI_HAS), ("en", SYM_GUI_EN), ("webs", SYM_GUI_WS)]
    out = {}
    for key, sym in syms:
        r, err = _sym_off(path, lay, sym)
        if r is None:
            return {"ok": False, "msg": err}
        if len(r.get("old") or "") < 12:
            return {"ok": False,
                    "msg": "%s entry bytes read under 6 bytes (got %d hex digits)"
                           % (sym, len(r.get("old") or ""))}
        r = dict(r)
        r["old"] = (r.get("old") or "")[:12]   # keep the old contract: 6 entry bytes
        out[key] = r
    return dict(ok=True, **out)


def _locate_qcs_patches():
    """Locate QtCarServer's three entries (has/enabled/webcamFeature) by symbol name,
    and uniformly write the entries as ENTRY_TRUE5 (mov al,1;ret). Replaces the old hard-coded DEFAULT_PATCHES offsets
    -- hard offsets patch the wrong function after a firmware change, and the old 'read-back verification' only checked the write, never noticing.
    Return (patches, err). Each patches item is {id,what,offset,old,new,sym}.
    """
    lay = _elf_layout(BINPATH)
    if lay is None:
        return None, "Failed to read QtCarServer's ELF header/section table (file missing or bad format)"
    out = []
    for i, (what, sym) in enumerate(QCS_SYMS, start=1):
        r, err = _sym_off(BINPATH, lay, sym)
        if r is None:
            return None, "%s: %s" % (what, err)
        if len(r.get("old") or "") < 12:
            return None, ("%s: %s entry bytes read under 6 bytes (got %d hex digits)"
                          % (what, sym, len(r.get("old") or "")))
        out.append({"id": i, "what": what, "offset": r["off"],
                    "old": (r["old"] or "")[:12], "new": ENTRY_TRUE5, "sym": sym})
    return out, None


def _patch_sym_entries(path, targets, skip_names=frozenset(), false_names=frozenset()):
    """On path (an already-prepared copy), patch each function entry by symbol name to always-true (or always-false for false_names).

    - skip_names: skip these functions (the two GUI sites overlapping the Zone A GUI guard, to avoid overwriting guard bytes).
    - Idempotent: skip if the entry already holds the target 5 bytes.
    - Return (dict, err): dict = {ok, written:[{name,off,ok,bytes}], skipped:[{name,status}]}.
    """
    lay = _elf_layout(path)
    if lay is None:
        return None, "Failed to read %s's ELF tables" % path
    plan = []
    missing = []
    for name, sym in targets:
        if name in skip_names:
            plan.append((name, None, None, "skip(guard)"))
            continue
        r, err = _sym_off(path, lay, sym)
        if r is None:
            plan.append((name, None, None, "miss: " + err))
            missing.append({"name": name, "sym": sym, "error": err})
            continue
        if len(r.get("old") or "") < 10:
            err = "%s entry bytes read under 5 bytes (got %d hex digits)" % (sym, len(r.get("old") or ""))
            plan.append((name, None, None, "miss: " + err))
            missing.append({"name": name, "sym": sym, "error": err})
            continue
        tgt = ENTRY_FALSE5 if name in false_names else ENTRY_TRUE5
        cur5 = (r["old"] or "")[:10]
        if cur5 == tgt:
            plan.append((name, r["off"], tgt, "already"))
        else:
            plan.append((name, r["off"], tgt, "write"))

    skipped = [{"name": n, "status": st} for (n, off, tgt, st) in plan if st == "skip(guard)" or st.startswith("miss")]
    if missing:
        # Symbols missing: write nothing in the whole file, so no half-finished copy gets mounted on the head unit
        return {"ok": False, "written": [], "skipped": skipped, "missing": missing,
                "aborted": "Symbols missing; no patches written"}, None

    cmds = [hexdd_at(path, off, tgt) for (n, off, tgt, st) in plan if st == "write"]
    if cmds:
        ok, o, e = ssh_ok(" && ".join(cmds), timeout=120)
        if not ok:
            return None, "Failed to write patches: %s" % (e or o)

    todo = [(n, off, tgt) for (n, off, tgt, st) in plan if st in ("write", "already")]
    parts = []
    for i, (n, off, tgt) in enumerate(todo):
        parts.append("echo P%d $(od -An -v -tx1 -j %d -N %d %s 2>/dev/null | tr -d ' \\n')"
                     % (i, off, len(tgt) // 2, path))
    got = {}
    if parts:
        ok, o, _ = ssh_ok("; ".join(parts), timeout=60)
        for line in (o or "").splitlines():
            p = line.split()
            if len(p) == 2 and p[0].startswith("P") and p[0][1:].isdigit():
                got[int(p[0][1:])] = p[1].lower()
    written = [{"name": n, "off": off, "ok": got.get(i) == tgt, "bytes": got.get(i)}
               for i, (n, off, tgt) in enumerate(todo)]
    # Missing symbols must not be silently skipped into a false success: record them in missing and set ok=False (caller fails explicitly on that)
    return {"ok": all(x["ok"] for x in written) and not missing,
            "written": written, "skipped": skipped, "missing": missing}, None


def _gui_meta():
    """Read /home/tesla/car-menu/gui_guard.json (the two patches' offsets + original/new bytes)."""
    ok, o, _ = ssh_ok("cat %s 2>/dev/null" % GUI_GUARD, timeout=30)
    s = (o or "").strip()
    if not ok or not s:
        return None
    try:
        m = json.loads(s)
    except Exception:
        return None
    if not isinstance(m, dict) or "has_off" not in m or "en_off" not in m:
        return None
    return m


def _gui_cn_jcc(off, fsize):
    """Find the conditional jump right after `cmp ..., 0x434e` (CN) in the function body -> make it unconditional.

    Same approach as upstream r211, just without depending on capstone:
    match byte templates directly (81 /7 imm32 = cmp r/m32, imm32; 3d imm32 = cmp eax, imm32).
    """
    n = min((fsize or 0x100) + 32, 512)
    b = _rd(GUI_LIB, off, n)
    if not b:
        return None
    for i in range(len(b) - 8):
        if b[i] == 0x81 and (b[i + 1] & 0x38) == 0x38 and b[i + 2:i + 6] == b"\x4e\x43\x00\x00":
            j = i + 6
        elif b[i] == 0x3D and b[i + 1:i + 5] == b"\x4e\x43\x00\x00":
            j = i + 5
        else:
            continue
        if j + 1 < len(b) and 0x70 <= b[j] <= 0x7F:
            return {"off": off + j, "old": b[j:j + 2].hex(),
                    "new": "eb" + b[j + 1:j + 2].hex()}
        if j + 5 < len(b) and b[j] == 0x0F and 0x80 <= b[j + 1] <= 0x8F:
            return {"off": off + j, "old": b[j:j + 6].hex(),
                    "new": "e9" + b[j + 2:j + 6].hex()}
    return None


def gui_guard_active():
    """Whether the copy still holds the Zone A GUI guard's patch bytes (car_patch keeps the copy/mount on revert based on this).

    Compatible with old gui_guard.json files that recorded only the has/en sites.
    """
    ents = _gui_entries(_gui_meta())
    if not ents:
        return False
    cur = _gui_bytes_any(ents)
    return all(cur[i] == ents[i][2] for i in range(len(ents)))


def _lib_patches_in_use(var):
    """Whether Zone B library patch groups still have patch bytes in effect for the given library (CG / CV / CU) (decides whether unmounting is allowed)."""
    try:
        import car_patch
    except Exception:
        return True
    # On cross-process calls _PROFILE may still be the default: refresh from the head unit's current library sizes first, so _probe
    # does not fetch BT as default while _eff_patches interprets as fsd-cn, misaligning reads/writes
    try:
        car_patch._refresh_profile(sorted(car_patch.FILES))
    except Exception:
        pass
    ids = [g for g in car_patch.ALL_IDS if car_patch.KINDS[g] == "lib"]
    d, _err = car_patch._probe(ids)
    if d is None:
        return True
    for gid in ids:
        # Use _eff_patches: after a build change (fsd-cn) patch offsets are post-symbol-relocation; built-in offsets must not be used
        for i, p in enumerate(car_patch._eff_patches(gid)):
            if p["var"] != var:
                continue
            cur = (d["bt"].get("%s_%d" % (gid, i)) or "").lower()
            if cur == p["new"].lower():
                return True
    return False


def _cg_patches_in_use():
    """Whether Zone B library patch groups still have CG (libQtCarGUI) patch bytes in effect (decides whether unmounting is allowed)."""
    return _lib_patches_in_use("CG")


def _cv_patches_in_use():
    """Whether Zone B library patch groups still have CV (libQtCarVAPI) patch bytes in effect (decides whether unmounting is allowed)."""
    return _lib_patches_in_use("CV")


GUI_PATCHES = 3   # has jump / enabled entry / WebcamSwitch premium jump


def _gui_three(meta):
    """Take the three sites (off, old, new) from the gui_guard.json record; None for old 2-site records / missing fields."""
    if not meta:
        return None
    try:
        offs = [int(meta["has_off"]), int(meta["en_off"]), int(meta["ws_off"])]
        news = [(meta.get("has_new") or "").lower(), (meta.get("en_new") or "").lower(),
                (meta.get("ws_new") or "").lower()]
        olds = [(meta.get("has_old") or "").lower(), (meta.get("en_old") or "").lower(),
                (meta.get("ws_old") or "").lower()]
    except Exception:
        return None
    for i in range(3):
        if not news[i] or not olds[i] or len(news[i]) != len(olds[i]):
            return None
    return offs, news, olds


def _gui_entries(meta):
    """Take the 'existing' patch items [(off, old, new)] from the record (compatible with old records holding only has/en)."""
    if not meta:
        return []
    out = []
    for k in ("has", "en", "ws"):
        try:
            off = int(meta[k + "_off"])
        except Exception:
            continue
        new = (meta.get(k + "_new") or "").lower()
        old = (meta.get(k + "_old") or "").lower()
        if new and old and len(new) == len(old):
            out.append((off, old, new))
    return out


def _gui_bytes_any(entries):
    """Read bytes at several (off, new) sites -> list of same-length hex strings."""
    parts = []
    for i, (off, _old, new) in enumerate(entries):
        parts.append("echo G%d $(od -An -v -tx1 -j %d -N %d %s 2>/dev/null | tr -d ' \\n')"
                     % (i, off, len(new) // 2, GUI_COPY))
    ok, o, _ = ssh_ok("; ".join(parts), timeout=40)
    got = [None] * len(entries)
    if not ok:
        return got
    for line in (o or "").splitlines():
        p = line.split()
        if len(p) == 2 and p[0].startswith("G") and p[0][1:].isdigit():
            i = int(p[0][1:])
            if i < len(got):
                got[i] = p[1].lower()
    return got


def _gui_bytes3(offs, news):
    """Read three sites' bytes in one ssh -> [hex, hex, hex]; list of None if unreadable."""
    parts = []
    for i in range(3):
        parts.append("echo G%d $(od -An -v -tx1 -j %d -N %d %s 2>/dev/null | tr -d ' \\n')"
                     % (i, offs[i], len(news[i]) // 2, GUI_COPY))
    ok, o, _ = ssh_ok("; ".join(parts), timeout=40)
    if not ok:
        return [None, None, None]
    got = [None, None, None]
    for line in (o or "").splitlines():
        p = line.split()
        if len(p) == 2 and p[0] in ("G0", "G1", "G2"):
            got[int(p[0][1])] = p[1].lower()
    return got


def _gui_ws_jcc(off, fsize):
    """The je in WebcamSwitch::updateSwitch for 'no premium, disable the switch'.

    Same as upstream r211: wipe it to nop (74 xx -> 90 90).
    No disassembly; byte templates:
      Preferred: call ...; test al,al; je xx  (the call is hasPremiumConnectivity)
      Fallback: test r,r; je (backward jump, span >= 0x10)
    """
    n = min((fsize or 0x100) + 16, 256)
    b = _rd(GUI_LIB, off, n)
    if not b:
        return None
    # Preferred: e8 rel32 84 c0 74 xx
    for i in range(5, len(b) - 4):
        if b[i] == 0x84 and b[i + 1] == 0xC0 and b[i + 2] == 0x74 and b[i - 5] == 0xE8:
            return {"off": off + i + 2, "old": b[i + 2:i + 4].hex(), "new": "9090"}
    # Fallback: test reg,reg + backward je
    for i in range(len(b) - 4):
        if b[i] in (0x84, 0x85) and b[i + 1] >= 0xC0 and b[i + 2] == 0x74:
            rel = b[i + 3] if b[i + 3] < 0x80 else b[i + 3] - 0x100
            if rel <= -0x10:
                return {"off": off + i + 2, "old": b[i + 2:i + 4].hex(), "new": "9090"}
    return None


def apply_gui(do_restart=True):
    """GUI guard (3 sites): hasMobile's CN jump made unconditional + enabled entry always true +
    WebcamSwitch skips premium (live-view switch not disabled). Mount and restart qtcar."""
    steps, checks = [], []
    meta = _gui_meta() or {}
    toffs = tnew = told = None

    # 0a) Clear old /var/car-menu + verify the shared copy matches the current /usr firmware (stale OTA copies must not be reused)
    lg, sc = ensure_persist_copies()
    if lg.get("mounts") or lg.get("removed") or not lg.get("ok"):
        steps.append({"step": "Clean up old path /var/car-menu", "ok": bool(lg.get("ok")),
                      "detail": lg.get("detail") or ""})
        if not lg.get("ok"):
            return steps, checks, False
    if sc.get("stale"):
        steps.append({"step": "Clean up stale libQtCarGUI copy (firmware changed; rebuild from current factory library)",
                      "ok": bool(sc.get("ok")), "detail": sc.get("detail") or ""})
        if not sc.get("ok"):
            return steps, checks, False
        meta = {}   # old firmware's gui_guard.json was cleared along with the stale copy

    # 0) Read the shared copy (/home/tesla/car-menu/libGUI.patch, shared with Zone B library patch groups)
    ok, o, e = ssh_ok(
        "mkdir -p /home/tesla/car-menu; if [ ! -f %s ]; then cp -f %s %s && chmod 644 %s; fi; echo ok"
        % (GUI_COPY, GUI_LIB, GUI_COPY, GUI_COPY), timeout=180)
    steps.append({"step": "Prepare libQtCarGUI copy", "ok": ok, "detail": (o or e).strip()[:200]})
    if not ok:
        return steps, checks, False
    record_copy_meta(sc)

    # Check the last record first (on repeat apply, GUI_LIB is already the mounted copy and relocation would read eb and misjudge)
    prev = _gui_three(meta)
    if prev:
        moff, mnew, mold = prev
        cur = _gui_bytes3(moff, mnew)
        if all(cur[i] in (mold[i], mnew[i]) for i in range(3)):
            toffs, tnew, told = moff, mnew, mold
            steps.append({"step": "Locate libQtCarGUI's three entries (using last record)", "ok": True,
                          "detail": "has@0x%X / enabled@0x%X / webs@0x%X"
                                    % (toffs[0], toffs[1], toffs[2])})

    if toffs is None and meta.get("has_off") and meta.get("en_off") and meta.get("ws_off") is None:
        # Old version recorded only 2 sites (has/en): reuse the old record, only locate WebcamSwitch additionally
        loc = _gui_locate([("webs", SYM_GUI_WS)])
        steps.append({"step": "Locate WebcamSwitch entry (by symbol name)", "ok": bool(loc.get("ok")),
                      "detail": ("webs@0x%X" % loc["webs"]["off"]) if loc.get("ok")
                                else loc.get("msg", "")})
        if not loc.get("ok"):
            return steps, checks, False
        wj = _gui_ws_jcc(loc["webs"]["off"], loc["webs"]["size"])
        if wj is None:
            steps.append({"step": "Locate WebcamSwitch's premium jump", "ok": False,
                          "detail": "call+test+je template not found in function body (firmware restructured?)"})
            return steps, checks, False
        toffs = [int(meta["has_off"]), int(meta["en_off"]), wj["off"]]
        tnew = [(meta.get("has_new") or "").lower(), (meta.get("en_new") or "").lower(), wj["new"]]
        told = [(meta.get("has_old") or "").lower(), (meta.get("en_old") or "").lower(), wj["old"]]
        steps.append({"step": "Reuse last record's has/en sites", "ok": True,
                      "detail": "has@0x%X / enabled@0x%X" % (toffs[0], toffs[1])})

    if toffs is None:
        # First time (or record mismatch): locate by dynamic symbol name
        loc = _gui_locate()
        steps.append({"step": "Locate libQtCarGUI's three entries (by symbol name)",
                      "ok": bool(loc.get("ok")),
                      "detail": ("has@0x%X / enabled@0x%X / webs@0x%X"
                                 % (loc["has"]["off"], loc["en"]["off"], loc["webs"]["off"]))
                                if loc.get("ok") else loc.get("msg", "")})
        if not loc.get("ok"):
            return steps, checks, False
        # hasMobileDashcamViewer: jcc after the CN comparison in the function body -> jmp (keeps the non-CN branch);
        # only fall back to entry always-true if no CN comparison is found (firmware restructured).
        hj = _gui_cn_jcc(loc["has"]["off"], loc["has"]["size"])
        if hj is None:
            hj = {"off": loc["has"]["off"], "old": loc["has"]["old"], "new": GUI_ENTRY_NEW}
        ep = {"off": loc["en"]["off"], "old": loc["en"]["old"], "new": GUI_ENTRY_NEW}
        wj = _gui_ws_jcc(loc["webs"]["off"], loc["webs"]["size"])
        if wj is None:
            steps.append({"step": "Locate WebcamSwitch's premium jump", "ok": False,
                          "detail": "call+test+je template not found in function body (firmware restructured?)"})
            return steps, checks, False
        toffs = [hj["off"], ep["off"], wj["off"]]
        tnew = [hj["new"], ep["new"], wj["new"]]
        told = [hj["old"], ep["old"], wj["old"]]

    # 1) Check copy bytes: only 'stock' or 'already patched' allowed
    cur = _gui_bytes3(toffs, tnew)
    bad = []
    names = ("has jump", "enabled entry", "webs jump")
    for i in range(3):
        if cur[i] != told[i] and cur[i] != tnew[i]:
            bad.append("%s @0x%X got %s (expected %s or %s)"
                       % (names[i], toffs[i], cur[i], told[i], tnew[i]))
    if not bad:
        n_new = sum(1 for i in range(3) if cur[i] == tnew[i])
        n_old = sum(1 for i in range(3) if cur[i] == told[i])
        det = "already patched" if n_new == 3 else ("stock" if n_old == 3 else "stock/already-patched mix")
    else:
        det = "; ".join(bad)
    steps.append({"step": "Check copy bytes", "ok": not bad, "detail": det})
    if bad:
        return steps, checks, False

    # 3) Patch + read back
    cmds = [hexdd_at(GUI_COPY, toffs[i], tnew[i]) for i in range(3)]
    ok, o, e = ssh_ok(" && ".join(cmds), timeout=60)
    steps.append({"step": "Write GUI patches (3 sites)", "ok": ok, "detail": (o or e).strip()[-200:]})
    if not ok:
        return steps, checks, False
    got = _gui_bytes3(toffs, tnew)
    checks = [
        {"id": 4, "expect": tnew[0], "got": got[0] or "", "ok": got[0] == tnew[0]},
        {"id": 5, "expect": tnew[1], "got": got[1] or "", "ok": got[1] == tnew[1]},
        {"id": 6, "expect": tnew[2], "got": got[2] or "", "ok": got[2] == tnew[2]},
    ]
    okc = all(x["ok"] for x in checks)
    steps.append({"step": "Read-back verify GUI patch bytes", "ok": okc,
                  "detail": "has %s / enabled %s / webs %s"
                            % tuple("ok" if c["ok"] else "BAD" for c in checks)})
    if not okc:
        return steps, checks, False

    # 4) bind-mount (same-source inode: no second layer; other source mounted: unmount first, then mount; rollback in mount_copy_cmd)
    ok, o, e = ssh_ok(mount_copy_cmd(GUI_LIB, GUI_COPY), timeout=90)
    steps.append({"step": "bind-mount libQtCarGUI", "ok": ok and "mounted" in (o or ""),
                  "detail": (o or e).strip()})
    if not (ok and "mounted" in (o or "")):
        return steps, checks, False

    # 5) Restart qtcar (GUI); processes that mapped the old library need a restart to take effect
    if do_restart:
        ok, o, e = ssh_ok(("sv restart %s 2>/dev/null || sv start %s 2>/dev/null; " % (GUI_SVC, GUI_SVC)) +
                          _service_health_command(GUI_SVC), timeout=90)
        healthy = ok and _service_is_running(o)
        steps.append({"step": "Restart qtcar (GUI)", "ok": healthy,
                      "detail": (o or e).strip() or "service did not report run state"})
        if not healthy:
            return steps, checks, False

    # 6) Record offsets + original/new bytes (for revert)
    m = json.dumps({"has_off": toffs[0], "has_old": told[0], "has_new": tnew[0],
                    "en_off": toffs[1], "en_old": told[1], "en_new": tnew[1],
                    "ws_off": toffs[2], "ws_old": told[2], "ws_new": tnew[2]},
                   separators=(",", ":"))
    ok, o, e = ssh_ok("printf '%%s' '%s' > %s; echo ok" % (m, GUI_GUARD), timeout=30)
    steps.append({"step": "Record GUI guard offsets", "ok": ok, "detail": (o or e).strip()})
    return steps, checks, ok


def _umount_all(target, tries=8):
    """Unmount the bind-mounts on target layer by layer, cleanly.

    Root cause of umount EBUSY on the real car: the library/binary is still mapped by a process (service not stopped).
    So the caller stops the service first, then unmounts layer by layer here; each failed round falls back to umount -l + sleep 1 and retries.
    Return (ok, detail).
    """
    cmd = ("i=0; while [ $i -lt %d ]; do "
           "n=$(awk -v t=%s '$2==t' /proc/mounts | wc -l | tr -d ' '); "
           "[ \"$n\" = 0 ] && break; "
           "umount %s 2>/dev/null || { umount -l %s 2>/dev/null; sleep 1; }; "
           "i=$((i+1)); done; "
           "n=$(awk -v t=%s '$2==t' /proc/mounts | wc -l | tr -d ' '); echo \"left=$n\""
           % (tries, target, target, target, target))
    ok, o, e = ssh_ok(cmd, timeout=120)
    left = ""
    for line in (o or "").splitlines():
        line = line.strip()
        if line.startswith("left="):
            left = line[5:].strip()
    return (left == "0"), ((o or e).strip()[-200:] or "left=?")


def revert_gui(stop_svc=True):
    """Restore the GUI's three patch-byte sites; if nobody uses the copy, stop qtcar -> unmount -> delete copy -> start qtcar.
    With no gui_guard.json (e.g. only 'full capability unlock' was enabled, Zone A guard never ran) but the GUI copy
    still mounted, still do the unmount cleanup, or /home/tesla/car-menu/libGUI.patch lingers."""
    steps = []
    m = _gui_meta()
    ents = _gui_entries(m)
    if not ents:
        if _is_mounted(GUI_LIB) and not _cg_patches_in_use():
            steps.append({"step": "Restore GUI-side patches", "ok": True,
                          "detail": "No GUI guard record, but libQtCarGUI is mounted and Zone B is not using it; running unmount cleanup"})
            if stop_svc:
                ssh_ok("sv stop %s 2>/dev/null; sleep 2; echo stopped" % GUI_SVC, timeout=30)
            uok, udet = _umount_all(GUI_LIB)
            ok, o, e = ssh_ok("rm -f %s %s; echo cleaned" % (GUI_COPY, GUI_GUARD), timeout=60)
            steps.append({"step": "Unmount and clean up libQtCarGUI copy", "ok": uok and ok,
                          "detail": "%s; %s" % (udet, (o or e).strip()[:120])})
            ok, o, e = ssh_ok("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; sleep 6; "
                              "sv status %s 2>/dev/null | head -1"
                              % (GUI_SVC, GUI_SVC, GUI_SVC), timeout=90)
            steps.append({"step": "Restart qtcar (GUI)", "ok": ok, "detail": (o or e).strip()})
        return steps
        steps.append({"step": "Restore GUI-side patches", "ok": True, "detail": "No GUI guard record; skipping"})
        return steps
    cur = _gui_bytes_any(ents)
    cmds = []
    for i, (off, old, new) in enumerate(ents):
        if cur[i] == new and old:
            cmds.append(hexdd_at(GUI_COPY, off, old))
    if cmds:
        ok, o, e = ssh_ok(" && ".join(cmds), timeout=60)
        steps.append({"step": "Restore GUI original bytes (%d site(s))" % len(cmds), "ok": ok,
                      "detail": (o or e).strip()[-200:]})
    else:
        steps.append({"step": "Restore GUI original bytes", "ok": True, "detail": "no guard bytes remain"})

    if _cg_patches_in_use():
        steps.append({"step": "Keep libQtCarGUI copy", "ok": True,
                      "detail": "Zone B library patch groups still use this copy/mount"})
    else:
        if stop_svc:
            ssh_ok("sv stop %s 2>/dev/null; sleep 2; echo stopped" % GUI_SVC, timeout=30)
        uok, udet = _umount_all(GUI_LIB)
        ok, o, e = ssh_ok("rm -f %s %s; echo cleaned" % (GUI_COPY, GUI_GUARD), timeout=60)
        steps.append({"step": "Unmount and clean up libQtCarGUI copy", "ok": uok and ok,
                      "detail": "%s; %s" % (udet, (o or e).strip()[:120])})

    ok, o, e = ssh_ok("sv restart %s 2>/dev/null || sv start %s 2>/dev/null; sleep 6; "
                      "sv status %s 2>/dev/null | head -1"
                      % (GUI_SVC, GUI_SVC, GUI_SVC), timeout=90)
    steps.append({"step": "Restart qtcar (GUI)", "ok": ok, "detail": (o or e).strip()})
    return steps


# ---------------------------------------------------------------- Live view (Live Camera)

# See 981773252/tesla-cn-live-camera-mod: live view needs two more steps (head-unit side)
#   1) hermes-livestream's run has an `if is-factory-gated ... fi` gate -- cars with unburned eom fuse
#      are blocked (service exits outright) and nobody takes the cloud streaming command. Remove that block -> bind-mount over run -> sv up.
#   2) DataValue GUI_mobileCameraAccessEnabled must be true (the WebcamSwitch switch).
# Plus QtCarServer's hasWebcamFeature always true (reports webcam_supported / webcam_available).
_AWK_STRIP_FACTORY = (
    r"'BEGIN{st=0} "
    r"/^if \/usr\/bin\/is-factory-gated/ {st=1; next} "
    r"st==1 && /^fi$/ {st=2; next} "
    r"st==1 {next} "
    r"st==2 && /^[[:space:]]*$/ {st=0; next} "
    r"st==2 {st=0} "
    r"{print}'"
)


def _live_keepalive_setup_cmd():
    """Create/restart the CAM_DV keepalive loop; safe before services restarted."""
    return ("if [ ! -f %s ]; then printf '#!/bin/sh\\nwhile true; do /usr/local/bin/sdv %s true >/dev/null 2>&1; sleep 5; done\\n' > %s; chmod 755 %s; fi; "
            "old=$(cat %s 2>/dev/null); [ -n \"$old\" ] && kill \"$old\" 2>/dev/null; "
            "nohup sh %s >/dev/null 2>&1 & echo $! > %s; echo live_keepalive_ready"
            % (LIVE_KA, CAM_DV, LIVE_KA, LIVE_KA, LIVE_PID, LIVE_KA, LIVE_PID))


def apply_live(do_restart=True, defer_restart=False):
    """Live view: remove hermes-livestream's factory gate + bind-mount + sv up + turn on the camera DataValue.

    defer_restart=True (restore.py unified-restart flow): do not restart services, and do not write DataValues that need services online;
    defer all of it to _restore_post_restart after the unified restart.
    """
    deferred = bool(defer_restart and not do_restart)
    steps = []

    # 0) First unmount old mounts on run: v1.1.10 and earlier noelon would bind-mount the sleep stub to
    #    /etc/sv/hermes-livestream/run, since v1.1.11 NOELON_SVCS no longer includes it → revert_noelon
    #    cannot unmount that old stub layer (stacked left=2). When stacked with the old stub, step 1 would back up the stub as the "original run",
    #    and the stub does not contain RunSandbox → verification always fails. Therefore, unmount layer by layer until clean before backing up.
    if _is_mounted(HERMES_RUN):
        uok, udet = _umount_all(HERMES_RUN)
        steps.append({"step": "Clean up old hermes-livestream run mounts (old noelon stub/stacked layers)",
                      "ok": uok, "detail": udet})
        if not uok:
            return steps, False

    # 1) Back up the original run (at this point the original /etc/sv/hermes-livestream/run is visible), generate a copy with the factory gating removed
    #    Include awk exit code in the determination: when awk fails to write, it no longer muddles through relying on orig=yes (previously it would leave a non-existent copy,
    #    and the next grep would fail to get a number, reporting "gating residue -1 lines").
    cmd = ("cp -f %s %s && "
           "awk %s %s > %s 2>/dev/null; r=$?; chmod 755 %s; "           "n=$(awk '$2==\"%s\"' /proc/mounts | wc -l); "
           "echo \"orig=$([ -f %s ] && echo yes || echo no) awk=$r left=$n\""
           % (HERMES_RUN, HL_ORIG, _AWK_STRIP_FACTORY, HL_ORIG,
              HL_PATCHED, HL_PATCHED, HERMES_RUN, HL_ORIG))
    ok, o, e = ssh_ok(cmd, timeout=60)
    detail = (o or e).strip()[-200:]
    good = ok and "orig=yes" in detail and "awk=0" in detail
    steps.append({"step": "Generate hermes-livestream run patch copy", "ok": good, "detail": detail})
    if not good:
        return steps, False

    # 2) Confirm that the copy indeed has no gating (after removal, there should be no more is-factory-gated lines)
    ok, o, e = ssh_ok("if [ -f %s ]; then LC_ALL=C grep -c 'is-factory-gated' %s 2>/dev/null; "
                      "grep -c 'RunSandbox' %s 2>/dev/null; else echo MISSING; fi"
                      % (HL_PATCHED, HL_PATCHED, HL_PATCHED), timeout=30)
    if "MISSING" in (o or ""):
        steps.append({"step": "Verify hermes-livestream copy", "ok": False,
                      "detail": "Copy %s does not exist (awk did not write it out in the previous step)" % HL_PATCHED})
        return steps, False
    nums = [x for x in (o or "").split() if x.isdigit()]
    gate_left = int(nums[0]) if len(nums) > 0 else -1
    has_run = int(nums[1]) if len(nums) > 1 else 0
    okp = gate_left == 0 and has_run >= 1
    steps.append({"step": "Check hermes-livestream copy", "ok": okp,
                  "detail": "gate leftover %s line(s) / RunSandbox %s line(s)" % (gate_left, has_run)})
    if not okp:
        return steps, False

    # 3) bind-mount (skip only if source inode matches; if mounted from another source, unmount layer by layer before mounting, no stacking)
    ok, o, e = ssh_ok(mount_copy_cmd(HERMES_RUN, HL_PATCHED), timeout=60)
    steps.append({"step": "bind-mount hermes-livestream run", "ok": ok and "mounted" in (o or ""),
                  "detail": (o or e).strip()[-200:]})
    if not (ok and "mounted" in (o or "")):
        return steps, False

    # 4) Bring the service up
    if do_restart:
        ok, o, e = ssh_ok(("sv up %s 2>/dev/null; sv restart %s 2>/dev/null; " % (HERMES_SVC, HERMES_SVC)) +
                          _service_health_command(HERMES_SVC, initial_wait=3), timeout=60)
        healthy = ok and _service_is_running(o)
        steps.append({"step": "Start hermes-livestream", "ok": healthy,
                      "detail": (o or e).strip() or "service did not report run state"})
        if not healthy:
            return steps, False

    # 5) Turn on the camera DataValue (Debug service may have just started; with retries)
    # With defer_restart (restore unified restart) services have not restarted yet; write this value after the unified restart.
    if deferred:
        ok, o, e = ssh_ok(_live_keepalive_setup_cmd(), timeout=30)
        steps.append({"step": "Deploy %s persistent keep-alive script" % CAM_DV,
                      "ok": ok and "live_keepalive_ready" in (o or ""),
                      "detail": (o or e).strip()[-120:]})
        steps.append({"step": "Turn on %s (deferred until after unified restart)" % CAM_DV, "ok": True,
                      "detail": "deferred"})
        return steps, True
    cmd = (("i=0; ok=0; while [ $i -lt 10 ]; do "
            "/usr/local/bin/sdv %s true >/dev/null 2>&1; sleep 1; "
            "v=$(/usr/local/bin/ldvs 2>/dev/null | awk -F, -v k=%s '$1==k{print $2; exit}'); "
            "case \"$v\" in *true*) ok=1; break;; esac; i=$((i+1)); done; "
            "echo \"cam=$ok\"; " % (CAM_DV, CAM_DV)) + _live_keepalive_setup_cmd())
    ok, o, e = ssh_ok(cmd, timeout=60)
    steps.append({"step": "Turn on %s" % CAM_DV, "ok": "cam=1" in (o or ""),
                  "detail": (o or e).strip()[-120:]})
    if "cam=1" in (o or ""):
        note_state("live", True)
    return steps, "cam=1" in (o or "")


def revert_live():
    """Revert live view: stop hermes-livestream -> unmount run -> delete temp copy -> turn off camera switch."""
    steps = []
    ok, o, e = ssh_ok("sv down %s 2>/dev/null; sleep 1; echo done" % HERMES_SVC, timeout=30)
    steps.append({"step": "Stop hermes-livestream", "ok": ok, "detail": (o or e).strip()})
    if _is_mounted(HERMES_RUN):
        uok, udet = _umount_all(HERMES_RUN)
        steps.append({"step": "Unmount hermes-livestream run", "ok": uok, "detail": udet})
    ok, o, e = ssh_ok("rm -f %s %s; echo cleaned" % (HL_PATCHED, HL_ORIG), timeout=30)
    steps.append({"step": "Clean up hermes-livestream copy", "ok": ok, "detail": (o or e).strip()})
    ok, o, e = ssh_ok("p=$(cat %s 2>/dev/null); [ -n \"$p\" ] && kill \"$p\" 2>/dev/null; rm -f %s; /usr/local/bin/sdv %s false; echo done" % (LIVE_PID, LIVE_PID, CAM_DV), timeout=30)
    steps.append({"step": "Turn off %s" % CAM_DV, "ok": ok, "detail": (o or e).strip()})
    note_state("live", False)
    return steps


# ---------------------------------------------------------------- Full camera capability unlock

def apply_webcam_full(do_restart=True, defer_restart=False):
    """Full camera capability unlock (see ZZctines/tesla-infoz-webcam-unlock).

    For the three libraries QtCarServer / libQtCarGUI / libQtCarVAPI, patch the 10 VehicleUtils capability
    function entries by symbol name to always-true (b001c39090); webcamInteriorOnlyMode, if it has a symbol, to always-false (b000c39090, cancelling
    'interior only'); create the dashcam/photobooth flag files; bind-mount and restart the three services.
    All idempotent; missing symbols auto-skip; the two GUI sites overlapping the Zone A guard are untouched.

    defer_restart=True (restore.py unified-restart flow): do not restart services, and do not write DataValues that need services online;
    defer to _restore_post_restart after the unified restart.
    """
    deferred = bool(defer_restart and not do_restart)
    touched = set()

    def _done(res):
        res.setdefault("services", sorted(touched))
        return res

    if not tunnel_up():
        return _done({"ok": False, "msg": "SSH tunnel not connected"})
    steps = []

    ok, det, _skipped = xpin_off()
    steps.append({"step": "Turn off xpin", "ok": ok, "detail": det})
    if not ok:
        return _done({"ok": False, "msg": "Failed to turn off xpin: %s" % det, "steps": steps})

    # 0) Clear old /var/car-menu + verify GUI/VAPI persistent copies match current firmware (stale OTA copies must not be reused)
    lg, sc = ensure_persist_copies()
    if lg.get("mounts") or lg.get("removed") or not lg.get("ok"):
        steps.append({"step": "Clean up old path /var/car-menu", "ok": bool(lg.get("ok")),
                      "detail": lg.get("detail") or ""})
        if not lg.get("ok"):
            return _done({"ok": False, "msg": "Failed to clean up old path /var/car-menu: %s"
                          % (lg.get("detail") or ""), "steps": steps})
    if sc.get("stale"):
        steps.append({"step": "Clean up stale libQtCarGUI / libQtCarVAPI copies"
                              "(firmware changed; rebuild from current factory libraries)",
                      "ok": bool(sc.get("ok")), "detail": sc.get("detail") or ""})
        if not sc.get("ok"):
            return _done({"ok": False, "msg": "Failed to clean up stale copies: %s"
                          % (sc.get("detail") or ""), "steps": steps})

    files = [
        ("QtCarServer", BINPATH, PATCHED, SVC, WEBCAM_SYMS, frozenset(), frozenset()),
        ("libQtCarGUI", GUI_LIB, GUI_COPY, GUI_SVC, WEBCAM_SYMS + GUI_EXTRA_SYMS,
         frozenset({"hasMobileDashcamViewer", "mobileDashcamViewerEnabled"}), frozenset()),
        ("libQtCarVAPI", VAPI_LIB, VAPI_COPY, VAPI_SVC, WEBCAM_SYMS, frozenset(),
         frozenset({"webcamInteriorOnlyMode"})),
    ]
    overall = True
    stopped_bins = []
    for label, orig, copy, svc, syms, skip, falses in files:
        exok, exo, _ = ssh_ok("test -f %s && echo ok" % orig, timeout=20)
        if not (exok and "ok" in (exo or "")):
            steps.append({"step": "%s: original file does not exist, skipping" % label, "ok": True, "detail": orig})
            continue

        # Executable copies must keep +x (otherwise qtcar-carserver will not start after bind-mount); .so uses 644.
        # Reuse an existing shared copy (it may already carry the Zone A guard / Zone B patches; do not re-cp over it).
        mode = "755" if orig == BINPATH else "644"
        stopped_bin = False
        if orig == BINPATH:
            # The copy may be mapped by the running qtcar-carserver (when Zone A was enabled) -> stop before modifying, or dd gets ETXTBSY
            ssh_ok("sv stop %s 2>/dev/null; sleep 1; echo stopped" % svc, timeout=30)
            stopped_bin = True
            stopped_bins.append(svc)
            touched.add(svc)
        cpok, cpo, cpe = ssh_ok(
            "mkdir -p /home/tesla/car-menu; if [ ! -f %s ]; then cp -f %s %s && chmod %s %s && echo copied; "
            "else echo exists; fi" % (copy, orig, copy, mode, copy), timeout=180)
        if not (cpok and ("copied" in (cpo or "") or "exists" in (cpo or ""))):
            steps.append({"step": "%s prepare copy" % label, "ok": False,
                          "detail": (cpo or cpe or "").strip()[-200:]})
            overall = False
            if stopped_bin:
                rk, ro, re_ = ssh_ok("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; sleep 3; "
                                     "sv status %s 2>/dev/null | head -1" % (svc, svc, svc), timeout=90)
                steps.append({"step": "Start %s" % svc, "ok": rk, "detail": (ro or re_).strip()})
                if svc in stopped_bins:
                    stopped_bins.remove(svc)
            break

        pr, err = _patch_sym_entries(copy, syms, skip_names=skip, false_names=falses)
        if pr is None:
            steps.append({"step": "%s patch" % label, "ok": False, "detail": err})
            overall = False
            if stopped_bin:
                rk, ro, re_ = ssh_ok("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; sleep 3; "
                                     "sv status %s 2>/dev/null | head -1" % (svc, svc, svc), timeout=90)
                steps.append({"step": "Start %s" % svc, "ok": rk, "detail": (ro or re_).strip()})
                if svc in stopped_bins:
                    stopped_bins.remove(svc)
            break
        n_ok = sum(1 for x in pr["written"] if x["ok"])
        misslist = pr.get("missing") or []
        if not misslist:
            misslist = [{"name": s["name"]} for s in pr["skipped"] if s["status"].startswith("miss")]
        n_miss = len(misslist)
        guardnames = ",".join(s["name"] for s in pr["skipped"] if s["status"] == "skip(guard)")
        detail = "located+wrote %d site(s) OK" % n_ok
        if guardnames:
            detail += "; guard already covers, skipped: " + guardnames
        if n_miss:
            detail += "; %d symbol(s) missing: %s" % (n_miss, ", ".join(
                (x.get("name") or "?") for x in misslist))
        steps.append({"step": "%s capability-function patch" % label, "ok": pr["ok"], "detail": detail})
        overall = overall and pr["ok"]
        if not pr["ok"]:
            # Missing symbols / patch verification failed: do not mount a half-finished copy; only bring back services that were stopped
            if stopped_bin:
                rk, ro, re_ = ssh_ok("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; sleep 3; "
                                     "sv status %s 2>/dev/null | head -1" % (svc, svc, svc), timeout=90)
                steps.append({"step": "Start %s" % svc, "ok": rk, "detail": (ro or re_).strip()})
                if svc in stopped_bins:
                    stopped_bins.remove(svc)
            break

        touched.add(svc)

        # Skip only if the same copy is already mounted; if something else is mounted (e.g. old path /var/car-menu), unmount first, then switch to the new copy
        mk, mo2, me = ssh_ok(mount_copy_cmd(orig, copy), timeout=90)
        steps.append({"step": "%s bind-mount" % label, "ok": mk and "mounted" in (mo2 or ""),
                      "detail": (mo2 or me).strip()})
        overall = overall and mk and ("mounted" in (mo2 or ""))
        if do_restart:
            rk, ro, re_ = ssh_ok("sv restart %s 2>/dev/null || sv start %s 2>/dev/null; sleep 3; "
                                 "sv status %s 2>/dev/null | head -1" % (svc, svc, svc), timeout=90)
            steps.append({"step": "Restart %s" % svc, "ok": rk, "detail": (ro or re_).strip()})
            if stopped_bin and svc in stopped_bins:
                stopped_bins.remove(svc)

    # Record factory fingerprints of unmounted libraries only after copy preparation/mounting (mounted libraries were already skipped in sync_copies)
    record_copy_meta(sc)

    # do_restart=False and not restore's deferred mode (standalone CLI --no-restart):
    # do not restart running services, but services this function stopped must be brought back, not left stopped.
    if not do_restart and not deferred:
        for svc in list(stopped_bins):
            rk, ro, re_ = ssh_ok("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; sleep 3; "
                                 "sv status %s 2>/dev/null | head -1" % (svc, svc, svc), timeout=90)
            steps.append({"step": "Start %s (--no-restart: do not leave stopped)" % svc, "ok": rk,
                          "detail": (ro or re_).strip()})
            stopped_bins.remove(svc)

    if not overall:
        bad = [s for s in steps if not s["ok"]]
        return _done({"ok": False,
                      "msg": ("Some steps failed: %s" % ", ".join(s["step"] for s in bad)) if bad else "Some steps failed",
                      "steps": steps})

    ok, o, e = ssh_ok(
        "mkdir -p /tmp/dashcam; printf '\\n' > %s; printf '\\n' > %s; "
        "chown tesla:tesla %s %s 2>/dev/null; chmod 770 %s %s; echo created"
        % (FLAG, FLAG_PHOTO, FLAG, FLAG_PHOTO, FLAG, FLAG_PHOTO), timeout=30)
    steps.append({"step": "Create dashcam / photobooth flag files", "ok": ok and "created" in (o or ""),
                  "detail": "remote_dashcam_enabled + remote_photobooth_enabled"})
    if deferred:
        steps.append({"step": "Persistent switch (sdv, deferred until after unified restart)", "ok": True, "detail": "deferred"})
    else:
        ok, o, e = ssh_ok("/usr/local/bin/sdv FEATURE_CamViewerServiceEnabled true && "
                          "/usr/local/bin/sdv GUI_CamViewerServiceEnabled true && echo sdv_ok", timeout=40)
        steps.append({"step": "Persistent switch (sdv)", "ok": ok and "sdv_ok" in (o or ""),
                      "detail": (o or e).strip()[-200:]})

    bad = [s for s in steps if not s["ok"]]
    if not bad:
        note_state("webcam_full", True)
    return _done({"ok": not bad,
                  "msg": ("Camera capabilities fully unlocked (live/selfie/photo/sentry preview). The phone still needs the app-side patch;"
                          "live view needs sentry mode on + the LSPosed module") if not bad
                         else "Some steps failed: %s" % ", ".join(s["step"] for s in bad),
                  "steps": steps})


def _lib_in_use_by_groups(var):
    """Whether Zone B library patch groups still use this library copy (some group state==on). Decides, when reverting the full unlock,
    whether the shared copy can be unmounted/deleted directly."""
    try:
        st = car_patch_status_all()
        if not st.get("ok"):
            return False
        for gid, g in (st.get("groups") or {}).items():
            if gid == "noelon":
                continue
            if g.get("state") == "on" and var in (g.get("vars") or []):
                return True
    except Exception:
        pass
    return False


def revert_webcam_full():
    """Revert full capability unlock: handle VAPI first (revert() does not touch it), then the full revert.
    Finally qtcar-vehicle must be brought back up (revert() only restarts qtcar-carserver/qtcar).
    While Zone B library patch groups still use the CV copy, keep mount and copy; neither unmount nor delete."""
    if not tunnel_up():
        return {"ok": False, "msg": "SSH tunnel not connected"}
    steps = []
    cv_in_use = _cv_patches_in_use() or _lib_in_use_by_groups("CV")
    if cv_in_use:
        steps.append({"step": "Keep libQtCarVAPI mount and copy", "ok": True,
                      "detail": "Zone B library patch groups still use libQtCarVAPI (CV)"})
    else:
        ok, o, e = ssh_ok("sv stop %s 2>/dev/null; sleep 2; echo stopped" % VAPI_SVC, timeout=30)
        steps.append({"step": "Stop qtcar-vehicle", "ok": ok, "detail": (o or e).strip()})
        if _is_mounted(VAPI_LIB):
            uok, udet = _umount_all(VAPI_LIB)
            steps.append({"step": "Unmount libQtCarVAPI", "ok": uok, "detail": udet})
        ok, o, e = ssh_ok("rm -f %s; echo cleaned" % VAPI_COPY, timeout=30)
        steps.append({"step": "Clean up libQtCarVAPI copy", "ok": ok, "detail": (o or e).strip()})
    rv = revert()
    steps.extend(rv.get("steps", []))
    # If qtcar-vehicle was stopped (or may be stopped after revert) it must be brought back; while Zone B still uses VAPI it especially must keep running
    ok, o, e = ssh_ok("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; sleep 3; "
                      "sv status %s 2>/dev/null | head -1" % (VAPI_SVC, VAPI_SVC, VAPI_SVC), timeout=90)
    steps.append({"step": "Restart qtcar-vehicle", "ok": ok, "detail": (o or e).strip()})
    allok = all(s["ok"] for s in steps)
    if allok:
        note_state("webcam_full", False)
    return {"ok": allok, "steps": steps,
            "msg": "Full camera unlock reverted" if allok else "Revert has unfinished steps"}


def car_patch_status_all():
    """Cross-module call to car_patch.status(ALL_IDS) (deferred import, avoiding circular dependency)."""
    try:
        import car_patch
        return car_patch.status(car_patch.ALL_IDS)
    except Exception:
        return {"ok": False}


def webcam_full_active():
    """Whether 'full capability unlock' is enabled (webcam_full recorded in trs_state).
    For car_patch.revert_lib: while the shared CG/CV copies are in use, do not unmount/delete them."""
    try:
        import trs_state
        return bool(trs_state.get().get("webcam_full"))
    except Exception:
        return False


# ---------------------------------------------------------------- No headlight flash on camera open
#
# Symptom: when the phone / head unit opens the live camera (sentry live preview / interior camera), the headlights flash once.
# Root cause: WebcamCommandHandler::headlightTimerTick() is a timer tick; while a camera session is active it
#       writes DataValue GUI_headLightFlashRequest as 1 ('flash request'), flashes N times, then stops.
#       Not fill light but an active light request; startWebcam has no light code, so the cut point must be in the tick itself.
# Approach: replace the function's first 3 entry bytes with 31 c0 c3 (xor eax,eax; ret) -> tick no-ops, writes no DataValue.
#       Factory entry 41 57 41 (push r15; first byte of push r14); replacing all 3 bytes keeps the stack balanced
#       (ret without pushing -> stack pointer as on entry; the later pop r15/r14 never execute).
#       Only disables 'that flash on camera open'; video/audio/WebRTC, approach lights, home lighting, high beams, turn signals all untouched.
# Located by symbol name (offsets change with firmware; cannot hard-code). Shares the PATCHED copy with Zone A / full capability unlock.
SYM_HEADLIGHT = "_ZN20WebcamCommandHandler18headlightTimerTickEv"
HEADLIGHT_OLD = "415741"
HEADLIGHT_NEW = "31c0c3"
NOFLASH_OFF = "/home/tesla/car-menu/noflash.off"   # recorded entry offset (for status to read bytes back cheaply)


def _hl_locate(path):
    """Find the headlightTimerTick entry by symbol name in QtCarServer (or the shared copy).

    Return (dict, err); dict = {'off', 'old3', 'size'}; old3 is the 3 entry bytes as hex.
    """
    lay = _elf_layout(path)
    if lay is None:
        return None, "Failed to read %s's ELF header/section table (file missing or bad format)" % path
    r, err = _sym_off(path, lay, SYM_HEADLIGHT)
    if r is None:
        return None, err
    return {"off": r["off"], "old3": (r["old"] or "")[:6].lower(), "size": r["size"]}, None


def _qtc_shared_other_active():
    """Other patches still use the QtCarServer shared copy (Zone A sentinel playback / full capability unlock).
    noflash revert uses this to decide whether to unmount + delete the copy (reads trs_state, same as webcam_full_active)."""
    try:
        import trs_state
        d = trs_state.get()
        return bool(d.get("mcu") or d.get("webcam_full"))
    except Exception:
        return False


def apply_noflash(do_restart=True, defer_restart=False):
    """No headlight flash on camera open: short-circuit the headlightTimerTick entry (31 c0 c3).

    Shares /tmp/QtCarServer.patched: cp from stock only if no copy exists (chmod 755; /tmp is noexec);
    reuse an existing one -- never overwrite wholesale, or Zone A / full-unlock bytes get wiped.

    defer_restart=True (restore.py unified-restart flow): leave the stopped QtCarServer for the unified restart
    to bring back; standalone CLI --no-restart (defer_restart=False) brings it back before exiting.
    """
    deferred = bool(defer_restart and not do_restart)
    touched = set()

    def _done(res):
        res.setdefault("services", sorted(touched))
        return res

    if not tunnel_up():
        return _done({"ok": False, "msg": "SSH tunnel not connected"})
    steps = []

    ok, det, _skipped = xpin_off()
    steps.append({"step": "Turn off xpin", "ok": ok, "detail": det})
    if not ok:
        return _done({"ok": False, "msg": "Failed to turn off xpin: %s" % det, "steps": steps})

    # 0) Clear old /var/car-menu (free /var space, avoid old-mount misalignment)
    lg = legacy_cleanup()
    if lg.get("mounts") or lg.get("removed") or not lg.get("ok"):
        steps.append({"step": "Clean up old path /var/car-menu", "ok": bool(lg.get("ok")),
                      "detail": lg.get("detail") or ""})
        if not lg.get("ok"):
            return _done({"ok": False, "msg": "Failed to clean up old path /var/car-menu: %s"
                          % (lg.get("detail") or ""), "steps": steps})

    # 1) Prepare the shared copy (create only if missing; executable copy must be 755 or it will not start after bind-mount)
    ok, o, e = ssh_ok(
        "mkdir -p /home/tesla/car-menu; if [ ! -f %s ]; then cp -f %s %s && chmod 755 %s && echo copied; "
        "else echo exists; fi" % (PATCHED, BINPATH, PATCHED, PATCHED), timeout=180)
    steps.append({"step": "Prepare QtCarServer shared copy", "ok": ok and ("copied" in (o or "") or "exists" in (o or "")),
                  "detail": (o or e).strip()[:200]})
    if not (ok and ("copied" in (o or "") or "exists" in (o or ""))):
        return _done({"ok": False, "msg": "Failed to prepare QtCarServer copy", "steps": steps})

    # 2) Stop the service before modifying the copy (process maps it -> dd gets ETXTBSY)
    ok, o, e = ssh_ok("sv stop %s 2>/dev/null; sleep 1; echo stopped" % SVC, timeout=30)
    touched.add(SVC)

    def _resume():
        """Any early exit must bring back the service just stopped, regardless of do_restart."""
        ssh_ok("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; echo up" % (SVC, SVC), timeout=60)

    # 3) Locate by symbol name (no hard-coded offsets)
    loc, lerr = _hl_locate(PATCHED)
    if loc is None:
        _resume()
        steps.append({"step": "Locate headlightTimerTick (by symbol name)", "ok": False, "detail": lerr})
        return _done({"ok": False, "msg": "Failed to locate headlightTimerTick: " + lerr, "steps": steps})
    steps.append({"step": "Locate headlightTimerTick (by symbol name)", "ok": True,
                  "detail": "0x%X, function %d B, entry %s" % (loc["off"], loc["size"], loc["old3"])})

    # 4) Check entry original bytes: accept only 'factory 41 57 41' or 'already patched 31 c0 c3'
    if loc["old3"] not in (HEADLIGHT_OLD, HEADLIGHT_NEW):
        _resume()
        steps.append({"step": "Check entry original bytes", "ok": False,
                      "detail": "Entry is %s, neither %s (push r15; push r14) nor %s (patched) -- firmware changed?"
                                % (loc["old3"], HEADLIGHT_OLD, HEADLIGHT_NEW)})
        return _done({"ok": False,
                      "msg": "headlightTimerTick entry is not as expected (do not force it; confirm the new entry instruction sequence)",
                      "steps": steps})
    steps.append({"step": "Check entry original bytes", "ok": True,
                  "detail": "%s (%s)" % (loc["old3"],
                                        "patched by this package" if loc["old3"] == HEADLIGHT_NEW else "factory push r15/r14")})

    # 5) Write 3 bytes + read back (idempotent: write even if already patched)
    okw, ow, ew = ssh_ok(hexdd_at(PATCHED, loc["off"], HEADLIGHT_NEW), timeout=40)
    got = ""
    if okw:
        _ok, og, _ = ssh_ok("od -An -v -tx1 -j %d -N 3 %s 2>/dev/null | tr -d ' \\n'"
                            % (loc["off"], PATCHED), timeout=30)
        got = (og or "").strip().lower()
    steps.append({"step": "Write entry short-circuit bytes (%s -> %s)" % (HEADLIGHT_OLD, HEADLIGHT_NEW),
                  "ok": okw and got == HEADLIGHT_NEW,
                  "detail": "read back %s" % (got or (ew or ow or "").strip()[:120])})
    if not (okw and got == HEADLIGHT_NEW):
        _resume()
        return _done({"ok": False, "msg": "Failed to write entry bytes", "steps": steps})

    # 6) bind-mount (same-source inode: no stacking; other source mounted: unmount first, then mount; rollback in mount_copy_cmd)
    ok, o, e = ssh_ok(mount_copy_cmd(BINPATH, PATCHED), timeout=90)
    steps.append({"step": "bind-mount QtCarServer", "ok": ok and "mounted" in (o or ""),
                  "detail": (o or e).strip()})
    if not (ok and "mounted" in (o or "")):
        _resume()
        return _done({"ok": False, "msg": "bind-mount failed (xpin not off, or filesystem read-only)",
                      "steps": steps})

    # 7) Record the entry offset (for status read-back; /home persists, and mount loss on reboot does not affect the patch itself)
    ssh_ok("mkdir -p /home/tesla/car-menu; printf '%%s' '%d' > %s; echo ok" % (loc["off"], NOFLASH_OFF),
           timeout=30)

    # 8) Restart the service (processes that mapped the old image need a restart to take effect)
    if do_restart:
        ok, o, e = ssh_ok(("sv restart %s 2>/dev/null || sv start %s 2>/dev/null; " % (SVC, SVC)) +
                          _service_health_command(SVC), timeout=90)
        healthy = ok and _service_is_running(o)
        steps.append({"step": "Restart QtCarServer", "ok": healthy,
                      "detail": (o or e).strip() or "service did not report run state"})
        if not healthy:
            rollback = revert_noflash()
            return _done({"ok": False, "msg": "QtCarServer not running stably after the no-flash patch; no-flash patch reverted",
                          "steps": steps, "rollback": rollback})
    elif not deferred:
        _resume()   # standalone CLI --no-restart: do not leave the just-stopped service stopped
    bad = [s for s in steps if not s["ok"]]
    if not bad:
        note_state("noflash", True)
    return _done({"ok": not bad,
                  "msg": "Camera open no longer flashes the headlights (only the headlightTimerTick entry is short-circuited; video/audio and other light logic remain factory)"
                         if not bad else "Some steps failed: %s" % ", ".join(s["step"] for s in bad),
                  "steps": steps})


def revert_noflash():
    """Revert no-flash: write the 3 entry bytes back to 41 57 41; if no other patch uses this copy, unmount + delete the copy."""
    if not tunnel_up():
        return {"ok": False, "msg": "SSH tunnel not connected"}
    steps = []

    ok, o, _ = ssh_ok("test -f %s && echo ok" % PATCHED, timeout=20)
    if not (ok and "ok" in (o or "")):
        note_state("noflash", False)
        steps.append({"step": "Restore headlightTimerTick entry", "ok": True, "detail": "No patch copy; skipping"})
        return {"ok": True, "steps": steps, "msg": "No no-flash patch copy; nothing to revert"}

    loc, lerr = _hl_locate(PATCHED)
    if loc is None:
        return {"ok": False, "msg": "Failed to locate headlightTimerTick: " + lerr, "steps": steps}
    steps.append({"step": "Locate headlightTimerTick (by symbol name)", "ok": True,
                  "detail": "0x%X, entry %s" % (loc["off"], loc["old3"])})

    stopped = False
    if loc["old3"] == HEADLIGHT_NEW:
        ok, o, e = ssh_ok("sv stop %s 2>/dev/null; sleep 1; echo stopped" % SVC, timeout=30)
        stopped = True
        okw, ow, ew = ssh_ok(hexdd_at(PATCHED, loc["off"], HEADLIGHT_OLD), timeout=40)
        got = ""
        if okw:
            _ok, og, _ = ssh_ok("od -An -v -tx1 -j %d -N 3 %s 2>/dev/null | tr -d ' \\n'"
                                % (loc["off"], PATCHED), timeout=30)
            got = (og or "").strip().lower()
        steps.append({"step": "Restore entry original bytes (%s -> %s)" % (HEADLIGHT_NEW, HEADLIGHT_OLD),
                      "ok": okw and got == HEADLIGHT_OLD,
                      "detail": "read back %s" % (got or (ew or ow or "").strip()[:120])})
        if not (okw and got == HEADLIGHT_OLD):
            if stopped:
                ssh_ok("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; echo up" % (SVC, SVC),
                       timeout=60)
            return {"ok": False, "msg": "Failed to restore entry bytes", "steps": steps}
    else:
        steps.append({"step": "Restore entry original bytes", "ok": True, "detail": "Entry already holds factory bytes; no restore needed"})

    # Copy still in use (Zone A / full capability unlock) -> restore bytes only; no unmount, no copy deletion
    if _is_mounted(BINPATH) and _qtc_shared_other_active():
        steps.append({"step": "Keep QtCarServer shared copy", "ok": True,
                      "detail": "Zone A / full capability unlock still use this copy and mount"})
    else:
        if not stopped:
            ok, o, e = ssh_ok("sv stop %s 2>/dev/null; sleep 1; echo stopped" % SVC, timeout=30)
            stopped = True
        if _is_mounted(BINPATH):
            uok, udet = _umount_all(BINPATH)
            steps.append({"step": "Unmount QtCarServer bind-mount", "ok": uok, "detail": udet})
        ok, o, e = ssh_ok("rm -f %s %s; echo cleaned" % (PATCHED, NOFLASH_OFF), timeout=60)
        steps.append({"step": "Clean up QtCarServer copy", "ok": ok, "detail": (o or e).strip()})

    ok, o, e = ssh_ok("sv restart %s 2>/dev/null || sv start %s 2>/dev/null; sleep 6; "
                      "sv status %s 2>/dev/null | head -1" % (SVC, SVC, SVC), timeout=90)
    steps.append({"step": "Restart QtCarServer", "ok": ok, "detail": (o or e).strip()})

    bad = [s for s in steps if not s["ok"]]
    if not bad:
        note_state("noflash", False)
    return {"ok": not bad, "steps": steps,
            "msg": "No-flash reverted" if not bad else "Revert has unfinished steps: %s" % ", ".join(s["step"] for s in bad)}


def _noflash_ready():
    """Whether 'no headlight flash on camera open' is in effect: QtCarServer copy mounted and headlightTimerTick entry == 31 c0 c3.

    Offset read from /home/tesla/car-menu/noflash.off (recorded at apply; /home persists). Without that file
    it does not count (avoiding a symbol-location pass over the 25 MB copy on every status refresh); after a head-unit reboot the mount layer
    is gone, so it is False anyway.
    """
    if not _is_mounted(BINPATH):
        return False
    ok, o, _ = ssh_ok("test -f %s && echo ok" % PATCHED, timeout=20)
    if not (ok and "ok" in (o or "")):
        return False
    ok, o, _ = ssh_ok("cat %s 2>/dev/null" % NOFLASH_OFF, timeout=20)
    s = (o or "").strip()
    if not s.isdigit():
        return False
    off = int(s)
    ok, o, _ = ssh_ok("od -An -v -tx1 -j %d -N 3 %s 2>/dev/null | tr -d ' \\n'" % (off, PATCHED),
                      timeout=30)
    return (o or "").strip().lower() == HEADLIGHT_NEW


def _is_mounted(target):
    ok, o, _ = ssh_ok("awk -v t=%s '$2==t{print 1}' /proc/mounts 2>/dev/null" % target, timeout=30)
    return bool((o or "").strip())


# ---------------------------------------------------------------- Persistent copies / old-path cleanup
#
# After patch copies moved from /var/car-menu (volatile) to /home/tesla/car-menu (persistent), a head-unit OTA
# firmware upgrade leaves the old firmware's libGUI.patch / libVAPI.patch / layout.json / gui_guard.json
# in /home; without fingerprint checks they would be reused directly on the new firmware libraries (ABI mismatch -> QtCar crash).
# So while a factory library is unmounted, compare its size:mtime fingerprint (recorded in orig_meta.json):
#   1) Fingerprint mismatch (or no record) -> delete stale copies and layout/gui_guard/noflash.off,
#      immediately rebuild copies from the current /usr factory libraries and record new fingerprints;
#   2) Target library mounted -> leave it (in use by running processes).
# Also clean up the old version's leftover /var/car-menu and mounts from that path (mount misalignment when upgraded without reboot).

CAR_MENU = "/home/tesla/car-menu"
ORIG_META = CAR_MENU + "/orig_meta.json"
LEGACY_CM = "/var/car-menu"


def _shq(s):
    """Wrap in single quotes (escaping embedded single quotes), for writing JSON safely into head-unit files."""
    return "'" + str(s).replace("'", "'\\''") + "'"


def _parse_orig_meta(text):
    s = (text or "").strip()
    if not s:
        return {}
    # Tolerate residue around marker lines (e.g. 'echo ' in mocks/echoes)
    i, j = s.find("{"), s.rfind("}")
    if i >= 0 and j > i:
        s = s[i:j + 1]
    try:
        m = json.loads(s)
        return m if isinstance(m, dict) else {}
    except Exception:
        return {}


def _orig_meta():
    ok, o, _ = ssh_ok("cat %s 2>/dev/null" % ORIG_META, timeout=30)
    if not ok:
        return {}
    return _parse_orig_meta(o)


def stale_copies(infos, meta):
    """Pick out stale copies by factory fingerprint (pure function, easy to unit-test).

    infos: [{"orig", "copy", "fp", "exists": bool, "mounted": bool}]
    Rules: mounted ones untouched; nonexistent copies untouched; unmounted with an existing copy but the recorded factory fingerprint
    (orig_meta.json) missing or different from the current /usr factory library fingerprint -> stale.
    """
    out = []
    for x in (infos or []):
        orig = x.get("orig")
        copy = x.get("copy")
        if not orig or not copy:
            continue
        if x.get("mounted"):
            continue
        if not x.get("exists"):
            continue
        fp = x.get("fp") or ""
        if not fp:
            continue
        rec = (meta or {}).get(orig)
        rec_fp = rec.get("fp") if isinstance(rec, dict) else None
        if rec_fp != fp:
            out.append((orig, copy))
    return out


def cleanup_stale_copies(stale_info, meta, clean_extra=()):
    """Delete stale copies -> rebuild from current factory libraries -> update orig_meta.json (one ssh).

    stale_info: [{"orig", "copy", "fp"}]
    clean_extra: auxiliary files to delete along (layout.json / gui_guard.json / noflash.off);
      noflash.off is deleted only while QtCarServer is unmounted (mounted means the no-flash patch is still in effect).
    """
    if not stale_info:
        return {"ok": True, "detail": "No stale copies", "meta": meta or {}}
    merged = dict(meta or {})
    extra = [x for x in (clean_extra or ()) if x]
    rm = [x["copy"] for x in stale_info] + [x for x in extra if x != NOFLASH_OFF]
    steps = ["mkdir -p %s" % CAR_MENU]
    if rm:
        steps.append("rm -f %s" % " ".join(rm))
    if NOFLASH_OFF in extra:
        steps.append("if ! awk -v t=%s '$2==t' /proc/mounts 2>/dev/null | grep -q .; "
                     "then rm -f %s; fi" % (BINPATH, NOFLASH_OFF))
    for x in stale_info:
        steps.append("cp -f %s %s && chmod 644 %s" % (x["orig"], x["copy"], x["copy"]))
        if x.get("fp"):
            merged[x["orig"]] = {"fp": x["fp"]}
    steps.append("printf '%%s' %s > %s" % (_shq(json.dumps(merged, ensure_ascii=False)), ORIG_META))
    cmd = " && ".join(steps) + " && echo cleaned"
    ok, o, e = ssh_ok(cmd, timeout=180)
    good = bool(ok and "cleaned" in (o or ""))
    return {"ok": good, "detail": (o or e or "").strip()[-200:],
            "meta": merged if good else (meta or {})}


def _copy_probe_cmd(pairs):
    lines = ["echo __CM__"]
    for i, (orig, copy) in enumerate(pairs):
        lines.append("printf 'FP %d %%s\\n' \"$(stat -c '%%s:%%Y' %s 2>/dev/null)\"" % (i, orig))
        lines.append("printf 'EX %d %%s\\n' \"$([ -f %s ] && echo 1 || echo 0)\"" % (i, copy))
        lines.append("printf 'MT %d %%s\\n' \"$(awk -v t=%s '$2==t{print 1}' /proc/mounts "
                     "2>/dev/null)\"" % (i, orig))
    lines.append("echo __MB__")
    lines.append("cat %s 2>/dev/null" % ORIG_META)
    lines.append("echo")
    lines.append("echo __ME__")
    lines.append("echo __CE__")
    return "; ".join(lines)


def _parse_copy_probe(out):
    s = out or ""
    if "__CM__" not in s or "__CE__" not in s:
        return None
    body = s.split("__CM__", 1)[1].split("__CE__", 1)[0]
    meta_txt, main = "", body
    if "__MB__" in body and "__ME__" in body:
        meta_txt = body.split("__MB__", 1)[1].split("__ME__", 1)[0]
        main = body.split("__MB__", 1)[0]
    infos = {}
    for line in main.splitlines():
        p = line.split()
        if len(p) < 3 or not p[1].isdigit():
            continue
        i = int(p[1])
        rec = infos.setdefault(i, {})
        if p[0] == "FP":
            rec["fp"] = p[2]
        elif p[0] == "EX":
            rec["exists"] = p[2] == "1"
        elif p[0] == "MT":
            rec["mounted"] = bool(p[2])
    ordered = [infos.get(i, {}) for i in range(max(infos.keys()) + 1)] if infos else []
    return ordered, _parse_orig_meta(meta_txt)


def sync_copies(pairs, clean_extra=()):
    """Verify persistent copies match the current /usr factory libraries (OTA stale-copy cleanup + rebuild).

    pairs: [(orig_path, copy_path), ...]
    Return {'ok', 'stale': [copy...], 'mounted': [orig...], 'fp': {orig: fp},
          "meta": {...}, "detail"}.
    delete nothing when ssh output is unrecognizable (e.g. offline mock).
    """
    res = {"ok": True, "stale": [], "mounted": [], "fp": {}, "meta": {}, "detail": ""}
    pairs = [(o, c) for (o, c) in (pairs or []) if o and c]
    if not pairs:
        return res
    ok, out, _e = ssh_ok(_copy_probe_cmd(pairs), timeout=60)
    parsed = _parse_copy_probe(out) if ok else None
    if parsed is None:
        return res
    ordered, meta = parsed
    res["meta"] = meta
    infos = []
    for i, (orig, copy) in enumerate(pairs):
        rec = ordered[i] if i < len(ordered) and isinstance(ordered[i], dict) else {}
        info = {"orig": orig, "copy": copy, "fp": rec.get("fp") or "",
                "exists": bool(rec.get("exists")), "mounted": bool(rec.get("mounted"))}
        infos.append(info)
        if info["mounted"]:
            res["mounted"].append(orig)
        # While mounted, stat on the /usr path sees the patch copy's new mtime; it must never be recorded as the factory fingerprint,
        # or after a normal reboot (mount gone, factory mtime back) it would be misjudged as cross-firmware OTA stale.
        elif info["fp"]:
            res["fp"][orig] = info["fp"]
    stale = stale_copies(infos, meta)
    if not stale:
        return res
    res["stale"] = [c for _o, c in stale]
    stale_info = [{"orig": o, "copy": c,
                   "fp": next((x["fp"] for x in infos if x["orig"] == o), "")}
                  for o, c in stale]
    r = cleanup_stale_copies(stale_info, meta, clean_extra)
    res["ok"] = r["ok"]
    res["detail"] = r["detail"]
    res["meta"] = r["meta"]
    return res


def record_copy_meta(sync_res):
    """Record the current factory fingerprint right after a copy is built (no ssh if already consistent).

    Defensively skip mounted libraries: stat on the factory path while mounted returns the patch copy's mtime.
    """
    if not sync_res:
        return True
    mounted = set(sync_res.get("mounted") or ())
    fp = sync_res.get("fp") or {}
    if not fp:
        return True
    meta = dict(sync_res.get("meta") or {})
    changed = {}
    for orig, v in fp.items():
        if orig in mounted:
            continue
        cur = meta.get(orig) if isinstance(meta.get(orig), dict) else {}
        if cur.get("fp") != v:
            changed[orig] = {"fp": v}
    if not changed:
        return True
    meta.update(changed)
    ok, _o, _e = ssh_ok("mkdir -p %s && printf '%%s' %s > %s && echo ok"
                        % (CAR_MENU, _shq(json.dumps(meta, ensure_ascii=False)), ORIG_META),
                        timeout=30)
    if ok:
        sync_res["meta"] = meta
    return ok


def _marker_text(text, start, end):
    """Take the text between start/end markers; None if a marker is missing."""
    s = text or ""
    if start not in s or end not in s:
        return None
    return s.split(start, 1)[1].split(end, 1)[0]


def _ld_flag(text):
    """Parse the `LD 0/1` line in the output (whether the /var/car-menu directory exists)."""
    for line in (text or "").splitlines():
        p = line.split()
        if len(p) == 2 and p[0] == "LD":
            return p[1] == "1"
    return False


def legacy_mount_targets(mountinfo):
    """Find bind-mounts whose source is under the old path /var/car-menu from /proc/self/mountinfo text.

    Linux /proc/mounts column 1 is the underlying device name, not the bind source path; the bind source is only in
    /proc/self/mountinfo column 4, root (relative to the filesystem mount-point root):
      - /var on its own partition: root looks like /car-menu/libGUI.patch, device number = /var's device number;
      - /var on the root partition: root looks like /var/car-menu/libGUI.patch, device number = /'s device number.
    Return [(root, mountpoint)]; entries whose mountpoint itself is /var/car-menu are skipped.
    """
    rows = []
    for line in (mountinfo or "").splitlines():
        p = line.split()
        if len(p) < 7 or "-" not in p:
            continue
        if p.index("-") < 6:
            continue
        rows.append((p[2], p[3], p[4]))
    var_dev = None
    root_dev = None
    for dev, _root, mp in rows:
        if mp == "/var":
            var_dev = dev
        elif mp == "/":
            root_dev = dev
    if var_dev is None:
        var_dev = root_dev
    if not var_dev:
        return []
    out = []
    for dev, root, mp in rows:
        if dev != var_dev:
            continue
        if mp == LEGACY_CM:
            continue
        if (root == "/car-menu" or root.startswith("/car-menu/")
                or root == LEGACY_CM or root.startswith(LEGACY_CM + "/")):
            out.append((root, mp))
    return out


def mount_copy_cmd(orig, copy):
    """Shell command to bind-mount copy over orig (same-source inode check + failure rollback).

    - Target already mounted and the same inode as copy (stat -c '%d:%i' equal) -> echo mounted, no stacking;
    - Target mounted from another source (old /var/car-menu or a rebuilt copy) -> unmount layer by layer first, then mount the new copy;
    - If remount,bind,exec fails, roll back the layer just mounted and output remount_failed.
    """
    return (
        "I=$(stat -c '%%d:%%i' %s 2>/dev/null); J=$(stat -c '%%d:%%i' %s 2>/dev/null); "
        "if awk -v t=%s '$2==t' /proc/mounts 2>/dev/null | grep -q . && "
        "[ -n \"$I\" ] && [ \"$I\" = \"$J\" ]; then echo mounted; "
        "else "
        "if awk -v t=%s '$2==t' /proc/mounts 2>/dev/null | grep -q .; then "
        "i=0; while [ $i -lt 8 ] && "
        "[ \"$(awk -v t=%s '$2==t' /proc/mounts 2>/dev/null | wc -l | tr -d ' ')\" != 0 ]; do "
        "umount %s 2>/dev/null || umount -l %s 2>/dev/null; sleep 1; i=$((i+1)); done; "
        "fi; "
        "if mount --bind %s %s; then "
        "if mount -o remount,bind,exec,nosuid,nodev %s; then "
        "awk -v t=%s '$2==t{print \"mounted\"}' /proc/mounts 2>/dev/null; "
        "else umount %s 2>/dev/null; echo remount_failed; fi; fi; fi"
        % (orig, copy, orig, orig, orig, orig, orig, copy, orig, orig, orig, orig)
    )


def legacy_cleanup():
    """Clean up the old path /var/car-menu and mounts from the old path.

    The old version kept patch copies in /var/car-menu; after upgrade the new version only operates on /home/tesla/car-menu:
    - First find bind-mounts sourced from the old path via /proc/self/mountinfo and unmount them (-l fallback);
      delete the directory only after confirming no old mounts remain (avoiding deleting a still-mounted old copy, or space never being freed);
    - After deletion, re-check that the directory really is gone; on failure return ok=False explicitly.
    Return {'ok', 'skipped', 'mounts': [(root, mountpoint)], 'remaining': [...],
          "removed": bool, "exists_after": bool, "detail"}.
    """
    cmd0 = ("echo __MI0__; cat /proc/self/mountinfo 2>/dev/null; echo __MI0E__; "
            "printf 'LD %s\\n' \"$([ -e /var/car-menu ] && echo 1 || echo 0)\"")
    ok, o, e = ssh_ok(cmd0, timeout=60)
    mi_txt = _marker_text(o, "__MI0__", "__MI0E__")
    if not ok or mi_txt is None:
        # Unrecognizable output (offline mock etc.): do nothing
        return {"ok": True, "skipped": True, "mounts": [], "remaining": [],
                "removed": False, "exists_after": False, "detail": ""}
    targets = legacy_mount_targets(mi_txt)
    has_dir = _ld_flag(o)
    if not targets and not has_dir:
        return {"ok": True, "skipped": False, "mounts": [], "remaining": [],
                "removed": False, "exists_after": False, "detail": "No old-path leftovers"}
    remaining = list(targets)
    exists_after = has_dir
    if targets:
        tgt = " ".join(t for _r, t in targets)
        cmd1 = ("for t in %s; do umount \"$t\" 2>/dev/null || umount -l \"$t\" 2>/dev/null; done; "
                "echo __MI1__; cat /proc/self/mountinfo 2>/dev/null; echo __MI1E__; "
                "printf 'LD %%s\\n' \"$([ -e /var/car-menu ] && echo 1 || echo 0)\"") % tgt
        ok1, o1, e1 = ssh_ok(cmd1, timeout=90)
        mi1 = _marker_text(o1, "__MI1__", "__MI1E__")
        remaining = legacy_mount_targets(mi1) if mi1 is not None else list(targets)
        exists_after = _ld_flag(o1)
        if not ok1 or remaining:
            detail = ("Old-path mounts not fully cleaned: %s"
                      % "; ".join("%s->%s" % m for m in remaining)[:160] if remaining
                      else "Old-path mount unmount command failed: %s" % (e1 or o1 or "").strip()[:160])
            return {"ok": False, "skipped": False, "mounts": targets, "remaining": remaining,
                    "removed": False, "exists_after": exists_after, "detail": detail}
    rem = False
    if exists_after:
        cmd2 = ("R=0; if [ -e /var/car-menu ]; then rm -rf /var/car-menu 2>/dev/null; "
                "if [ -e /var/car-menu ]; then R=0; else R=1; fi; fi; echo \"AFTER rem=$R\"")
        ok2, o2, e2 = ssh_ok(cmd2, timeout=90)
        rem = bool(ok2 and "AFTER rem=1" in (o2 or ""))
        exists_after = not rem
        if not rem:
            return {"ok": False, "skipped": False, "mounts": targets, "remaining": [],
                    "removed": False, "exists_after": exists_after,
                    "detail": "Failed to delete /var/car-menu: %s" % (e2 or o2 or "").strip()[:160]}
    if targets:
        detail = ("Unmounted %d old-path mount(s)%s"
                  % (len(targets), ", and deleted /var/car-menu" if rem else ""))
    elif rem:
        detail = "Deleted /var/car-menu"
    else:
        detail = "No old-path leftovers"
    return {"ok": True, "skipped": False, "mounts": targets, "remaining": [],
            "removed": rem, "exists_after": exists_after, "detail": detail}


def ensure_persist_copies():
    """Safe moment: clear old /var/car-menu + verify GUI/VAPI persistent copies (cross-firmware OTA staleness guard)."""
    lg = legacy_cleanup()
    pairs = [(GUI_LIB, GUI_COPY), (VAPI_LIB, VAPI_COPY)]
    sc = sync_copies(pairs, (CAR_MENU + "/layout.json", GUI_GUARD, NOFLASH_OFF))
    if sc.get("stale"):
        _DYN_CACHE.clear()
    return lg, sc


# ---------------------------------------------------------------- Status

def status():
    if not tunnel_up():
        return {"ok": False, "msg": "SSH tunnel not connected (do step 1, USB-drive Root, first, then start the service)"}

    cmd = (
        "echo '__BEGIN__';"
        "echo \"xpin=$(cat %s 2>/dev/null || echo NA)\";"
        "echo \"bin=$(ls -l %s 2>/dev/null | awk '{print $5}')\";"
        "echo \"patched=$(ls -l %s 2>/dev/null | awk '{print $5}')\";"
        "echo \"mounted=$(awk '$2==\"%s\"{print \"yes\"}' /proc/mounts)\";"
        "echo \"flag=$([ -e %s ] && echo yes || echo no)\";"
        "echo \"svc=$(sv status %s 2>/dev/null | head -1)\";"
        "echo \"sv=$(sv list 2>/dev/null | grep -c . )\";"
        "echo \"hlmount=$(awk '$2==\"%s\"{print \"yes\"}' /proc/mounts)\";"
        "echo \"hlrun=$(sv status %s 2>/dev/null | head -1)\";"
        "echo \"camdv=$(/usr/local/bin/ldvs 2>/dev/null | awk -F, -v k=%s '$1==k{print $2; exit}' || echo NA)\";"
        "echo \"vapim=$(awk '$2==\"%s\"{print \"yes\"}' /proc/mounts)\";"
        "/usr/local/bin/ldvs 2>/dev/null | grep -E 'CamViewerServiceEnabled' || true;"
        "echo '__END__'"
    ) % (XPIN, BINPATH, PATCHED, BINPATH, FLAG, SVC, HERMES_RUN, HERMES_SVC, CAM_DV, VAPI_LIB)

    ok, o, e = ssh_ok(cmd, timeout=40)
    if not ok or "__BEGIN__" not in o:
        return {"ok": False, "msg": "Failed to read head-unit state: %s" % (e or "no output")}

    body = o.split("__BEGIN__", 1)[1].split("__END__", 1)[0]
    d = {}
    flags = {}
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        if "=" in line:
            k, _, v = line.partition("=")
            d[k.strip()] = v.strip()
    flags["xpin_off"] = d.get("xpin") in ("0", "NA")   # NA = no xpin module (fsd-cn), equivalent to off
    flags["bind_mounted"] = bool(d.get("mounted"))
    flags["flag_file"] = d.get("flag") == "yes"
    flags["patched_bin"] = bool(d.get("patched"))

    # GUI guard state: the copy's two patch-byte sites are present and mounted over the original library
    m = _gui_meta()
    gui_ok = gui_guard_active()
    okg, og, _ = ssh_ok("awk -v t=%s '$2==t{print 1}' /proc/mounts 2>/dev/null" % GUI_LIB,
                        timeout=30)
    flags["gui_mounted"] = bool((og or "").strip())
    flags["gui_guarded"] = gui_ok and flags["gui_mounted"]
    d["gui"] = "yes" if gui_ok else "no"
    d["guimount"] = "yes" if flags["gui_mounted"] else "no"

    # Live view: hermes-livestream gate copy mounted + camera DataValue true
    flags["live_gated_off"] = bool(d.get("hlmount"))
    cam = (d.get("camdv") or "").strip().strip('"').strip("'").lower()
    flags["live_cam_dv"] = cam == "true"
    flags["live_ready"] = flags["live_gated_off"] and flags["live_cam_dv"]

    # Full camera capability unlock: all three library copies mounted (VAPI is mounted only by 'full capability unlock' -> use it as the criterion)
    flags["webcam_full_ready"] = (flags.get("bind_mounted") and flags.get("gui_mounted")
                                  and (d.get("vapim") == "yes"))

    # No headlight flash on camera open: QtCarServer copy's headlightTimerTick entry 3 bytes == 31 c0 c3 and mounted
    flags["noflash_ready"] = _noflash_ready()

    missing = []
    if d.get("bin") in (None, "", "0"):
        missing.append("Cannot find %s (this head unit may not be a Ryzen MCU3)" % BINPATH)

    return {"ok": True, "raw": d, "flags": flags, "missing": missing,
            "firmware_note": "Offsets are strongly tied to firmware version; after an upgrade, re-check with 'locate offsets'"}


# ---------------------------------------------------------------- Enable

def apply(patches=None, do_restart=True, defer_restart=False):
    deferred = bool(defer_restart and not do_restart)
    touched = set()

    def _done(res):
        res.setdefault("services", sorted(touched))
        return res

    if not tunnel_up():
        return _done({"ok": False, "msg": "SSH tunnel not connected"})
    steps = []

    if patches is None:
        # Camera DV updates can invoke CarConfigChangeProcessRestarter. Require the
        # tested summon no-restart patch first; noelon also conflicts with live camera.
        try:
            import car_patch
            guard = car_patch.status(["summon", "noelon"])
        except Exception as exc:
            return _done({"ok": False, "msg": "Zone A precheck failed, nothing written: cannot read summon/noelon state: %s" % exc,
                          "steps": steps})
        if not guard.get("ok"):
            return _done({"ok": False, "msg": "Zone A precheck failed, nothing written: cannot confirm config restart-protection/noelon state",
                          "steps": steps})
        summon = guard.get("groups", {}).get("summon", {})
        noelon = guard.get("groups", {}).get("noelon", {})
        if summon.get("state") != "on" or not summon.get("mounted"):
            return _done({"ok": False, "msg": "Zone A not enabled: first enable and confirm the summon group's 'no auto-restart on config change' patch is mounted",
                          "steps": [{"step": "summon restart-protection precheck", "ok": False,
                                     "detail": "state=%s mounted=%s" % (summon.get("state"), summon.get("mounted"))}]})
        # noelon conflicts with live view only while it would still stub hermes-livestream; current noelon
        # keeps that service and can coexist with Zone A. Judge by noelon's target list; do not blanket-reject.
        if noelon.get("state") == "on" and HERMES_SVC in getattr(car_patch, "NOELON_SVCS", []):
            return _done({"ok": False, "msg": "Zone A not enabled: current noelon would stub %s, conflicting with the live camera service; revert noelon first" % HERMES_SVC,
                          "steps": [{"step": "noelon conflict precheck", "ok": False, "detail": "noelon=on and includes %s" % HERMES_SVC}]})
        steps.append({"step": "Config restart-protection/noelon precheck", "ok": True,
                      "detail": "summon mounted; noelon=%s (%s not stubbed)" % (noelon.get("state"), HERMES_SVC)})

    # 0a) Clear old /var/car-menu and mounts from the old path (avoid mount misalignment / /var staying full when upgraded without reboot)
    lg = legacy_cleanup()
    if lg.get("mounts") or lg.get("removed") or not lg.get("ok"):
        steps.append({"step": "Clean up old path /var/car-menu", "ok": bool(lg.get("ok")),
                      "detail": lg.get("detail") or ""})
        if not lg.get("ok"):
            return _done({"ok": False, "msg": "Failed to clean up old path /var/car-menu: %s"
                          % (lg.get("detail") or ""), "steps": steps})

    # 0) Locate QtCarServer's three sites by symbol name (no more hard-coded offsets: offsets change with firmware and hard-coding patches the wrong function,
    #    while the old 'read-back verification' only checked the write and never noticed a wrong location -> false green).
    if patches is None:
        patches, lerr = _locate_qcs_patches()
        if patches is None:
            return _done({"ok": False, "msg": "Failed to locate QtCarServer patch sites: " + lerr, "steps": steps})
        steps.append({"step": "Locate QtCarServer's three entries (by symbol name)", "ok": True,
                      "detail": " / ".join("%s@0x%X" % (p["what"], p["offset"]) for p in patches)})
    else:
        patches = list(patches)
        steps.append({"step": "Use custom patch table", "ok": True, "detail": "%d site(s)" % len(patches)})

    # 1) Turn off xpin: bind-mounting over an executable is rejected by xpin (buried_kind='verity');
    #    firmware without an xpin module (fsd-cn) just skips.
    ok, det, _skipped = xpin_off()
    steps.append({"step": "Turn off xpin", "ok": ok, "detail": det})
    if not ok:
        return _done({"ok": False, "msg": "Failed to turn off xpin: %s" % det, "steps": steps})

    # 2) Stop the service before copying, avoiding 'Text file busy'
    ok, o, e = ssh_ok("sv stop %s 2>/dev/null; echo stopped" % SVC, timeout=30)
    steps.append({"step": "Stop QtCarServer", "ok": ok, "detail": (o or e).strip()})
    touched.add(SVC)

    # 2b) Unmount previously mounted layers cleanly first (otherwise cp reads the old patch copy, and layers stack)
    if _is_mounted(BINPATH):
        uok, udet = _umount_all(BINPATH)
        steps.append({"step": "Unmount QtCarServer's old mount layers", "ok": uok, "detail": udet})

    # 3) Copy + patch
    cmds = ["cp %s %s" % (BINPATH, PATCHED), "chmod 755 %s" % PATCHED]
    for p in patches:
        cmds.append(hexdd(p["offset"], p["new"]))
    ok, o, e = ssh_ok(" && ".join(cmds), timeout=60)
    steps.append({"step": "Copy and patch (%d site(s))" % len(patches), "ok": ok,
                  "detail": (o or e).strip()[-400:]})
    if not ok:
        return _done({"ok": False, "msg": "Patching failed: %s" % e, "steps": steps})

    # 4) Read-back verification: confirm every site's bytes really changed
    checks = []
    for p in patches:
        c = "dd if=%s bs=1 skip=%d count=%d 2>/dev/null | od -An -tx1 | tr -d ' \\n'" % (
            PATCHED, p["offset"], len(p["new"]) // 2)
        ok2, o2, _ = ssh_ok(c, timeout=20)
        got = (o2 or "").strip().lower()
        checks.append({"id": p["id"], "expect": p["new"].lower(), "got": got,
                       "ok": got == p["new"].lower()})
    steps.append({"step": "Read-back verify patch bytes", "ok": all(x["ok"] for x in checks),
                  "detail": "; ".join("#%d %s" % (x["id"], "ok" if x["ok"] else
                                                  "expected %s got %s" % (x["expect"], x["got"]))
                                      for x in checks)})

    # 4b) The shared copy was just reset by a wholesale cp -> the previously patched 'no-flash' entry short-circuit is lost; restore it from the record
    if _state_flag("noflash"):
        loc, _lerr = _hl_locate(PATCHED)
        if loc is not None and loc["old3"] == HEADLIGHT_OLD:
            ssh_ok(hexdd_at(PATCHED, loc["off"], HEADLIGHT_NEW), timeout=40)
            _ok, og, _ = ssh_ok("od -An -v -tx1 -j %d -N 3 %s 2>/dev/null | tr -d ' \\n'"
                                % (loc["off"], PATCHED), timeout=30)
            gotn = (og or "").strip().lower()
            if gotn == HEADLIGHT_NEW:
                # Record the entry offset: after reboot restore.py only runs apply() (step 4b restores the bytes),
                # and status's _noflash_ready() relies on this file to read back the 3 bytes
                ssh_ok("mkdir -p /home/tesla/car-menu && printf '%%s' '%d' > %s"
                       % (loc["off"], NOFLASH_OFF), timeout=30)
            checks.append({"id": 7, "expect": HEADLIGHT_NEW, "got": gotn, "ok": gotn == HEADLIGHT_NEW})
            steps.append({"step": "Restore no-flash entry short-circuit (shared copy was reset)", "ok": gotn == HEADLIGHT_NEW,
                          "detail": "headlightTimerTick@0x%X -> %s" % (loc["off"], gotn or "?")})

    # 5) bind-mount (confirm no leftover layers before mounting)
    ok, o, e = ssh_ok("mount --bind %s %s && awk '$2==\"%s\"{print \"mounted\"}' /proc/mounts"
                      % (PATCHED, BINPATH, BINPATH), timeout=40)
    steps.append({"step": "bind-mount over", "ok": ok and "mounted" in o,
                  "detail": (o or e).strip()})
    if not (ok and "mounted" in o):
        return _done({"ok": False, "msg": "bind-mount failed (xpin not off, or filesystem read-only): %s" % e,
                      "steps": steps})

    # 6) Start the service
    if do_restart:
        ok, o, e = ssh_ok(("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; " % (SVC, SVC)) +
                          _service_health_command(SVC), timeout=60)
        healthy = ok and _service_is_running(o)
        steps.append({"step": "Restart QtCarServer", "ok": healthy,
                      "detail": (o or e).strip() or "service did not report run state"})
        if not healthy:
            rollback = revert()
            return _done({"ok": False, "msg": "QtCarServer not running stably after patching; Zone A revert executed",
                          "steps": steps, "rollback": rollback})
    elif not deferred:
        # Standalone CLI --no-restart: the service stopped in step 2 must be brought back, not left stopped
        ok, o, e = ssh_ok(("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; " % (SVC, SVC)) +
                          _service_health_command(SVC, initial_wait=3), timeout=60)
        healthy = ok and _service_is_running(o)
        steps.append({"step": "Start QtCarServer (--no-restart: do not leave stopped)", "ok": healthy,
                      "detail": (o or e).strip() or "service did not report run state"})
        if not healthy:
            rollback = revert()
            return _done({"ok": False, "msg": "QtCarServer not running stably after patching; Zone A revert executed",
                          "steps": steps, "rollback": rollback})

    # 6b) GUI guard: also patch the GUI's third copy of mobileDashcamViewerEnabled to always true,
    #     otherwise remoteFeaturesChanged clearSentinels the flag file away (flag file greys out)
    gsteps, gchecks, gok = apply_gui(do_restart=do_restart)
    touched.add(GUI_SVC)
    steps.extend(gsteps)
    checks.extend(gchecks)
    if not gok:
        rollback = revert()
        return _done({"ok": False,
                      "msg": "GUI guard / service health check failed; Zone A revert executed: %s"
                             % ", ".join(s["step"] for s in gsteps if not s["ok"]),
                      "steps": steps, "checks": checks, "rollback": rollback})

    # 7) The flag file must be created after the service is up, or the restart clears it
    ok, o, e = ssh_ok(
        "mkdir -p /tmp/dashcam && printf '\\n' > %s && chown tesla:tesla %s "
        "&& chmod 770 %s && echo created" % (FLAG, FLAG, FLAG), timeout=30)
    steps.append({"step": "Create remote recording flag file", "ok": ok and "created" in o,
                  "detail": (o or e).strip()})

    # 8) Persistent switch (with defer_restart head-unit services are not up yet; write after the unified restart)
    if not deferred:
        ok, o, e = ssh_ok("/usr/local/bin/sdv FEATURE_CamViewerServiceEnabled true && "
                          "/usr/local/bin/sdv GUI_CamViewerServiceEnabled true && echo sdv_ok", timeout=40)
        steps.append({"step": "Persistent switch (sdv)", "ok": ok and "sdv_ok" in (o or ""),
                      "detail": (o or e).strip()[-300:]})
    else:
        steps.append({"step": "Persistent switch (sdv, deferred until after unified restart)", "ok": True, "detail": "deferred"})

    # 9) Live view (Live Camera): remove hermes-livestream's factory gate + GUI_mobileCameraAccessEnabled
    lsteps, lok = apply_live(do_restart=do_restart, defer_restart=defer_restart)
    touched.add(HERMES_SVC)
    steps.extend(lsteps)
    if not lok:
        rollback = revert()
        return _done({"ok": False,
                      "msg": "Live-view part failed; Zone A revert executed: %s"
                             % ", ".join(s["step"] for s in lsteps if not s["ok"]),
                      "steps": steps, "checks": checks, "rollback": rollback})

    bad = [s for s in steps if not s["ok"]]
    if not bad:
        note_state("mcu", True)
    return _done({"ok": not bad,
                  "msg": "Enabled. Fully quit the Tesla App on the phone and reopen it -> Security page -> Dashcam Viewer;"
                         "live view needs sentry mode on + the phone-side LSPosed module"
                         if not bad else "Some steps failed: %s" % ", ".join(s["step"] for s in bad),
                  "steps": steps, "checks": checks})


# ---------------------------------------------------------------- Revert

def revert():
    if not tunnel_up():
        return {"ok": False, "msg": "SSH tunnel not connected"}
    steps = []
    # Restore the GUI side first (before deleting the flag file; otherwise qtcar may delete it again after restart)
    steps.extend(revert_gui())
    steps.extend(revert_live())
    # 'No-flash' shares the same QtCarServer copy with Zone A / full capability unlock; deleting the whole copy below takes it too
    had_noflash = _state_flag("noflash")

    # Unmount QtCarServer's bind-mount: stop the service first (process maps it -> EBUSY), then unmount layer by layer + -l fallback
    ok, o, e = ssh_ok("sv stop %s 2>/dev/null; sleep 2; echo stopped" % SVC, timeout=30)
    steps.append({"step": "Stop QtCarServer", "ok": ok, "detail": (o or e).strip()})
    uok, udet = _umount_all(BINPATH)
    steps.append({"step": "Unmount QtCarServer bind-mount", "ok": uok, "detail": udet})

    cmds = [
        ("Delete patch files", "rm -f %s %s; echo removed" % (PATCHED, NOFLASH_OFF)),
        ("Delete flag files", "rm -f %s %s; echo removed" % (FLAG, FLAG_PHOTO)),
        ("Restore xpin", None),  # via xpin_on(): skip when there is no module
        ("Re-enable stock", ("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; " % (SVC, SVC)) +
                   _service_health_command(SVC)),
        ("Restore config switches", "/usr/local/bin/sdv FEATURE_CamViewerServiceEnabled false; "
                    "/usr/local/bin/sdv GUI_CamViewerServiceEnabled false; echo done"),  # restore is best-effort; missing items do not fail it
    ]
    for name, c in cmds:
        if c is None:
            okx, detx = xpin_on()
            steps.append({"step": name, "ok": okx, "detail": detx[-300:]})
            continue
        ok, o, e = ssh_ok(c, timeout=60)
        steps.append({"step": name, "ok": ok, "detail": (o or e).strip()[-300:]})
    bad = [s for s in steps if not s["ok"]]
    if not bad:
        note_state("mcu", False)
        note_state("live", False)
        if had_noflash:
            note_state("noflash", False)   # copy deleted wholesale; clear the record too
    return {"ok": not bad,
            "msg": "Reverted; head unit back to stock QtCarServer / libQtCarGUI" if not bad
                   else "Revert has unfinished steps: %s" % ", ".join(s["step"] for s in bad),
            "steps": steps}


# ---------------------------------------------------------------- Locate

def locate(binpath):
    """Call qtcarserver.py for local location."""
    py = sys.executable or "python"
    tool = os.path.join(ROOT, "qtcarserver.py")
    try:
        p = subprocess.run([py, tool, "--bin", binpath],
                           capture_output=True, text=True, timeout=120)
        out = (p.stdout or "").strip()
        if p.returncode != 0:
            err = (p.stderr or out).strip()[-600:]
            if "capstone" in err or "elftools" in err:
                err += "\nHint: locating needs capstone + pyelftools; run pip install capstone pyelftools"
            return {"ok": False, "msg": err}
        return json.loads(out)
    except json.JSONDecodeError:
        return {"ok": False, "msg": "Locator tool output cannot be parsed: %s" % (p.stdout or "")[:300]}
    except Exception as e:
        return {"ok": False, "msg": "Locator tool execution failed: %s" % e}


def pull_bin():
    """Pull QtCarServer from the head unit to a local temp directory."""
    if not tunnel_up():
        return {"ok": False, "msg": "SSH tunnel not connected"}
    dst = os.path.join(tempfile.gettempdir(), "QtCarServer")
    args = [_scp_exe(), "-i", _key_path(), "-P", SSH_PORT,
            "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=" + KNOWN_HOSTS,
            "-o", "ConnectTimeout=8", "-o", "BatchMode=yes",
            "%s:%s" % (TARGET, BINPATH), dst]
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=180)
        if p.returncode != 0:
            return {"ok": False, "msg": "Pull failed: %s" % (p.stderr or "").strip()[-300:]}
        sz = os.path.getsize(dst)
        return {"ok": True, "path": dst, "size": sz}
    except Exception as e:
        return {"ok": False, "msg": "Pull failed: %s" % e}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--revert", action="store_true")
    ap.add_argument("--live", action="store_true", help="Live view only (hermes-livestream + camera DV)")
    ap.add_argument("--live-revert", action="store_true", help="Revert live view")
    ap.add_argument("--webcam-full", action="store_true", help="Full camera capability unlock (three libraries, by symbol name)")
    ap.add_argument("--webcam-full-revert", action="store_true", help="Revert full camera unlock")
    ap.add_argument("--noflash", action="store_true", help="No headlight flash on camera open (short-circuit headlightTimerTick)")
    ap.add_argument("--noflash-revert", action="store_true", help="Revert no-flash")
    ap.add_argument("--no-restart", action="store_true")
    ap.add_argument("--locate", action="store_true", help="Pull the head-unit binary and locate offsets")
    ap.add_argument("--bin", help="Path to a QtCarServer already local")
    ap.add_argument("--patches", help="JSON array, custom patch table")
    a = ap.parse_args()

    if a.status:
        emit(status())
    elif a.live:
        st, ok = apply_live(do_restart=not a.no_restart)
        emit({"ok": ok, "steps": st,
              "msg": "Live view enabled (needs sentry mode on; phone needs the LSPosed module + patched.bundle)" if ok
                     else "Live view has failed steps: %s" % ", ".join(s["step"] for s in st if not s["ok"])})
    elif a.live_revert:
        emit({"ok": True, "steps": revert_live(), "msg": "Live view reverted"})
    elif a.webcam_full:
        emit(apply_webcam_full(do_restart=not a.no_restart))
    elif a.webcam_full_revert:
        emit(revert_webcam_full())
    elif a.noflash:
        emit(apply_noflash(do_restart=not a.no_restart))
    elif a.noflash_revert:
        emit(revert_noflash())
    elif a.revert:
        emit(revert())
    elif a.locate:
        if a.bin:
            r = locate(a.bin)
            r["local_bin"] = a.bin
            emit(r)
        else:
            pr = pull_bin()
            if not pr.get("ok"):
                emit(pr); return
            r = locate(pr["path"])
            r["local_bin"] = pr["path"]
            emit(r)
    elif a.apply:
        patches = json.loads(a.patches) if a.patches else None
        emit(apply(patches, do_restart=not a.no_restart))
    else:
        emit({"ok": False, "msg": "One of --status / --apply / --revert / --locate is required"})


if __name__ == "__main__":
    main()
