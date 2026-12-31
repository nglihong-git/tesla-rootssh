#!/usr/bin/env python3
"""300.12 LVM trigger chain: pe retuning and CRC recomputation for the AMD / Atom chips.

Atom (Intel MCU2) runs the same lvm2 version as AMD but with a different heap layout, so 4
stripe extents in the metadata must be retuned (pe49/pe55/pe59/pe61; the full Atom value set was verified on a real 2026.26.300.12 car). This locks in:
  - the stock AMD blob is unchanged (sha 2c04da17...)
  - Atom blob = AMD blob with 4 numbers changed + the mda_header and raw_locn CRCs recomputed
  - the recomputed Atom blob touches only the 4 numbers in the text and the two CRCs
"""
import hashlib
import os
import re
import struct
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAC_DIR = os.path.join(ROOT, "mac")
if MAC_DIR not in sys.path:
    sys.path.insert(0, MAC_DIR)

import lvm_usb as L  # noqa: E402

ATOM_SHA = "5ea143f9b3ea60c5cdd25c66beaa4e2100bbf46bb337037cbd25649452775e2e"


class TestLvmChip(unittest.TestCase):
    def test_amd_blob_untouched(self):
        b = L.blob_for_chip("amd")
        self.assertEqual(len(b), L.BLOB_BYTES)
        self.assertEqual(hashlib.sha256(b).hexdigest(), L.BLOB_SHA256)
        self.assertEqual(L.chip_of_blob(b), "amd")

    def test_atom_blob_only_changes_pe_and_crc(self):
        amd, atom = L.blob_for_chip("amd"), L.blob_for_chip("atom")
        self.assertEqual(len(atom), L.BLOB_BYTES)
        # LBA0 loader and LBA1 label are unchanged
        self.assertEqual(amd[:512], atom[:512])
        self.assertEqual(amd[512:4096], atom[512:4096])
        # Only the mda_header (4-byte own crc + 4-byte raw_locn crc) and the pe numbers in the text may change
        t0, tlen = L._vg_text_span(amd)
        diffs = [i for i in range(L.BLOB_BYTES) if amd[i] != atom[i]]
        for i in diffs:
            self.assertTrue((4096 <= i < 4100) or (4152 <= i < 4156)
                            or (t0 <= i < t0 + tlen),
                            "unexpected diff at %d" % i)
        # Only 4 digit changes should occur at the pe numbers (the rest is the two 4-byte CRCs)
        self.assertLessEqual(len(diffs), 16 + 12)

    def test_atom_pe_values_match_community(self):
        atom = L.blob_for_chip("atom")
        t0, tlen = L._vg_text_span(atom)
        text = atom[t0:t0 + tlen].decode("latin1")
        i = text.index("stripes = [")
        j = text.index("]", i)
        ents = re.findall(r'"(pv\d+)",\s*(\d+)', text[i:j])
        got = tuple(int(ents[k][1]) for k in L.PE59_SLOTS)
        # pe49 = 0x69c77 + 0x1a0 = 0x69e17 = 433687 (Atom value verified on a real car)
        self.assertEqual(got[0], 0x69C77 + 0x1A0)
        self.assertEqual(got[0], 433687)
        self.assertEqual(got[1], 0xFFEE4F4)
        self.assertEqual(got[2], 0xFFB6204)
        self.assertEqual(got[3], 0xFE3CB29)
        self.assertEqual(got, L.PE_ATOM)
        # The other stripe entries match AMD
        for k, (pv, ext) in enumerate(ents):
            if k not in L.PE59_SLOTS:
                self.assertIn(ext, ("0", "1", "57408", "65520", "57240", "64640",
                                    "320319", "319975", "319967", "319959"))

    def test_atom_crcs_recomputed_and_valid(self):
        atom = L.blob_for_chip("atom")
        t0, tlen = L._vg_text_span(atom)
        text = atom[t0:t0 + tlen]
        self.assertEqual(struct.unpack_from("<I", atom, L.MDA_OFFSET + 56)[0], L._lvm_crc(text))
        mda = atom[L.MDA_OFFSET:L.MDA_OFFSET + L.MDA_HDR_BYTES]
        self.assertEqual(struct.unpack_from("<I", atom, L.MDA_OFFSET)[0], L._lvm_crc(mda[4:]))
        # Other fields in the text are untouched: seqno is still 2
        self.assertIn(b"seqno = 2", text)

    def test_atom_sha_and_chip_detect(self):
        self.assertEqual(L.blob_sha256("atom"), ATOM_SHA)
        self.assertEqual(L.chip_of_blob(L.blob_for_chip("atom")), "atom")
        self.assertEqual(L.chip_of_blob(b"\0" * 10752), "")

    def test_build_image_uses_chip_blob(self):
        raw_a, ag = L.build_image("10.0.0.5", 2222, "amd")
        raw_t, _ = L.build_image("10.0.0.5", 2222, "atom")
        self.assertEqual(len(raw_a), L.IMG_SIZE)
        self.assertEqual(raw_a[:L.BLOB_BYTES], L.blob_for_chip("amd"))
        self.assertEqual(raw_t[:L.BLOB_BYTES], L.blob_for_chip("atom"))
        self.assertEqual(raw_a[L.AGENT_LBA * 512:L.AGENT_LBA * 512 + len(ag)], ag)
        self.assertIn(b'REV_HOSTS="10.0.0.5"', ag)
        with self.assertRaises(ValueError):
            L.build_image("10.0.0.5", 2222, "riscv")

    def test_retune_rejects_wrong_base_or_width(self):
        good = L.load_blob()
        with self.assertRaises(ValueError):
            L.retune_blob(good, (1, 2, 3, 4))          # different digit count
        with self.assertRaises(ValueError):
            L.retune_blob(L.blob_for_chip("atom"), L.PE_ATOM)  # not the stock AMD values
        with self.assertRaises(ValueError):
            L.retune_blob(good, (433687, 268362996))

    def test_parity_mac_win(self):
        for rel in ("lvm_usb.py", "lvm/B_66030_blob.bin", "lvm/ssh_agent.sh",
                    "lvm/sector_agent.sh"):
            with open(os.path.join(MAC_DIR, rel), "rb") as a, \
                    open(os.path.join(ROOT, "win", "scripts", rel), "rb") as b:
                self.assertEqual(a.read(), b.read(), "mismatch in " + rel)


class TestEsp32Gadget(unittest.TestCase):
    """ESP32-S3 gadget: both blob headers are generated by lvm_usb.py; the sketch picks one via G_CHIP_ATOM."""

    GADGET_DIR = os.path.join(ROOT, "esp32", "lvm_gadget")

    @staticmethod
    def _parse_header(text):
        body = text.split("{", 1)[1].rsplit("}", 1)[0]
        return bytes(int(x, 16) for x in re.findall(r"0x[0-9a-fA-F]{2}", body))

    def test_headers_match_generated_blobs(self):
        a = self._parse_header(L.esp32_header("amd"))
        t = self._parse_header(L.esp32_header("atom"))
        self.assertEqual(a, L.blob_for_chip("amd"))
        self.assertEqual(t, L.blob_for_chip("atom"))
        self.assertEqual(len(a), L.BLOB_BYTES)
        self.assertEqual(len(t), L.BLOB_BYTES)
        self.assertIn("USB_BLOB_AMD_LEN 10752u", L.esp32_header("amd"))
        self.assertIn("USB_BLOB_ATOM_LEN 10752u", L.esp32_header("atom"))
        self.assertIn(ATOM_SHA, L.esp32_header("atom"))

    def test_checked_in_headers_up_to_date(self):
        for chip in ("amd", "atom"):
            path = os.path.join(self.GADGET_DIR, "usb_blob_%s.h" % chip)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), L.esp32_header(chip),
                                 "usb_blob_%s.h is stale: cd mac && python3 lvm_usb.py "
                                 "--emit-esp32-headers ../esp32/lvm_gadget" % chip)

    def test_sketch_uses_chip_selector_and_ran_marker(self):
        with open(os.path.join(self.GADGET_DIR, "lvm_gadget.ino"), encoding="utf-8") as f:
            s = f.read()
        self.assertIn("#define G_CHIP_ATOM 1", s)
        self.assertIn('#include "usb_blob_amd.h"', s)
        self.assertIn('#include "usb_blob_atom.h"', s)
        self.assertNotIn("usb_blob_cmd", s)          # the community version's hardcoded AMD blob has been replaced with two blobs
        self.assertIn("RAN_LBA   = 131329", s)
        self.assertIn("g_ran_mark == (uint8_t)'L'", s)
        self.assertIn('\\"ran\\":%s', s)

    def test_ran_marker_constants(self):
        self.assertEqual(L.RAN_MARK_LBA * 512, 131329 * 512)
        self.assertEqual(L.RAN_MARK, ord("L"))


class TestSectorMailbox(unittest.TestCase):
    """Sector-mailbox disk layout (f699e1e5..., verified on a real car in the 300.12 Atom handoff package): LBA 131072 = AGENT_SCRIPT 1777 B,
    LBA 131200 = pre-seeded command, LBA 131264 output, 131328 status, 131329 'L', 131400..131448 debug flags."""

    VERIFIED_IMG_SHA = "f699e1e53feee2485cab3c51e29decd8df52e02e3d9abf17a56ded08a7ae0355"

    def test_sector_agent_is_ino_script(self):
        """lvm/sector_agent.sh is byte-identical to the AGENT_SCRIPT embedded in the esp32 sketch (the same rapRabbit script)."""
        ag = L.load_sector_agent()
        self.assertEqual(len(ag), 1777)
        self.assertEqual(ag, L.load_sector_agent())
        ino = os.path.join(ROOT, "esp32", "lvm_gadget", "lvm_gadget.ino")
        with open(ino, encoding="utf-8") as f:
            src = f.read()
        s = src.index('R"AGENT(') + len('R"AGENT(')
        e = src.index(')AGENT"', s)
        self.assertEqual(ag, src[s:e].encode("utf-8"))

    def test_atom_sector_image_matches_verified_package(self):
        """Atom + sector + default command `id; uname -a` == the handoff package image f699e1e5... verified on a real car (byte for byte)."""
        raw, ag = L.build_sector_image("", 2222, "atom")
        self.assertEqual(len(raw), L.IMG_SIZE)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), self.VERIFIED_IMG_SHA)
        self.assertEqual(raw[:L.BLOB_BYTES], L.blob_for_chip("atom"))
        self.assertEqual(raw[L.AGENT_LBA * 512:L.AGENT_LBA * 512 + 1777], ag)
        # Everything else is zero (except the pre-seeded command sector 131200)
        nz = [i for i in range(L.IMG_SIZE // 512) if any(raw[i * 512:(i + 1) * 512])]
        self.assertEqual(nz, [0, 1] + list(range(8, 21)) + [131072, 131073, 131074, 131075, 131200])
        self.assertTrue(raw[L.CMD_LBA * 512:].startswith(b"1\nid; uname -a"))

    def test_build_image_agent_mode_dispatch(self):
        raw_s, ag_s = L.build_image("10.0.0.5", 2222, "atom", "sector")
        self.assertEqual(ag_s, L.load_sector_agent())
        self.assertEqual(L.agent_kind(ag_s), "sector")
        raw_ssh, ag_ssh = L.build_image("10.0.0.5", 2222, "amd")
        self.assertEqual(L.agent_kind(ag_ssh), "ssh")
        self.assertIn(b'REV_HOSTS="10.0.0.5"', ag_ssh)
        with self.assertRaises(ValueError):
            L.build_image("10.0.0.5", 2222, "amd", "nope")
        # In sector mode hosts/port do not affect the disk layout (the mailbox needs no network)
        raw2, _ = L.build_image("9.9.9.9", 3333, "atom", "sector")
        self.assertEqual(raw_s, raw2)

    def test_trigger_cmd_fits_and_shrinks(self):
        c = L.trigger_cmd(["10.0.0.1"])
        self.assertIn("for H in 10.0.0.1; do curl", c)
        self.assertNotIn("/bin/sh -c", c)
        self.assertLessEqual(len(c.encode()), 510)
        many = ["10.%d.%d.%d" % (i, i, i) for i in range(40)]
        c2 = L.trigger_cmd(many)
        self.assertLessEqual(len(c2.encode()), 510)
        with self.assertRaises(ValueError):
            L.trigger_cmd([])

    def test_send_cmd_rejects_too_long(self):
        raw = bytearray(L.IMG_SIZE)
        with self.assertRaises(ValueError):
            L._put_cmd(raw, "x" * 600)
        L._put_cmd(raw, "id", 7)
        self.assertTrue(bytes(raw[L.CMD_LBA * 512:]).startswith(b"7\nid"))


class TestUiRouting(unittest.TestCase):
    """Page 1 copy and dropdowns: both mac and win hardcode the 200.11 vs 300.12 routing, and 2b has an "agent" selector for sector."""

    def _read(self, rel):
        with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
            return f.read()

    def test_mac_ui_has_routing_and_agent(self):
        sw = self._read("mac/app/RootSSH/main.swift")
        self.assertIn("2. Cars on 200.11 and below - REMOVE_CMD disk", sw)
        self.assertIn("2b. Cars on 300.12 - LVM trigger disk", sw)
        self.assertIn("2026.26.200.11 and below", sw)
        self.assertIn("2026.26.300.12", sw)
        self.assertIn('@Published var lvmAgent = "ssh"', sw)
        self.assertIn('["--agent", "sector"]', sw)
        self.assertIn('["--agent", "sector", "--trigger"]', sw)
        self.assertIn("Sector mailbox (pre-seeded id; uname -a, no network needed)", sw)
        self.assertIn("root_confirmed", sw)
        self.assertNotIn("2. Dedicated USB drive (writes only the last N-2 sectors", sw)

    def test_win_ui_has_routing_and_agent(self):
        cs = self._read("win/PageHome.cs")
        self.assertIn("2. Cars on 200.11 and below - REMOVE_CMD disk", cs)
        self.assertIn("2b. Cars on 300.12 - LVM trigger disk", cs)
        self.assertIn("2026.26.200.11 and below", cs)
        self.assertIn("Sector mailbox (pre-seeded id; uname -a, no network needed)", cs)
        self.assertIn('--agent sector', cs)
        self.assertIn('--agent sector --trigger', cs)
        self.assertIn("lvmAgent.Items.Add", cs)
        self.assertNotIn("2. Dedicated USB drive (writes only the last N-2 sectors", cs)

    def test_win_inspect_reads_mailbox(self):
        cs = self._read("win/LvmDisk.cs")
        self.assertIn("skip=131200", cs)
        self.assertIn("131200L * 512", cs)
        self.assertIn("131264L * 512", cs)
        self.assertIn("131328L * 512", cs)
        self.assertIn("uid=0(root)", cs)
        self.assertIn("ROOT CONFIRMED", cs)

    def test_mac_disk_writer_geometry_three_paths(self):
        """'Could not read device geometry (/dev/disk4) euid=0': geometry now tries ioctl on both nodes -> IOKit -> diskutil,
        three paths plus errno diagnostics, and re-checks that the device node still exists before writing."""
        sw = self._read("mac/app/RootSSH/DiskWriter.swift")
        self.assertIn("import IOKit", sw)
        self.assertIn("static func geometryDiag", sw)
        self.assertIn("IOBSDNameMatching", sw)
        self.assertIn("IORegistryEntryCreateCFProperty", sw)
        self.assertIn('"Size" as CFString', sw)
        self.assertIn('"BlockSize" as CFString', sw)
        self.assertIn("static func diskutilGeometry", sw)
        self.assertIn("static func geometryWithUnmount", sw)
        self.assertIn("static func geometryHint", sw)
        self.assertIn("geometryErrText", sw)
        self.assertIn("source: \"ioctl\"", sw)
        self.assertIn("source: \"iokit\"", sw)
        self.assertIn("source: \"diskutil\"", sw)
        # The old bare one-line error must not reappear (diagnostics are required)
        self.assertNotIn('msg = "Could not read device geometry (\(dev))"; return done()', sw)
        msw = self._read("mac/app/RootSSH/main.swift")
        self.assertIn("--write-probe", msw)
        self.assertIn("geom_source", msw)
        self.assertIn("geom_err", msw)
        self.assertIn("geom_total", msw)
        # Re-check that the selectedDisk node still exists before elevating (disk numbers get re-enumerated)
        self.assertIn("FileManager.default.fileExists(atPath: selectedDisk)", msw)

    def test_readme_routes_and_atom_verified(self):
        md = self._read("README.md")
        self.assertIn("200.11 and below -> REMOVE_CMD disk; 300.12 -> LVM trigger disk", md)
        self.assertIn("f699e1e53feee2485cab3c51e29decd8df52e02e3d9abf17a56ded08a7ae0355", md)
        self.assertIn("0x6a040", md)
        self.assertIn("Could not read device geometry", md)
        self.assertIn("iokit", md)
        self.assertIn("pe49 + 0x229", md)
        self.assertNotIn("F - 0x230` following", md)


if __name__ == "__main__":
    unittest.main()
