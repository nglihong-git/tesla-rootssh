#!/usr/bin/env python3
"""Head-unit library patch-group engine (Tesla INFOZ 2026.26.200.11).

vent / theater / drivemodes / otahide / summon / fsd The six groups share the same /home/tesla/car-menu under
copy + bind-mount over the /usr originals, so no group can own a file exclusively: this engine changes only each group's own
few bytes (absolute target values); enabling / reverting one group does not affect the others, and the /usr originals are untouched.

noelon is a different kind: replace the background services that actually exist (keeping hermes-livestream for live view) with sleep stubs + rename parameters in odin's three network scripts (not binaries).

Subcommands:
  --list                 group list (id / title / desc / kind)
  --status [--id ID]     check status (without --id, check all at once)
  --apply  --id ID       enable one group
  --revert --id ID       revert one group
"""
import os
import sys
import json
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mcu_mod  # noqa: E402  reuse the same SSH tunnel
from tesla_groups import GROUPS, BY_ID, FILES, XPIN  # noqa: E402

# ---------------------------------------------------------------- no-elon constants
NOELON_SVCS = [
    "hermes-teleforce", "service-shell", "screenshare", "hermes-grablogs",
    "hermes-eventlogs", "hermes-historylogs",
    "hermes-dynamic-triggers", "data-upload-manager", "canlogs",
    "urgent-canlogs", "gtw-logger", "drmlognotify", "paniclognotify",
    "crashlognotify", "shell-history-monitor", "bwlogger",
]
NE_STUB = "/var/lib/mcu-root-utils/no_elon/disabled.run"
NE_MARK = "#__no_elon_stub__"
ODIN_W = "/home/tesla/car-menu/odin"
ODIN_FILES = [
    ("/opt/odin/odin_bundle/odin_bundle/networks/Common/lib/ICE_INFO_EXECUTE-SCRIPT.py",
     "ICE_INFO_EXECUTE-SCRIPT.py", "inputScript.value", "inputScriptX.value"),
    ("/opt/odin/odin_bundle/odin_bundle/networks/Common/lib/ICE_INFO_SV-COMMAND.py",
     "ICE_INFO_SV-COMMAND.py", "inputAction.value", "inputActionX.value"),
    ("/opt/odin/odin_bundle/odin_bundle/networks/Gen3/lib/CID_EXEC.py",
     "CID_EXEC.py", "path.value", "pathX.value"),
]

ALL_IDS = [g["id"] for g in GROUPS] + ["noelon"]
TITLES = dict([(g["id"], g["title"]) for g in GROUPS])
TITLES["noelon"] = "Disable background services / block remote-execution surface"
DESCS = dict([(g["id"], g["desc"]) for g in GROUPS])
DESCS["noelon"] = ("Replace the run scripts of the background / logging / livestream services that actually exist on the head unit (keeping hermes-livestream for live view)"
                   "with sleep stubs, and rewrite the parameter names in odin's three network scripts,"
                   "so the remote-execution chain stops working.")
KINDS = dict([(g["id"], "lib") for g in GROUPS])
KINDS["noelon"] = "noelon"

# Build detection: tell known builds apart by shared-library size (factory 2026.26.200.11 fsd-cn vs other/stock builds).
# Only used to select the build-aware patch table / skipped entries; the actual bytes are still verified per site via old/new/symbol.
AUTO_SHIFT_DV = "FEATURE_autoshiftDREnabled"
AUTO_SHIFT_ORIG = "/home/tesla/car-menu/drivemodes-autoshift.original"


def _autoshift_apply():
    """Enable the actual D/R auto-shift DataValue and verify it; save its prior value."""
    cmd = (
        "mkdir -p /home/tesla/car-menu || exit 30; "
        "if [ ! -s %s ]; then V=$(/usr/local/bin/ldvs 2>/dev/null | grep -E '^%s,' | head -1 | cut -d, -f2); "
        "case \"$V\" in true|false|0|1) printf '%%s' \"$V\" > %s;; *) echo DV_ORIG_MISSING; exit 31;; esac; fi; "
        "/usr/local/bin/sdv %s true >/dev/null 2>&1 || { echo DV_WRITE_FAILED; exit 32; }; "
        "V=$(/usr/local/bin/ldvs 2>/dev/null | grep -E '^%s,' | head -1 | cut -d, -f2); "
        "[ \"$V\" = true ] || { echo DV_READBACK_FAILED:$V; exit 33; }; echo AUTOSHIFT_ENABLED"
    ) % (AUTO_SHIFT_ORIG, AUTO_SHIFT_DV, AUTO_SHIFT_ORIG, AUTO_SHIFT_DV, AUTO_SHIFT_DV)
    ok, o, e = ssh_ok(cmd, timeout=45)
    return ok and "AUTOSHIFT_ENABLED" in (o or ""), (o or e).strip()


def _autoshift_restore():
    """Restore the exact saved auto-shift value; never guess a default."""
    cmd = (
        "if [ ! -s %s ]; then echo NO_AUTOSHIFT_BACKUP; exit 34; fi; "
        "V=$(cat %s 2>/dev/null); case \"$V\" in true|false|0|1) ;; *) echo BAD_AUTOSHIFT_BACKUP; exit 35;; esac; "
        "/usr/local/bin/sdv %s \"$V\" >/dev/null 2>&1 || { echo DV_RESTORE_FAILED; exit 36; }; "
        "R=$(/usr/local/bin/ldvs 2>/dev/null | grep -E '^%s,' | head -1 | cut -d, -f2); "
        "[ \"$R\" = \"$V\" ] || { echo DV_RESTORE_READBACK_FAILED:$R; exit 37; }; "
        "rm -f %s; echo AUTOSHIFT_RESTORED"
    ) % (AUTO_SHIFT_ORIG, AUTO_SHIFT_ORIG, AUTO_SHIFT_DV, AUTO_SHIFT_DV, AUTO_SHIFT_ORIG)
    ok, o, e = ssh_ok(cmd, timeout=45)
    return ok and "AUTOSHIFT_RESTORED" in (o or ""), (o or e).strip()


PROFILE_FSD_CN = "fsd-cn"
PROFILE_AMD30012 = "amd30012"
PROFILE_DEFAULT = "default"
BUILD_SIZES = {
    PROFILE_FSD_CN: {"CG": 79864856, "CV": 13733768, "CU": 5391480},
    PROFILE_AMD30012: {"CG": 87850936, "CV": 14616344, "CU": 5438072},
}
_PROFILE = PROFILE_DEFAULT


def detect_profile(sizes):
    """Detect the build from copy file sizes; only call it fsd-cn if all known fsd-cn sizes match."""
    sz = {}
    for k, v in (sizes or {}).items():
        try:
            sz[k] = int(str(v).strip())
        except Exception:
            pass
    if not sz:
        return PROFILE_DEFAULT
    for name, known in BUILD_SIZES.items():
        hit = [k for k in sz if k in known and sz[k] == known[k]]
        if hit and all(k not in known or sz[k] == known[k] for k in sz):
            return name
    return PROFILE_DEFAULT


def _refresh_profile(vars_):
    """Read copy sizes and refresh the current build profile; keep the existing value if unreadable."""
    global _PROFILE
    try:
        sizes = _file_sizes(vars_)
    except Exception:
        sizes = {}
    if sizes:
        _PROFILE = detect_profile(sizes)
    return _PROFILE


def _entry_for_build(p, profile=None):
    """Resolve an entry for the build: return (effective entry, skip reason); entry is None when skipped."""
    prof = profile or _PROFILE
    e = dict(p)
    pb = e.pop("per_build", None) or {}
    ov = pb.get(prof)
    if ov is None and prof != PROFILE_DEFAULT and PROFILE_DEFAULT in pb:
        ov = pb.get(PROFILE_DEFAULT)
    if ov:
        e.update(ov)
    if e.get("skip"):
        return None, e.get("skip_reason") or ("safely skipped on build %s" % prof)
    if prof in (p.get("skip_builds") or []):
        return None, p.get("skip_reason") or ("safely skipped on build %s" % prof)
    only = p.get("only_builds")
    if only and prof not in only:
        return None, p.get("skip_reason") or ("only applies to build %s, skipped on current build" % ",".join(only))
    # Strip fields that only carry scheduling notes
    e.pop("per_build", None)
    return e, None


def emit(o):
    print(json.dumps(o, ensure_ascii=False))


def _note_group(gid, on):
    """Record enabled groups so restore.py can replay them in one go after a head-unit reboot (failure does not block the main flow)."""
    try:
        import trs_state
        trs_state.group(gid, on)
    except Exception:
        pass


def tunnel_up():
    return mcu_mod.tunnel_up()


def ssh_ok(cmd, timeout=90):
    return mcu_mod.ssh_ok(cmd, timeout)


def _hexdd(copy_path, off, hexs):
    esc = "".join("\\x" + hexs[i:i + 2] for i in range(0, len(hexs), 2))
    return "printf '%s' | dd of=%s bs=1 seek=%d conv=notrunc 2>/dev/null" % (esc, copy_path, off)


# ---------------------------------------------------------------- Symbol relocation across builds

LAYOUT = "/home/tesla/car-menu/layout.json"   # cached on the head unit:{gid: {"sz": {...}, "n": int, "map": {key: {"off","old"}}}}
_LAYOUT = None                         # this process's cache


def _load_layout():
    ok, o, _ = ssh_ok("cat %s 2>/dev/null" % LAYOUT, timeout=30)
    s = (o or "").strip()
    if not ok or not s:
        return {}
    try:
        v = json.loads(s)
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def _layout():
    global _LAYOUT
    if _LAYOUT is None:
        _LAYOUT = _load_layout()
    return _LAYOUT


def _save_layout(lay):
    global _LAYOUT
    ok, o, e = ssh_ok("mkdir -p %s && printf '%%s' %s > %s && echo ok"
                      % (os.path.dirname(LAYOUT), _q(json.dumps(lay, ensure_ascii=False)), LAYOUT),
                      timeout=30)
    _LAYOUT = lay if ok else None
    return ok


def _invalidate_layout():
    global _LAYOUT
    _LAYOUT = None


def _persist_pairs():
    """(factory library, copy) list for persistent-copy verification (the three shared CG/CV/CU copies)."""
    return [(f["path"], f["copy"]) for f in FILES.values()]


def _pkey(p):
    return "%s|%d|%s" % (p["var"], p["off"], p["old"].lower())


def _bytes_match_target(old, target):
    """Whether the cached old is actually some target patch byte string (identical, or a full prefix of a longer target).

    If same-symbol entries differ in length on an old build (e.g. 4B b001c390 vs 5B b001c39090),
    the old read for the shorter target may just be a prefix of the longer target, which its own new alone cannot reveal.
    """
    old = (old or "").lower()
    target = (target or "").lower()
    if not old or not target:
        return False
    if old == target:
        return True
    n = min(len(old), len(target))
    return n >= 8 and old[:n] == target[:n]


def _entry_same_site(a, b):
    """Whether two patches point at the same function / address range (same var and same symbol, or overlapping address ranges)."""
    if a.get("var") != b.get("var"):
        return False
    if a.get("sym") and b.get("sym") and a["sym"] == b["sym"]:
        return True
    a0, b0 = int(a["off"]), int(b["off"])
    al = max(len(a.get("old") or ""), len(a.get("new") or "")) // 2
    bl = max(len(b.get("old") or ""), len(b.get("new") or "")) // 2
    return a0 < b0 + max(1, bl) and b0 < a0 + max(1, al)


def _entry_conflict(a, b):
    """Same site but different target bytes (including different length / different bytes) -> conflict; they cannot stack or overwrite each other."""
    if not _entry_same_site(a, b):
        return False
    return (a.get("new") or "").lower() != (b.get("new") or "").lower()


def _target_bytes(p):
    """Target byte set: current new plus legacy_new old-version targets.
    Summon limit rose 1000m to 10000m in v1.1.11; legacy bytes still count
    as applied, re-enable upgrades in place."""
    out = [(p.get("new") or "").lower()]
    out += [(x or "").lower() for x in (p.get("legacy_new") or [])]
    return [x for x in out if x]


def _is_new_bytes(p, cur):
    """Whether read bytes already match this entry target, legacy included."""
    return (cur or "").lower() in _target_bytes(p)


def _site_other_entries(gid, p, profile=None):
    """Effective entries in other library patch groups at the same site as p (including targets after layout entry rewriting)."""
    lay = _layout()
    for other in GROUPS:
        oid = other["id"]
        if oid == gid or KINDS.get(oid) != "lib":
            continue
        m = ((lay.get(oid) or {}).get("map") or {})
        for q in other["patches"]:
            qe, _why = _entry_for_build(q, profile)
            if qe is None:
                continue
            hit = m.get(_pkey(q))
            if hit and hit.get("new"):
                qe = dict(qe)
                qe["off"] = int(hit["off"])
                qe["new"] = hit["new"]
            if _entry_same_site(p, qe):
                yield oid, qe


def _conflicting_other_entry(gid, p, profile=None):
    """Return (other_gid, other_entry) if p shares a site with another group but has different target bytes."""
    for oid, q in _site_other_entries(gid, p, profile):
        if _entry_conflict(p, q):
            return oid, q
    return None


def _old_is_patched(gid, p, old, profile=None):
    """Whether the bytes read are already the target patch bytes of this entry or another same-site entry."""
    for t in _target_bytes(p):
        if _bytes_match_target(old, t):
            return True
    for _oid, q in _site_other_entries(gid, p, profile):
        for t in _target_bytes(q):
            if _bytes_match_target(old, t):
                return True
    return False


def _hit_poisoned(p, hit, profile=None, gid=None):
    """Whether the old bytes recorded in layout.json are actually patch target bytes (already patched by this or another group)."""
    old = (hit.get("old") or "").lower()
    if not old:
        return True
    e, _why = _entry_for_build(p, profile)
    targets = _target_bytes(e or p)
    if hit.get("new") and hit.get("new").lower() not in targets:
        targets.append(hit["new"].lower())
    if any(_bytes_match_target(old, t) for t in targets):
        return True
    # Other groups' targets at the same symbol/address (including conflicting targets with different length/bytes) also count as poisoning
    for _oid, q in _site_other_entries(gid, p, profile):
        for t in _target_bytes(q):
            if _bytes_match_target(old, t):
                return True
    return False


def _layout_poisoned(gid, entry, profile=None):
    """Whether this group's cache has an entry with old == target new (possibly poisoned by an earlier patch from this or another group)."""
    m = (entry or {}).get("map") or {}
    for p in BY_ID[gid]["patches"]:
        hit = m.get(_pkey(p))
        if hit and _hit_poisoned(p, hit, profile, gid):
            return True
    return False


def _known_old_for(gid, all_lay, var, off, target, want_len, profile=None, sym=None):
    """Recover the factory old bytes from other groups' known entries, so already-patched copy bytes are not persisted as old.

    Besides 'same offset, same target', also covers the conflict case of same symbol but different target bytes/length:
    another group's entry on the same function can still give that entry point's factory old bytes.
    """
    target = (target or "").lower()
    for other in GROUPS:
        oid = other["id"]
        if oid == gid or KINDS.get(oid) != "lib":
            continue
        kmap = ((all_lay.get(oid) or {}).get("map") or {})
        for q in other["patches"]:
            qe, _why = _entry_for_build(q, profile)
            if qe is None:
                continue
            hit = kmap.get(_pkey(q))
            if hit and _hit_poisoned(q, hit, profile, oid):
                hit = None
            qoff = int(hit["off"]) if hit else int(qe["off"])
            qold = (hit.get("old") if hit else qe.get("old")) or ""
            qnew = (hit.get("new") if hit and hit.get("new") else qe.get("new")) or ""
            if qe.get("var") != var:
                continue
            same_site = qoff == int(off) or (sym and qe.get("sym") == sym)
            if not same_site:
                continue
            qo = qold.lower()
            if len(qo) == want_len and qo != target and not _bytes_match_target(qo, target):
                return qo
    return None


def _eff_patches(gid, profile=None):
    """This group's patch table actually in effect on the current build.

    - first apply per_build overrides / skipped entries per build profile;
    - then use the symbol-relocation results recorded in layout.json (function entries located via .dynsym after a build change).
    """
    g = BY_ID[gid]
    m = ((_layout().get(gid) or {}).get("map") or {})
    out = []
    for p in g["patches"]:
        e, _why = _entry_for_build(p, profile)
        if e is None:
            continue
        hit = m.get(_pkey(p))
        if hit and not _hit_poisoned(p, hit, profile, gid):
            e["off"] = int(hit["off"])
            e["old"] = hit["old"]
            if hit.get("new"):
                # Entry-style relocation (the original entry patches an instruction inside the function body; after a build change it becomes 'ret right at the function entry')
                e["new"] = hit["new"]
            e["reloc"] = True
        out.append(e)
    return out


def _skipped_entries(gid, profile=None):
    """List of this group's entries safely skipped on the current build.

    Entries whose only_builds does not cover the current build are 'this supplement does not exist on this build' and do not count as safely skipped.
    """
    g = BY_ID[gid]
    prof = profile or _PROFILE
    out = []
    for p in g["patches"]:
        e, why = _entry_for_build(p, prof)
        if e is None:
            only = p.get("only_builds")
            if only and prof not in only:
                continue
            out.append({"sub": p.get("sub", ""), "var": p.get("var", ""),
                        "reason": why})
    return out


def _total_for_build(g, profile=None):
    """Total entries of this group on this build (excluding entries whose only_builds lacks the current build)."""
    prof = profile or _PROFILE
    return sum(1 for p in g["patches"]
               if not (p.get("only_builds") and prof not in p["only_builds"]))


def _skipped_summary(skipped, with_reason=False, limit=0):
    """Merge skipped items with the same sub in first-appearance order (duplicates get a xN suffix), avoiding repeated long text being truncated."""
    order = []
    counts = {}
    reasons = {}
    for x in skipped:
        sub = x.get("sub", "")
        if sub not in counts:
            order.append(sub)
            counts[sub] = 0
            reasons[sub] = x.get("reason", "")
        counts[sub] += 1
        if not reasons[sub] and x.get("reason"):
            reasons[sub] = x.get("reason", "")
    parts = []
    for sub in order:
        label = sub + (" x%d" % counts[sub] if counts[sub] > 1 else "")
        if with_reason:
            parts.append("%s (%s)" % (label, reasons[sub]))
        else:
            parts.append(label)
    s = "; ".join(parts)
    return s[:limit] if limit else s


def _entry_shared(a, b):
    """Whether two patches point at the same place with the same target bytes (shared across groups, can stack idempotently).

    Entries for the same exported symbol count as shared even before relocation (different offsets); symbol-less entries are judged by
    var + off + length + old/new.
    """
    if a["var"] != b["var"]:
        return False
    an, bn = (a.get("new") or "").lower(), (b.get("new") or "").lower()
    if an != bn:
        return False
    if a.get("sym") and b.get("sym") and a["sym"] == b["sym"]:
        return True
    if int(a["off"]) != int(b["off"]):
        return False
    return (a.get("old") or "").lower() == (b.get("old") or "").lower()


def _entry_shared_with_other(gid, p, exclude_off=False):
    """Whether this group's entry is shared with other library patch groups (same position, same target bytes)."""
    for other in GROUPS:
        oid = other["id"]
        if oid == gid or KINDS.get(oid) != "lib":
            continue
        for q in _eff_patches(oid):
            if _entry_shared(p, q):
                return True
    return False


def _group_vars(gid, profile=None):
    """Libraries this group may touch on the given build (base entries + vars appearing in that build's per_build overrides).

    profile='*' returns the union over all builds (used to detect the profile after a build change).
    """
    prof = _PROFILE if profile is None else profile
    out = set()
    for p in BY_ID[gid]["patches"]:
        if prof != "*" and p.get("only_builds") and prof not in p["only_builds"]:
            continue
        if p.get("var"):
            out.add(p["var"])
        for pk, ov in (p.get("per_build") or {}).items():
            if not isinstance(ov, dict) or not ov.get("var"):
                continue
            if prof == "*" or pk == prof:
                out.add(ov["var"])
    return sorted(out)


def _enabled_groups_state():
    """Read the enabled groups recorded in /home/tesla/.trs_state.json (empty set on failure)."""
    try:
        import trs_state
        g = trs_state.get().get("groups") or []
        if isinstance(g, list):
            return set(x for x in g if isinstance(x, str))
    except Exception:
        pass
    return set()


def _unique_entry_indices(gid, eff=None):
    """Indexes of this group's unique entries, shared with no other group."""
    eff = eff if eff is not None else _eff_patches(gid)
    return [i for i, q in enumerate(eff) if not _entry_shared_with_other(gid, q)]


def _other_engaged(other_gid, d):
    """Whether another group has its own unique entries in patched state (same semantics as _classify).

    Cross-group shared bytes cannot show who patched them, so they are not evidence that group itself is enabled;
    only unique entries being new proves the group is in effect.
    """
    eff = _eff_patches(other_gid)
    for i in _unique_entry_indices(other_gid, eff):
        q = eff[i]
        cur = (d.get("bt", {}).get("%s_%d" % (other_gid, i)) or "").lower()
        if cur == (q.get("new") or "").lower():
            return True
    return False


def _all_entries_new(gid, d):
    eff = _eff_patches(gid)
    if not eff:
        return False
    for i, q in enumerate(eff):
        cur = (d.get("bt", {}).get("%s_%d" % (gid, i)) or "").lower()
        if cur != (q.get("new") or "").lower():
            return False
    return True


def _other_uses_shared(other_gid, d, enabled_groups):
    """Whether another group still needs a byte shared with this revert.

    - normal group (has unique entries): only check whether its own unique entries are patched (new),
      so cross-group shared bytes written by a third group cannot false-trigger it;
    - pure-union group (all effective entries shared with other groups, e.g. a legacy duplicate group):
      bytes alone cannot show who patched them, so trs_state must explicitly record the group as enabled and on disk
      all of the group's effective entries must be new before it counts as in use, so a stale .trs_state.json cannot wrongly block a revert.
    """
    eff = _eff_patches(other_gid)
    if not eff:
        return False
    if _unique_entry_indices(other_gid, eff):
        return _other_engaged(other_gid, d)
    return bool(enabled_groups) and other_gid in enabled_groups and _all_entries_new(other_gid, d)


def _file_sizes(vars_):
    # Factory library first: when not mounted, trust the factory library's size (the /home persistent copy may be a stale copy left by old firmware,
    # so its size must not be used to detect the build); when mounted, stat on the original path sees the mounted copy anyway.
    # Only fall back to copy sizes when the factory file is unreadable (build can still be detected before copies exist).
    cmd = "; ".join("printf '%%s %%s\\n' %s \"$(stat -c %%s %s 2>/dev/null || stat -c %%s %s 2>/dev/null)\""
                    % (v, FILES[v]["path"], FILES[v]["copy"])
                    for v in vars_)
    ok, o, _ = ssh_ok(cmd, timeout=30)
    out = {}
    for line in (o or "").splitlines():
        part = line.split()
        if len(part) == 2:
            out[part[0]] = part[1]
    return out


def _ensure_layout(gid, vars_, force=False):
    """When built-in offsets do not match, relocate sym-bearing entries via `.dynsym` and cache the result in layout.json.

    Return (relocated_count, notes). Does not touch file contents (locate only); the real check happens after _probe.
    force=True: ignore the old cache in layout.json and recompute (stale cache, e.g. firmware changed back).
    """
    global _PROFILE
    g = BY_ID[gid]
    all_lay = dict(_layout())
    cur = all_lay.get(gid) or {}
    sizes = _file_sizes(vars_)
    if sizes:
        _PROFILE = detect_profile(sizes)
    prof = _PROFILE
    if cur and cur.get("sz") == sizes and not force:
        return int(cur.get("n") or 0), []
    m = {}
    notes = []
    layc = {}
    for p in g["patches"]:
        e, _why = _entry_for_build(p, prof)
        if e is None:
            continue
        sym = e.get("sym")
        if not sym:
            continue
        var = e["var"]
        copy = FILES[var]["copy"]
        if var not in layc:
            layc[var] = mcu_mod._elf_layout(copy)
        lay = layc[var]
        if lay is None:
            continue
        need = max(32, (len(e["old"]) + 1) // 2)
        r, err = mcu_mod._sym_off(copy, lay, sym, n=need)
        if r is None:
            notes.append("%s: %s" % (sym, err))
            continue
        if r["off"] == e["off"]:
            continue
        entry_new = e.get("entry_new")
        if entry_new:
            # Instruction patches inside a function body (e.g. otahide's 3 status expressions) cannot be found at the original offsets on a new build;
            # but the function itself has an exported symbol -> switch to ret right at the function entry (equivalent to 'this update simply never happens').
            # When the built-in offsets already match, keep the built-in instruction-level patch; do not change behavior.
            aoff = mcu_mod._rd(copy, e["off"], len(e["old"]) // 2)
            if aoff is not None and aoff.hex() in (e["old"].lower(), e["new"].lower()):
                continue
            n = len(entry_new) // 2
            old = (r["old"] or "")[:n * 2]
            if len(old) != n * 2:
                notes.append("%s: entry bytes too short" % sym)
                continue
            tmp_e = dict(e)
            tmp_e["new"] = entry_new
            if _old_is_patched(gid, tmp_e, old, prof):
                rec = _known_old_for(gid, all_lay, var, r["off"], entry_new, n * 2, prof, sym=sym)
                if not rec:
                    notes.append("%s: copy already holds target/conflicting patch bytes (possibly patched by another group); entry old bytes not cached" % sym)
                    continue
                old = rec
            m[_pkey(p)] = {"off": r["off"], "old": old, "new": entry_new}
            continue
        raw_old = (r["old"] or "")
        # Only accept entry bytes long enough to cover this entry's old (_probe reads only len(new) bytes to compare,
        # reading short would never match; entries in one group have different old lengths, so validate per entry)
        if len(raw_old) < len(e["old"]):
            notes.append("%s: entry bytes too short (need %d bytes, got %d)"
                         % (sym, len(e["old"]) // 2, len(raw_old) // 2))
            continue
        old = raw_old[:len(e["old"])]
        if _old_is_patched(gid, e, old, prof):
            rec = _known_old_for(gid, all_lay, var, r["off"], e["new"], len(e["old"]), prof, sym=sym)
            if not rec:
                notes.append("%s: copy already holds target/conflicting patch bytes (possibly patched by another group); old bytes not cached" % sym)
                continue
            old = rec
        m[_pkey(p)] = {"off": r["off"], "old": old}
    all_lay[gid] = {"sz": sizes, "n": len(m), "map": m}
    _save_layout(all_lay)
    return len(m), notes


def _reloc_if_unknown(ids, d):
    """When built-in offsets do not match (build changed) and the layout cache is lost, recompute relocation via .dynsym.

    layout.json lives in /home/tesla/car-menu on the head unit (persistent /home partition). Once lost,
    `_eff_patches` has only built-in offsets left -> status shows unknown everywhere and revert cannot recognize already-patched
    bytes. So on seeing unknown, force-recompute for sym-bearing groups (.dynsym is cached in-process, fast),
    then probe again. Return (d, notes).
    """
    lay = _layout()
    todo = []
    for gid in ids:
        if KINDS[gid] != "lib":
            continue
        g = BY_ID[gid]
        # Use _eff_patches: syms in per_build (fsd-cn) must also be able to trigger relocation
        if not any(p.get("sym") for p in _eff_patches(gid)):
            continue
        cur = lay.get(gid) or {}
        poisoned = _layout_poisoned(gid, cur)
        if _classify(g, d) != "unknown" and not poisoned:
            continue
        vars_ = _group_vars(gid)
        cur_sz = {v: d["sz"][v] for v in vars_ if d["sz"].get(v)}
        # Do not relocate while copies are not all built yet (stat cannot read sizes): otherwise _ensure_layout would persist a
        # cache with empty sz and lock out the real relocation later
        if len(cur_sz) != len(vars_):
            continue
        # Only recompute when 'cache missing' or 'this group's library sizes no longer match now (build changed)';
        # with a valid cache, unknown really means a different build / tampering; do not recompute on every status and waste time
        if not cur or cur.get("sz") != cur_sz or poisoned:
            todo.append(gid)
    if not todo:
        return d, []
    notes = []
    for gid in todo:
        vars_ = _group_vars(gid)
        n, nt = _ensure_layout(gid, vars_, force=True)
        notes.append("%s: relocated %d site(s)%s" % (gid, n, ("; " + "; ".join(nt[:2])) if nt else ""))
    d2, _ = _probe(ids)
    return (d2 if d2 is not None else d), notes


# ---------------------------------------------------------------- Probe (fetch everything in one ssh)

def _probe(ids, _cleanup_rounds=0, profile=None):
    """Fetch the bytes and mount state all groups need in one ssh. Return (dict, err).

    Also brings back what normalization checks need (factory library size:mtime fingerprints, orig_meta.json,
    old-path /var/car-menu leftovers/mounts): on finding stale copies (cross-firmware OTA) or old-path leftovers,
    clean up / rebuild first, then probe again, so status is not misreported from old-firmware copy bytes.
    Also detects the build profile by size (stock / fsd-cn): if the detected profile differs from the one used to fetch BT bytes this time,
    probe again under the new profile, so d['bt'] and _PROFILE do not get out of sync.
    """
    global _LAYOUT
    global _PROFILE
    prof = profile or _PROFILE
    lib_ids = [i for i in ids if KINDS[i] == "lib"]
    vars_ = sorted({v for i in lib_ids for v in _group_vars(i, prof)})
    lines = ["echo __B__"]
    for var in vars_:
        f = FILES[var]
        lines.append("printf 'SZ %%s %%s\\n' %s \"$(stat -c %%s %s 2>/dev/null)\""
                     % (var, f["copy"]))
        lines.append("printf 'OG %%s %%s\\n' %s \"$(stat -c %%s %s 2>/dev/null)\""
                     % (var, f["path"]))
        lines.append("printf 'OM %%s %%s\\n' %s \"$(stat -c %%Y %s 2>/dev/null)\""
                     % (var, f["path"]))
        lines.append("printf 'MT %%s %%s\\n' %s \"$(awk -v t=%s '$2==t{print 1}' /proc/mounts "
                     "2>/dev/null)\"" % (var, f["path"]))
    if lib_ids:
        lines.append("printf 'XP %%s\\n' \"$(cat %s 2>/dev/null || echo NA)\"" % XPIN)
    for gid in lib_ids:
        for i, p in enumerate(_eff_patches(gid, prof)):
            n = len(p["new"]) // 2
            lines.append("printf 'BT %%s %%s %%s\\n' %s %d \"$(od -An -tx1 -j %d -N %d %s "
                         "2>/dev/null | tr -d ' \\n')\""
                         % (gid, i, p["off"], n, FILES[p["var"]]["copy"]))
    if "noelon" in ids:
        lines.append("printf 'NS %%s\\n' \"$(grep -l '%s' /etc/sv/*/run 2>/dev/null | wc -l "
                     "| tr -d ' ')\"" % NE_MARK)
        lines.append("printf 'NT %%s\\n' \"$(for s in %s; do [ -f /etc/sv/$s/run ] "
                     "&& echo x; done | wc -l | tr -d ' ')\"" % " ".join(NOELON_SVCS))
        lines.append("printf 'NK %%s\\n' \"$([ -f %s ] && echo 1)\"" % NE_STUB)
        for _, base, _o, new in ODIN_FILES:
            lines.append("printf 'NO %%s %%s %%s\\n' %s \"$(grep -c '%s' %s/%s 2>/dev/null)\" "
                         "\"$(grep -c '%s' %s 2>/dev/null)\""
                         % (base, new, ODIN_W, base, new,
                            [x[0] for x in ODIN_FILES if x[1] == base][0]))
    lines.append("echo __MI0__")
    lines.append("cat /proc/self/mountinfo 2>/dev/null")
    lines.append("echo __MI0E__")
    lines.append("printf 'LD %s\\n' \"$([ -e /var/car-menu ] && echo 1 || echo 0)\"")
    lines.append("echo __MB__")
    lines.append("cat %s 2>/dev/null" % mcu_mod.ORIG_META)
    lines.append("echo")
    lines.append("echo __ME__")
    lines.append("echo __E__")
    ok, o, e = ssh_ok("; ".join(lines), timeout=120)
    if not ok or "__B__" not in o:
        return None, (e or "no output")
    body = o.split("__B__", 1)[1].split("__E__", 1)[0]
    meta_txt = ""
    if "__MB__" in body and "__ME__" in body:
        meta_txt = body.split("__MB__", 1)[1].split("__ME__", 1)[0]
        body = body.split("__MB__", 1)[0]
    mi_txt = mcu_mod._marker_text(body, "__MI0__", "__MI0E__")
    if mi_txt is not None:
        body = body.split("__MI0__", 1)[0] + body.split("__MI0E__", 1)[1]

    d = {"sz": {}, "og": {}, "om": {}, "mt": {}, "bt": {}, "no": {},
         "meta": mcu_mod._parse_orig_meta(meta_txt),
         "legacy_mounts": (mcu_mod.legacy_mount_targets(mi_txt)
                           if mi_txt is not None else []),
         "legacy_dir": False}
    for line in body.splitlines():
        p = line.split()
        if not p:
            continue
        tag = p[0]
        if tag == "SZ" and len(p) >= 3:
            d["sz"][p[1]] = p[2]
        elif tag == "OG" and len(p) >= 3:
            d["og"][p[1]] = p[2]
        elif tag == "OM" and len(p) >= 3:
            d["om"][p[1]] = p[2]
        elif tag == "MT" and len(p) >= 3:
            d["mt"][p[1]] = p[2]
        elif tag == "BT" and len(p) >= 4:
            d["bt"]["%s_%s" % (p[1], p[2])] = p[3] if p[3] != "-" else ""
        elif tag == "XP" and len(p) >= 2:
            d["xpin"] = p[1]
        elif tag == "NS" and len(p) >= 2:
            d["n_stub"] = p[1]
        elif tag == "NT" and len(p) >= 2:
            d["n_target"] = p[1]
        elif tag == "NK" and len(p) >= 2:
            d["stub_file"] = p[1]
        elif tag == "NO" and len(p) >= 4:
            d["no"][p[1]] = (p[2], p[3])
        elif tag == "LD" and len(p) >= 2:
            d["legacy_dir"] = p[1] == "1"
    if _cleanup_rounds < 2:
        stale_info = []
        if vars_:
            infos = []
            for var in vars_:
                f = FILES[var]
                og = d["og"].get(var) or ""
                om = d["om"].get(var) or ""
                fp = ("%s:%s" % (og, om)) if (og and om) else ""
                infos.append({"orig": f["path"], "copy": f["copy"], "fp": fp,
                              "exists": bool(d["sz"].get(var)),
                              "mounted": bool(d["mt"].get(var))})
            for orig, copy in mcu_mod.stale_copies(infos, d["meta"]):
                fp = next((x["fp"] for x in infos if x["orig"] == orig), "")
                stale_info.append({"orig": orig, "copy": copy, "fp": fp})
        legacy_need = bool(d["legacy_mounts"]) or bool(d["legacy_dir"])
        if stale_info or legacy_need:
            if legacy_need:
                mcu_mod.legacy_cleanup()
            if stale_info:
                mcu_mod.cleanup_stale_copies(
                    stale_info, d["meta"], (LAYOUT, mcu_mod.GUI_GUARD, mcu_mod.NOFLASH_OFF))
                _LAYOUT = None
                mcu_mod._DYN_CACHE.clear()
            # Probe again after cleanup (old mounts / stale copies cleared)
            return _probe(ids, _cleanup_rounds=_cleanup_rounds + 1)

    # Build detection: factory library first, factory sizes while copies do not exist yet; if the detected profile differs from the one used
    # to fetch BT bytes this time (e.g. just rebooted, caller did not _refresh_profile first), BT offsets/indexes
    # were generated under the old profile, so probe again under the new profile to keep d['bt'] and _PROFILE in sync
    sizes = {}
    for var in vars_:
        # Factory library sizes first (the /home copy may be a stale copy from old firmware; its size must not identify the build)
        val = d["og"].get(var) or d["sz"].get(var) or ""
        if val:
            sizes[var] = val
    if sizes:
        detected = detect_profile(sizes)
        _PROFILE = detected
        if profile is None and detected != prof:
            return _probe(ids, profile=detected)
    return d, ""


def _classify(g, d, enabled_groups=None):
    """off / on / staged / partial / unknown

    When an entry is shared across groups, disk bytes alone cannot prove this group is applied:
    - group with unique entries: all unique entries old means off (shared bytes were patched by another group; no false report);
      all unique entries new and shared entries all new is required for on;
    - pure-union group (all entries shared with other groups): requires
      trs_state recording this group as enabled and all entries new to count as on/partial, otherwise treated as off.
    """
    gid = g["id"]
    pats = _eff_patches(gid)
    if not pats:
        return "off"
    uniq, shared = [], []
    for i, p in enumerate(pats):
        cur = (d["bt"].get("%s_%d" % (gid, i)) or "").lower()
        if cur == p["new"].lower():
            st = "new"
        elif cur == p["old"].lower():
            st = "old"
        else:
            st = "unknown"
        (shared if _entry_shared_with_other(gid, p) else uniq).append(st)
    if "unknown" in uniq or "unknown" in shared:
        return "unknown"
    if not uniq:
        if enabled_groups is not None and gid not in enabled_groups:
            return "off"
        if shared and all(x == "new" for x in shared):
            return "on"
        if shared and all(x == "old" for x in shared):
            return "off"
        return "partial"
    if all(x == "new" for x in uniq):
        if shared and not all(x == "new" for x in shared):
            return "partial"
        return "on"
    if any(x == "new" for x in uniq):
        return "partial"
    return "off"


def _state_lib(gid, d, enabled_groups=None):
    g = BY_ID[gid]
    st = _classify(g, d, enabled_groups)
    eff = _eff_patches(gid)
    skipped = _skipped_entries(gid)
    vars_ = sorted({p["var"] for p in eff}) if eff else sorted({p["var"] for p in g["patches"]})
    mounted = all(bool(d["mt"].get(v)) for v in vars_)
    if st == "on" and not mounted:
        st = "staged"
    out = {"state": st, "patches": len(eff), "total_patches": _total_for_build(g),
           "vars": vars_, "mounted": mounted,
           "xpin_off": d.get("xpin") in ("0", "NA")}  # NA = no xpin module, equivalent to off
    if skipped:
        out["skipped"] = skipped
    return out


def _state_noelon(d):
    n = int(d.get("n_stub") or 0)
    total = int(d.get("n_target") or 0)
    odin_done = True
    for _, base, _o, _n in ODIN_FILES:
        cur, orig = d["no"].get(base, ("0", "0"))
        if (cur or "0") in ("0", ""):
            odin_done = False
    if total > 0 and n >= total and odin_done:
        st = "on"
    elif n == 0 and not odin_done:
        st = "off"
    else:
        st = "partial"
    return {"state": st, "patches": total + len(ODIN_FILES), "svc_stubbed": n,
            "svc_total": total, "odin_patched": odin_done, "mounted": st == "on"}


def status(ids):
    if not tunnel_up():
        return {"ok": False, "msg": "SSH tunnel not connected (do step 1, USB-drive Root, first, then start the service)"}
    lib_vars = sorted({v for i in ids if KINDS[i] == "lib" for v in _group_vars(i, "*")})
    if lib_vars:
        _refresh_profile(lib_vars)
    d, err = _probe(ids)
    if d is None:
        return {"ok": False, "msg": "Failed to read head-unit state: %s" % err}
    d, rnotes = _reloc_if_unknown(ids, d)   # layout cache lost (build changed) -> recompute
    lib_ids = [i for i in ids if KINDS[i] == "lib"]
    miss = []
    for var in sorted({v for i in lib_ids for v in _group_vars(i)}):
        if d["og"].get(var) in (None, "", "0"):
            miss.append("Cannot find %s" % FILES[var]["path"])
    out = {"ok": True, "xpin_off": d.get("xpin") in ("0", "NA"), "missing": miss, "groups": {}}
    enabled_groups = None
    for gid in lib_ids:
        eff = _eff_patches(gid)
        if eff and not _unique_entry_indices(gid, eff):
            enabled_groups = _enabled_groups_state()
            break
    for gid in ids:
        out["groups"][gid] = (_state_lib(gid, d, enabled_groups)
                              if KINDS[gid] == "lib" else _state_noelon(d))
    reloc = {}
    for gid in lib_ids:
        n = int(((_layout().get(gid) or {}).get("n")) or 0)
        if n:
            reloc[gid] = n
    if reloc:
        out["relocated"] = reloc  # build changed: number of this group's entries relocated via .dynsym
    if rnotes:
        out["reloc_notes"] = rnotes
    return out


# ---------------------------------------------------------------- Enable (library group)

def apply_lib(gid, restart=True):
    g = BY_ID[gid]
    steps = []
    vars_ = sorted({p["var"] for p in g["patches"]})
    mounted_vars = []

    if gid == "drivemodes":
        # FEATURE_autoshiftDREnabled also triggers configuration processing;
        # require the same no-restart guard used by EAP/A camera changes.
        guard = status(["summon"])
        summon = guard.get("groups", {}).get("summon", {}) if guard.get("ok") else {}
        if summon.get("state") != "on" or not summon.get("mounted"):
            return {"ok": False,
                    "msg": "Auto-shift not enabled: first enable and confirm the summon 'no auto-restart on config change' patch is mounted",
                    "steps": [{"step": "summon restart-protection precheck", "ok": False,
                               "detail": "state=%s mounted=%s" % (summon.get("state"), summon.get("mounted"))}],
                    "services": []}

    def _svcs():
        return sorted({FILES[v]["svc"] for v in mounted_vars})

    # First refresh the build profile and check for applicable entries: if the whole group is safely skipped (e.g. summon on fsd-cn),
    # return immediately; do not turn off xpin or copy tens of MB of copies, avoiding orphan lib*.patch files
    _refresh_profile(_group_vars(gid, "*"))
    vars_ = _group_vars(gid)
    pats = _eff_patches(gid)
    skipped = _skipped_entries(gid)
    if not pats:
        if skipped:
            steps.append({"step": "Safely skipped %d item(s) on this build" % len(skipped), "ok": True,
                          "detail": _skipped_summary(skipped, with_reason=True, limit=300)})
        return {"ok": False, "all_skipped": True, "steps": steps, "skipped": skipped,
                "msg": "This group has no applicable patch entries on this build (all safely skipped); aborted"}

    ok, det, _skipped = mcu_mod.xpin_off()
    steps.append({"step": "Turn off xpin", "ok": ok, "detail": det})
    if not ok:
        return {"ok": False, "msg": "Failed to turn off xpin: %s" % det, "steps": steps, "services": []}

    # Safe moment: clear old /var/car-menu + verify /home persistent copies match the current /usr firmware
    # (after an OTA upgrade, old-firmware copies must not be reused, or an old .so would overlay the new firmware)
    lg = mcu_mod.legacy_cleanup()
    if lg.get("mounts") or lg.get("removed") or not lg.get("ok"):
        steps.append({"step": "Clean up old path /var/car-menu", "ok": bool(lg.get("ok")),
                      "detail": lg.get("detail") or ""})
        if not lg.get("ok"):
            return {"ok": False, "msg": "Failed to clean up old path /var/car-menu: %s"
                    % (lg.get("detail") or ""), "steps": steps, "services": []}
    sc = mcu_mod.sync_copies(_persist_pairs(),
                             (LAYOUT, mcu_mod.GUI_GUARD, mcu_mod.NOFLASH_OFF))
    if sc.get("stale"):
        steps.append({"step": "Clean up stale library patch copies (firmware changed; rebuild from current factory libraries)",
                      "ok": bool(sc.get("ok")), "detail": sc.get("detail") or ""})
        if not sc.get("ok"):
            return {"ok": False, "msg": "Failed to clean up stale copies: %s"
                    % (sc.get("detail") or ""), "steps": steps, "services": []}
        _invalidate_layout()
        mcu_mod._DYN_CACHE.clear()

    # Copy from stock only if the copy does not exist (the same copy is reused afterwards, six groups stacking)
    ens = ["mkdir -p /home/tesla/car-menu"]
    for var in vars_:
        f = FILES[var]
        ens.append("[ -f %s ] || { cp -f %s %s && chmod 644 %s; }"
                   % (f["copy"], f["path"], f["copy"], f["copy"]))
    ok, o, e = ssh_ok("; ".join(ens), timeout=180)
    steps.append({"step": "Prepare copies (%s)" % " / ".join(vars_), "ok": ok,
                  "detail": (o or e).strip()[:200]})
    if not ok:
        return {"ok": False, "msg": "Failed to copy copies: %s" % e, "steps": steps, "services": []}
    mcu_mod.record_copy_meta(sc)

    # Check each site: must be either 'stock' or 'already patched'; a mismatch means the build changed -> relocate via .dynsym and check again
    d, err = _probe([gid])
    if d is None:
        return {"ok": False, "msg": "Failed to read copies: %s" % err, "steps": steps, "services": []}
    pats = _eff_patches(gid)
    skipped = _skipped_entries(gid)

    def _bad(ps):
        out = []
        for i, p in enumerate(ps):
            cur = (d["bt"].get("%s_%d" % (gid, i)) or "").lower()
            if cur != p["old"].lower() and cur != p["new"].lower():
                out.append("%s@%d expected %s or %s, got %s"
                           % (p["var"], p["off"], p["old"], p["new"], cur or "empty"))
        return out

    bad = _bad(pats)
    if bad and any(p.get("sym") for p in pats):
        # Built-in offsets do not match: either the build changed (fsd-cn) or the last relocation cache expired
        # (head unit flashed back to the original build) -> always force-recompute (.dynsym is cached, purely local lookup, fast)
        nrel, notes = _ensure_layout(gid, vars_, force=True)
        pats = _eff_patches(gid)
        skipped = _skipped_entries(gid)
        d_new, _ = _probe([gid])
        if d_new is not None:
            d = d_new
        bad = _bad(pats)
        steps.append({"step": "Relocate via .dynsym (build changed)", "ok": not bad,
                      "detail": "relocated %d site(s)%s" % (nrel, ("; " + "; ".join(notes[:2])) if notes else "")})
    if bad:
        nosym = sum(1 for p in pats if not p.get("sym"))
        return {"ok": False, "steps": steps,
                "msg": ("%d site(s) have unexpected bytes (different firmware version). Of this group's %d site(s), %d have no exported symbol and"
                        "cannot be relocated via .dynsym; this build still needs adaptation; aborted" % (len(bad), len(pats), nosym))
                       if nosym else
                       ("%d site(s) have unexpected bytes and still do not match after .dynsym relocation; aborted" % len(bad)),
                "services": [],
                "checks": [{"id": k + 1, "expect": b, "got": "", "ok": False}
                           for k, b in enumerate(bad[:8])]}

    if not pats:
        return {"ok": False, "all_skipped": True, "steps": steps, "skipped": skipped,
                "msg": "This group has no applicable patch entries on this build (all safely skipped); aborted"}
    if skipped:
        steps.append({"step": "Safely skipped %d item(s) on this build" % len(skipped), "ok": True,
                      "detail": _skipped_summary(skipped, with_reason=True, limit=300)})
    conflicts = []
    for p in pats:
        hit = _conflicting_other_entry(gid, p, _PROFILE)
        if hit:
            oid, q = hit
            conflicts.append("%s@%d (this group %s vs group %s %s)"
                             % (p["var"], p["off"], p["new"], oid, q.get("new")))
    if conflicts:
        return {"ok": False, "steps": steps,
                "msg": "This group's patches conflict at the same site with other library patch groups (different target bytes); aborted to avoid breaking the instruction stream: "
                       + "; ".join(conflicts[:3])}
    cmds = [_hexdd(FILES[p["var"]]["copy"], p["off"], p["new"]) for p in pats]
    ok, o, e = ssh_ok(" && ".join(cmds), timeout=90)
    steps.append({"step": "Write patches (%d site(s))" % len(pats), "ok": ok,
                  "detail": (o or e).strip()[-200:]})
    if not ok:
        return {"ok": False, "msg": "Failed to write patches: %s" % e, "steps": steps, "services": []}

    d2, err2 = _probe([gid])
    checks = []
    if d2 is not None:
        for i, p in enumerate(pats):
            got = (d2["bt"].get("%s_%d" % (gid, i)) or "").lower()
            checks.append({"id": i + 1, "expect": p["new"].lower(), "got": got,
                           "ok": got == p["new"].lower()})
    allok = bool(checks) and all(x["ok"] for x in checks)
    steps.append({"step": "Read-back verification", "ok": allok,
                  "detail": "%d/%d site(s) match" % (sum(1 for x in checks if x["ok"]), len(checks))})
    if not allok:
        return {"ok": False, "msg": "Read-back bytes do not match; aborted (not mounted)", "steps": steps,
                "checks": checks, "services": []}

    if gid == "drivemodes":
        dv_ok, dv_detail = _autoshift_apply()
        steps.append({"step": "Enable auto D/R shift DataValue and read back", "ok": dv_ok,
                      "detail": dv_detail})
        if not dv_ok:
            rollback = revert_lib(gid)
            return {"ok": False, "msg": "Auto-shift DataValue did not take effect; this group's patches reverted",
                    "steps": steps, "rollback": rollback, "services": []}

    for var in vars_:
        f = FILES[var]
        # If the same copy (same inode) is already mounted, do not stack another layer; if another source is mounted (old /var/car-menu / rebuilt copy),
        # unmount it first, then switch to the new copy; if remount,bind,exec fails, roll back the layer just mounted (see mcu_mod.mount_copy_cmd)
        ok, o, e = ssh_ok(mcu_mod.mount_copy_cmd(f["path"], f["copy"]), timeout=90)
        steps.append({"step": "bind-mount %s" % var, "ok": ok and "mounted" in o,
                      "detail": (o or e).strip()})
        if not (ok and "mounted" in o):
            return {"ok": False, "msg": "bind-mount failed (xpin not off, or read-only): %s" % e,
                    "steps": steps, "services": _svcs()}
        mounted_vars.append(var)

    if restart:
        for svc in sorted({FILES[v]["svc"] for v in vars_}):
            ok, o, e = ssh_ok(("sv restart %s 2>/dev/null || sv start %s 2>/dev/null; " % (svc, svc)) +
                              mcu_mod._service_health_command(svc), timeout=90)
            healthy = ok and mcu_mod._service_is_running(o)
            steps.append({"step": "Restart %s" % svc, "ok": healthy,
                          "detail": (o or e).strip() or "service did not report run state"})
            if not healthy:
                rollback = revert_lib(gid)
                return {"ok": False, "msg": "%s service not running stably after patching; this group reverted" % svc,
                        "steps": steps, "rollback": rollback, "services": _svcs()}

    _note_group(gid, True)
    msg = "Enabled '%s'. Mounts are lost on head-unit reboot; come back to this page and re-run." % TITLES[gid]
    if skipped:
        msg += " Safely skipped %d item(s) on this build: %s" % (
            len(skipped), _skipped_summary(skipped))
    return {"ok": True, "msg": msg,
            "steps": steps, "checks": checks, "skipped": skipped,
            "services": _svcs()}


# ---------------------------------------------------------------- Revert (library group)

def revert_lib(gid):
    g = BY_ID[gid]
    steps = []
    _refresh_profile(_group_vars(gid, "*"))
    vars_ = _group_vars(gid)
    d, err = _probe([gid])
    if d is None:
        return {"ok": False, "msg": "Failed to read copies: %s" % err, "steps": steps}
    d, rnotes = _reloc_if_unknown([gid], d)   # build changed + cache lost -> recompute before recognizing bytes
    if rnotes:
        steps.append({"step": "Relocate via .dynsym (build changed)", "ok": True, "detail": "; ".join(rnotes)[:200]})
    skipped = _skipped_entries(gid)
    if skipped:
        steps.append({"step": "Safely skipped %d item(s) on this build" % len(skipped), "ok": True,
                      "detail": _skipped_summary(skipped, limit=200)})

    # Probe other groups' state first (to judge whether shared bytes are still needed by another group)
    others = [x for x in ALL_IDS if KINDS[x] == "lib" and x != gid]
    d2, _ = _probe(others) if others else ({"bt": {}}, "")
    if d2 is None:
        d2 = {"bt": {}}
    enabled_groups = _enabled_groups_state()

    cmds = []
    kept = 0
    pats = _eff_patches(gid)
    for i, p in enumerate(pats):
        cur = (d["bt"].get("%s_%d" % (gid, i)) or "").lower()
        if cur != p["new"].lower():
            continue
        # Cross-group shared entry: only another group that 'also shares this byte' can depend on it;
        # if that group still has its own patched entries (it still needs this byte), keep it unrestored,
        # so reverting group A does not wipe group B's patch too
        shared_others = [oid for oid in others
                         if any(_entry_shared(p, q) for q in _eff_patches(oid))]
        if shared_others and any(_other_uses_shared(oid, d2, enabled_groups)
                                 for oid in shared_others):
            kept += 1
            continue
        cmds.append(_hexdd(FILES[p["var"]]["copy"], p["off"], p["old"]))
    if cmds:
        ok, o, e = ssh_ok(" && ".join(cmds), timeout=90)
        steps.append({"step": "Restore stock bytes (%d site(s))" % len(cmds), "ok": ok,
                      "detail": (o or e).strip()[-200:]})
        if not ok:
            return {"ok": False, "msg": "Failed to restore stock bytes: %s" % (e or o), "steps": steps}
    else:
        steps.append({"step": "Restore stock bytes", "ok": True,
                      "detail": "no independent patch bytes of this group remain" if not kept else "none"})
    if kept:
        steps.append({"step": "Keep shared patch bytes (%d site(s))" % kept, "ok": True,
                      "detail": "still used by other library patch groups; not restored"})

    # Re-probe other groups after the restore write: pre-restore d2 holds old bytes, and judging 'still' from it directly would always be true,
    # so with only this group enabled, revert would keep the mount forever and never clean up the copy
    d_after = d2
    if cmds and others:
        d_after2, _ = _probe(others)
        if d_after2 is not None:
            d_after = d_after2

    # Another group still uses this copy -> keep the mount; none -> unmount + delete the copy
    gui_guard = mcu_mod.gui_guard_active()   # the Zone A sentinel-replay GUI guard also uses the CG copy
    wf = mcu_mod.webcam_full_active()        # 'full capability unlock' also uses the CG/CV copies
    for var in vars_:
        still = (var == "CG" and gui_guard) or (wf and var in ("CG", "CV"))
        for gid2 in others:
            # on a build change (fsd-cn), use _eff_patches for the real offsets after symbol relocation
            for i, p in enumerate(_eff_patches(gid2)):
                if p["var"] != var:
                    continue
                cur = (d_after["bt"].get("%s_%d" % (gid2, i)) or "").lower()
                if cur == p["new"].lower():
                    still = True
        f = FILES[var]
        if still:
            steps.append({"step": "Keep %s mount" % var, "ok": True,
                          "detail": "other groups, the Zone A GUI guard, or full camera unlock still use this copy"})
            continue
        # Stop the service using this library first (process still maps it -> umount EBUSY), then unmount layer by layer (with -l fallback)
        svcs_using = sorted({FILES[v]["svc"] for v in vars_})
        for _sv in svcs_using:
            ssh_ok("sv stop %s 2>/dev/null; sleep 1; echo stopped" % _sv, timeout=30)
        uok, udet = mcu_mod._umount_all(f["path"])
        ok, o, e = ssh_ok("rm -f %s; echo cleaned" % f["copy"], timeout=60)
        steps.append({"step": "Unmount and clean up %s" % var, "ok": uok and ok,
                      "detail": ("%s; %s" % (udet, (o or e).strip()))[:200]})

    if gid == "drivemodes":
        dv_ok, dv_detail = _autoshift_restore()
        if not dv_ok and "NO_AUTOSHIFT_BACKUP" not in dv_detail:
            steps.append({"step": "Restore original auto D/R shift DataValue", "ok": False,
                          "detail": dv_detail})
        elif dv_ok:
            steps.append({"step": "Restore original auto D/R shift DataValue", "ok": True,
                          "detail": dv_detail})

    for svc in sorted({FILES[v]["svc"] for v in vars_}):
        ok, o, e = ssh_ok(("sv restart %s 2>/dev/null || sv start %s 2>/dev/null; " % (svc, svc)) +
                          mcu_mod._service_health_command(svc), timeout=90)
        healthy = ok and mcu_mod._service_is_running(o)
        steps.append({"step": "Restart %s" % svc, "ok": healthy,
                      "detail": (o or e).strip() or "service did not report stable run state"})

    _note_group(gid, False)
    bad_steps = [x for x in steps if not x.get("ok", False)]
    return {"ok": not bad_steps, "msg": "Reverted '%s'" % TITLES[gid] if not bad_steps
            else "Patch bytes reverted, but some steps failed: %s" % ", ".join(x["step"] for x in bad_steps),
            "steps": steps}


# ---------------------------------------------------------------- no-elon

def apply_noelon():
    steps = []
    # Also clean up the old version's leftover /var/car-menu (frees /var space; failure does not block noelon itself)
    lg = mcu_mod.legacy_cleanup()
    if lg.get("mounts") or lg.get("removed") or not lg.get("ok"):
        steps.append({"step": "Clean up old path /var/car-menu", "ok": bool(lg.get("ok")),
                      "detail": lg.get("detail") or ""})
    # Stub script: same four lines as upstream (echo notice + sleep 2147483647 to hang without exiting)
    stub_lines = [
        "#!/bin/sh",
        NE_MARK,
        "exec 2>&1",
        'echo "no_elon: this service is disabled"',
        "exec /bin/sleep 2147483647",
    ]
    svcs = " ".join(NOELON_SVCS)
    # printf '%s\n' 'line' ... write line by line, avoiding %s with no argument -> empty file
    write_stub = ("printf '%s\\n' "
                  + " ".join(_q(x) for x in stub_lines)
                  + " > " + NE_STUB)
    script = (
        "mkdir -p /var/lib/mcu-root-utils/no_elon; "
        + write_stub + "; chmod 755 " + NE_STUB + "; "
        "for s in " + svcs + "; do [ -f /etc/sv/$s/run ] && ( grep -q '" + NE_MARK +
        "' /etc/sv/$s/run || { mount --bind " + NE_STUB + " /etc/sv/$s/run && "
        "mount -o remount,bind,exec /etc/sv/$s/run; } ); done; "
        "for s in " + svcs + "; do sv restart $s 2>/dev/null; done; "
        "exp=$(for s in " + svcs + "; do [ -f /etc/sv/$s/run ] && echo x; done | wc -l | tr -d ' '); "
        "stub=$(grep -l '" + NE_MARK + "' /etc/sv/*/run 2>/dev/null | wc -l | tr -d ' '); "
        "echo __NE__ $exp $stub"
    )
    ok, o, e = ssh_ok("sh -c " + _q(script), timeout=180)
    exp = stub = 0
    if ok and o:
        for line in reversed((o or "").strip().splitlines()):
            parts = line.split()
            if len(parts) >= 3 and parts[0] == "__NE__" and parts[1].isdigit() and parts[2].isdigit():
                exp, stub = int(parts[1]), int(parts[2])
                break
    # fsd-cn has no data-upload-manager among the target services -> go by the count of /etc/sv/$s/run files that actually exist
    ok_stub = bool(ok) and exp > 0 and stub == exp
    steps.append({"step": "Disable background services (stub script)", "ok": ok_stub,
                  "detail": "Stubbed %d/%d target services that actually exist" % (stub, exp)})

    ens = ["mkdir -p %s" % ODIN_W]
    for orig, base, old, new in ODIN_FILES:
        copy = "%s/%s" % (ODIN_W, base)
        ens.append("cp -f %s %s && chmod 644 %s" % (orig, copy, copy))
        ens.append("sed -i 's/%s/%s/' %s" % (old.replace(".", "\\."), new, copy))
        ens.append("grep -c '%s' %s" % (new, copy))
    ok, o, e = ssh_ok("; ".join(ens), timeout=120)
    steps.append({"step": "Rewrite odin's three network scripts", "ok": ok,
                  "detail": (o or e).strip().splitlines()[-1][:80] if ok else (e or "")[:120]})

    if ok:
        mounts = " && ".join("mount --bind %s/%s %s" % (ODIN_W, b, orig)
                             for orig, b, _o, _n in ODIN_FILES)
        ok2, o2, e2 = ssh_ok(mounts + "; sv restart odin-engine 2>/dev/null; echo ok", timeout=90)
        steps.append({"step": "bind-mount odin scripts and restart odin-engine", "ok": ok2,
                      "detail": (o2 or e2).strip()[-120:]})

    st = status(["noelon"])
    good = bool(st.get("ok")) and st["groups"]["noelon"]["state"] == "on"
    if good:
        _note_group("noelon", True)
    return {"ok": good,
            "msg": ("Disabled %d background services and blocked odin's remote-execution surface" % exp) if good
                   else "Some steps did not complete; see details",
            "steps": steps}


def revert_noelon():
    steps = []
    svcs = " ".join(NOELON_SVCS)
    ok, o, e = ssh_ok("sh -c " + _q(
        "for s in %s; do umount /etc/sv/$s/run 2>/dev/null; sv restart $s 2>/dev/null; done; echo done"
        % svcs), timeout=180)
    steps.append({"step": "Restore background services (remove stubs and restart)", "ok": ok, "detail": (o or e).strip()[-80:]})
    cmds = ["umount %s 2>/dev/null" % orig for orig, _b, _o, _n in ODIN_FILES]
    cmds += ["rm -f %s/%s" % (ODIN_W, b) for _o2, b, _o, _n in ODIN_FILES]
    ok, o, e = ssh_ok("; ".join(cmds) + "; sv restart odin-engine 2>/dev/null; echo done",
                      timeout=120)
    steps.append({"step": "Restore odin's three scripts", "ok": ok, "detail": (o or e).strip()[-80:]})
    _note_group("noelon", False)
    return {"ok": True, "msg": "Background services and odin scripts restored", "steps": steps}


def _q(s):
    """Wrap in single quotes (escaping embedded single quotes)."""
    return "'" + s.replace("'", "'\\''") + "'"


# ---------------------------------------------------------------- Entry point

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--revert", action="store_true")
    ap.add_argument("--id")
    a = ap.parse_args()

    if a.list:
        emit({"ok": True, "groups": [
            {"id": i, "title": TITLES[i], "desc": DESCS[i], "kind": KINDS[i]}
            for i in ALL_IDS]})
        return

    if a.id and a.id not in KINDS:
        emit({"ok": False, "msg": "Unknown group: %s (available: %s)" % (a.id, ", ".join(ALL_IDS))})
        return

    if a.status:
        emit(status([a.id] if a.id else ALL_IDS))
        return

    if a.apply:
        if not a.id:
            emit({"ok": False, "msg": "--id required"})
            return
        if not tunnel_up():
            emit({"ok": False, "msg": "SSH tunnel not connected"})
            return
        emit(apply_noelon() if KINDS[a.id] == "noelon" else apply_lib(a.id))
        return

    if a.revert:
        if not a.id:
            emit({"ok": False, "msg": "--id required"})
            return
        if not tunnel_up():
            emit({"ok": False, "msg": "SSH tunnel not connected"})
            return
        emit(revert_noelon() if KINDS[a.id] == "noelon" else revert_lib(a.id))
        return

    emit({"ok": False, "msg": "One of --list / --status / --apply / --revert is required"})


if __name__ == "__main__":
    main()
