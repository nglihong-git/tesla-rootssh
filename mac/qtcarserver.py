#!/usr/bin/env python3
"""QtCarServer patch locator (across firmware versions).

Locate by symbol name the "country code == CN" conditional jumps in two functions, plus the mobileDashcamViewerEnabled
entry point, convert to **file offsets**, and output JSON. Offsets are not hardcoded; just re-run after a firmware change.

Usage:
  python3 qtcarserver.py --bin /tmp/QtCarServer            # output JSON
  python3 qtcarserver.py --bin /tmp/QtCarServer --human    # human-readable

Depends on capstone + pyelftools; if missing, **only when the file truly matches the built-in offset table's original bytes (or already-patched bytes)**
does it fall back to the built-in offset table (valid only for the 2026.26.200.11 non-fsd-cn build); otherwise it errors clearly and says this build
needs the dependencies installed or symbol-based auto-location; it never outputs the non-fsd-cn hardcoded offsets as if they were offsets in the current file.
"""
import sys
import json
import argparse
import hashlib

# Built-in offsets for known firmware (vaddr -> file offset is converted via program headers; file offsets are given directly here)
KNOWN = {
    "2026.26.200.11": {
        "firmware": "2026.26.200.11",
        "source": "builtin",
        "build": "2026.26.200.11 non-fsd-cn",
        "patches": [
            {"id": 1, "what": "hasMobileDashcamViewer CN check", "offset": 0xC183F7,
             "old": "75", "new": "eb", "kind": "jcc"},
            {"id": 2, "what": "mobileDashcamViewerEnabled CN check", "offset": 0xC1852C,
             "old": "75", "new": "eb", "kind": "jcc"},
            {"id": 3, "what": "mobileDashcamViewerEnabled entry", "offset": 0xC184F0,
             "old": "5553488d35c7", "new": "b801000000c3", "kind": "entry"},
        ],
    }
}

def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _matches_known(data, entry):
    """Whether the built-in offset table applies to this file: every site must match known original or patched bytes."""
    for p in entry["patches"]:
        off = p["offset"]
        old = bytes.fromhex(p["old"])
        new = bytes.fromhex(p["new"])
        cur = data[off:off + max(len(old), len(new))]
        if not (cur.startswith(old) or cur.startswith(new)):
            return False, p
    return True, None


def _load_deps():
    """Load disassembly dependencies; return (ELFFile, Cs, CS_ARCH_X86, CS_MODE_64) or raise."""
    from elftools.elf.elffile import ELFFile
    from capstone import Cs, CS_ARCH_X86, CS_MODE_64
    return ELFFile, Cs, CS_ARCH_X86, CS_MODE_64

SYM_VIEWER = "hasMobileDashcamViewer"
SYM_ENABLED = "mobileDashcamViewerEnabled"
CN_LITTLE = 0x434E  # "CN" little-endian


def _vaddr_to_off(elf, addr):
    """Convert a virtual address to a file offset.

    Prefer the PT_LOAD segment table (executables); with no segment table (ET_REL object files),
    fall back to the "which section contains the address" method.
    """
    found = False
    for seg in elf.iter_segments():
        if seg["p_type"] != "PT_LOAD":
            continue
        found = True
        v, sz, off = seg["p_vaddr"], seg["p_filesz"], seg["p_offset"]
        if v <= addr < v + sz:
            return off + (addr - v)
    if found:
        return None
    for sec in elf.iter_sections():
        try:
            a, sz, off = sec["sh_addr"], sec["sh_size"], sec["sh_offset"]
        except Exception:
            continue
        if a == 0 or sz == 0:
            continue
        if a <= addr < a + sz:
            return off + (addr - a)
    return None


def _find_syms(elf):
    """Find the two target functions in .dynsym / .symtab (C++ name just needs to contain the function name).

    Also record the symbol's section, so ET_REL object files can convert via "section offset + symbol offset".
    """
    out = {}
    for secname in (".dynsym", ".symtab"):
        try:
            sec = elf.get_section_by_name(secname)
        except Exception:
            sec = None
        if sec is None:
            continue
        for s in sec.iter_symbols():
            n = s.name
            if not n or s["st_value"] == 0:
                continue
            for key in (SYM_VIEWER, SYM_ENABLED):
                if key in n and key not in out:
                    out[key] = {"name": n, "addr": s["st_value"], "size": s["st_size"],
                                "shndx": s["st_shndx"]}
    return out


def _sym_to_off(elf, sym):
    """Symbol -> file offset.

    Executable: vaddr converted via PT_LOAD; ET_REL: st_value is the offset within the section,
    file offset = section sh_offset + st_value.
    """
    off = _vaddr_to_off(elf, sym["addr"])
    if off is not None:
        return off
    idx = sym.get("shndx")
    if not isinstance(idx, int):
        return None
    try:
        sec = elf.get_section(idx)
    except Exception:
        return None
    if sec is None or not sec["sh_size"]:
        return None
    return sec["sh_offset"] + sym["addr"]


def _jcc_after_cn(md, data, start, size):
    """Find the conditional jump immediately following `cmp reg, 0x434e` in the function body.

    start/size are both **file offsets**; capstone disassembles with start as the base address,
    so ins.address converts to a file offset as start + (ins.address - start).
    Supports 2-byte jcc (0x70..0x7f, change to 0xEB unconditional jump) and 6-byte jcc
    (0f 80..8f, change to E9 + rel32).
    """
    hits = []
    prev_cn = False
    for ins in md.disasm(data[start:start + size], start):
        if prev_cn and ins.mnemonic.startswith("j"):
            off = ins.address
            if ins.size == 2 and 0x70 <= data[off] <= 0x7F:
                hits.append({"offset": off, "old": data[off:off + 2].hex(),
                             "new": "eb" + data[off + 1:off + 2].hex(),
                             "kind": "jcc", "at": hex(ins.address)})
            elif ins.size == 6 and data[off] == 0x0F:
                hits.append({"offset": off, "old": data[off:off + 6].hex(),
                             "new": "e9" + data[off + 2:off + 6].hex(),
                             "kind": "jcc", "at": hex(ins.address)})
            prev_cn = False
            continue
        prev_cn = False
        if ins.mnemonic == "cmp" and len(ins.operands) == 2:
            try:
                prev_cn = (ins.operands[1].imm == CN_LITTLE)
            except Exception:
                prev_cn = False
    return hits


def locate(path):
    """Locate the three patch sites. Returns a dict (with patches / source / error info)."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except Exception as e:
        return {"ok": False, "msg": "cannot read binary: %s" % e}
    sha = _sha256(data)

    try:
        ELFFile, Cs, CS_ARCH_X86, CS_MODE_64 = _load_deps()
    except Exception as e:
        # No dependencies: only fall back when the file truly matches the built-in table's original/new bytes; never misreport another build
        # (e.g. fsd-cn) using the built-in offsets
        k = KNOWN.get("2026.26.200.11")
        if k:
            okk, badp = _matches_known(data, k)
            if okk:
                r = dict(k)
                r.update({"ok": True, "sha256": sha,
                          "note": "capstone/pyelftools not installed, using built-in offsets (only valid for %s)" % k.get("build", "2026.26.200.11")})
                return r
            return {"ok": False, "sha256": sha,
                    "msg": ("capstone/pyelftools missing (%s), and this file (sha256=%s) at built-in offset @0x%X"
                            "matches neither the known original bytes (%s) nor the known patched bytes (%s), so the non-fsd-cn built-in offsets cannot be applied;"
                            "please pip install capstone pyelftools first and retry (for fsd-cn and other new builds, use symbol-based auto-location)"
                            % (e, sha[:16], badp["offset"], badp["old"], badp["new"]))}
        return {"ok": False, "msg": "capstone/pyelftools missing and no built-in offset table: %s" % e}

    try:
        import io
        with io.BytesIO(data) as f:
            elf = ELFFile(f)
            syms = _find_syms(elf)
            if SYM_VIEWER not in syms or SYM_ENABLED not in syms:
                return {"ok": False,
                        "msg": "target function not found in the symbol table (firmware may have renamed it or been stripped)",
                        "found": sorted(syms.keys())}

            md = Cs(CS_ARCH_X86, CS_MODE_64)
            md.detail = True

            patches = []
            for key, what in ((SYM_VIEWER, "hasMobileDashcamViewer CN check"),
                              (SYM_ENABLED, "mobileDashcamViewerEnabled CN check")):
                s = syms[key]
                sz = s["size"] or 0x800
                off = _sym_to_off(elf, s)
                if off is None:
                    return {"ok": False, "msg": "cannot convert address of %s to a file offset" % key}
                hits = _jcc_after_cn(md, data, off, sz)
                if not hits:
                    return {"ok": False,
                            "msg": "no conditional jump after cmp ...,0x434e found in %s (this firmware may have been refactored)" % key,
                            "func": s["name"], "vaddr": hex(s["addr"])}
                h = hits[0]
                h.update({"what": what, "func": s["name"], "id": len(patches) + 1})
                patches.append(h)

            # 3. Function entry returns true directly
            s = syms[SYM_ENABLED]
            off = _sym_to_off(elf, s)
            if off is None:
                return {"ok": False, "msg": "cannot convert entry address of %s to a file offset" % SYM_ENABLED}
            old = data[off:off + 6].hex()
            patches.append({"id": 3, "what": "mobileDashcamViewerEnabled entry (return true directly)",
                            "func": s["name"], "offset": off, "old": old,
                            "new": "b801000000c3", "kind": "entry",
                            "at": hex(s["addr"])})

        return {"ok": True, "source": "disasm", "bin_size": len(data), "sha256": sha,
                "patches": patches}
    except Exception as e:
        return {"ok": False, "msg": "%s" % e}


def human(r):
    if not r.get("ok"):
        return "location failed: " + str(r.get("msg"))
    note = r.get("note", "")
    lines = ["source: %s %s" % (r.get("source"), note)]
    for p in r["patches"]:
        lines.append("  #%d %-42s off=0x%X  %s -> %s"
                     % (p["id"], p["what"], p["offset"], p["old"], p["new"]))
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True, help="local path to QtCarServer")
    ap.add_argument("--human", action="store_true")
    ap.add_argument("--json", action="store_true", help="force JSON output (default)")
    a = ap.parse_args()
    r = locate(a.bin)
    if a.human:
        print(human(r))
    else:
        print(json.dumps(r, ensure_ascii=False))


if __name__ == "__main__":
    main()
