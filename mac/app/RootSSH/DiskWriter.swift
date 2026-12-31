import Foundation
import IOKit

// MARK: - Native disk writing (no python subprocess)
//
// Why this must happen inside the App binary:
// TCC attributes the grant to 'the process that actually calls open()'. Logs show that when writing
// /dev/rdiskN through a python subprocess, tccd records responsible_path as python3.13, not RootSSH.app,
// so checking RootSSH.app in 'Full Disk Access' never takes effect -- that path is not covered by
// RootSSH.app's grant at all. Moving open/write into this process makes the attribution RootSSH.app,
// so the user's existing FDA grant applies directly.
//
// The placement algorithm matches _payload_offset in usbdisk.py:
//   off = (total / 512 - 2) * 512;  sectorOff = off / bps * bps
// i.e. 'total 512B sector count - 2', then aligned to the device's real sector size (also correct for 4Kn drives).

enum DiskWriter {

    static let sig = Array("Intel Raid ISM Cfg Sig. ".utf8)

    // DKIOCGETBLOCKSIZE  = _IOR('d', 24, uint32_t)
    // DKIOCGETBLOCKCOUNT = _IOR('d', 25, uint64_t)
    static let IOC_BLOCKSIZE: UInt = 0x4004_6418
    static let IOC_BLOCKCOUNT: UInt = 0x4008_6419

    /// Build the 512-byte payload sector (equivalent to usbdisk.build_payload_sector)
    static func buildPayload(_ cmd: String) -> [UInt8]? {
        var b = sig
        b.append(0x0A)
        b.append(contentsOf: Array("E:REMOVE_CMD=".utf8))
        b.append(contentsOf: Array(cmd.utf8))
        b.append(0x0A)
        guard b.count <= 512 else { return nil }
        b.append(contentsOf: [UInt8](repeating: 0, count: 512 - b.count))
        return b
    }

    struct Geometry { var total: Int; var bps: Int; var source: String }

    /// Total device bytes and logical sector size. Tries three routes in order, and returns diagnostic text explaining 'why it could not be read':
    ///   1) open(/dev/diskN | /dev/rdiskN) + DKIOC ioctl -- try both nodes (a mounted volume / some
    ///      bridges only allow one of them to open; an EPERM on open means TCC does not cover this process)
    ///   2) IOKit: read the IOMedia Size/BlockSize properties directly, **without opening the device node**
    ///      -- capacity is available even if TCC rejects open (the community report 'cannot read device geometry (/dev/disk4), euid=0'
    ///      swallowed the real cause; here we add the source and errno)
    ///   3) diskutil info -plist (subprocess reads IORegistry)
    static func geometryDiag(_ dev: String) -> (g: Geometry?, err: String) {
        var errs: [String] = []
        let base = dev.replacingOccurrences(of: "/dev/rdisk", with: "disk")
        let raw = dev.hasPrefix("/dev/rdisk") ? dev
                  : dev.replacingOccurrences(of: "/dev/disk", with: "/dev/rdisk")
        for p in (raw == base ? [base] : [raw, base]) {
            let fd = open(p, O_RDONLY)
            if fd < 0 {
                errs.append("\(p): open \(String(cString: strerror(errno)))(\(errno))")
                continue
            }
            var bps: UInt32 = 0
            let r1 = ioctl(fd, IOC_BLOCKSIZE, &bps)
            let e1 = errno
            var count: UInt64 = 0
            let r2 = ioctl(fd, IOC_BLOCKCOUNT, &count)
            let e2 = errno
            close(fd)
            if r1 == 0, r2 == 0, bps > 0, count > 0 {
                return (Geometry(total: Int(count) * Int(bps), bps: Int(bps), source: "ioctl"), "")
            }
            errs.append("\(p): DKIOC ioctl r1=\(r1)(bps=\(bps),errno=\(e1) \(String(cString: strerror(e1)))) "
                        + "r2=\(r2)(count=\(count),errno=\(e2) \(String(cString: strerror(e2))))")
        }
        if let g = iokitGeometry(dev) {
            return (Geometry(total: g.total, bps: g.bps, source: "iokit"), errs.joined(separator: "; "))
        }
        errs.append("IOKit: no IOMedia properties found for this drive (device node gone?)")
        if let g = diskutilGeometry(dev) {
            return (Geometry(total: g.total, bps: g.bps, source: "diskutil"), errs.joined(separator: "; "))
        }
        errs.append("diskutil info: cannot read TotalSize either")
        return (nil, errs.joined(separator: "; "))
    }

    /// Get geometry; if the first read fails, unmount the volume and retry once (mounted volumes / some bridges only allow open after unmount)
    static func geometryWithUnmount(_ dev: String) -> (g: Geometry?, err: String) {
        var gd = geometryDiag(dev)
        if gd.g == nil {
            _ = unmount(dev)
            gd = geometryDiag(dev)
        }
        return gd
    }

    /// Compatibility with the old signature (callers that only need total/bps)
    static func geometry(_ dev: String) -> (total: Int, bps: Int)? {
        return geometryDiag(dev).g.map { ($0.total, $0.bps) }
    }

    /// IOKit: /dev/disk4 and /dev/rdisk4 map to the same IOMedia node (BSD Name)
    static func iokitGeometry(_ dev: String) -> (total: Int, bps: Int)? {
        var name = (dev as NSString).lastPathComponent
        if name.hasPrefix("r") { name = String(name.dropFirst()) }
        guard name.hasPrefix("disk") else { return nil }
        guard let matching = IOBSDNameMatching(kIOMainPortDefault, 0, name) else { return nil }
        let service = IOServiceGetMatchingService(kIOMainPortDefault, matching)
        guard service != 0 else { return nil }
        defer { IOObjectRelease(service) }
        var size: Int64 = 0
        if let p = IORegistryEntryCreateCFProperty(service, "Size" as CFString, kCFAllocatorDefault, 0) {
            size = (p.takeRetainedValue() as? NSNumber)?.int64Value ?? 0
        }
        var bps = 512
        if let p = IORegistryEntryCreateCFProperty(service, "BlockSize" as CFString, kCFAllocatorDefault, 0) {
            bps = (p.takeRetainedValue() as? NSNumber)?.intValue ?? 512
        }
        guard size > 0, bps > 0 else { return nil }
        return (Int(size), bps)
    }

    static func diskutilGeometry(_ dev: String) -> (total: Int, bps: Int)? {
        let base = dev.replacingOccurrences(of: "/dev/rdisk", with: "disk")
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/sbin/diskutil")
        p.arguments = ["info", "-plist", base]
        let pipe = Pipe(); p.standardOutput = pipe; p.standardError = pipe
        do { try p.run() } catch { return nil }
        p.waitUntilExit()
        let d = pipe.fileHandleForReading.readDataToEndOfFile()
        guard let pl = (try? PropertyListSerialization.propertyList(from: d, options: [], format: nil)) as? [String: Any] else {
            return nil
        }
        let total = (pl["TotalSize"] as? NSNumber)?.intValue ?? (pl["Size"] as? NSNumber)?.intValue ?? 0
        let bps = (pl["DeviceBlockSize"] as? NSNumber)?.intValue ?? 512
        guard total > 0, bps > 0 else { return nil }
        return (total, bps)
    }

    /// Human-readable troubleshooting hint when geometry cannot be read (do not leave just 'cannot read device geometry')
    static func geometryHint(_ dev: String) -> String {
        if !FileManager.default.fileExists(atPath: dev) {
            return "Device node \(dev) does not exist: the USB drive may have been unplugged or re-enumerated (disk number changed) -- tap 'Refresh USB drive', reselect, and retry."
        }
        return "Device node exists but capacity cannot be read: make sure the whole USB drive (/dev/diskN) is selected, not a partition or a synthesized APFS container; "
             + "unplug and replug the external drive, then tap 'Refresh USB drive'; if it still fails, check whether RootSSH.app is granted in 'Full Disk Access'."
    }

    static func geometryErrText(_ dev: String, _ err: String) -> String {
        return "Cannot read device geometry (\(dev))\n\(err)\n\(geometryHint(dev))"
    }

    /// Payload placement (sector byte offset, in-sector offset, LBA)
    static func payloadOffset(total: Int, bps: Int) -> (off: Int, inSector: Int, lba: Int) {
        let o = (total / 512 - 2) * 512
        let sectorOff = o / bps * bps
        return (sectorOff, o - sectorOff, sectorOff / bps)
    }

    /// Try both device paths. raw (/dev/rdiskN) and buffered (/dev/diskN) are independent open paths,
    /// and some USB bridge chips / virtual drives only allow one of them to be writable.
    struct Opened { var fd: Int32?; var path: String; var errs: [String] }

    static func openRW(_ dev: String) -> Opened {
        let base = dev.replacingOccurrences(of: "/dev/rdisk", with: "disk")
        let raw = dev.hasPrefix("/dev/rdisk") ? dev
                  : dev.replacingOccurrences(of: "/dev/disk", with: "/dev/rdisk")
        var errs: [String] = []
        for p in (raw == base ? [base] : [raw, base]) {
            let fd = open(p, O_RDWR)
            if fd >= 0 { return Opened(fd: fd, path: p, errs: errs) }
            errs.append("\(p) -> \(String(cString: strerror(errno)))(\(errno))")
        }
        return Opened(fd: nil, path: "", errs: errs)
    }

    /// Before writing the whole disk, all volumes on it must be unmounted first: while a volume is mounted, even root opening
    /// /dev/rdiskN gets Resource busy / Operation not permitted.
    @discardableResult
    static func unmount(_ dev: String) -> String {
        let base = dev.replacingOccurrences(of: "/dev/rdisk", with: "disk")
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/sbin/diskutil")
        p.arguments = ["unmountDisk", "force", base]
        let pipe = Pipe(); p.standardOutput = pipe; p.standardError = pipe
        do { try p.run() } catch { return "Failed to invoke diskutil" }
        p.waitUntilExit()
        let d = pipe.fileHandleForReading.readDataToEndOfFile()
        return String(data: d, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }

    /// This App's signing identity. TCC grants for ad-hoc signatures are checked by CDHash,
    /// which changes on every rebuild, so the old grant no longer matches -- this is
    /// the most common cause of 'checked in Full Disk Access yet still rejected'.
    static func signatureInfo() -> (cdhash: String, adhoc: Bool, id: String) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/codesign")
        p.arguments = ["-dv", "--verbose=4", Bundle.main.bundlePath]
        let pipe = Pipe(); p.standardOutput = pipe; p.standardError = pipe
        do { try p.run() } catch { return ("", true, "") }
        p.waitUntilExit()
        let d = pipe.fileHandleForReading.readDataToEndOfFile()
        let s = String(data: d, encoding: .utf8) ?? ""
        var cd = "", adhoc = false, id = ""
        for line in s.split(separator: "\n") {
            if line.hasPrefix("CDHash=") { cd = String(line.dropFirst(7)) }
            if line.contains("Signature=adhoc") { adhoc = true }
            if line.hasPrefix("Identifier=") { id = String(line.dropFirst(11)) }
        }
        return (cd, adhoc, id)
    }

    static func backupDir() -> String {
        let d = NSHomeDirectory() + "/Library/Application Support/TeslaRootSSH/backups"
        try? FileManager.default.createDirectory(atPath: d, withIntermediateDirectories: true)
        return d
    }

    static func stamp() -> String {
        let f = DateFormatter(); f.dateFormat = "yyyyMMdd_HHmmss"
        return f.string(from: Date())
    }

    static func esc(_ s: String) -> String {
        var o = ""
        for c in s.unicodeScalars {
            switch c {
            case "\"": o += "\\\""
            case "\\": o += "\\\\"
            case "\n": o += "\\n"
            default: o.append(Character(c))
            }
        }
        return o
    }

    /// Write the tail sector: back up -> read the whole block -> modify the trailing 512B -> write the whole block -> close, reopen, and read back to verify
    /// Returns one line of JSON (for osascript to pass back to the GUI to parse)
    static func runJSON(dev: String, cmd: String) -> String {
        var ok = false, msg = "", lba = 0, backup = "", used = ""

        func done() -> String {
            return "{\"ok\": \(ok), \"msg\": \"\(esc(msg))\", \"lba\": \(lba), "
                 + "\"backup\": \"\(esc(backup))\", \"path\": \"\(esc(used))\", "
                 + "\"euid\": \(geteuid()), \"exe\": \"\(esc(Bundle.main.executablePath ?? ""))\"}"
        }

        guard let payload = buildPayload(cmd) else {
            msg = "Command too long: payload exceeds 512 bytes"; return done()
        }
        let gd = geometryWithUnmount(dev)
        guard let g = gd.g else {
            msg = geometryErrText(dev, gd.err); return done()
        }
        let (off, inSector, lbaV) = payloadOffset(total: g.total, bps: g.bps)
        lba = lbaV

        // Unmount first: even root is rejected while mounted
        _ = unmount(dev)
        let op = openRW(dev)
        guard let fd = op.fd else {
            msg = "Both disk write paths were rejected: " + op.errs.joined(separator: "; ")
            if geteuid() == 0 {
                msg += " | Still rejected as root, meaning TCC does not cover this process; in 'Full Disk Access',"
                     + "check RootSSH.app, then quit completely and reopen"
            }
            return done()
        }
        let path = op.path
        used = path

        // Read the original sector and back it up
        var orig = [UInt8](repeating: 0, count: g.bps)
        let n1 = pread(fd, &orig, g.bps, off_t(off))
        if n1 != g.bps {
            close(fd)
            msg = "Failed to read the original sector (\(path), read \(n1)/\(g.bps) bytes)"
            return done()
        }
        backup = "\(dev.split(separator: "/").last ?? "disk")_LBA\(lba)_\(stamp()).bak"
        try? Data(orig).write(to: URL(fileURLWithPath: backupDir() + "/" + backup))

        // Modify the trailing 512 bytes, then write the whole block back
        var buf = orig
        for i in 0..<512 { buf[inSector + i] = payload[i] }
        let n2 = pwrite(fd, buf, g.bps, off_t(off))
        let werr = errno
        if n2 != g.bps {
            close(fd)
            msg = "Write to \(path) failed: \(String(cString: strerror(werr)))(\(werr)), wrote \(n2)/\(g.bps) bytes"
            return done()
        }
        fsync(fd)
        close(fd)

        // Close the handle, reopen, and read again to bypass the page cache
        let rfd = open(path, O_RDONLY)
        if rfd < 0 {
            msg = "Failed to open for read-back: \(String(cString: strerror(errno)))"; return done()
        }
        var back = [UInt8](repeating: 0, count: g.bps)
        let n3 = pread(rfd, &back, g.bps, off_t(off))
        close(rfd)
        if n3 != g.bps {
            msg = "Read-back failed (\(n3)/\(g.bps) bytes)"; return done()
        }

        if let bad = (0..<512).first(where: { back[inSector + $0] != payload[$0] }) {
            // Verification failed -> write the original sector back
            let fd2 = open(path, O_RDWR)
            if fd2 >= 0 {
                _ = pwrite(fd2, orig, g.bps, off_t(off)); fsync(fd2); close(fd2)
            }
            msg = "Read-back verification failed: byte \(bad) mismatch (read 0x\(String(format: "%02x", back[inSector + bad]))"
                + ", expected 0x\(String(format: "%02x", payload[bad]))), original sector restored"
            return done()
        }

        ok = true
        msg = "Wrote LBA \(lba)"
        return done()
    }

    // MARK: - 300.12 whole-disk LVM image (erases the USB drive)

    static let lvmImageSize = 128 * 1024 * 1024
    static let lvmBlobBytes = 10752
    static let lvmAgentLBA = 131072
    static let lvmAgentBytes = 8192

    /// Write the 128 MiB LVM image to the whole disk (B_66030 + LBA 131072 root agent).
    /// The image file is generated by lvm_usb.py --build (with the current NIC IP -> REV_HOSTS); here we only
    /// open()/write() as the App itself (see the file header for TCC attribution).
    static func runLVMJSON(dev: String, img: String) -> String {
        var ok = false, msg = "", used = ""
        func done() -> String {
            return "{\"ok\": \(ok), \"msg\": \"\(esc(msg))\", \"path\": \"\(esc(used))\", "
                 + "\"euid\": \(geteuid()), \"exe\": \"\(esc(Bundle.main.executablePath ?? ""))\"}"
        }
        guard let data = try? Data(contentsOf: URL(fileURLWithPath: img)) else {
            msg = "Cannot read image file \(img)"; return done()
        }
        guard data.count == lvmImageSize else {
            msg = "Image size is \(data.count) bytes, expected \(lvmImageSize) (128 MiB)"; return done()
        }
        let gd = geometryWithUnmount(dev)
        guard let g = gd.g else {
            msg = geometryErrText(dev, gd.err); return done()
        }
        guard g.total >= lvmImageSize else {
            msg = "USB drive is only \(g.total / 1024 / 1024) MiB (< 128 MiB), too small for the LVM image"
                + "(capacity source: \(g.source), block size \(g.bps))"; return done()
        }

        // Unmount first: even root is rejected while mounted
        _ = unmount(dev)
        let op = openRW(dev)
        guard let fd = op.fd else {
            msg = "Both disk write paths were rejected: " + op.errs.joined(separator: "; ")
            if geteuid() == 0 {
                msg += " | Still rejected as root, meaning TCC does not cover this process; in 'Full Disk Access',"
                     + "check RootSSH.app, then quit completely and reopen"
            }
            return done()
        }
        let path = op.path
        used = path

        // Write 128 MiB in chunks (a single 128 MiB pwrite short-writes on some USB bridges)
        let step = 4 * 1024 * 1024
        var off = 0
        while off < data.count {
            let n = min(step, data.count - off)
            let rc = data.withUnsafeBytes { (raw: UnsafeRawBufferPointer) -> Int in
                pwrite(fd, raw.baseAddress! + off, n, off_t(off))
            }
            if rc != n {
                let e = errno
                msg = "Write to \(path) failed at offset \(off): \(String(cString: strerror(e)))(\(e)), wrote \(rc)/\(n) bytes"
                close(fd); return done()
            }
            off += n
        }
        fsync(fd); close(fd)

        // Close, reopen, and read back to verify (only the two regions the car actually reads: LBA 0..20 and 8 KB from LBA 131072)
        let rfd = open(path, O_RDONLY)
        if rfd < 0 { msg = "Failed to open for read-back: \(String(cString: strerror(errno)))"; return done() }
        defer { close(rfd) }
        var blk = [UInt8](repeating: 0, count: lvmBlobBytes + lvmAgentBytes)
        let n1 = pread(rfd, &blk, lvmBlobBytes, 0)
        let n2 = pread(rfd, &blk[lvmBlobBytes], lvmAgentBytes, off_t(lvmAgentLBA * 512))
        let exp = [UInt8](data)
        if n1 != lvmBlobBytes || n2 != lvmAgentBytes {
            msg = "Read-back failed (blob \(n1)/\(lvmBlobBytes), agent \(n2)/\(lvmAgentBytes))"; return done()
        }
        if let bad = (0..<lvmBlobBytes).first(where: { blk[$0] != exp[$0] }) {
            msg = "Read-back verification failed: LBA 0 region byte \(bad) mismatch (read 0x\(String(format: "%02x", blk[bad]))"
                + ", expected 0x\(String(format: "%02x", exp[bad]))), try another USB drive"
            return done()
        }
        let abase = lvmAgentLBA * 512
        if let bad = (0..<lvmAgentBytes).first(where: { blk[lvmBlobBytes + $0] != exp[abase + $0] }) {
            msg = "Read-back verification failed: LBA \(lvmAgentLBA) agent byte \(bad) mismatch (read 0x\(String(format: "%02x", blk[lvmBlobBytes + bad]))"
                + ", expected 0x\(String(format: "%02x", exp[abase + bad]))), try another USB drive"
            return done()
        }
        ok = true
        msg = "Wrote the 128 MiB LVM image to the whole disk (LBA 0 blob + LBA \(lvmAgentLBA) agent); this erases the existing data on that USB drive"
        return done()
    }
}
