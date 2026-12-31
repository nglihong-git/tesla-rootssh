#!/usr/bin/env python3
"""SR display enhancement (lane-smooth-tesla) -- libApVizGodot + ap_visualization.zip.

Auto-detect the build from the stock lib / zip SHA-256:
  - 2026.26.200.11 (non fsd-cn)
  - 2026.26.200.11 fsd-cn (no AVX/SSE4.1 code page; junction view not yet adapted, skipped automatically with a notice)
Unknown hashes abort safely; nothing is patched blindly.

Upstream ships scripts only, no artifacts. The old approach pulled the 3 MB library and the 155 MB asset pack back to this machine, built
locally and pushed them back -- 310 MB round trip, and it had to start with `sv stop apviz`: for the minutes the pack was downloading,
the in-car SR display (including the car model) was blank, and on a slow network it looked frozen right there.

Now it **builds in place on the car**, moving only tens of KB each way:
  - lib: read the 8 KB ELF header (to compute the program header layout) -> cp a copy on the car -> dd 28 patches
    (18 dd patches + 10 hooks) -> append the program header page + code page (base64, about 8 KB);
  - zip: read only the central directory + 4 target entries (shader + three color schemes) -> rewrite locally, then dd the new compressed
    bytes and header fields back into the copy; the 155 MB file itself does not move;
  - apviz keeps running throughout, down only for the final few seconds of "stop -> swap mount -> start".

Subcommands:
  --status                  current car-side state (sizes / hashes / mounts / apviz service / xpin)
  --apply                   enable in one step
  --revert                  revert to stock
  --build --lib X --zip Y   local-only build (offline verification, does not touch the car)
"""
import os
import sys
import io
import re
import json
import zlib
import struct
import hashlib
import argparse
import base64
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mcu_mod  # noqa: E402
import lane_smooth_data as LSD  # noqa: E402

CM = "/home/tesla/car-menu"
LIB = "/usr/tesla/UI/lib/libApVizGodot.so.1.0.0"
ZIP = "/usr/tesla/UI/assets/ap_visualization.zip"
CA = CM + "/libApVizGodot.patch"
CZ = CM + "/ap_visualization.patch"
NA = CM + "/libApVizGodot.new"
NZ = CM + "/ap_visualization.new"
SVC = "apviz"
XPIN = mcu_mod.XPIN

PH, CODE, STATE = LSD.PH, LSD.CODE, LSD.STATE
CODE_SIZE, STATE_SIZE = LSD.CODE_SIZE, LSD.STATE_SIZE
LIB_NEW_SIZE = CODE + CODE_SIZE          # 2 627 856
ZIP_NEW_SIZE = 162966704                 # finished size from the upstream README

ORIG_LIB = "2b302656634bd2acfbfc0e7c4e16c07c253bddf3503e00a7b60e6acda98faa6d"
# The 2026.26.300.12 (AMD) libApVizGodot shares the same offsets/code page as 200.11:
# same ORIG_ZIP, byte-identical after patching. Only the stock library hash differs -> one profile accepts two hashes.
AMD30012_ORIG_LIB = "101d587fafbb410ed6fbe924da815d72eff31f2a24378709fdb97d151fad4f0e"
ORIG_ZIP = "c87b77f94d0cb5871e52e81ac01ff29b68f5fd1f41a77a7e33fe004ced9eabf0"
# finished hashes from the upstream README (for cross-checking: a different zlib version makes the zip bytes differ slightly; not a hard requirement)
NEW_LIB = "cd80f22434d5922971b8c1aad18a90baf776e4a26618845fba998fe38c0a624b"
NEW_ZIP = "c03c44875e2a05d2a00d4e99fad0d77129499fb23cba277245d37e66726dacd9"

# 2026.26.200.11 fsd-cn baseline (lib/zip hashes both measured from samples)
FSD_CN_ORIG_LIB = "de3592dcf1de79bd397eb6b0efd4887fac13aac1fe185f8efa25efebdda34052"
FSD_CN_ORIG_ZIP = "de19bdb307f9d75a5684745602d7da0356d2a789592e6d827d0462460f74bcce"
FSD_CN_PH = LSD.FSD_CN_PH
FSD_CN_CODE = LSD.FSD_CN_CODE
FSD_CN_STATE = LSD.FSD_CN_STATE
FSD_CN_CODE_SIZE = LSD.FSD_CN_CODE_SIZE
FSD_CN_STATE_SIZE = LSD.FSD_CN_STATE_SIZE
FSD_CN_LIB_NEW_SIZE = FSD_CN_CODE + FSD_CN_CODE_SIZE
FSD_CN_ZIP_NEW_SIZE = 125466891
FSD_CN_NEW_LIB = "67b33ce44ce2ed502bf35a9f725c759804360887af1fca46898005e7cd72a4e5"

# dd patches from upstream _build_ca.py (file offset + old bytes + new bytes)
DDPATCH = [
    ("20 showBev",   1439984, "80bf492c000000c5f857c074", "b80000803f660f6ec0c39090"),
    ("22 C1a",       1353217, "0f97c2", "b20190"),
    ("22 C1b",       1353220, "83f001", "83c801"),
    ("23 C2",        1670048, "0f869d000000", "e99e00000090"),
    ("24 D",         1473216, "e80b37f3ff", "c5f857c090"),
    ("25 B1",        1582881, "743d", "9090"),
    ("25 B2",        2049900, "83f001", "31c090"),
    ("25 B3",        2049950, "0f84ac040000", "909090909090"),
    ("25 B4",        1968243, "7529", "9090"),
    ("25 B5",        2246032, "740a", "9090"),
    ("25 B6",        2245214, "0fb60573e60100", "b8010000009090"),
    ("26 cam1",      577496, "000000000000fc3f", "6666666666660040"),
    ("26 cam2",      577600, "000000000000f43f", "9a9999999999f53f"),
    ("26 cam3",      577384, "000000000000f83f", "333333333333fb3f"),
    ("28 Y1",        1928631, "742d", "eb2d"),
    ("32 truck",     2251260, "0f845e030000", "909090909090"),
    ("33 gate1",     1478682, "7624", "9090"),
    ("33 gate2",     1478749, "7621", "9090"),
]

# hook sites from upstream smooth.py (virtual address, old bytes, code page symbol, is-jmp, original instruction to restore after the call).
# The weights site must restore `mov rdi,[r15+0x708]` (reload scene) -- when start_frame
# returns, rdi has already been used as a scratch register; without restoring it, the later call dereferences a wild pointer -> crash.
HOOKS = [
    (0x14b2f0, "415741564155", "draw_frame", True, ""),
    (0x14b50f, "e8bc0ef5ff498bbf08070000c5fa11442478e8ba0ef5ff498bbf08070000c5fa11442454",
     "weights", False, "498bbf08070000"),
    (0x14b8df, "c5f828d3ffd0", "side", False, ""),
    (0x14c29a, "c5f828d3ffd0", "side", False, ""),
    (0x14c0d4, "c5fa7e4c242841ffd3", "ego", False, ""),
    (0x14c11c, "c5fa7e4c241841ffd3", "ego_right", False, ""),
    (0x14ca5c, "4c89fe41ffd2", "map_side", False, ""),
    (0x14cdaf, "4c89fe41ffd2", "map_side", False, ""),
    (0x1896f0, "488bbe08070000", "gold", False, ""),
    (0x189792, "c5f8292424", "second", False, ""),
]

# "key bytes" from section 5 of the upstream README: read back and self-check after placement
KEYCHECKS = [
    (1439984, 12, "b80000803f660f6ec0c39090"),   # #20 showBev
    (1473216, 5, "c5f857c090"),                 # #24 laneHealth
    (1607408, 7, "e85e6c0f009090"),             # gold hook
    (2251260, 6, "909090909090"),               # #32 truck
    (1478682, 2, "9090"),                       # #33 gate1
    (1478749, 2, "9090"),                       # #33 gate2
]

# the 18 fsd-cn DDPATCH entries (offsets are file offsets; old bytes verified byte by byte)
FSD_CN_DDPATCH = [
    ("20 showBev",   0x15cda0, "80bf492c0000000f57c07441", "b80000803f660f6ec0c39090"),
    ("22 C1a",       0x147953, "0f97c2", "b20190"),
    ("22 C1b",       0x147956, "83f001", "83c801"),
    ("23 C2",        0x19445d, "0f8699000000", "e99a00000090"),
    ("24 D",         0x162df8, "e84378f3ff", "0f57c09090"),
    ("25 B1",        0x17f512, "7434", "9090"),
    ("25 B2",        0x1ebfeb, "83f001", "31c090"),
    ("25 B3",        0x1ec01e, "0f84c4040000", "909090909090"),
    ("25 B4",        0x1dacb4, "7527", "9090"),
    ("25 B5",        0x2186f1, "740a", "9090"),
    ("25 B6",        0x21838f, "0fb605a2d80100", "b8010000009090"),
    ("26 cam1",      0x8c7b8, "000000000000fc3f", "6666666666660040"),
    ("26 cam2",      0x8c810, "000000000000f43f", "9a9999999999f53f"),
    ("26 cam3",      0x8c748, "000000000000f83f", "333333333333fb3f"),
    ("28 Y1",        0x1d1e5a, "742a", "eb2a"),
    ("32 truck",     0x219aef, "0f842b030000", "909090909090"),
    ("33 gate1",     0x165fc6, "7628", "9090"),
    ("33 gate2",     0x166009, "7625", "9090"),
]

# the 10 fsd-cn hooks (register allocation/stack slots differ from upstream: ctx in rbx, right weight slot 0x58,
# theme alpha slot 0xbc, existing_count in r12d in both map_side loops, second uses xmm8)
FSD_CN_HOOKS = [
    (0x148650, "415741564155", "draw_frame", True, ""),
    (0x14886b,
     "e8d02ff5ff488bbb08070000f30f11442478"
     "e8ce2ff5ff488bbb08070000f30f11442458",
     "weights", False, "488bbb08070000"),
    (0x148c07, "4889deffd0", "side", False, ""),
    (0x149580, "4889deffd0", "side", False, ""),
    (0x1493bc, "4889de41ffd3", "ego", False, ""),
    (0x149403, "4889de41ffd3", "ego_right", False, ""),
    (0x149d0b, "4c89ee41ffd2", "map_side1", False, ""),
    (0x14a03e, "4889de41ffd2", "map_side2", False, ""),
    (0x1868a0, "488bbe08070000", "gold", False, ""),
    (0x18694d, "440f290424", "second", False, ""),
]

FSD_CN_KEYCHECKS = [
    (0x15cda0, 12, "b80000803f660f6ec0c39090"),   # #20 showBev
    (0x162df8, 5, "0f57c09090"),                 # #24 laneHealth
    (0x1858a0, 7, "e8c49a0d009090"),             # gold hook
    (0x219aef, 6, "909090909090"),               # #32 truck
    (0x165fc6, 2, "9090"),                       # #33 gate1
    (0x166009, 2, "9090"),                       # #33 gate2
]


def _mk_profile(**kw):
    return kw


PROFILE_ORIG = _mk_profile(
    id="orig", name="2026.26.200.11 / 2026.26.300.12",
    label="2026.26.200.11 / 2026.26.300.12 (non fsd-cn)",
    orig_lib=ORIG_LIB, alt_libs=[AMD30012_ORIG_LIB], orig_zip=ORIG_ZIP,
    ph=PH, code=CODE, state=STATE,
    code_size=CODE_SIZE, state_size=STATE_SIZE,
    lib_new_size=LIB_NEW_SIZE, zip_new_size=ZIP_NEW_SIZE,
    code_bytes=LSD.code_bytes, symbols=LSD.SYMBOLS,
    ddpatch=DDPATCH, hooks=HOOKS, keychecks=KEYCHECKS,
    junc=True, new_lib=NEW_LIB, new_zip=NEW_ZIP,
)
PROFILE_FSD_CN = _mk_profile(
    id="fsd_cn", name="2026.26.200.11 fsd-cn", label="2026.26.200.11 fsd-cn",
    orig_lib=FSD_CN_ORIG_LIB, orig_zip=FSD_CN_ORIG_ZIP,
    ph=FSD_CN_PH, code=FSD_CN_CODE, state=FSD_CN_STATE,
    code_size=FSD_CN_CODE_SIZE, state_size=FSD_CN_STATE_SIZE,
    lib_new_size=FSD_CN_LIB_NEW_SIZE, zip_new_size=FSD_CN_ZIP_NEW_SIZE,
    code_bytes=LSD.fsd_cn_code_bytes, symbols=LSD.FSD_CN_SYMBOLS,
    ddpatch=FSD_CN_DDPATCH, hooks=FSD_CN_HOOKS, keychecks=FSD_CN_KEYCHECKS,
    junc=False, new_lib=FSD_CN_NEW_LIB, new_zip=None,
)
PROFILES = {p["id"]: p for p in (PROFILE_ORIG, PROFILE_FSD_CN)}


def _profile(profile=None):
    if profile is None:
        return PROFILE_ORIG
    if isinstance(profile, str):
        try:
            return PROFILES[profile]
        except KeyError:
            raise ValueError("Unknown build profile: %s" % profile)
    return profile


def _lib_hash_of(p):
    """Stock lib hashes this profile accepts (orig_lib + other builds sharing the same patch set)."""
    return [p["orig_lib"]] + list(p.get("alt_libs") or [])


def detect_lib_profile(stock):
    """Pick the build by the stock lib SHA-256; return None if unknown. stock may be bytes or a hash string."""
    h = sha(stock) if isinstance(stock, (bytes, bytearray)) else str(stock)
    for p in PROFILES.values():
        if h in _lib_hash_of(p):
            return p
    return None


def detect_zip_profile(stock):
    h = sha(stock) if isinstance(stock, (bytes, bytearray)) else str(stock)
    for p in PROFILES.values():
        if h == p["orig_zip"]:
            return p
    return None


def detect_build_info(lib_sha, zip_sha, lib_size, zip_size, probe_ok=None):
    """Identify the build at runtime by hash/size (including the state after a patched mount).
    probe_ok(profile) -> bool verifies the patched key bytes, avoiding same-size false positives."""
    lib_p, lib_state = None, "unknown"
    for p in PROFILES.values():
        if lib_sha and lib_sha in _lib_hash_of(p):
            lib_p, lib_state = p, "orig"
            break
    if lib_p is None and lib_size:
        cands = [p for p in PROFILES.values() if p["lib_new_size"] == lib_size]
        if len(cands) == 1 and (probe_ok is None or probe_ok(cands[0])):
            lib_p, lib_state = cands[0], "patched"
    zip_p, zip_state = None, "unknown"
    if lib_p is not None:
        for p in PROFILES.values():
            if zip_sha and zip_sha == p["orig_zip"]:
                zip_p, zip_state = p, "orig"
                break
        if zip_p is not None and zip_p["id"] != lib_p["id"]:
            return {"supported": False, "profile": None, "name": "Unknown build",
                    "lib_state": lib_state, "zip_state": zip_state,
                    "lib_profile": lib_p["id"], "zip_profile": zip_p["id"],
                    "reason": "lib and zip belong to different builds"}
        if zip_p is None and zip_sha and zip_size == lib_p["zip_new_size"]:
            zip_p, zip_state = lib_p, "patched"
        elif zip_p is None and not zip_sha and not zip_size:
            zip_state = "missing"
    if lib_p is None:
        return {"supported": False, "profile": None, "name": "Unknown build",
                "lib_state": lib_state, "zip_state": "unknown",
                "lib_profile": None, "zip_profile": None,
                "reason": "lib hash/size matches no supported build"}
    if zip_p is None:
        return {"supported": False, "profile": None, "name": lib_p["label"],
                "lib_state": lib_state, "zip_state": "unknown",
                "lib_profile": lib_p["id"], "zip_profile": None,
                "reason": "zip hash/size does not match the current build"}
    return {"supported": True, "profile": lib_p, "name": lib_p["label"],
            "lib_state": lib_state, "zip_state": zip_state,
            "lib_profile": lib_p["id"], "zip_profile": zip_p["id"], "reason": ""}


# the 4 junction view (side_min=2/3) key bytes: decision block head, immediate in the decision block, two trampolines
JUNC_KEYHEAD = "c341c685621b0000"


def _keylist(side=2, profile=None):
    """Base 6 sites + 4 junction view sites (excluded when side=0 or this build has no junction view adaptation)."""
    p = _profile(profile)
    ks = list(p["keychecks"])
    if side and p["junc"]:
        off = LSD.JUNC_VA - 0x1000
        ks += [(off, 8, JUNC_KEYHEAD),
               (off + LSD.JUNC_IMM, 1, "%02x" % side),
               (0x141992, 3, "e97af1"),
               (0x14093b, 5, "e928020000")]
    return ks


SHADER_KEY = "shaders/spline_segment.shader"
SKIN_RE = r"skins/m3_(day|night|daydark)_colors\.tres"


def emit(o):
    print(json.dumps(o, ensure_ascii=False))


def sha(b):
    return hashlib.sha256(b).hexdigest()


def q(s):
    return "'" + s.replace("'", "'\\''") + "'"


def tunnel_up():
    return mcu_mod.tunnel_up()


def ssh_ok(cmd, timeout=90):
    return mcu_mod.ssh_ok(cmd, timeout)


# ---------------------------------------------------------------- write table (computed locally)

def _records(profile=None):
    """[(name, off, old, new)]: first the 18 dd patches, then the 10 hooks; old/new are equal length."""
    p = _profile(profile)
    recs = []
    for name, off, oldhex, newhex in p["ddpatch"]:
        old, new = bytes.fromhex(oldhex), bytes.fromhex(newhex)
        if len(old) != len(new):
            raise ValueError("%s old/new length mismatch" % name)
        recs.append((name, off, old, new))
    for va, expect_hex, name, jump, after in p["hooks"]:
        src = bytes.fromhex(expect_hex)
        to = p["symbols"][name]
        if not (p["code"] <= to < p["code"] + p["code_size"]):
            raise ValueError("hook %s target outside the code page: 0x%x" % (name, to))
        dst = (b"\xe9" if jump else b"\xe8") + struct.pack("<i", to - va - 5) + bytes.fromhex(after)
        if len(dst) > len(src):
            raise ValueError("hook %s too long: %d > %d" % (name, len(dst), len(src)))
        recs.append((name, va - 0x1000, src, dst + b"\x90" * (len(src) - len(dst))))
    return recs


def _elf_writes(head, size, profile=None):
    """Stock ELF header (>=8 KB) + file length -> new program header / code page writes [(off, bytes)].
    Constraints match upstream smooth.py build(); raise on mismatch (a firmware change will not corrupt the file)."""
    p = _profile(profile)
    PH_, CODE_, STATE_ = p["ph"], p["code"], p["state"]
    CODE_SIZE_, STATE_SIZE_ = p["code_size"], p["state_size"]
    code = p["code_bytes"]()
    if len(code) != CODE_SIZE_:
        raise ValueError("code page length mismatch: %d != %d" % (len(code), CODE_SIZE_))
    if len(head) < 64 or head[:4] != b"\x7fELF" or head[4] != 2:
        raise ValueError("not a 64-bit ELF")
    e_phoff = struct.unpack_from("<Q", head, 32)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", head, 54)
    ph = struct.Struct("<IIQQQQQQ")
    if e_phentsize != ph.size:
        raise ValueError("e_phentsize=%d is not the expected value" % e_phentsize)
    if e_phoff + e_phnum * ph.size > len(head):
        raise ValueError("program header table exceeds the fetched header (%d bytes)" % len(head))
    headers = [list(ph.unpack_from(head, e_phoff + i * ph.size)) for i in range(e_phnum)]
    hsize = (e_phnum + 1) * ph.size
    if not (size < PH_ and PH_ + hsize <= CODE_ and 0 < STATE_SIZE_ <= PH_ - STATE_):
        raise ValueError("program header/code page layout out of expected range (file %d bytes)" % size)
    headers[0][2:7] = [PH_, PH_, PH_, hsize, hsize]
    rw = [h for h in headers if h[0] == 1][-1]
    if rw[1] != 6:
        raise ValueError("last PT_LOAD is not RW")
    if rw[3] + rw[6] != STATE_:
        raise ValueError("RW segment end 0x%x does not match .state 0x%x" % (rw[3] + rw[6], STATE_))
    rw[6] += STATE_SIZE_
    headers.append([1, 5, PH_, PH_, PH_, CODE_ + CODE_SIZE_ - PH_,
                    CODE_ + CODE_SIZE_ - PH_, 4096])
    table = b"".join(ph.pack(*h) for h in headers)
    return [(32, struct.pack("<Q", PH_)),
            (56, struct.pack("<H", e_phnum + 1)),
            (PH_, table),
            (CODE_, code)]


def _junc_check_region(buf):
    """The stock camera region (0x140540..0x141caf) hash must equal upstream CAMERA_HASH. buf is the whole library or that region."""
    return sha(buf) == LSD.JUNC_HASH


def build_lib(stock, side=2, profile=None):
    """Stock libApVizGodot -> SR-enhanced bytes (side=0 excludes junction view). Returns (bytes, log).
    When profile is empty, auto-detect the build from the stock SHA-256; unknown hashes raise immediately."""
    if profile is None:
        p = detect_lib_profile(stock)
        if p is None:
            raise ValueError(
                "Stock library hash mismatch or unsupported build: local %s, currently supported: %s. "
                "This tool will not blindly patch an unknown build."
                % (sha(stock)[:16], ", ".join(v["label"] + " (" + "/".join(
                    h[:12] + "..." for h in _lib_hash_of(v)) + ")"
                                              for v in PROFILES.values())))
    else:
        p = _profile(profile)
        if sha(stock) not in _lib_hash_of(p):
            raise ValueError("Stock library hash mismatch: local %s, the %s build requires %s..."
                             % (sha(stock)[:16], p["label"], p["orig_lib"][:16]))
    log = ["Build: %s" % p["label"]]
    if p["junc"]:
        lo, hi = LSD.JUNC_LO, LSD.JUNC_HI   # upstream slices a byte array: this is a file offset, do not subtract 0x1000
        if not _junc_check_region(stock[lo:hi]):
            raise ValueError("Stock camera region hash mismatch (wrong firmware version?): %s" % sha(stock[lo:hi])[:16])
    d = bytearray(stock)
    for name, off, old, new in _records(p):
        cur = bytes(d[off:off + len(old)])
        if cur == new:
            log.append("%s already patched" % name)
            continue
        if cur != old:
            raise ValueError("%s@%d stock bytes mismatch: expected %s, got %s"
                             % (name, off, old.hex(), cur.hex()))
        d[off:off + len(new)] = new
        log.append("%s ok" % name)
    writes = _elf_writes(bytes(d[:8192]), len(d), p)
    need = max(o + len(b) for o, b in writes)
    if len(d) < need:
        d.extend(bytes(need - len(d)))
    for o, blob in writes:
        d[o:o + len(blob)] = blob
    if side:
        if p["junc"]:
            for off, blob in LSD.junc_writes(side):
                d[off:off + len(blob)] = blob
            log.append("Junction view side_min=%d (3 blocks)" % side)
        else:
            log.append("Junction view: %s not yet adapted for junction view, skipped (side=%d)" % (p["label"], side))
    log.append("code page %d bytes; %d hooks; output %d bytes"
               % (p["code_size"], len(p["hooks"]), len(d)))
    return bytes(d), log


# ---------------------------------------------------------------- asset pack (local only)

def _shading(shader):
    """Shader rewrite from upstream _build_cz.py (ported as-is)."""
    begin = shader.index(b"vec3 point(")
    end = shader.index(b"vec3 worldPos", begin)
    new = shader[:begin] + b"""
const float rim=0.35;
void vertex() {
    float lat=VERTEX.x;
    float lon=VERTEX.z+0.5;
    vec3 e=c2-c1;
    vec3 a=c1d+c2d-2.0*e;
    vec3 q=e-c1d-a;
    vec3 p=c1+lon*(c1d+lon*(q+lon*a));
    vec2 t=(c1d+lon*(2.0*q+3.0*lon*a)).xy;
    if(length(t)<0.0001) t=e.xy;
    t=length(t)>0.0001?normalize(t):vec2(1.0,0.0);
    v_uv=vec2(lat,dot(p.xy,t));
    float b=WORLD_MATRIX[3].x;
    if(abs(abs(b)-0.175)>0.001) b=0.0;
    vec2 w=t*(lat*u_weight+b)-vec2(b,0.0);
    if(u_dashed < -6.0) {
        float hw=mix(-6.0-u_dashed,4.0*color.r,lon);
        w=vec2(lat*hw,0.0);
        v_uv.y=1.0-smoothstep(3.0,4.0,hw)*(1.0-smoothstep(0.6,0.9,abs(t.x)));
        if(abs(lon-0.5)>0.499)
            p.xy+=(2.0*lon-1.0)*rim*vec2(1.0,t.y/max(t.x,0.35));
    }
    v_pos=vec4(w.x-p.y,-p.z,-p.x-w.y,1.0);
    """ + shader[end:]
    begin = new.index(b"float factor = smoothstep(")
    end = new.index(b"float feather", begin)
    new = new[:begin] + b"""
    float alpha=1.0;
    if(u_dashed > -1.0) {
        float cut=u_dashed*(1.0-smoothstep(-1.0,-0.5,u_dashed));
        alpha=smoothstep(-0.08,0.08,sin(v_uv.y*0.5+u_distance)-cut);
    }
    """ + new[end:]
    new = new.replace(b"ALPHA = clamp(", b"""
    if (u_dashed < -6.0) {
        float x=abs(v_uv.x);
        feather=v_uv.y*(1.0-0.16*x*x)*(1.0-smoothstep(0.90,1.0,x));
    }
    float z=-v_pos.z;
    float d=clamp(u_span.y/0.97,1.0,200.0);
    float fade=1.0-smoothstep(0.2*d,d,z);
    if(z<0.0 && u_span.y!=0.0) fade=1.0-z/u_span.y;
    float opacity=clamp(""")
    new = new.replace(b"(1.0-(-v_pos.z/u_span.y))", b"fade")
    new = new.replace(b"ALBEDO = color.rgb;", b"""
    if(u_dashed < -6.0){
        float f=smoothstep(-rim,rim,z-c1.x)-smoothstep(-rim,rim,z-c2.x);
        if(f<1.0) opacity=1.0-pow(1.0-opacity,f);
    }
    ALPHA=opacity;
    ALBEDO = (u_dashed < -6.0) ? vec3(color.g) : color.rgb;""")
    new = re.sub(rb"//[^\n]*", b"", new)
    return b"\n".join(i.strip() for i in new.splitlines() if i.strip())


def _palette(src, theme):
    colors = (("0.03137", "0.70"), ("0", "0.50")) if theme == "day" else \
             (("0.96078", "1"), ("0.85490", "1"))
    text = src.decode()
    for name, (v, a) in zip(("disengaged", "unavailable"), colors):
        text, n = re.subn(r"(?m)^lane_line_" + name + r" = Color\(.*?\)",
                          "lane_line_" + name + " = Color( " + v + ", " + v + ", "
                          + v + ", " + a + " )", text)
        if n != 1:
            raise ValueError("color scheme entry not found: %s" % name)
    return text.replace(", ", ",").replace(" = ", "=").replace("( ", "(").replace(" )", ")").encode()


def _zip_transform(name, raw):
    """Pick the rewrite by entry name: shader via _shading, the three color schemes via _palette."""
    if name == SHADER_KEY:
        return _shading(raw)
    m = re.fullmatch(SKIN_RE, name)
    if m:
        return _palette(raw, m.group(1))
    raise ValueError("entry not in the change list: %s" % name)


def build_zip(stock, profile=None):
    """Stock ap_visualization.zip -> rewritten shader + three color schemes. Returns (bytes, log). Local only.
    When profile is empty, auto-detect the build from the stock SHA-256."""
    if profile is None:
        p = detect_zip_profile(stock)
        if p is None:
            raise ValueError(
                "Stock zip hash mismatch or unsupported build: local %s, currently supported: %s. This tool will not blindly patch an unknown build."
                % (sha(stock)[:16], ", ".join(v["label"] + " (" + v["orig_zip"][:12] + "...)"
                                              for v in PROFILES.values())))
    else:
        p = _profile(profile)
        if sha(stock) != p["orig_zip"]:
            raise ValueError("Stock zip hash mismatch: local %s, the %s build requires %s..."
                             % (sha(stock)[:16], p["label"], p["orig_zip"][:16]))
    z = zipfile.ZipFile(io.BytesIO(stock))
    test = bytearray(stock)
    pos = z.start_dir
    changed, log = {}, []
    for e in z.infolist():
        cd = pos
        pos += 46 + sum(struct.unpack_from("<3H", stock, cd + 28))
        m = re.fullmatch(SKIN_RE, e.filename)
        if e.filename != SHADER_KEY and not m:
            continue
        new = _zip_transform(e.filename, z.read(e))
        changed[e.filename] = new
        off = e.header_offset
        start = off + 30 + sum(struct.unpack_from("<HH", stock, off + 26))
        packed = zlib.compress(new, 9)[2:-4]
        if len(packed) > e.compress_size:
            raise ValueError("%s compresses larger than stock, cannot replace in place" % e.filename)
        crc = zlib.crc32(new)
        struct.pack_into("<III", test, off + 14, crc, len(packed), len(new))
        struct.pack_into("<III", test, cd + 16, crc, len(packed), len(new))
        test[start:start + len(packed)] = packed
        log.append("%s %d B" % (e.filename, len(packed)))
    with zipfile.ZipFile(io.BytesIO(bytes(test))) as ck:
        bad = ck.testzip()
        if bad:
            raise ValueError("rebuilt zip verification failed: %s" % bad)
        for f, n in changed.items():
            if ck.read(f) != n:
                raise ValueError("rebuilt %s content mismatch" % f)
    log.append("zip rebuilt %d files" % len(changed))
    return bytes(test), ["Build: %s" % p["label"]] + log


# ---------------------------------------------------------------- car side: read

def _junc_state():
    """Read the first 23 bytes of the decision block + the two trampolines to tell whether junction view is applied (returns (0/2/3, raw string))."""
    cmd = ("echo __J__; echo J0 $(od -An -tx1 -j %d -N 23 %s 2>/dev/null | tr -d ' \\n'); "
           "echo J1 $(od -An -tx1 -j %d -N 7 %s 2>/dev/null | tr -d ' \\n'); "
           "echo J2 $(od -An -tx1 -j %d -N 10 %s 2>/dev/null | tr -d ' \\n'); echo __E__"
           % (LSD.JUNC_VA - 0x1000, LIB, 0x141992, LIB, 0x14093b, LIB))
    ok, o, e = ssh_ok(cmd, timeout=60)
    if not ok or "__J__" not in (o or ""):
        return 0, ""
    body = o.split("__J__", 1)[1].split("__E__", 1)[0]
    d = {}
    for line in body.splitlines():
        p = line.split()
        if len(p) == 2 and p[0] in ("J0", "J1", "J2"):
            d[p[0]] = p[1].lower()
    j0 = d.get("J0", "")
    if not j0.startswith(JUNC_KEYHEAD) or len(j0) < 2 * (LSD.JUNC_IMM + 1):
        return 0, j0
    if d.get("J1", "")[:6] != "e97af1" or d.get("J2", "")[:10] != "e928020000":
        return 0, j0
    try:
        sm = int(j0[2 * LSD.JUNC_IMM:2 * LSD.JUNC_IMM + 2], 16)
    except ValueError:
        return 0, j0
    return (sm if sm in (2, 3) else 0), j0


def _stat_raw():
    """One ssh round trip for sizes / hashes / mounts / service / xpin. Returns a dict or None."""
    cmds = [
        "echo __B__",
        'echo "SZ $(stat -c %%s %s 2>/dev/null)"' % LIB,
        'echo "SZ2 $(stat -c %%s %s 2>/dev/null)"' % ZIP,
        'echo "SH1 $(sha256sum %s 2>/dev/null | cut -d\' \' -f1)"' % LIB,
        'echo "SH2 $(sha256sum %s 2>/dev/null | cut -d\' \' -f1)"' % ZIP,
        'echo "MTA $(awk -v t=%s \'$2==t\' /proc/mounts 2>/dev/null | wc -l)"' % LIB,
        'echo "MTB $(awk -v t=%s \'$2==t\' /proc/mounts 2>/dev/null | wc -l)"' % ZIP,
        'echo "SV $(sv status %s 2>/dev/null | head -1)"' % SVC,
        'echo "XP $(cat %s 2>/dev/null || echo NA)"' % XPIN,
        "echo __E__",
    ]
    ok, o, e = ssh_ok("; ".join(cmds), timeout=60)
    if not ok or "__B__" not in (o or ""):
        return None, (e or "no output")
    body = o.split("__B__", 1)[1].split("__E__", 1)[0]
    d = {}
    for line in body.splitlines():
        line = line.strip()
        if not line or " " not in line:
            continue
        k, _, v = line.partition(" ")
        if k in ("SZ", "SZ2", "SH1", "SH2", "MTA", "MTB", "SV", "XP"):
            d[k] = v.strip()
    return d, ""


def _read(path, off, length, timeout=300):
    """Read [off, off+length) of path on the car (tail -c +N | head -c M | base64)."""
    cmd = "tail -c +%d %s 2>/dev/null | head -c %d | base64 | tr -d '\\n'" % (off + 1, path, length)
    ok, o, e = ssh_ok(cmd, timeout=timeout)
    if not ok:
        return None, (e or "read failed")
    try:
        return base64.b64decode((o or "").strip()), ""
    except Exception as ex:
        return None, "base64 decode failed: %s" % ex


def _zip_cd():
    """Read the zip EOCD and central directory. Returns ({name: dict}, err).
    Note the relative header offset in the CD is only an "offset within the CD"; add cd_off when writing back."""
    st, err = _stat_raw()
    if err:
        return None, err
    size = int(st.get("SZ2") or 0)
    if size <= 0:
        return None, "%s not found on the car" % ZIP
    tlen = min(size, 65557)
    tail, err = _read(ZIP, size - tlen, tlen)
    if err:
        return None, "reading zip tail failed: %s" % err
    i = tail.rfind(b"PK\x05\x06")
    if i < 0:
        return None, "zip EOCD not found (not a plain zip?)"
    cd_size, cd_off = struct.unpack_from("<II", tail, i + 12)
    if cd_size == 0xFFFFFFFF or cd_off == 0xFFFFFFFF:
        return None, "zip is zip64, not supported by this tool"
    if cd_off + cd_size > size:
        return None, "zip central directory out of bounds (%d+%d > %d)" % (cd_off, cd_size, size)
    cd, err = _read(ZIP, cd_off, cd_size)
    if err:
        return None, "reading zip central directory failed: %s" % err
    if len(cd) != cd_size:
        return None, "central directory length mismatch: %d != %d" % (len(cd), cd_size)
    out, p = {}, 0
    while p + 46 <= len(cd) and cd[p:p + 4] == b"PK\x01\x02":
        (_vm, _vn, flags, method, _mt, _md, crc, csize, usize,
         nlen, elen, clen, _disk, _ia, _ea, rel) = struct.unpack_from(
            "<HHHHHHIIIHHHHHII", cd, p + 4)
        name = cd[p + 46:p + 46 + nlen].decode("utf-8", "replace")
        out[name] = {"cd": cd_off + p, "lho": rel, "csize": csize, "usize": usize,
                     "crc": crc, "flags": flags, "method": method, "cd_off": cd_off}
        p += 46 + nlen + elen + clen
    if not out:
        return None, "no entries parsed from the central directory"
    return out, ""


def _probe_patched_lib(profile):
    """Read back the first key byte site of the patched lib to confirm it really is this build's output."""
    off, n, exp = profile["keychecks"][0]
    buf, err = _read(LIB, off, n, timeout=30)
    return (not err) and buf is not None and buf.hex() == exp


def status():
    if not tunnel_up():
        return {"ok": False, "msg": "SSH tunnel not connected (do step 1, USB Root, first, then start the service)"}
    st, err = _stat_raw()
    if st is None:
        return {"ok": False, "msg": "reading car state failed: %s" % err}
    nl = int(st.get("MTA") or 0)
    nz = int(st.get("MTB") or 0)
    lib_sha = st.get("SH1") or ""
    zip_sha = st.get("SH2") or ""
    lib_size = int(st.get("SZ") or 0)
    zip_size = int(st.get("SZ2") or 0)
    ans = [None]

    def probe(p):
        if ans[0] is None:
            ans[0] = _probe_patched_lib(p)
        return ans[0]

    info = detect_build_info(lib_sha, zip_sha, lib_size, zip_size, probe)
    prof = info.get("profile")
    jside = 0
    if prof is not None and prof["junc"]:
        jside, _jraw = _junc_state()
    bits = []
    if lib_sha:
        bits.append("lib " + {"orig": "stock", "patched": "patched"}.get(info["lib_state"], "unknown"))
    if zip_sha:
        bits.append("zip " + {"orig": "stock", "patched": "patched"}.get(info["zip_state"], "unknown"))
    if info["supported"]:
        msg = "Detected build: %s (%s)" % (info["name"], " / ".join(bits) if bits else "state unknown")
        if nl or nz:
            msg += "; SR enhancement currently mounted"
    else:
        msg = "Unrecognized build or state: %s (lib %s / zip %s) -- will not patch blindly" % (
            info.get("reason") or "hash mismatch", lib_sha[:16] or "none", zip_sha[:16] or "none")
    return {"ok": True, "msg": msg,
            "build": info["name"], "build_supported": bool(info["supported"]),
            "flags": {
        "lib_present": bool(st.get("SZ")),
        "zip_present": bool(st.get("SZ2")),
        "md_lib": nl > 0,
        "md_zip": nz > 0,
        "svc": "run:" in (st.get("SV") or ""),
        "xpin_off": st.get("XP") == "0",
        "orig_lib_exposed": info["lib_state"] == "orig",
        "orig_zip_exposed": info["zip_state"] == "orig",
        "lib_patched": info["lib_state"] == "patched",
        "zip_patched": info["zip_state"] == "patched",
        "build_supported": bool(info["supported"]),
        "junc_supported": bool(prof and prof["junc"]),
        "junc": jside in (2, 3),
    }, "raw": {"build": info["name"],
               "build_supported": bool(info["supported"]),
               "lib_state": info["lib_state"], "zip_state": info["zip_state"],
               "lib_sha": lib_sha[:16],
               "junc_side": jside,
               "zip_sha": zip_sha[:16],
               "lib_size": st.get("SZ") or "", "zip_size": st.get("SZ2") or "",
               "layers_lib": nl, "layers_zip": nz,
               "sv": st.get("SV") or ""}}


# ---------------------------------------------------------------- car side: write

def _dd(path, off, blob):
    b64 = base64.b64encode(blob).decode("ascii")
    return ("printf '%%s' %s | base64 -d | dd of=%s bs=1 seek=%d conv=notrunc 2>/dev/null"
            % (q(b64), path, off))


def _run_dd(path, writes, chunk=12000):
    """dd [(off, blob)] into path on the car in batches (each batch command line <= chunk chars)."""
    batches, cur, n = [], [], 0
    for off, blob in writes:
        c = _dd(path, off, blob)
        if cur and n + len(c) > chunk:
            batches.append("; ".join(cur))
            cur, n = [], 0
        cur.append(c)
        n += len(c)
    if cur:
        batches.append("; ".join(cur))
    for i, line in enumerate(batches):
        ok, o, e = ssh_ok(line + "; echo __W__", timeout=240)
        if not ok or "__W__" not in (o or ""):
            return False, "batch %d/%d failed: %s" % (i + 1, len(batches), (e or "no output")[:160])
    return True, "%d batches / %d sites" % (len(batches), len(writes))


def _clear_layers():
    """Plain umount, layer by layer, to clear the bind layers on LIB / ZIP. Returns (layers remaining, lib_sha, zip_sha, err)."""
    cmd = ("for t in %s %s; do n=$(awk -v t=$t '$2==t' /proc/mounts | wc -l); "
           "while [ \"$n\" -gt 0 ]; do umount $t || break; n=$((n-1)); done; done; "
           "echo LAYERS $(awk -v a=%s -v b=%s '$2==a||$2==b' /proc/mounts | wc -l); "
           "echo STOCK $(sha256sum %s 2>/dev/null | cut -d' ' -f1) "
           "$(sha256sum %s 2>/dev/null | cut -d' ' -f1)"
           % (LIB, ZIP, LIB, ZIP, LIB, ZIP))
    ok, o, e = ssh_ok(cmd, timeout=180)
    if not ok:
        return -1, "", "", (e or "clearing layers failed")[:160]
    nl, hl, hz = -1, "", ""
    for line in (o or "").splitlines():
        p = line.split()
        if p[:1] == ["LAYERS"] and len(p) >= 2:
            nl = int(p[1])
        elif p[:1] == ["STOCK"] and len(p) >= 3:
            hl, hz = p[1], p[2]
    return nl, hl, hz, ""


def _svc_restart(wait=6):
    ok, o, e = ssh_ok("sv restart %s 2>/dev/null; sleep %d; sv status %s 2>/dev/null | head -1"
                      % (SVC, wait, SVC), timeout=120)
    return ok, (o or e).strip()


def _svc_start_restart(wait=2):
    """Bring apviz back immediately after clearing layers: sv start first, sv restart on failure (stock apviz resumes first)."""
    ok, o, e = ssh_ok("sv start %s 2>/dev/null || sv restart %s 2>/dev/null; "
                      "sleep %d; sv status %s 2>/dev/null | head -1"
                      % (SVC, SVC, wait, SVC), timeout=120)
    return ok, (o or e).strip()


def _svc_status():
    ok, o, e = ssh_ok("sv status %s 2>/dev/null | head -1" % SVC, timeout=30)
    return (o or e).strip()


def _sha_of(path):
    ok, o, e = ssh_ok("sha256sum %s 2>/dev/null | cut -d' ' -f1" % path, timeout=60)
    return (o or "").strip()


def _zip_plan(profile=None):
    """Read the 4 target entries of the car zip -> rewrite locally -> return the dd write table [(off, bytes)] and log.
    Only each entry's compressed data moves (shader ~a few KB, each of the three tres a few hundred B)."""
    _profile(profile)
    cd, err = _zip_cd()
    if err:
        return None, None, err
    names = [SHADER_KEY] + [n for n in cd if re.fullmatch(SKIN_RE, n)]
    writes, info = [], []
    for name in names:
        e = cd.get(name)
        if not e:
            return None, None, "%s not found in zip" % name
        if e["flags"] & 0x08:
            return None, None, "%s has the data descriptor flag, not supported" % name
        if e["method"] not in (0, 8):
            return None, None, "%s compression method %d not supported" % (name, e["method"])
        lho, err = _read(ZIP, e["lho"], 30)
        if err:
            return None, None, "reading %s local header failed: %s" % (name, err)
        if len(lho) != 30 or lho[:4] != b"PK\x03\x04":
            return None, None, "%s local header signature wrong (lho=%d)" % (name, e["lho"])
        nlen, elen = struct.unpack_from("<HH", lho, 26)
        start = e["lho"] + 30 + nlen + elen
        packed, err = _read(ZIP, start, e["csize"])
        if err:
            return None, None, "reading %s compressed data failed: %s" % (name, err)
        if len(packed) != e["csize"]:
            return None, None, "%s compressed data length mismatch: %d != %d" % (name, len(packed), e["csize"])
        try:
            raw = packed if e["method"] == 0 else zlib.decompress(packed, -15)
        except Exception as ex:
            return None, None, "%s decompression failed: %s" % (name, ex)
        if zlib.crc32(raw) != e["crc"]:
            return None, None, "%s stock CRC mismatch (data read is wrong)" % name
        new = _zip_transform(name, raw)
        npk = zlib.compress(new, 9)[2:-4]
        if len(npk) > e["csize"]:
            return None, None, "%s compresses larger than stock (%d > %d)" % (name, len(npk), e["csize"])
        crc = zlib.crc32(new)
        writes.append((e["lho"] + 14, struct.pack("<III", crc, len(npk), len(new))))
        writes.append((e["cd"] + 16, struct.pack("<III", crc, len(npk), len(new))))
        writes.append((start, npk))
        info.append("%s %d->%d B" % (name, e["csize"], len(npk)))
    return writes, info, ""


def _keycheck(path=LIB, side=0, profile=None):
    """Read back the key bytes (6 sites from section 5 of the upstream README + 4 junction view sites). Returns (ok, [str])."""
    keys = _keylist(side, profile)
    cmds = ["echo __K__"]
    for off, n, _exp in keys:
        cmds.append("echo K %d $(od -An -tx1 -j %d -N %d %s 2>/dev/null | tr -d ' \\n')"
                    % (off, off, n, path))
    cmds.append("echo __E__")
    ok, o, e = ssh_ok("; ".join(cmds), timeout=60)
    if not ok or "__K__" not in (o or ""):
        return False, ["read-back failed: %s" % ((e or "no output")[:120])]
    body = o.split("__K__", 1)[1].split("__E__", 1)[0]
    got = {}
    for line in body.splitlines():
        p = line.split()
        if len(p) == 3 and p[0] == "K":
            got[int(p[1])] = p[2].lower()
    lines, allok = [], True
    for off, _n, exp in keys:
        g = got.get(off, "")
        good = (g == exp)
        allok = allok and good
        lines.append("%s %d %s" % ("ok" if good else "BAD", off, g or "?"))
    return allok, lines


# ---------------------------------------------------------------- enable / rollback

def _fail(steps, msg, restore=None):
    """Failure return; if apviz is still stopped (restore callback), bring it back as a safety net before returning."""
    if restore is not None:
        restore()
    return {"ok": False, "msg": msg, "steps": steps}


def apply(do_restart=True, side=2):
    """Enable in one step. **apviz keeps running throughout the build**, stopped only for the final mount-swap seconds.
    side = junction view threshold (sum of left+right lane counts, 2 or 3); 0 = junction view off."""
    if not tunnel_up():
        return {"ok": False, "msg": "SSH tunnel not connected (do step 1, USB Root, first, then start the service)"}
    steps = []

    def step(name, ok, detail=""):
        steps.append({"step": name, "ok": bool(ok), "detail": str(detail)[:200]})

    apviz_stopped = False

    def restore_apviz():
        """Safety net for layer clearing / early failure: if this run stopped apviz, immediately sv start || sv restart to bring stock back."""
        nonlocal apviz_stopped
        if not apviz_stopped:
            return True
        ok, det = _svc_start_restart(wait=2)
        step("restore apviz", ok, det)
        if ok:
            apviz_stopped = False
        return ok

    def fail(msg):
        return _fail(steps, msg, restore_apviz)

    st, err = _stat_raw()
    if st is None:
        return fail("reading car state failed: %s" % err)
    if not st.get("SZ"):
        return fail("%s not found on the car" % LIB)
    if not st.get("SZ2"):
        return fail("%s not found on the car" % ZIP)
    size = int(st["SZ"])
    step("read current state", True, "lib %d B / zip %d B" % (size, int(st["SZ2"])))

    # 1) Clear old mount layers (only stop apviz if something was actually mounted)
    nl = int(st.get("MTA") or 0)
    nz = int(st.get("MTB") or 0)
    if nl or nz:
        # Actually stop apviz first, so a server restart does not keep the .so mmap-held and make umount fail with EBUSY
        apviz_stopped = True
        ok, o, e = ssh_ok("sv stop %s 2>/dev/null; sleep 2; echo STOPPED" % SVC, timeout=60)
        step("old mount present -> stop apviz, clear layers", ok and "STOPPED" in (o or ""),
             (o or e).strip()[:120])
    try:
        nl2, hl, hz, cerr = _clear_layers()
    finally:
        # Whether clearing succeeds or fails, bring stock apviz back immediately so later failure paths never leave a black screen
        restore_apviz()
    if cerr:
        step("clear old mounts", False, cerr)
        return fail("clearing old mounts failed: %s" % cerr)
    step("clear old mounts", True, "%d layers remaining" % nl2)
    p_lib = detect_lib_profile(hl)
    p_zip = detect_zip_profile(hz)
    if p_lib is None or p_zip is None or p_lib["id"] != p_zip["id"]:
        step("identify build", False, "lib %s / zip %s" % (hl[:16], hz[:16]))
        return fail("After clearing mounts, the file hashes belong to no supported build (lib %s / zip %s; supported: %s). "
                            "This tool will not blindly patch an unknown build."
                            % (hl[:16], hz[:16],
                               ", ".join(v["label"] + " lib " + "/".join(
                                   h[:12] for h in _lib_hash_of(v)) + "... zip "
                                         + v["orig_zip"][:12] + "..." for v in PROFILES.values())))
    prof = p_lib
    step("identify build", True, prof["label"])
    step("verify stock hashes", True, "lib / zip are both stock %s" % prof["label"])

    # Re-read sizes after clearing layers: before clearing, the visible size is the mount-covered one (the previously patched 2,627,856);
    # applying the stock ELF layout constraints to it always fails -> re-clicking "enable in one step" could never pass.
    st, err = _stat_raw()
    if st is None or not st.get("SZ"):
        return fail("re-reading car state failed: %s" % (err or "no size"))
    size = int(st["SZ"])
    zip_size0 = int(st.get("SZ2") or 0)
    step("re-read sizes after clearing layers", True, "lib %d B / zip %d B" % (size, zip_size0))

    # 2) Compute the write table read-only: 8 KB ELF header + zip central directory + 4 entries
    try:
        head, herr = _read(LIB, 0, 8192, timeout=120)
        if herr:
            step("read ELF header", False, herr)
            return fail("reading ELF header failed: %s" % herr)
        lib_w = _elf_writes(head, size, prof)
    except Exception as ex:
        step("parse ELF structure", False, ex)
        return fail("ELF structure not as expected: %s" % ex)

    # Junction view rewrites the camera region (0x140540..0x141caf) -- first read back this small piece (about 6 KB) and check it against
    # upstream CAMERA_HASH; a mismatch means the wrong firmware version, and no byte has been touched yet.
    # fsd-cn has no junction view adaptation yet: skip safely with a clear notice, never reuse the old offsets.
    if side and prof["junc"]:
        cam, cerr = _read(LIB, LSD.JUNC_LO, LSD.JUNC_HI - LSD.JUNC_LO, timeout=120)
        if cerr:
            step("read back camera region", False, cerr)
            return fail("reading back camera region failed: %s" % cerr)
        if len(cam) != LSD.JUNC_HI - LSD.JUNC_LO or not _junc_check_region(cam):
            step("verify camera region hash", False, sha(cam)[:16] if cam else "empty")
            return fail("Camera region hash mismatch (expected %s, got %s) -- wrong firmware version, no bytes changed"
                                % (LSD.JUNC_HASH[:16], (sha(cam)[:16] if cam else "empty")))
        step("verify camera region hash", True, "6 KB matches upstream CAMERA_HASH")
    elif side:
        step("Junction view", True, "%s not yet adapted for junction view, safely skipped (side=%d not applied)"
             % (prof["label"], side))

    zw, zinfo, zerr = _zip_plan(prof)
    if zerr:
        step("parse zip entries", False, zerr)
        return fail("parsing zip failed: %s" % zerr)
    step("compute write table", True, "ELF header 8 KB; 4 zip entries: %s" % "; ".join(zinfo))

    # 2b) Clean up unmounted old copies: the persistent /home copies may be leftovers of the last build (especially across a firmware OTA),
    # .patch (about 122 MB) / .new (about 128 MB); not deleting them first wastes space (cloning could hit
    # No space left on device halfway) and risks reusing an old-firmware copy. The old mount layers were already
    # cleared in step 1 and apviz runs the stock library, so deleting old copies does not affect the display.
    if nl2 != 0:
        step("clean old copies", False, "%d old mount layers still not cleared, cannot safely delete old copies" % nl2)
        return _fail(steps, "%d old mount layers still not cleared, aborted (no old copies deleted)" % nl2)
    # Also clean up the legacy /var/car-menu left by old versions (frees /var space, avoids stale mount sources)
    lg = mcu_mod.legacy_cleanup()
    step("clean legacy path /var/car-menu", bool(lg.get("ok")),
         (lg.get("detail") or ("cleaned" if lg.get("removed") else "no leftovers"))[:160])
    if not lg.get("ok"):
        return _fail(steps, "Cleaning legacy path /var/car-menu failed (old mounts remain or cannot delete): %s"
                            % (lg.get("detail") or ""))
    ok, o, e = ssh_ok("rm -f %s %s %s %s && echo CLEANED" % (CA, CZ, NA, NZ), timeout=60)
    cleaned = bool(ok and "CLEANED" in (o or ""))
    step("clean old copies", cleaned, (o or e).strip()[:120])
    if not cleaned:
        return _fail(steps, "Cleaning old SR copies failed: %s" % ((e or o or "").strip()[:160]))

    # 3) Clone both copies on the car (copying stock; apviz is still running)
    ok, o, e = ssh_ok("mkdir -p %s; cp -f %s %s && chmod 644 %s && "
                      "cp -f %s %s && chmod 644 %s && echo COPIED"
                      % (CM, LIB, NA, NA, ZIP, NZ, NZ), timeout=180)
    step("clone copies on the car", ok and "COPIED" in (o or ""), (o or e).strip()[:120])
    if not ok:
        return fail("Copying copies on the car failed: %s" % e)

    # 4) dd all the way: 28 patches -> program header + code page -> 4 zip entries
    pw = [(off, new) for _n, off, _old, new in _records(prof)]
    ok, det = _run_dd(NA, pw)
    step("dd write %d patches" % len(pw), ok, det)
    if not ok:
        return fail("Writing patches failed: %s" % det)

    ok, det = _run_dd(NA, lib_w)
    step("dd write program header + code page", ok, det)
    if not ok:
        return fail("Writing program header/code page failed: %s" % det)

    if side and prof["junc"]:
        jw = LSD.junc_writes(side)
        ok, det = _run_dd(NA, jw)
        step("dd write junction view %d blocks (side>=%d)" % (len(jw), side), ok, det)
        if not ok:
            return fail("Writing junction view failed: %s" % det)

    ok, det = _run_dd(NZ, zw)
    step("dd rewrite 4 zip entries", ok, det)
    if not ok:
        return fail("Rewriting zip entries failed: %s" % det)

    # 5) Verify the copies (not mounted yet; apviz never stopped)
    ok, o, e = ssh_ok("echo N $(stat -c %%s %s) $(stat -c %%s %s)" % (NA, NZ), timeout=60)
    p = (o or "").split()
    if len(p) < 3:
        step("verify copy sizes", False, "could not get copy sizes")
        return fail("Could not get copy sizes")
    lib_size, zip_size = int(p[1]), int(p[2])
    if lib_size != prof["lib_new_size"] or zip_size != prof["zip_new_size"]:
        step("verify copy sizes", False, "lib %d (expected %d) / zip %d (expected %d)"
             % (lib_size, prof["lib_new_size"], zip_size, prof["zip_new_size"]))
        return fail("Copy sizes wrong: lib %d / zip %d (expected %d / %d)"
                           % (lib_size, zip_size, prof["lib_new_size"], prof["zip_new_size"]))
    step("verify copy sizes", True, "lib %d B / zip %d B" % (lib_size, zip_size))

    kc_side = side if prof["junc"] else 0
    kc_ok, kc_lines = _keycheck(NA, kc_side, prof)
    if not kc_ok:
        step("copy key-byte self-check", False, "; ".join(kc_lines)[:180])
        return fail("Copy key-byte self-check failed (wrong firmware version?): %s" % "; ".join(kc_lines)[:200])
    step("copy key-byte self-check", True, "%d/%d match upstream%s" % (len(kc_lines), len(kc_lines), " (including junction view side>=%d)" % side if kc_side else ""))

    # 6) Swap mounts: the only stretch where apviz is stopped
    ok, o, e = ssh_ok("mv -f %s %s && mv -f %s %s && chmod 644 %s %s && echo MOVED"
                      % (NA, CA, NZ, CZ, CA, CZ), timeout=120)
    step("place files (mv to .patch)", ok and "MOVED" in (o or ""), (o or e).strip()[:120])
    if not ok:
        return fail("Placing files failed: %s" % e)

    # If remount,bind,exec fails, roll back the just-mounted layer (avoid leaving a noexec layer blocking library loading)
    ok, o, e = ssh_ok("sv stop %s 2>/dev/null; sleep 2; "
                      "if mount --bind %s %s; then "
                      "if mount -o remount,bind,exec,nosuid,nodev %s; then "
                      "if mount --bind %s %s; then echo MOUNTED; "
                      "else umount %s 2>/dev/null; echo ZIP_MOUNT_FAIL; fi; "
                      "else umount %s 2>/dev/null; echo REMOUNT_FAIL; fi; "
                      "else echo LIB_MOUNT_FAIL; fi"
                      % (SVC, CA, LIB, LIB, CZ, ZIP, LIB, LIB), timeout=120)
    mounted_ok = bool(ok and "MOUNTED" in (o or ""))
    step("stop apviz -> bind-mount", mounted_ok, (o or e).strip()[:120])
    if not mounted_ok:
        _svc_restart(wait=3)        # even if mounting failed, bring apviz back; do not leave the display blank
        return _fail(steps, "bind-mount failed (apviz restarted): %s"
                            % ((o or e or "").strip()[:160]),
                     restore_apviz)

    if do_restart:
        ok, det = _svc_restart(wait=6)
        step("restart apviz", ok, det)

    # 7) Read back after mounting: hashes + key bytes
    kc_ok, kc_lines = _keycheck(LIB, kc_side, prof)
    step("post-mount key-byte self-check", kc_ok, "; ".join(kc_lines)[:180])
    st2, _ = _stat_raw()
    hl2 = (st2 or {}).get("SH1", "")
    hz2 = (st2 or {}).get("SH2", "")
    ca_sha = _sha_of(CA)
    cz_sha = _sha_of(CZ)
    checks = [
        {"id": 1, "expect": ca_sha[:16], "got": hl2[:16], "ok": hl2 == ca_sha},
        {"id": 2, "expect": cz_sha[:16], "got": hz2[:16], "ok": hz2 == cz_sha},
    ]
    good = bool(kc_ok) and all(x["ok"] for x in checks) and hl2 != prof["orig_lib"]
    if good:
        try:
            import trs_state
            trs_state.set_sr(int(side) or 0)
        except Exception:
            pass
    expect_lib = prof.get("new_lib") or ""
    msg = ("SR display enhancement enabled (build: %s; the mount does not survive a car reboot, re-run from this page)" % prof["label"]
           if good else "Post-mount verification mismatch, see details")
    if good and side and not prof["junc"]:
        msg += "; junction view not applied (not yet adapted for this build)"
    return {"ok": good, "msg": msg, "build": prof["label"],
            "steps": steps, "checks": checks,
            "note": "new lib hash %s (upstream finished %s); apviz state: %s"
                    % (ca_sha[:16], expect_lib[:16] or "-", _svc_status())}


def revert():
    """Revert to stock: stop apviz -> plain umount layer by layer -> delete copies -> start apviz -> verify stock hashes."""
    if not tunnel_up():
        return {"ok": False, "msg": "SSH tunnel not connected (do step 1, USB Root, first, then start the service)"}
    steps = []

    def step(name, ok, detail=""):
        steps.append({"step": name, "ok": bool(ok), "detail": str(detail)[:200]})

    ok, o, e = ssh_ok("sv stop %s 2>/dev/null; sleep 2; echo STOPPED" % SVC, timeout=60)
    step("stop apviz", ok, (o or e).strip()[:80])

    nl, hl, hz, cerr = _clear_layers()
    if cerr:
        step("unmount layer by layer", False, cerr)
    else:
        step("unmount layer by layer", True, "%d layers remaining" % nl)

    ok, o, e = ssh_ok("rm -f %s %s %s %s && echo CLEANED" % (CA, CZ, NA, NZ), timeout=60)
    step("delete copies", ok and "CLEANED" in (o or ""), (o or e).strip()[:80])
    lg = mcu_mod.legacy_cleanup()
    if lg.get("mounts") or lg.get("removed") or not lg.get("ok"):
        step("clean legacy path /var/car-menu", bool(lg.get("ok")),
             (lg.get("detail") or "")[:160])

    ok, det = _svc_restart(wait=6)
    step("start apviz", ok, det)

    st, _ = _stat_raw()
    sh1 = (st or {}).get("SH1", "")
    sh2 = (st or {}).get("SH2", "")
    p_lib = detect_lib_profile(sh1)
    p_zip = detect_zip_profile(sh2)
    zip_ok = bool(p_zip) and (p_lib is None or p_zip["id"] == p_lib["id"])
    good = bool(p_lib) and zip_ok
    exp_lib = sh1 if (p_lib and sh1 in _lib_hash_of(p_lib)) else (p_lib["orig_lib"] if p_lib else "unknown")
    exp_zip = p_lib["orig_zip"] if (p_lib and zip_ok) else (p_zip["orig_zip"] if p_zip else "unknown")
    checks = [
        {"id": 1, "expect": exp_lib[:16], "got": sh1[:16], "ok": bool(p_lib)},
        {"id": 2, "expect": exp_zip[:16], "got": sh2[:16], "ok": zip_ok},
    ]
    if good:
        try:
            import trs_state
            trs_state.set_sr(0)
        except Exception:
            pass
    supported = ", ".join("%s lib %s... / zip %s..." % (
        v["label"], "/".join(h[:12] for h in _lib_hash_of(v)), v["orig_zip"][:12])
                          for v in PROFILES.values())
    return {"ok": good,
            "build": p_lib["label"] if good else "Unknown build",
            "msg": ("Reverted to stock libApVizGodot + ap_visualization (build: %s)" % p_lib["label"])
                   if good else
                   ("Unmounted and restarted, but the file hashes are not stock for any supported build (lib %s / zip %s; supported: %s)"
                    "-- please verify manually" % (sh1[:16], sh2[:16], supported)),
            "steps": steps, "checks": checks,
            "note": "apviz state: %s" % _svc_status()}


# ---------------------------------------------------------------- entry point

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--revert", action="store_true")
    ap.add_argument("--no-restart", action="store_true")
    ap.add_argument("--build", action="store_true", help="local-only build (needs --lib / --zip)")
    ap.add_argument("--lib")
    ap.add_argument("--zip")
    ap.add_argument("--side", type=int, default=2, choices=(0, 2, 3),
                    help="junction view threshold: left+right lane count sum >= N (default 2; 0 = off)")
    a = ap.parse_args()

    if a.status:
        emit(status())
        return
    if a.build:
        if not (a.lib and a.zip):
            emit({"ok": False, "msg": "--build needs --lib and --zip"})
            return
        try:
            with open(a.lib, "rb") as f:
                lb = f.read()
            with open(a.zip, "rb") as f:
                zb = f.read()
            lp = detect_lib_profile(lb)
            zp = detect_zip_profile(zb)
            if lp is None:
                raise ValueError("lib hash %s belongs to no supported build" % sha(lb)[:16])
            if zp is None:
                raise ValueError("zip hash %s belongs to no supported build" % sha(zb)[:16])
            if lp["id"] != zp["id"]:
                raise ValueError("lib belongs to %s, zip belongs to %s; not the same build" % (lp["label"], zp["label"]))
            ln, l1 = build_lib(lb, side=a.side, profile=lp)
            zn, l2 = build_zip(zb, profile=zp)
        except Exception as ex:
            emit({"ok": False, "msg": "%s" % ex})
            return
        emit({"ok": True, "build": lp["label"], "build_id": lp["id"],
              "lib_sha": sha(ln), "zip_sha": sha(zn),
              "lib_size": len(ln), "zip_size": len(zn), "log": l1 + l2})
        return
    if a.apply:
        emit(apply(do_restart=not a.no_restart, side=a.side))
        return
    if a.revert:
        emit(revert())
        return
    emit({"ok": False, "msg": "one of --status / --apply / --revert / --build is required"})


if __name__ == "__main__":
    main()
