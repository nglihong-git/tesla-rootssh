import SwiftUI
import AppKit
import Foundation

// MARK: - Resource paths
enum Paths {
    static var scriptsDir: String { Bundle.main.resourcePath.map { $0 + "/scripts" } ?? "" }
    static let python = "/usr/bin/python3"
    static var vendor: String { scriptsDir + "/_vendor" }
    /// Runtime writable directory: logs (*.out / *.log), job.txt / remote / fixip.sh are all here.
    /// Cannot write inside the App bundle: any extra files in the bundle will break the code signing seal (codesign reports
    /// "a sealed resource is missing or invalid"), and macOS TCC will immediately revoke "Full Disk Access" authorization,
    /// causing writing to /dev/rdiskN to still return EPERM (Operation not permitted) even after privilege escalation. Same directory as sshkey.run_dir().
    static var runDir: String {
        let d = NSHomeDirectory() + "/Library/Application Support/TeslaRootSSH/run"
        try? FileManager.default.createDirectory(atPath: d, withIntermediateDirectories: true)
        return d
    }
    /// Locally generated id_tesla (not in repository / release, see sshkey.py)
    static var sshKey: String {
        NSHomeDirectory() + "/Library/Application Support/TeslaRootSSH/ssh/id_tesla"
    }
}

// MARK: - Data models
struct NicInfo: Decodable, Identifiable {
    let name: String; let ip: String; let mac: String
    var id: String { name }
    var label: String { "\(name) | \(ip) | \(mac.isEmpty ? "--" : mac)" }
}

struct DiskInfo: Decodable, Identifiable {
    let device: String
    let model: String?
    let sectors: Int?
    let size_gb: Double?
    let bps: Int?
    let lba: Int?
    var id: String { device }
    var label: String {
        let m = model ?? "External drive"
        let gb = size_gb.map { String(format: "%.1f GB", $0) } ?? "?"
        let sec = sectors.map { "\($0) sectors" } ?? "?"
        return "\(device) | \(m) | \(gb) | \(sec)"
    }
}

struct CfgItem: Decodable, Identifiable {
    let key: String; let kind: String; let module: String; let desc: String
    let def: String; let current: String; let initial: String?
    let changed: Bool; let editable: Bool
    let liveMissing: Bool?; let source: String?
    var id: String { key }
    var isLiveMissing: Bool { liveMissing == true }
    enum CodingKeys: String, CodingKey {
        case key, kind, module, desc, current, initial, changed, editable, source
        case def = "default"
        case liveMissing = "live_missing"
    }
}

struct CfgDump: Decodable {
    let tunnel: Bool; let offline: Bool
    let total: Int; let editable: Int; let changed: Int
    let liveMissing: Int?
    let items: [CfgItem]
    enum CodingKeys: String, CodingKey {
        case tunnel, offline, total, editable, changed, items
        case liveMissing = "live_missing"
    }
}

struct FileEntry: Decodable, Identifiable {
    let name: String; let path: String; let isDir: Bool
    let size: Int; let mode: String; let mtime: String?
    var id: String { path }
}

// MARK: - Backend
@MainActor
final class Backend: ObservableObject {
    // Service status
    @Published var httpUp = false
    @Published var sshUp = false
    @Published var tunnelUp = false
    @Published var servicesRunning = false
    @Published var statusLine = "Not started"
    @Published var logs = "(no logs yet)"

    // NIC / disk
    @Published var nics: [NicInfo] = []
    @Published var selectedNic = ""
    @Published var disks: [DiskInfo] = []
    @Published var selectedDisk = ""
    @Published var usbMsg = ""
    @Published var busy = false

    // 300.12 LVM trigger chain (whole disk 128 MiB, erases the USB drive)
    @Published var lvmMsg = ""
    @Published var lvmBusy = false
    /// Car chip: amd (Ryzen, default) / atom (Intel MCU2) -- the two use different LVM metadata pe tuning
    @Published var lvmChip = "amd"
    /// 300.12 on-disk agent: ssh (default, LBA 131072 = ssh_agent.sh reverse-connects to the PC)
    /// / sector (sector mailbox, pre-embedded id; uname -a, no network) / sector_trigger (sector mailbox + pre-embedded trigger command that pulls fixip.sh)
    @Published var lvmAgent = "ssh"

    // Config page
    @Published var cfg: CfgDump?
    @Published var cfgLoading = false
    @Published var cfgMsg = ""

    // Custom command
    @Published var cmdOutput = "(waiting for a command)"
    @Published var cmdHistory: [String] = []

    // File manager
    @Published var files: [FileEntry] = []
    @Published var filePath = "/"
    @Published var fileMsg = ""
    @Published var fileText = ""

    // Remote Sentry playback (mcu-mods)
    @Published var mcuStatus: [String: Any] = [:]
    @Published var mcuMsg = "Tap 'Read current status' to see the car's current patch / xpin / flag-file status"
    @Published var mcuBusy = false
    @Published var mcuLocateMsg = ""

    // Car library patch groups (car_patch.py: vent / theater / drivemodes / otahide / summon / fsd / noelon)
    @Published var cgList: [[String: Any]] = []
    @Published var cgStatus: [String: Any] = [:]
    @Published var cgMsg = "Tap 'Read current status' to see each patch group's status"
    @Published var cgBusy = false
    @Published var cgPicked = ""

    // SR display enhancement (sr_enhance.py: libApVizGodot + ap_visualization.zip)
    @Published var srStatus: [String: Any] = [:]
    @Published var srMsg = "Tap 'Read current status' to see the SR enhancement status"
    @Published var srBusy = false
    @Published var srSide = 2          // Intersection bird's-eye threshold: 0 off / 2 / 3

    // EAP without a module (eap_mod.py: sdv VAPI_autopilot=2 + keepalive + start on boot)
    @Published var eapStatus: [String: Any] = [:]
    @Published var eapMsg = "Tap 'Read current status' to see the EAP keepalive status"
    @Published var eapBusy = false

    // One-tap restore after a car reboot (restore.py)
    @Published var restoreMsg = "Tap 'View record' to see the installed-patch record"
    @Published var restoreBusy = false

    private var agentProc: Process?
    private var revProc: Process?

    // MARK: Execution
    nonisolated static func run(_ cmd: String, env: [String: String]? = nil) -> (Int32, String) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/sh")
        p.arguments = ["-c", cmd]
        if let env = env {
            var e = ProcessInfo.processInfo.environment
            for (k, v) in env { e[k] = v }
            p.environment = e
        }
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        do { try p.run() } catch { return (1, "run error: \(error)") }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return (p.terminationStatus, String(data: data, encoding: .utf8) ?? "")
    }

    nonisolated static func runAsync(_ cmd: String, env: [String: String]? = nil) async -> (Int32, String) {
        await withCheckedContinuation { cont in
            DispatchQueue.global(qos: .userInitiated).async {
                cont.resume(returning: Backend.run(cmd, env: env))
            }
        }
    }

    nonisolated static func q(_ s: String) -> String {
        "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    /// AppleScript string literals must use double quotes, and inner backslashes and double quotes must be escaped.
    /// Stuffing the shell single-quote form straight into `do shell script ...` gives a -2741 syntax error.
    nonisolated static func osaq(_ s: String) -> String {
        "\"" + s.replacingOccurrences(of: "\\", with: "\\\\")
                  .replacingOccurrences(of: "\"", with: "\\\"") + "\""
    }

    /// Turn make_usb.py's JSON result into a message the user can understand directly.
    /// Key point: do not dump the whole JSON into the UI (it gets truncated, losing exactly the most useful fields).
    nonisolated static func friendly(_ o: String) -> String {
        guard let s = o.range(of: "{"),
              let d = String(o[s.lowerBound...]).data(using: .utf8),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
            return String(o.suffix(300))
        }
        let msg = (j["msg"] as? String) ?? ""
        let log = (j["diag_log"] as? String) ?? ""
        var out = msg.isEmpty ? "Disk write failed (no reason returned)" : msg
        if let euid = j["euid"] as? Int { out += "\n(process euid=\(euid))" }
        if !log.isEmpty { out += "\nDiagnostic log: \(log)" }
        return out
    }

    /// lvm_usb.py --inspect JSON -> a readable verdict.
    /// The key field is ran: first byte 'L' at LBA 131329 = the out-of-bounds write hit (the loader ran).
    /// For sector-mailbox drives (agent_mode=sector), also read the command / output / status regions: uid=0(root) in out means ROOT.
    nonisolated static func lvmFriendly(_ o: String) -> String {
        guard let s = o.range(of: "{"),
              let d = String(o[s.lowerBound...]).data(using: .utf8),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
            return String(o.suffix(300))
        }
        let chip = (j["chip"] as? String) ?? ""
        let hosts = (j["hosts"] as? String) ?? ""
        let mode = (j["agent_mode"] as? String) ?? ""
        var out = "Device \((j["model"] as? String) ?? "?")  \(j["size_gb"] ?? "?") GB"
        if j["is_lvm_boot"] as? Bool == true {
            let cn = chip == "atom" ? "Atom (Intel MCU2 · ice)" : (chip == "amd" ? "AMD (Ryzen · infoz)" : chip)
            out += "\n✅ 300.12 LVM trigger drive, chip \(cn.isEmpty ? "?" : cn)"
        } else {
            out += "\n❌ Not a 300.12 LVM trigger drive (blob sha256 matches no chip)"
        }
        if mode == "sector" { out += "; agent = sector mailbox (no network)" }
        else if j["has_agent"] as? Bool == true { out += "; agent = SSH reverse-connect ssh_agent.sh" }
        if mode != "sector" {
            if hosts.isEmpty { out += "; REV_HOSTS is empty" } else { out += "; REV_HOSTS=\(hosts)" }
        }
        if j["ran"] as? Bool == true {
            out += "\n✅ The car ran this drive (LBA 131329 = 0x4C) -- the out-of-bounds write hit cmd->filter"
        } else if let m = j["marker_byte"] as? Int {
            out += String(format: "\n⚠️ The car did not run this drive (LBA 131329 = 0x%02X, not 0x4C)"
                          + " -- chip/pe mismatch, or udev did not start pvscan; see the staged verdicts in esp32/README.md", m)
        }
        if mode == "sector" {
            let cmd = (j["cmd"] as? String) ?? ""
            let st = (j["status"] as? String) ?? ""
            let outTxt = (j["out"] as? String) ?? ""
            if !cmd.isEmpty { out += "\nCommand region 131200: " + cmd.replacingOccurrences(of: "\n", with: " ⏎ ").prefix(160) }
            if !st.isEmpty { out += "\nStatus 131328: \(st)" }
            if !outTxt.isEmpty { out += "\nOutput region 131264:\n\(outTxt.prefix(1200))" }
            if j["root_confirmed"] as? Bool == true {
                out += "\n✅ ROOT CONFIRMED: output region contains uid=0(root)"
            } else if j["ran"] as? Bool == true && outTxt.isEmpty {
                out += "\n⚠️ Loader ran but the output region is still empty: plug into the car for 10+ seconds before unplugging; or check that the id at 131200 increments (changing the command requires a new id)"
            }
        }
        return out
    }

    func pyScript(_ name: String, _ args: [String] = []) async -> (Int32, String) {
        let a = args.map(Backend.q).joined(separator: " ")
        let cmd = "cd \(Backend.q(Paths.scriptsDir)) && \(Paths.python) \(Backend.q(name)) \(a)"
        // PYTHONDONTWRITEBYTECODE: Don't let Python write __pycache__ into the App package (it will break the signature seal)
        return await Backend.runAsync(cmd, env: ["PYTHONPATH": Paths.vendor, "PYTHONDONTWRITEBYTECODE": "1"])
    }

    // MARK: Services
    private func launch(_ script: String) -> Process? {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: Paths.python)
        p.arguments = [Paths.scriptsDir + "/" + script]
        // Working directory / output logs are both placed in runDir (not written into the App bundle, see Paths.runDir)
        p.currentDirectoryURL = URL(fileURLWithPath: Paths.runDir)
        var env = ProcessInfo.processInfo.environment
        env["PYTHONPATH"] = Paths.vendor
        env["PYTHONDONTWRITEBYTECODE"] = "1"   // Do not write __pycache__ into App bundle (will break the signature seal)
        p.environment = env
        let logPath = Paths.runDir + "/" + script + ".out"
        // Truncate the previous run's output: FileHandle(forWritingAtPath:) does not truncate,
        // so without this the log pane keeps showing the old run's output after a restart.
        try? FileManager.default.removeItem(atPath: logPath)
        FileManager.default.createFile(atPath: logPath, contents: nil)
        if let fh = FileHandle(forWritingAtPath: logPath) {
            p.standardOutput = fh; p.standardError = fh
        }
        do { try p.run(); return p } catch { return nil }
    }

    func startServices(silent: Bool = false) async {
        guard !Paths.scriptsDir.isEmpty else { statusLine = "Resources missing"; return }
        statusLine = "Starting..."
        stopServices(quiet: true)
        _ = await pyScript("make_fixip.py", ["--nics", selectedNic])
        agentProc = launch("agent_server.py")
        revProc = launch("rev_ssh_server.py")
        servicesRunning = true
        statusLine = "Backend services ready: HTTP 8000 / reverse SSH 2222"
        refreshStatus()
    }

    func stopServices(quiet: Bool = false) {
        agentProc?.terminate(); agentProc = nil
        revProc?.terminate(); revProc = nil
        _ = Backend.run("pkill -f agent_server.py; pkill -f rev_ssh_server.py")
        servicesRunning = false
        if !quiet { statusLine = "Backend services stopped" }
        refreshStatus()
    }

    func refreshStatus() {
        let (_, o1) = Backend.run("lsof -nP -iTCP:8000 -sTCP:LISTEN 2>/dev/null | grep -c Python")
        httpUp = (Int(o1.trimmingCharacters(in: .whitespacesAndNewlines)) ?? 0) > 0
        let (_, o2) = Backend.run("lsof -nP -iTCP:2222 -sTCP:LISTEN 2>/dev/null | grep -c Python")
        sshUp = (Int(o2.trimmingCharacters(in: .whitespacesAndNewlines)) ?? 0) > 0
        let (rc3, _) = Backend.run("nc -z -G 1 127.0.0.1 2200 2>/dev/null")
        tunnelUp = (rc3 == 0)
        // "Check status" must refresh the log pane too: it previously only updated the
        // port booleans above, so the button appeared to do nothing to the logs.
        refreshLogs()
    }
}

extension Backend {
    // MARK: NIC / disk
    func refreshNics() async {
        let (rc, o) = await pyScript("netinfo.py", ["--json"])
        guard rc == 0, let d = o.data(using: .utf8),
              let arr = try? JSONDecoder().decode([NicInfo].self, from: d) else { return }
        nics = arr
        if selectedNic.isEmpty || !arr.contains(where: { $0.ip == selectedNic }) {
            selectedNic = arr.first(where: { $0.ip == arr.first?.ip })?.ip ?? (arr.first?.ip ?? "")
        }
    }

    func refreshDisks() async {
        let (rc, o) = await pyScript("make_usb.py", ["--info"])
        guard rc == 0, let d = o.data(using: .utf8),
              let arr = try? JSONDecoder().decode([DiskInfo].self, from: d) else { return }
        disks = arr
        if !arr.contains(where: { $0.device == selectedDisk }) {
            selectedDisk = arr.first?.device ?? ""
        }
    }

    // MARK: One-tap USB drive creation and SSH startup
    func createUSB() async {
        guard !selectedDisk.isEmpty else { usbMsg = "⚠️ Select a USB drive first (tap 'Refresh USB drive')"; return }
        let ip = selectedNic.isEmpty ? (nics.first?.ip ?? "") : selectedNic
        guard !ip.isEmpty else { usbMsg = "⚠️ No computer IP detected; check the network"; return }
        busy = true
        usbMsg = "1. Preparing backend services..."
        await startServices(silent: true)
        // Re-check before writing: during the seconds services take to start, the USB drive may be unplugged / re-enumerated (disk number changed),
        // and writing to the old disk number after elevation reports 'cannot read device geometry'
        if !FileManager.default.fileExists(atPath: selectedDisk) {
            let old = selectedDisk
            await refreshDisks()
            busy = false
            usbMsg = "⚠️ USB drive \(old) is gone (unplugged / re-enumerated, disk number changed); list refreshed, confirm the new disk number and tap again."
                   + (selectedDisk.isEmpty ? "" : "\nCurrently selected: \(selectedDisk)")
            return
        }
        usbMsg = "2. Writing only the last 512 bytes to \(selectedDisk), enter your system password..."
        // Write with the App's own binary (not python): TCC attributes the grant to the process that actually calls open(),
        // via python the attribution is python3.13, so checking RootSSH.app in 'Full Disk Access' has no effect.
        let exe = Bundle.main.executablePath ?? Paths.scriptsDir + "/../MacOS/RootSSH"
        let inner = "\(Backend.q(exe)) --write-tail \(Backend.q(selectedDisk)) \(Backend.q(ip))"
        let osa = "do shell script \(Backend.osaq(inner)) with administrator privileges"
        let (rc, o) = Backend.run("osascript -e \(Backend.q(osa))")
        busy = false
        if o.contains("-128") { usbMsg = "Write cancelled."; return }
        if rc == 0 && o.contains("\"ok\": true") {
            usbMsg = "✅ Created successfully: only the last 512 bytes were written, the USB drive was not erased. Plug it into the car USB port, wait 3-5 seconds, then unplug."
        } else {
            usbMsg = "❌ Creation failed:\n\(Backend.friendly(o))"
        }
    }

    func inspectDisk() async {
        guard !selectedDisk.isEmpty else { usbMsg = "⚠️ Select a USB drive first"; return }
        let py = "\(Paths.python) \(Backend.q(Paths.scriptsDir + "/make_usb.py")) --inspect \(Backend.q(selectedDisk))"
        let script = "cd \(Backend.q(Paths.scriptsDir)) && " + py
        let osa = "do shell script \(Backend.osaq(script)) with administrator privileges"
        let (_, o) = Backend.run("osascript -e \(Backend.q(osa))")
        usbMsg = "Sector check:\n" + o
    }

    func restoreDisk() async {
        guard !selectedDisk.isEmpty else { usbMsg = "⚠️ Select a USB drive first"; return }
        let py = "\(Paths.python) \(Backend.q(Paths.scriptsDir + "/make_usb.py")) --restore \(Backend.q(selectedDisk))"
        let script = "cd \(Backend.q(Paths.scriptsDir)) && " + py
        let osa = "do shell script \(Backend.osaq(script)) with administrator privileges"
        let (_, o) = Backend.run("osascript -e \(Backend.q(osa))")
        usbMsg = "Restore original sector:\n" + o
    }

    // MARK: 300.12 (LVM trigger chain, whole disk 128 MiB, erases the USB drive)
    /// 1. Generate the 128 MiB LVM image with the currently selected NIC IP (lvm_usb.py --build, includes REV_HOSTS)
    /// 2. Write the whole disk via osascript elevation as the App itself (TCC attribution as in createUSB).
    func createLVMUSB() async {
        guard !selectedDisk.isEmpty else { lvmMsg = "⚠️ Select a USB drive first (tap 'Refresh USB drive')"; return }
        let ip = selectedNic.isEmpty ? (nics.first?.ip ?? "") : selectedNic
        guard !ip.isEmpty else { lvmMsg = "⚠️ No computer IP detected; check the network"; return }
        lvmBusy = true
        lvmMsg = "1. Preparing backend services (HTTP 8000 / reverse SSH 2222)..."
        // Start services first, same as the 200.x 'one-tap create': the root agent pulls fixip.sh over HTTP 8000 (EAP start-on-boot uses it),
        // and the tunnel relies on the local rev_ssh_server 2222 to accept the car's reverse connection.
        await startServices(silent: true)
        lvmMsg = lvmAgent == "ssh"
            ? "2. Generating the 128 MiB LVM image (REV_HOSTS=\(ip)) ..."
            : "2. Generating the 128 MiB LVM image (sector mailbox, \(lvmAgent == "sector_trigger" ? "pre-embedded trigger command IP=\(ip)" : "pre-embedded id; uname -a")) ..."
        // Put the selected NIC IP first (revwatch tries it first); the other IPs follow as fallbacks
        var ipArgs = [ip]
        for n in nics where !n.ip.isEmpty && !ipArgs.contains(n.ip) { ipArgs.append(n.ip) }
        var buildArgs = ["--build", "--ips", ipArgs.joined(separator: " "), "--chip", lvmChip]
        if lvmAgent == "sector" { buildArgs += ["--agent", "sector"] }
        if lvmAgent == "sector_trigger" { buildArgs += ["--agent", "sector", "--trigger"] }
        let (brc, bo) = await pyScript("lvm_usb.py", buildArgs)
        guard brc == 0, let bd = bo.data(using: .utf8),
              let bj = try? JSONSerialization.jsonObject(with: bd) as? [String: Any],
              let img = bj["path"] as? String else {
            lvmBusy = false
            lvmMsg = "❌ Image generation failed:\n\(bo)"
            return
        }
        // Re-check before writing: during the seconds image generation takes, the USB drive may be unplugged / re-enumerated (disk number changes from disk4 to disk6),
        // and writing to the old disk number after elevation reports 'cannot read device geometry'. If the node is gone, refresh the list first and let the user reselect.
        if !FileManager.default.fileExists(atPath: selectedDisk) {
            let old = selectedDisk
            await refreshDisks()
            lvmBusy = false
            lvmMsg = "⚠️ USB drive \(old) is gone (unplugged / re-enumerated, disk number changed); list refreshed, confirm the new disk number and tap again."
                   + (selectedDisk.isEmpty ? "" : "\nCurrently selected: \(selectedDisk)")
            return
        }
        lvmMsg = "3. Writing 128 MiB to the whole disk at \(selectedDisk) (this erases that USB drive), enter your system password..."
        let exe = Bundle.main.executablePath ?? Paths.scriptsDir + "/../MacOS/RootSSH"
        let inner = "\(Backend.q(exe)) --write-lvm \(Backend.q(selectedDisk)) \(Backend.q(img))"
        let osa = "do shell script \(Backend.osaq(inner)) with administrator privileges"
        let (rc, o) = Backend.run("osascript -e \(Backend.q(osa))")
        lvmBusy = false
        if o.contains("-128") { lvmMsg = "Write cancelled."; return }
        if rc == 0 && o.contains("\"ok\": true") {
            lvmMsg = "✅ 300.12 LVM trigger drive created successfully: whole disk 128 MiB, existing USB drive data erased."
                  + "\nPlug it into the car USB port, wait 5-10 seconds, then unplug."
            if lvmAgent != "ssh" {
                lvmMsg += "\nSector mailbox mode: after 10 seconds in the car, plug it back into the computer and tap 'Check LVM drive' to see whether the output region has uid=0(root)"
                       + " (or Linux ice 5.4.302-PLK)."
            }
        } else {
            lvmMsg = "❌ LVM disk write failed:\n\(Backend.friendly(o))"
        }
    }

    func inspectLVM() async {
        guard !selectedDisk.isEmpty else { lvmMsg = "⚠️ Please select a USB drive first"; return }
        // /dev/rdiskN is root:operator 640, regular users calling open() will definitely get EACCES.
        // Consistent with "Sector Check" on the same page: use AppleScript for privilege escalation (TCC belongs to the App itself).
        let inner = "cd \(Backend.q(Paths.scriptsDir)) && PYTHONPATH=\(Backend.q(Paths.vendor)) \(Paths.python) \(Backend.q("lvm_usb.py")) --inspect \(Backend.q(selectedDisk))"
        let osa = "do shell script \(Backend.osaq(inner)) with administrator privileges"
        let (_, o) = Backend.run("osascript -e \(Backend.q(osa))")
        if o.contains("-128") { lvmMsg = "Check cancelled."; return }
        lvmMsg = "LVM disk check:\n" + Backend.lvmFriendly(o)    }

    // MARK: Root SSH
    func openRootSSH() {
        let inner = "ssh -i \(Backend.q(Paths.sshKey)) -p 2200 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null root@127.0.0.1"
        let esc = inner.replacingOccurrences(of: "\"", with: "\\\"")
        let osa = "tell application \"Terminal\" to do script \"\(esc)\"\ntell application \"Terminal\" to activate"
        _ = Backend.run("osascript -e \(Backend.q(osa))")
    }

    // MARK: Logs
    /// Read the log files directly, per file, like the Windows DebugLog does.
    /// The old version piped everything through one shell `tail ... 2>/dev/null` and ignored the
    /// exit code, so any failure in that chain (cd, quoting, a missing file) silently produced
    /// empty output and the pane sat on "(No logs available)" even though the files had content.
    /// Direct reads surface problems instead of hiding them: each file gets a header plus an
    /// explicit "(no such file yet)" / "(file is empty)" marker when there is nothing to show.
    func refreshLogs() {
        let names = ["rev_ssh.log", "agent_srv.log", "rev_ssh_server.py.out", "agent_server.py.out"]
        var out = ""
        for name in names {
            out += "========== \(name) ==========\n"
            out += Backend.tailText(Paths.runDir + "/" + name, lines: 60)
            out += "\n"
        }
        logs = out
    }

    /// Last `lines` lines of a file, reading at most the final 64 KB so a huge log stays cheap.
    nonisolated static func tailText(_ path: String, lines: Int) -> String {
        guard FileManager.default.fileExists(atPath: path) else { return "(no such file yet)\n" }
        guard let fh = FileHandle(forReadingAtPath: path) else { return "(could not open file)\n" }
        defer { try? fh.close() }
        let size = (try? fh.seekToEnd()) ?? 0
        if size == 0 { return "(file is empty)\n" }
        let chunk: UInt64 = 65536
        let start = size > chunk ? size - chunk : 0
        try? fh.seek(toOffset: start)
        let data = fh.readDataToEndOfFile()
        var text = String(data: data, encoding: .utf8) ?? ""
        if start > 0, let nl = text.firstIndex(of: "\n") {
            text = String(text[text.index(after: nl)...])   // drop the partial first line
        }
        let all = text.split(separator: "\n", omittingEmptySubsequences: false)
        return all.suffix(lines).joined(separator: "\n") + "\n"
    }

    // MARK: Car config switches
    func loadConfig() async {
        cfgLoading = true; cfgMsg = "Reading the built-in config table / current car values..."
        let (rc, o) = await pyScript("car_config.py", ["--dump"])
        cfgLoading = false
        guard rc == 0, let d = o.data(using: .utf8),
              let dump = try? JSONDecoder().decode(CfgDump.self, from: d) else {
            cfgMsg = "Read failed"; return
        }
        cfg = dump
        cfgMsg = dump.offline ? "Offline: built-in config table loaded (writing requires the tunnel)" : "Read current values from the car"
        if dump.offline {
            cfgMsg = "Offline: built-in config table loaded; current car values will be read automatically once the tunnel connects"
        } else {
            cfgMsg = "Read current car values (\(dump.total) items, \(dump.editable) editable)"
            if let lm = dump.liveMissing, lm > 0 {
                cfgMsg += "; this build is missing \(lm) catalog keys (currently showing defaults)"
            }
        }
    }

    func writeConfig(_ key: String, _ value: String) async {
        cfgMsg = "Writing \(key) = \(value) ..."
        let (rc, o) = await pyScript("car_config.py", ["--write", key, value])
        guard rc == 0, let d = o.data(using: .utf8),
              let r = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
            cfgMsg = "Write failed"; return
        }
        if (r["ok"] as? Bool) == true {
            cfgMsg = "✅ \(key) written and read-back verified"
        } else {
            cfgMsg = "❌ Write did not take effect: \(r["msg"] as? String ?? "sdv returned an error")"
        }
        await loadConfig()
    }

    func restoreConfig(_ key: String) async {
        cfgMsg = "Restoring \(key) initial value..."
        let (rc, o) = await pyScript("car_config.py", ["--restore", key])
        if rc == 0 { cfgMsg = "Restored \(key)" }
        _ = o
        await loadConfig()
    }

    func exportConfig(dest: String) async {
        let (rc, o) = await pyScript("car_config.py", ["--export", dest])
        _ = o
        cfgMsg = rc == 0 ? "Exported to: \(dest)" : "Export failed"
    }
}

extension Backend {
    // Run on the car (via the reverse SSH tunnel 2200)
    func ssh(_ inner: String) async -> (Int32, String) {
        let s = "ssh -i \(Backend.q(Paths.sshKey)) -p 2200 " +
                "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=6 " +
                "root@127.0.0.1 \(Backend.q(inner))"
        return await Backend.runAsync(s)
    }

    // MARK: Custom command
    func runRemote(_ cmd: String) async {
        let c = cmd.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !c.isEmpty else { return }
        if !cmdHistory.contains(c) { cmdHistory.insert(c, at: 0) }
        let (rc, o) = await ssh(c)
        let tag = rc != 0 ? "\n[exit \(rc)]" : ""
        cmdOutput += "\n\n$ \(c)\n\(o)\(tag)"
    }

    // MARK: File manager
    func listFiles(_ path: String) async {
        filePath = path
        let inner = "cd \(Backend.q(path)) 2>/dev/null && for f in * .*; do " +
            "case \"$f\" in .|..) continue;; esac; [ -e \"$f\" ] || continue; " +
            "if [ -d \"$f\" ]; then t=d; else t=f; fi; " +
            "sz=$(wc -c <\"$f\" 2>/dev/null); echo \"$t|$sz|$f\"; done"
        let (rc, o) = await ssh(inner)
        guard rc == 0 else { fileMsg = "Cannot enter \(path)"; files = []; return }
        var out: [FileEntry] = []
        var p = path
        if !p.hasSuffix("/") { p += "/" }
        for line in o.split(separator: "\n") {
            let parts = line.split(separator: "|", maxSplits: 2, omittingEmptySubsequences: false)
            guard parts.count == 3 else { continue }
            let isDir = parts[0] == "d"
            let sz = Int(parts[1].trimmingCharacters(in: .whitespaces)) ?? 0
            let name = String(parts[2])
            if name.isEmpty { continue }
            out.append(FileEntry(name: name, path: p + name, isDir: isDir, size: sz, mode: "", mtime: nil))
        }
        out.sort { ($0.isDir ? 0 : 1, $0.name) < ($1.isDir ? 0 : 1, $1.name) }
        files = out
        fileMsg = "\(path) (\(out.count) items)"
    }

    func readFile(_ path: String) async {
        let (rc, o) = await ssh("stat -c '%s' \(Backend.q(path)) 2>/dev/null; echo __CUT__; cat \(Backend.q(path))")
        if rc != 0 { fileMsg = "Read failed"; return }
        let segs = o.components(separatedBy: "__CUT__")
        let head = (segs.first ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let size = Int(head.split(separator: "\n").last.map(String.init) ?? "") ?? 0
        var body = segs.count > 1 ? segs[1] : ""
        if body.hasPrefix("\n") { body.removeFirst() }
        if size > 2_000_000 { fileMsg = "File is over 2 MB; use export instead"; return }
        fileText = body
        fileMsg = "Opened \(path)"
    }

    func saveFile(_ path: String) async {
        let b64 = Data(fileText.utf8).base64EncodedString()
        let (rc, o) = await ssh("cp -f \(Backend.q(path)) \(Backend.q(path + ".bak")) 2>/dev/null; echo \(Backend.q(b64)) | base64 -d > \(Backend.q(path))")
        fileMsg = rc == 0 ? "Saved (original backed up as .bak)" : "Save failed: \(o)"
    }

    func exportFile(_ path: String) async {
        let (rc, o) = await ssh("base64 \(Backend.q(path)) 2>/dev/null")
        guard rc == 0 else { fileMsg = "Export failed"; return }
        let b64 = o.replacingOccurrences(of: "\n", with: "")
        guard let data = Data(base64Encoded: b64) else { fileMsg = "Export decode failed"; return }
        let name = (path as NSString).lastPathComponent
        let dest = NSHomeDirectory() + "/Desktop/" + name
        try? data.write(to: URL(fileURLWithPath: dest))
        fileMsg = "Exported to: \(dest)"
    }

    func uploadFile(localPath: String, remoteDir: String) async {
        guard let data = try? Data(contentsOf: URL(fileURLWithPath: localPath)) else { fileMsg = "Failed to read the local file"; return }
        let b64 = data.base64EncodedString()
        let name = (localPath as NSString).lastPathComponent
        var dir = remoteDir; if !dir.hasSuffix("/") { dir += "/" }
        let (rc, _) = await ssh("echo \(Backend.q(b64)) | base64 -d > \(Backend.q(dir + name))")
        fileMsg = rc == 0 ? "Uploaded to \(dir + name)" : "Upload failed"
        await listFiles(remoteDir)
    }
}

// MARK: - Remote Sentry playback (mcu-mods)
extension Backend {
    /// Turn mcu_mod.py's JSON result into readable text (steps / checks / hints).
    nonisolated static func mcuFriendly(_ o: String) -> String {
        guard let s = o.range(of: "{"),
              let d = String(o[s.lowerBound...]).data(using: .utf8),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
            return String(o.suffix(400))
        }
        var out = (j["msg"] as? String) ?? ""
        if let steps = j["steps"] as? [[String: Any]] {
            for st in steps {
                let mark = (st["ok"] as? Bool) == true ? "✅" : "❌"
                let name = (st["step"] as? String) ?? ""
                let det = (st["detail"] as? String) ?? ""
                out += "\n\(mark) \(name)"
                if !det.isEmpty { out += " , \(det)" }
            }
        }
        if let checks = j["checks"] as? [[String: Any]] {
            for c in checks {
                let ok = (c["ok"] as? Bool) == true
                out += "\n\(ok ? "✅" : "❌") patch #\(c["id"] as? Int ?? 0) expected \(c["expect"] as? String ?? "") got \(c["got"] as? String ?? "")"
            }
        }
        if let missing = j["missing"] as? [String], !missing.isEmpty {
            out += "\n⚠️ " + missing.joined(separator: "; ")
        }
        if let groups = j["groups"] as? [String: Any] {
            for gid in groups.keys.sorted() {
                guard let g = groups[gid] as? [String: Any],
                      let sk = g["skipped"] as? [[String: Any]], !sk.isEmpty else { continue }
                var order: [String] = []
                var counts: [String: Int] = [:]
                for x in sk {
                    let sub = (x["sub"] as? String) ?? ""
                    if sub.isEmpty { continue }
                    if counts[sub] == nil { order.append(sub); counts[sub] = 0 }
                    counts[sub, default: 0] += 1
                }
                let subs = order.map { s -> String in
                    let n = counts[s] ?? 1
                    return n > 1 ? "\(s) ×\(n)" : s
                }
                let line = "⚠️ \(gid) safely skipped \(sk.count) items" + (subs.isEmpty ? "" : ": " + subs.joined(separator: "; "))
                out += (out.isEmpty ? "" : "\n") + line
            }
        }
        return out.isEmpty ? "(nothing returned)" : out
    }

    func mcuRefresh() async {
        mcuBusy = true
        defer { mcuBusy = false }
        let (rc, o) = await pyScript("mcu_mod.py", ["--status"])
        guard rc == 0, let d = o.data(using: .utf8),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
            mcuMsg = "Failed to read current status"; mcuStatus = [:]; return
        }
        mcuStatus = j
        mcuMsg = Backend.mcuFriendly(o)
    }

    func mcuApply() async {
        mcuBusy = true; mcuMsg = "Patching and restarting QtCarServer / qtcar, about 40 seconds..."
        defer { mcuBusy = false }
        let (rc, o) = await pyScript("mcu_mod.py", ["--apply"])
        _ = rc
        let result = Backend.mcuFriendly(o)
        await mcuRefresh()
        mcuMsg = result
    }

    func mcuRevert() async {
        mcuBusy = true; mcuMsg = "Rolling back..."
        defer { mcuBusy = false }
        let (_, o) = await pyScript("mcu_mod.py", ["--revert"])
        let result = Backend.mcuFriendly(o)
        await mcuRefresh()
        mcuMsg = result
    }

    /// Live view (Live Camera): remove the hermes-livestream factory gate + camera DataValue.
    func mcuLive() async {
        mcuBusy = true; mcuMsg = "Enabling live view (removing the hermes-livestream factory-test gate)..."
        defer { mcuBusy = false }
        let (_, o) = await pyScript("mcu_mod.py", ["--live"])
        let result = Backend.mcuFriendly(o)
        await mcuRefresh()
        mcuMsg = result
    }

    func mcuLiveRevert() async {
        mcuBusy = true; mcuMsg = "Rolling back live view..."
        defer { mcuBusy = false }
        let (_, o) = await pyScript("mcu_mod.py", ["--live-revert"])
        let result = Backend.mcuFriendly(o)
        await mcuRefresh()
        mcuMsg = result
    }

    /// Unlock all camera capabilities (patch 10 VehicleUtils capability functions across three libraries by symbol name).
    func mcuWebcamFull() async {
        mcuBusy = true; mcuMsg = "Unlocking capability functions in three libraries by symbol name and restarting, about 30-60 seconds..."
        defer { mcuBusy = false }
        let (_, o) = await pyScript("mcu_mod.py", ["--webcam-full"])
        let result = Backend.mcuFriendly(o)
        await mcuRefresh()
        mcuMsg = result
    }

    func mcuWebcamFullRevert() async {
        mcuBusy = true; mcuMsg = "Rolling back the full camera unlock..."
        defer { mcuBusy = false }
        let (_, o) = await pyScript("mcu_mod.py", ["--webcam-full-revert"])
        let result = Backend.mcuFriendly(o)
        await mcuRefresh()
        mcuMsg = result
    }

    /// No headlight flash when opening the camera: short-circuit the headlightTimerTick entry (31 c0 c3), disabling only the flash 'at the moment the camera opens'.
    func mcuNoflash() async {
        mcuBusy = true; mcuMsg = "Disabling the headlight flash when the camera opens (short-circuiting the headlightTimerTick entry)..."
        defer { mcuBusy = false }
        let (_, o) = await pyScript("mcu_mod.py", ["--noflash"])
        let result = Backend.mcuFriendly(o)
        await mcuRefresh()
        mcuMsg = result
    }

    func mcuNoflashRevert() async {
        mcuBusy = true; mcuMsg = "Rolling back no-flash..."
        defer { mcuBusy = false }
        let (_, o) = await pyScript("mcu_mod.py", ["--noflash-revert"])
        let result = Backend.mcuFriendly(o)
        await mcuRefresh()
        mcuMsg = result
    }

    // MARK: EAP (eap_mod.py) 
    func eapRefresh() async {
        eapBusy = true; defer { eapBusy = false }
        let (rc, o) = await pyScript("eap_mod.py", ["--status"])
        guard rc == 0, let d = o.data(using: .utf8),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
            eapMsg = "Failed to read EAP status"; eapStatus = [:]; return
        }
        eapStatus = j
        eapMsg = Backend.mcuFriendly(o)
    }

    func eapApply() async {
        eapBusy = true; eapMsg = "Enabling EAP (write sdv + start keepalive + hook start-on-boot)..."
        defer { eapBusy = false }
        let (_, o) = await pyScript("eap_mod.py", ["--apply"])
        let result = Backend.mcuFriendly(o)
        await eapRefresh()
        eapMsg = result
    }

    func eapRevert() async {
        eapBusy = true; eapMsg = "Disabling the EAP keepalive and restoring..."
        defer { eapBusy = false }
        let (_, o) = await pyScript("eap_mod.py", ["--revert"])
        let result = Backend.mcuFriendly(o)
        await eapRefresh()
        eapMsg = result
    }

    // MARK: One-tap restore (restore.py)
    func restoreShow() async {
        restoreBusy = true; defer { restoreBusy = false }
        let (_, o) = await pyScript("restore.py", ["--status"])
        restoreMsg = o.isEmpty ? "(no output)" : o
    }

    func restoreRun() async {
        restoreBusy = true; restoreMsg = "Replaying installed patches from the record..."
        defer { restoreBusy = false }
        let (_, o) = await pyScript("restore.py", ["--restore"])
        restoreMsg = Backend.mcuFriendly(o)
        await mcuRefresh()
        await cgRefresh()
        await srRefresh()
        await eapRefresh()
    }

    /// Pull QtCarServer from the car to this machine and re-locate patch offsets (use after a firmware change).
    func mcuLocate() async {
        mcuBusy = true; mcuLocateMsg = "Pulling QtCarServer from the car and locating offsets..."
        defer { mcuBusy = false }
        let (rc, o) = await pyScript("mcu_mod.py", ["--locate"])
        _ = rc
        guard let s = o.range(of: "{"),
              let d = String(o[s.lowerBound...]).data(using: .utf8),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
            mcuLocateMsg = String(o.suffix(300)); return
        }
        guard (j["ok"] as? Bool) == true else {
            mcuLocateMsg = "Locate failed: \(j["msg"] as? String ?? "unknown reason")"; return
        }
        var out = "Source: \(j["source"] as? String ?? "?")"
        if let note = j["note"] as? String, !note.isEmpty { out += " (\(note))" }
        if let ps = j["patches"] as? [[String: Any]] {
            for p in ps {
                let off = p["offset"] as? Int ?? 0
                out += "\n#\(p["id"] as? Int ?? 0) \(p["what"] as? String ?? "")"
                out += String(format: "  offset 0x%X  %@ → %@", off,
                              p["old"] as? String ?? "", p["new"] as? String ?? "")
            }
        }
        mcuLocateMsg = out
    }
}

// MARK: - Library patch groups (vent / theater / drivemodes / otahide / summon / fsd / noelon)
extension Backend {
    /// --list: group list (id / title / desc / kind)
    func cgLoadList() async {
        let (_, o) = await pyScript("car_patch.py", ["--list"])
        guard let s = o.range(of: "{"),
              let d = String(o[s.lowerBound...]).data(using: .utf8),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
              let gs = j["groups"] as? [[String: Any]] else { return }
        cgList = gs
    }

    func cgRefresh() async {
        cgBusy = true
        defer { cgBusy = false }
        if cgList.isEmpty { await cgLoadList() }
        let (_, o) = await pyScript("car_patch.py", ["--status"])
        guard let s = o.range(of: "{"),
              let d = String(o[s.lowerBound...]).data(using: .utf8),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
            cgMsg = "Failed to read patch group status"; cgStatus = [:]; return
        }
        cgStatus = j
        cgMsg = Backend.cgFriendly(o)
    }

    func cgApply(_ id: String) async {
        cgBusy = true; cgMsg = "Enabling \(id) (patch + bind-mount + restart service)..."
        defer { cgBusy = false }
        let (_, o) = await pyScript("car_patch.py", ["--apply", "--id", id])
        let result = Backend.cgFriendly(o)
        await cgRefresh()
        cgMsg = result
    }

    func cgRevert(_ id: String) async {
        cgBusy = true; cgMsg = "Rolling back \(id)..."
        defer { cgBusy = false }
        let (_, o) = await pyScript("car_patch.py", ["--revert", "--id", id])
        let result = Backend.cgFriendly(o)
        await cgRefresh()
        cgMsg = result
    }

    /// car_patch.py result text: msg + steps + checks + missing (same shape as mcuFriendly).
    nonisolated static func cgFriendly(_ o: String) -> String {
        return mcuFriendly(o)
    }

    /// Get a group's state from cgStatus: off / on / staged / partial / unknown
    func cgState(_ id: String) -> String {
        let gs = (cgStatus["groups"] as? [String: Any]) ?? [:]
        let g = (gs[id] as? [String: Any]) ?? [:]
        return (g["state"] as? String) ?? "unknown"
    }
}

// MARK: - SR display enhancement (libApVizGodot + ap_visualization.zip)
extension Backend {
    func srRefresh() async {
        srBusy = true
        defer { srBusy = false }
        let (_, o) = await pyScript("sr_enhance.py", ["--status"])
        guard let s = o.range(of: "{"),
              let d = String(o[s.lowerBound...]).data(using: .utf8),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
            srMsg = "Failed to read SR status"; srStatus = [:]; return
        }
        srStatus = j
        srMsg = Backend.mcuFriendly(o)
    }

    func srApply() async {
        srBusy = true
        srMsg = "Building in place on the car (reading ELF headers + zip entries, returning a few dozen KB)... usually 20-40 seconds"
        defer { srBusy = false }
        let (_, o) = await pyScript("sr_enhance.py", ["--apply", "--side", String(srSide)])
        let result = Backend.mcuFriendly(o)
        await srRefresh()
        srMsg = result
    }

    func srRevert() async {
        srBusy = true; srMsg = "Rolling back the SR enhancement..."
        defer { srBusy = false }
        let (_, o) = await pyScript("sr_enhance.py", ["--revert"])
        let result = Backend.mcuFriendly(o)
        await srRefresh()
        srMsg = result
    }
}

// MARK: - Tabs
enum Page: String, CaseIterable, Identifiable {
    case home, config, cmd, files, ai, mcu
    var id: String { rawValue }
    var title: String {
        switch self {
        case .home:      return "USB / SSH Tunnel"
        case .config:    return "Car Head Unit Config Switches"
        case .cmd:       return "Custom Commands"
        case .files:     return "File Manager"
        case .ai:        return "AI Assistant"
        case .mcu:       return "Car Patch"        }
    }
    var num: String {
        switch self {
        case .home: return "①"; case .config: return "②"; case .cmd: return "③"
        case .files: return "④"; case .ai: return "⑤"; case .mcu: return "⑥"
        }
    }
    var icon: String {
        switch self {
        case .home:      return "externaldrive.connected.to.line.below"
        case .config:    return "switch.2"
        case .cmd:       return "terminal"
        case .files:     return "folder"
        case .ai:        return "sparkles"
        case .mcu:       return "video.badge.checkmark"
        }
    }
}

struct ContentView: View {
    @StateObject private var backend = Backend()
    @State private var page: Page? = Page(rawValue: ProcessInfo.processInfo.environment["ROOTSSH_PAGE"] ?? "") ?? .home

    var body: some View {
        HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(Page.allCases) { p in
                    Button { page = p } label: {
                        HStack(spacing: 8) {
                            Image(systemName: p.icon).frame(width: 20)
                            Text("\(p.num) \(p.title)")
                            Spacer()
                        }
                        .padding(.vertical, 7).padding(.horizontal, 12)
                        .background(page == p ? Color.accentColor.opacity(0.16) : Color.clear)
                        .contentShape(Rectangle())
                    }.buttonStyle(.plain)
                }
                Spacer()
                VStack(alignment: .leading, spacing: 2) {
                    Text("Tesla one-tap Root + SSH tunnel").font(.caption).bold()
                    Text("macOS port - no license key").font(.caption2).foregroundStyle(.secondary)
                }.padding(12)
            }
            .padding(.top, 10)
            .frame(width: 216)
            .background(Color(nsColor: .windowBackgroundColor))
            Divider()
            Group {
                switch page ?? .home {
                case .home:   HomeView(backend: backend)
                case .config: ConfigView(backend: backend)
                case .cmd:    CmdView(backend: backend)
                case .files:  FilesView(backend: backend)
                case .ai:     AIView(backend: backend)
                case .mcu:    MCUView(backend: backend)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(minWidth: 1080, minHeight: 700)
        .onAppear {
            backend.refreshStatus()
            Task { await backend.refreshNics(); await backend.refreshDisks() }
            Timer.scheduledTimer(withTimeInterval: 2.0, repeats: true) { _ in
                Task { @MainActor in backend.refreshStatus() }
            }
        }
    }
}

// MARK: - 1. USB drive / SSH tunnel
struct HomeView: View {
    @ObservedObject var backend: Backend
    @State private var timer: Timer?

    private var curNic: NicInfo? { backend.nics.first { $0.ip == backend.selectedNic } }
    private var curDisk: DiskInfo? { backend.disks.first { $0.device == backend.selectedDisk } }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Tesla one-tap Root + SSH tunnel").font(.largeTitle).bold()
                    Text("Create the USB trigger drive in one tap and start HTTP + reverse SSH; once SSH connects, the car config table is read automatically and editable switches are generated.")
                        .font(.subheadline).foregroundStyle(.secondary)
                }

                GroupBox {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text("NIC").frame(width: 44, alignment: .leading)
                            Picker("", selection: $backend.selectedNic) {
                                if backend.nics.isEmpty { Text("No NIC detected").tag("") }
                                ForEach(backend.nics) { n in Text(n.label).tag(n.ip) }
                            }.labelsHidden()
                            Button("Refresh") { Task { await backend.refreshNics() } }
                        }
                        Text("Computer IP: \(curNic?.ip ?? "-")    MAC: \(curNic?.mac ?? "-")    (all IPs are tried automatically)")
                            .font(.system(.caption, design: .monospaced)).foregroundStyle(.secondary)
                    }.padding(4)
                } label: { Label("1. Computer network (car and computer must be on the same Wi-Fi)", systemImage: "wifi") }

                GroupBox {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text("USB drive").frame(width: 72, alignment: .leading)
                            Picker("", selection: $backend.selectedDisk) {
                                if backend.disks.isEmpty { Text("No external drive detected").tag("") }
                                ForEach(backend.disks) { d in Text(d.label).tag(d.device) }
                            }.labelsHidden()
                            Button("Refresh USB drive") { Task { await backend.refreshDisks() } }
                        }
                        Text("Target LBA = \(curDisk?.lba.map(String.init) ?? "-") (total sectors \(curDisk?.sectors.map(String.init) ?? "-") - 2, sector \(curDisk?.bps.map(String.init) ?? "512") bytes); only the last 512 bytes are written, files are not erased")
                            .font(.system(.caption, design: .monospaced)).foregroundStyle(.secondary)
                        HStack(spacing: 10) {
                            Button("Sector check") { Task { await backend.inspectDisk() } }
                            Button("Restore original USB sector") { Task { await backend.restoreDisk() } }
                        }
                    }.padding(4)
                } label: { Label("2. Cars on 200.11 and below - REMOVE_CMD drive (writes only the trailing N-2 sector, existing files are not erased)", systemImage: "sdcard") }

                GroupBox {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("2026.26.300.12 cars use the LVM trigger chain (malicious PV metadata -> LBA0 loader -> LBA 131072 agent),"
                             + " which is a separate path from the 200.11 REMOVE_CMD tail-sector chain above: a USB drive can only be one or the other (once the whole disk is recognized as LVM2_member it is no longer isw_raid_member).")
                            .font(.caption).foregroundStyle(.secondary)
                        Text("Writing the 128 MiB image to the whole disk erases the existing files on that USB drive (dedicated drive, >= 128 MiB)."
                             + " Computer and car on the same Wi-Fi; redo it if the IP changes.")
                            .font(.caption).foregroundStyle(.secondary)
                        HStack(spacing: 8) {
                            Text("Car chip").font(.caption).foregroundStyle(.secondary)
                            Picker("", selection: $backend.lvmChip) {
                                Text("AMD (Ryzen · infoz)").tag("amd")
                                Text("Atom (Intel MCU2 · ice)").tag("atom")
                            }.labelsHidden().frame(width: 190)
                            Text("Wrong chip = pvscan exits after reading the metadata (loader never runs)")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        HStack(spacing: 8) {
                            Text("Agent").font(.caption).foregroundStyle(.secondary)
                            Picker("", selection: $backend.lvmAgent) {
                                Text("SSH reverse-connect (needs local HTTP 8000 + 2222)").tag("ssh")
                                Text("Sector mailbox (pre-embedded id; uname -a, no network)").tag("sector")
                                Text("Sector mailbox + pre-embedded trigger command (pulls fixip.sh)").tag("sector_trigger")
                            }.labelsHidden().frame(width: 320)
                            Text("Mailbox version: 10 seconds in the car -> back to the computer -> 'Check LVM drive' to see the output region")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        HStack(spacing: 10) {
                            Button {
                                Task { await backend.createLVMUSB() }
                            } label: { Label("Create 300.12 LVM trigger drive (whole-disk write)", systemImage: "externaldrive.badge.plus").frame(minWidth: 220) }
                            .buttonStyle(.borderedProminent).controlSize(.large)
                            .disabled(backend.lvmBusy || backend.selectedDisk.isEmpty || backend.busy)
                            Button("Check LVM drive") { Task { await backend.inspectLVM() } }.controlSize(.large)
                            if backend.lvmBusy { ProgressView().controlSize(.small) }
                        }
                        if !backend.lvmMsg.isEmpty {
                            Text(backend.lvmMsg).font(.callout).foregroundStyle(.secondary)
                                .textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }.padding(4)
                } label: { Label("2b. 300.12 cars - LVM trigger drive (whole disk 128 MiB, erases the USB drive)", systemImage: "internaldrive") }

                GroupBox {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack(spacing: 10) {
                            Button {
                                Task { await backend.createUSB() }
                            } label: { Label("Create USB drive and start SSH in one tap", systemImage: "bolt.fill").frame(minWidth: 180) }
                            .buttonStyle(.borderedProminent).controlSize(.large)
                            .disabled(backend.busy || backend.selectedDisk.isEmpty)

                            Button("Start SSH tunnel only") { Task { await backend.startServices() } }
                                .controlSize(.large)
                            Button("Open Root SSH") { backend.openRootSSH() }
                                .controlSize(.large).disabled(!backend.tunnelUp)
                            Button("Check status") { backend.refreshStatus() }.controlSize(.large)
                        }
                        HStack(spacing: 8) {
                            Button(role: .destructive) { backend.stopServices() } label: { Text("Stop backend services") }
                            Text(statusText).font(.callout)
                        }.padding(.top, 2)
                        if backend.busy { ProgressView().controlSize(.small) }
                        if !backend.usbMsg.isEmpty {
                            Text(backend.usbMsg).font(.callout).foregroundStyle(.secondary)
                                .textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                        }
                        Text("Logs").font(.caption).foregroundStyle(.secondary)
                        ScrollView {
                            Text(backend.logs).font(.system(.caption, design: .monospaced))
                                .frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled).padding(8)
                        }
                        .frame(height: 210)
                        .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 8))
                    }.padding(4)
                } label: { Label("3. One-tap actions", systemImage: "gearshape.2") }

                Text("Pick the path by firmware first: car Software -> version is 2026.26.200.11 or below -> use sections 2 + 3 'Create USB drive and start SSH in one tap' (tail sector only, drive not erased);"
                     + " if it is 2026.26.300.12 -> use section 2b (whole-disk write, erases the USB drive; plug into the car for 5-10 seconds, then unplug)."
                     + " The two chains are mutually exclusive: when the whole USB disk is recognized as LVM2_member, REMOVE_CMD does not trigger, and vice versa."
                     + " Computer and car must be on the same reachable Wi-Fi; after changing Wi-Fi / IP, create the drive again.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            .padding(22)
        }
        .onAppear {
            backend.refreshLogs()
            timer = Timer.scheduledTimer(withTimeInterval: 1.8, repeats: true) { _ in
                Task { @MainActor in backend.refreshLogs() }
            }
        }
        .onDisappear { timer?.invalidate() }
    }

    private var statusText: String {
        "HTTP 8000: \(backend.httpUp ? "OK" : "Not started")   |   Reverse SSH 2222: \(backend.sshUp ? "OK" : "Not started")   |   Car tunnel 2200: \(backend.tunnelUp ? "Connected" : "Not connected")"
    }
}

// MARK: - 2. Car config switches
struct ConfigView: View {
    @ObservedObject var backend: Backend
    @State private var search = ""
    @State private var kindFilter = "All categories"
    @State private var moduleFilter = "All modules"
    @State private var editableOnly = true
    @State private var liveMonitor = false
    @State private var selectedKey: String?
    @State private var timer: Timer?

    private var items: [CfgItem] { backend.cfg?.items ?? [] }
    private var kinds: [String] { ["All categories"] + Array(Set(items.map { $0.kind })).sorted() }
    private var modules: [String] { ["All modules"] + Array(Set(items.map { $0.module })).sorted() }
    private var filtered: [CfgItem] {
        items.filter { it in
            (kindFilter == "All categories" || it.kind == kindFilter) &&
            (moduleFilter == "All modules" || it.module == moduleFilter) &&
            (!editableOnly || it.editable) &&
            (search.isEmpty || it.key.localizedCaseInsensitiveContains(search)
             || it.desc.contains(search) || it.module.contains(search))
        }
    }
    private var selectedItem: CfgItem? { items.first { $0.key == selectedKey } }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Car config switches").font(.largeTitle).bold()
            Text("Once the SSH tunnel connects, the full car config table is read automatically and editable switches are generated.")
                .font(.subheadline).foregroundStyle(.secondary)

            // Toolbar
            HStack(spacing: 10) {
                Text("Search").foregroundStyle(.secondary)
                TextField("Key / description / module", text: $search)
                    .textFieldStyle(.roundedBorder).frame(width: 220)
                Picker("", selection: $kindFilter) { ForEach(kinds, id: \.self) { Text($0) } }
                    .labelsHidden().frame(width: 120)
                Picker("", selection: $moduleFilter) { ForEach(modules, id: \.self) { Text($0) } }
                    .labelsHidden().frame(width: 140)
                Toggle("Editable only", isOn: $editableOnly)
                Toggle("Live monitor", isOn: $liveMonitor)
                Spacer()
                Button { Task { await backend.loadConfig() } } label: { Label("Re-read", systemImage: "arrow.clockwise") }
            }

            // Status line
            HStack {
                Text(backend.cfgMsg.isEmpty ? "Offline: built-in config table loaded; current car values will be read automatically once the SSH tunnel connects" : backend.cfgMsg)
                    .font(.caption).foregroundStyle(.secondary)
                Spacer()
                if let c = backend.cfg {
                    Text("Showing \(filtered.count)/\(c.total)   |   Editable \(c.editable)   |   Changed \(c.changed)"
                         + ((c.liveMissing ?? 0) > 0 ? "   |   Missing in this build: \(c.liveMissing ?? 0)" : ""))
                        .font(.caption).bold()
                }
                if backend.cfgLoading { ProgressView().controlSize(.small) }
            }

            // Table
            Table(filtered, selection: $selectedKey) {
                TableColumn("Editable") { it in Text(it.editable ? "Yes" : "No").foregroundStyle(it.editable ? .primary : .secondary) }.width(44)
                TableColumn("Raw key") { it in Text(it.key).font(.system(.caption, design: .monospaced)) }.width(min: 240, ideal: 300)
                TableColumn("Current value") { it in
                    Text(it.isLiveMissing ? "Default" : valText(it.current))
                        .foregroundStyle(it.isLiveMissing ? .secondary : valColor(it.current))
                        .help(it.isLiveMissing ? "This build's ldvs has no such key; showing the catalog default" : "")
                }.width(80)
                TableColumn("Description") { it in Text(it.desc) }
                TableColumn("Module") { it in Text(it.module).foregroundStyle(.secondary) }.width(90)
            }
            .frame(minHeight: 260)

            // Selected item actions
            GroupBox {
                if let it = selectedItem {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(it.key).font(.headline).textSelection(.enabled)
                        Text("[\(it.kind) / \(it.module)] \(it.desc)")
                            .font(.callout).foregroundStyle(.secondary)
                        HStack(spacing: 20) {
                            Text(it.isLiveMissing ? "Current car value: no such key in this build (default \(valText(it.current)))"
                                                  : "Current car value: \(valText(it.current))").font(.callout)
                            Text("Initial value: \(it.initial.map(valText) ?? "car not read yet")").font(.callout).foregroundStyle(.secondary)
                            if it.changed { Text("Modified").font(.caption).foregroundStyle(.orange) }
                        }
                        if it.isLiveMissing {
                            Text("⚠️ This build's ldvs does not have this key (e.g. keys missing in fsd-cn): the catalog default is shown, not a measured car value, and writing may have no effect.")
                                .font(.caption).foregroundStyle(.orange)
                        }
                        HStack(spacing: 10) {
                            Button { Task { await backend.writeConfig(it.key, "true") } }
                                label: { Text("On (true)").frame(minWidth: 110) }
                                .buttonStyle(.borderedProminent).tint(it.current.lowercased() == "true" ? .green : .gray)
                            Button { Task { await backend.writeConfig(it.key, "false") } }
                                label: { Text("Off (false)").frame(minWidth: 110) }
                                .buttonStyle(.borderedProminent).tint(it.current.lowercased() == "false" ? .red : .gray)
                            Spacer()
                        }
                        HStack(spacing: 10) {
                            Button("Restore this item's initial value") { Task { await backend.restoreConfig(it.key) } }
                                .disabled(it.initial == nil)
                            Button("Restore all initial values") { Task { await restoreAll() } }
                            Button("Export current table") { exportTable() }
                        }
                        Text("Old values are recorded automatically before changes; initial values are kept in backups; some derived switches may revert on their own after a reboot.")
                            .font(.caption).foregroundStyle(.secondary)
                    }.padding(6).frame(maxWidth: .infinity, alignment: .leading)
                } else {
                    Text("Select any item above to change its switch / restore / export.")
                        .foregroundStyle(.secondary).padding(10)
                }
            }

            if !backend.cfgMsg.isEmpty {
                Text(backend.cfgMsg).font(.caption).foregroundStyle(.secondary)
            }
        }
        .padding(20)
        .onAppear {
            if backend.cfg == nil { Task { await backend.loadConfig() } }
            timer = Timer.scheduledTimer(withTimeInterval: 2.0, repeats: true) { _ in
                Task { @MainActor in
                    if liveMonitor, backend.tunnelUp { await backend.loadConfig() }
                }
            }
        }
        .onDisappear { timer?.invalidate() }
    }

    private func restoreAll() async {
        guard let c = backend.cfg else { return }
        for it in c.items where it.changed {
            await backend.restoreConfig(it.key)
        }
        await backend.loadConfig()
    }

    private func exportTable() {
        let p = NSSavePanel()
        p.nameFieldStringValue = "car-config.csv"
        p.directoryURL = URL(fileURLWithPath: NSHomeDirectory() + "/Desktop")
        if p.runModal() == .OK, let url = p.url {
            Task { await backend.exportConfig(dest: url.path) }
        }
    }

    private func valText(_ v: String) -> String {
        let l = v.lowercased()
        if l == "true" || l == "1" { return "On (true)" }
        if l == "false" || l == "0" { return "Off (false)" }
        return v
    }
    private func valColor(_ v: String) -> Color {
        let l = v.lowercased()
        if l == "true" || l == "1" { return .green }
        if l == "false" || l == "0" { return .secondary }
        return .primary
    }
}

// onKeyPress is a macOS 14+ API; on older systems (13) it degrades to no up/down history, without affecting input
struct CmdHistoryKeys: ViewModifier {
    @Binding var input: String
    @Binding var hi: Int
    let history: [String]

    @ViewBuilder
    func body(content: Content) -> some View {
        if #available(macOS 14.0, *) {
            content
                .onKeyPress(.upArrow) {
                    if hi < history.count { hi += 1; input = history[hi - 1] }
                    return .handled
                }
                .onKeyPress(.downArrow) {
                    if hi > 1 { hi -= 1; input = history[hi - 1] } else { hi = 0; input = "" }
                    return .handled
                }
        } else {
            content
        }
    }
}

// MARK: - 3. Custom command
struct CmdView: View {
    @ObservedObject var backend: Backend
    @State private var input = ""
    @State private var hi = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Custom command").font(.largeTitle).bold()
            Text("Enter any single-line Linux command and press Enter or tap 'Send (Enter)' to run it on the car over SSH; output/errors are shown live.")
                .font(.subheadline).foregroundStyle(.secondary)
            HStack(spacing: 8) {
                Text("Quick fill: ").foregroundStyle(.secondary)
                Button("System info") { input = "cat /proc/version" }
                Button("Disk space") { input = "df" }
                Button("Memory info") { input = "cat /proc/meminfo" }
                Button("Config table") { input = "/usr/local/bin/ldvs | head -n 30" }
                Spacer()
                Button("Stop") { backend.cmdOutput += "\n[stop requested]" }.disabled(!backend.tunnelUp)
            }
            HStack(spacing: 8) {
                TextField("Enter a car command, e.g. cat /proc/version", text: $input)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit { send() }
                    .modifier(CmdHistoryKeys(input: $input, hi: $hi, history: backend.cmdHistory))
                Button { send() } label: { Label("Send (Enter)", systemImage: "paperplane.fill") }
                    .buttonStyle(.borderedProminent)
                    .disabled(input.isEmpty || !backend.tunnelUp)
            }
            ScrollView {
                Text(backend.cmdOutput).font(.system(.caption, design: .monospaced))
                    .frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled).padding(8)
            }
            .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 8))
        }
        .padding(20)
    }

    private func send() {
        let c = input; input = ""; hi = 0
        Task { await backend.runRemote(c) }
    }
}

// MARK: - 4. File manager
struct FilesView: View {
    @ObservedObject var backend: Backend
    @State private var pathField = "/home/tesla"
    @State private var selID: String?

    private var selectedFile: FileEntry? { backend.files.first { $0.path == selID } }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("File manager").font(.largeTitle).bold()
            Text("Browse / edit / export / upload car files (tunnel required). A .bak backup is created automatically before saving.")
                .font(.subheadline).foregroundStyle(.secondary)
            HStack(spacing: 8) {
                Button("Up one level") { up() }
                Button("Refresh") { Task { await backend.listFiles(backend.filePath) } }
                TextField("Path, e.g. /home/tesla", text: $pathField)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit { Task { await backend.listFiles(pathField) } }
                Button("Go") { Task { await backend.listFiles(pathField) } }
            }
            HStack(spacing: 8) {
                Text("Common: ").foregroundStyle(.secondary)
                ForEach(["/", "/home/tesla", "/etc", "/usr/local/bin", "/tmp"], id: \.self) { p in
                    Button(p) { pathField = p; Task { await backend.listFiles(p) } }.controlSize(.small)
                }
                Spacer()
                Button("Export selected") {
                    if let f = selectedFile, !f.isDir { Task { await backend.exportFile(f.path) } }
                }.disabled((selectedFile?.isDir ?? true))
                Button("Upload file...") { upload() }
            }
            Text(backend.fileMsg).font(.caption).foregroundStyle(.secondary)
            HSplitView {
                List(backend.files, selection: $selID) { f in
                    Label(f.isDir ? f.name : f.name, systemImage: f.isDir ? "folder" : "doc.text")
                        .onTapGesture(count: 2) { open(f) }
                        .tag(f.path)
                }
                .frame(minWidth: 260, idealWidth: 300)
                VStack(spacing: 0) {
                    HStack {
                        Text(selectedFile?.name ?? "(double-click a file on the left to open it / a folder to enter it)").font(.caption).foregroundStyle(.secondary)
                        Spacer()
                        Button("Save") {
                            if let f = selectedFile, !f.isDir { Task { await backend.saveFile(f.path) } }
                        }.disabled(selectedFile == nil || (selectedFile?.isDir ?? true))
                            .controlSize(.small)
                    }.padding(6)
                    Divider()
                    TextEditor(text: $backend.fileText)
                        .font(.system(.body, design: .monospaced))
                }
                .frame(minWidth: 420)
            }
        }
        .padding(20)
        .onAppear { Task { await backend.listFiles(pathField) } }
    }

    private func up() {
        let par = (backend.filePath as NSString).deletingLastPathComponent
        let np = par.isEmpty ? "/" : par
        pathField = np
        Task { await backend.listFiles(np) }
    }
    private func open(_ f: FileEntry) {
        if f.isDir { pathField = f.path; Task { await backend.listFiles(f.path) } }
        else { Task { await backend.readFile(f.path) } }
    }
    private func upload() {
        let p = NSOpenPanel(); p.allowsMultipleSelection = false
        if p.runModal() == .OK, let u = p.url {
            Task { await backend.uploadFile(localPath: u.path, remoteDir: backend.filePath) }
        }
    }
}

// MARK: - 5. AI assist
struct AIView: View {
    @ObservedObject var backend: Backend
    @AppStorage("ai_base") private var base = "https://your-relay/v1"
    @AppStorage("ai_key") private var key = ""
    @AppStorage("ai_model") private var model = ""
    @State private var req = ""
    @State private var candidates: [CfgItem] = []
    @State private var picked = Set<String>()
    @State private var msg = ""

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Text("AI assist").font(.largeTitle).bold()
                Text("Use your own OpenAI-compatible API relay. The AI only picks editable items from the built-in candidates; writes still go through the car's sdv with read-back verification; nothing can be written while the car is offline.")
                    .font(.subheadline).foregroundStyle(.secondary)

                GroupBox {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack { Text("Relay URL").frame(width: 84, alignment: .leading)
                            TextField("https://your-relay/v1", text: $base).textFieldStyle(.roundedBorder) }
                        HStack { Text("API Key").frame(width: 84, alignment: .leading)
                            TextField("sk-...", text: $key).textFieldStyle(.roundedBorder) }
                        HStack { Text("Model").frame(width: 84, alignment: .leading)
                            TextField("Auto / leave blank", text: $model).textFieldStyle(.roundedBorder) }
                        HStack(spacing: 8) {
                            Button("Auto-detect model and reasoning level") { test() }
                            Button("Test connection") { test() }
                            Button("Fill in example") {
                                base = "https://your-relay/v1"; key = "sk-fill-in-your-own"; model = ""
                                msg = "The example is only for viewing the UI; replace it with a real configuration"
                            }
                            Spacer()
                        }
                    }.padding(6)
                } label: { Label("API configuration (stored only on this machine, not bundled into the EXE, not uploaded)", systemImage: "key") }

                HStack(spacing: 8) {
                    Text("Request").frame(width: 64, alignment: .leading)
                    TextField("e.g. enable live camera view / change the language to English", text: $req)
                        .textFieldStyle(.roundedBorder).onSubmit { match() }
                    Button("Match candidates") { match() }.buttonStyle(.borderedProminent)
                }
                HStack(spacing: 8) {
                    Text("Shortcuts: ").foregroundStyle(.secondary)
                    Button("Live camera view") { req = "Live camera view"; match() }
                    Button("Change to English") { req = "change the language to English"; match() }
                    Button("Voice assistant") { req = "Voice assistant"; match() }
                }
                if !msg.isEmpty { Text(msg).font(.caption).foregroundStyle(.secondary) }

                if !candidates.isEmpty {
                    Text("Matched \(candidates.count) candidates (check them, then tap Confirm write)").font(.callout).bold()
                    ScrollView {
                        VStack(alignment: .leading, spacing: 6) {
                            ForEach(candidates) { it in
                                HStack {
                                    Toggle("", isOn: Binding(
                                        get: { picked.contains(it.key) },
                                        set: { on in if on { picked.insert(it.key) } else { picked.remove(it.key) } }))
                                        .labelsHidden()
                                    VStack(alignment: .leading, spacing: 1) {
                                        Text(it.key).font(.system(.caption, design: .monospaced))
                                        Text(it.desc).font(.caption).foregroundStyle(.secondary)
                                    }
                                    Spacer()
                                    Text(it.isLiveMissing ? "No such key in this build (default)" : it.current)
                                        .font(.caption).foregroundStyle(.secondary)
                                }.padding(4)
                            }
                        }
                    }.frame(maxHeight: 220)
                    Button("Confirm write (\(picked.count) items)") {
                        let ks = Array(picked)
                        Task {
                            for k in ks { await backend.writeConfig(k, "true") }
                            msg = "Wrote \(ks.count) items"
                        }
                    }.buttonStyle(.borderedProminent).disabled(picked.isEmpty || !backend.tunnelUp)
                }
            }.padding(20)
        }
        .onAppear { if backend.cfg == nil { Task { await backend.loadConfig() } } }
    }

    private func match() {
        let q = req.trimmingCharacters(in: .whitespaces)
        if q.isEmpty { return }
        let words = q.lowercased().split(whereSeparator: { " ，,;；/、".contains($0) }).map(String.init)
        let items = backend.cfg?.items ?? []
        candidates = items.filter { it in
            let hay = (it.key + " " + it.desc + " " + it.module).lowercased()
            if words.contains(where: { w in !w.isEmpty && hay.contains(w) }) { return true }
            if (q.contains("camera") || q.lowercased().contains("camera")) && it.key.lowercased().contains("camera") { return true }
            if (q.contains("voice") || q.lowercased().contains("voice")) && it.desc.contains("voice") { return true }
            if (q.contains("summon") || q.lowercased().contains("summon")) && it.desc.contains("summon") { return true }
            if q.lowercased().contains("language") && it.key.lowercased().contains("language") { return true }
            return false
        }
        picked = Set(candidates.prefix(3).map { $0.key })
        msg = "Matched \(candidates.count) candidates"
    }

    private func test() {
        let u = base.hasSuffix("/") ? base + "models" : base + "/models"
        guard let url = URL(string: u) else { msg = "Invalid relay URL"; return }
        var r = URLRequest(url: url)
        r.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        Task {
            do {
                let (data, resp) = try await URLSession.shared.data(for: r)
                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                await MainActor.run { msg = code == 200 ? "Connection succeeded (returned \(data.count) bytes)" : "HTTP \(code)" }
            } catch {
                await MainActor.run { msg = "Connection failed: \(error.localizedDescription)" }
            }
        }
    }
}

// MARK: - 6. Car patches (Sentry playback / library patch groups / SR display enhancement)
struct MCUView: View {
    @ObservedObject var backend: Backend

    private var flags: [String: Any] { (backend.mcuStatus["flags"] as? [String: Any]) ?? [:] }
    private var raw: [String: String] {
        (backend.mcuStatus["raw"] as? [String: Any])?.compactMapValues { $0 as? String } ?? [:]
    }
    private var cgGroups: [String: Any] {
        (backend.cgStatus["groups"] as? [String: Any]) ?? [:]
    }
    private var srFlags: [String: Any] {
        (backend.srStatus["flags"] as? [String: Any]) ?? [:]
    }

    private func chip(_ on: Bool, _ title: String) -> some View {
        Text((on ? "● " : "○ ") + title)
            .font(.caption).padding(.horizontal, 8).padding(.vertical, 4)
            .background((on ? Color.green : Color.secondary).opacity(0.14),
                        in: Capsule())
            .foregroundStyle(on ? Color.green : Color.secondary)
    }

    /// Group state -> English label
    private func stateText(_ s: String) -> String {
        switch s {
        case "on": return "Enabled"
        case "off": return "Not enabled"
        case "staged": return "Patched, not mounted"
        case "partial": return "Partial"
        default: return "Unknown"
        }
    }

    private func stateColor(_ s: String) -> Color {
        switch s {
        case "on": return .green
        case "staged": return .orange
        case "partial": return .orange
        default: return .secondary
        }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text("Car patches").font(.largeTitle).bold()
                Text("All of these 'modify the car's own binaries / libraries -> bind-mount over them -> restart the service',"
                     + " without changing the /usr originals; they stop working after a car reboot and must be re-run. Prerequisites: USB root done on page 1,"
                     + " SSH tunnel (:2200) connected.")
                    .font(.subheadline).foregroundStyle(.secondary)

                // ───────────────────────── A. Sentry playback
                GroupBox {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("How it works: QtCarServer and libQtCarGUI each carry a copy of hasMobileDashcamViewer / "
                             + "mobileDashcamViewerEnabled, hard-coded 'CN -> false'; patch seven byte sites and bypass xpin."
                             + " If the GUI copy is left alone, DashCamManager::remoteFeaturesChanged() calls clearSentinel "
                             + "and deletes the flag file (the flag file greys out after a while -> the app cannot view remote video)."
                             + " Live Sentry additionally removes the hermes-livestream is-factory-gated gate,"
                             + " and sets hasWebcamFeature true and GUI_mobileCameraAccessEnabled true."
                             + " 'No flash': replace the 3 entry bytes of WebcamCommandHandler::headlightTimerTick with "
                             + "xor eax,eax; ret (located by symbol name, sharing this section's QtCarServer copy) --"
                             + " disabling only the flash at the moment the camera opens; approach lights / home lighting / high beam / turn signals stay stock."
                             + " (see 981773252/tesla-cn-live-camera-mod)")
                            .font(.caption).foregroundStyle(.secondary)

                        HStack(spacing: 8) {
                            chip(flags["xpin_off"] as? Bool ?? false, "xpin off")
                            chip(flags["patched_bin"] as? Bool ?? false, "Patch file present")
                            chip(flags["bind_mounted"] as? Bool ?? false, "Bind-mounted")
                            chip(flags["flag_file"] as? Bool ?? false, "Flag file")
                            chip(flags["gui_guarded"] as? Bool ?? false, "GUI guard")
                            chip(flags["live_ready"] as? Bool ?? false, "Live Sentry")
                            chip(flags["webcam_full_ready"] as? Bool ?? false, "All capabilities unlocked")
                            chip(flags["noflash_ready"] as? Bool ?? false, "No flash")
                            Spacer()
                            Button { Task { await backend.mcuRefresh() } } label: {
                                Label("Read current status", systemImage: "arrow.clockwise")
                            }.disabled(backend.mcuBusy || !backend.tunnelUp)
                        }

                        HStack(spacing: 10) {
                            Button { Task { await backend.mcuApply() } } label: {
                                Label("Enable in one tap", systemImage: "play.circle.fill")
                            }.buttonStyle(.borderedProminent)
                             .disabled(backend.mcuBusy || !backend.tunnelUp)

                            Button { Task { await backend.mcuRevert() } } label: {
                                Label("Roll back", systemImage: "arrow.uturn.backward")
                            }.disabled(backend.mcuBusy || !backend.tunnelUp)

                            Button { Task { await backend.mcuLocate() } } label: {
                                Label("Locate offsets (after a firmware change)", systemImage: "scope")
                            }.disabled(backend.mcuBusy || !backend.tunnelUp)

                            Button { Task { await backend.mcuLive() } } label: {
                                Label("Live Sentry", systemImage: "livephoto.video")
                            }.disabled(backend.mcuBusy || !backend.tunnelUp)

                            Button { Task { await backend.mcuLiveRevert() } } label: {
                                Label("Roll back live", systemImage: "livephoto.slash")
                            }.disabled(backend.mcuBusy || !backend.tunnelUp)

                            Button { Task { await backend.mcuWebcamFull() } } label: {
                                Label("All capabilities unlocked", systemImage: "video.badge.checkmark")
                            }.disabled(backend.mcuBusy || !backend.tunnelUp)

                            Button { Task { await backend.mcuWebcamFullRevert() } } label: {
                                Label("Roll back full unlock", systemImage: "video.badge.ellipsis")
                            }.disabled(backend.mcuBusy || !backend.tunnelUp)

                            if backend.mcuBusy { ProgressView().controlSize(.small) }
                            Spacer()
                        }

                        HStack(spacing: 10) {
                            Button { Task { await backend.mcuNoflash() } } label: {
                                Label("No flash", systemImage: "light.beacon.max")
                            }.disabled(backend.mcuBusy || !backend.tunnelUp)

                            Button { Task { await backend.mcuNoflashRevert() } } label: {
                                Label("Roll back no-flash", systemImage: "light.beacon.max.fill")
                            }.disabled(backend.mcuBusy || !backend.tunnelUp)

                            Text("Replace the 3 entry bytes of headlightTimerTick with 31 c0 c3 (xor eax,eax; ret, located by symbol name) --"
                                 + " disabling only the flash at the moment the camera opens; approach lights / home lighting / high beam / turn signals stay stock.")
                                .font(.caption2).foregroundStyle(.secondary)
                            Spacer()
                        }

                        if !backend.mcuLocateMsg.isEmpty {
                            Text(backend.mcuLocateMsg)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled).padding(8)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background(Color(nsColor: .textBackgroundColor),
                                            in: RoundedRectangle(cornerRadius: 6))
                        }

                        ScrollView {
                            Text(backend.mcuMsg)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading).padding(10)
                        }
                        .frame(height: 110)
                        .background(Color(nsColor: .textBackgroundColor),
                                    in: RoundedRectangle(cornerRadius: 8))

                        if !raw.isEmpty {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Raw status").font(.caption).bold()
                                ScrollView {
                                    VStack(alignment: .leading, spacing: 2) {
                                        ForEach(raw.keys.sorted(), id: \.self) { k in
                                            Text("\(k) = \(raw[k] ?? "")")
                                                .font(.system(.caption2, design: .monospaced))
                                                .textSelection(.enabled)
                                        }
                                    }.frame(maxWidth: .infinity, alignment: .leading).padding(8)
                                }
                                .frame(height: 90)
                                .background(Color(nsColor: .textBackgroundColor),
                                            in: RoundedRectangle(cornerRadius: 8))
                            }
                        }
                    }.padding(6)
                } label: { Label("A. Dashcam remote playback (QtCarServer)", systemImage: "video") }

                // ───────────────────────── B. Library patch groups
                GroupBox {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("The six groups share copies such as /home/tesla/car-menu/libGUI.patch (offsets do not overlap; enabling / rolling back each does not affect the others);"
                             + " each deployment writes absolute target bytes after first verifying the original bytes, aborting on any mismatch;"
                             + " entries that cannot be confirmed 100% under fsd-cn are safely skipped and explicitly listed in the result.")
                            .font(.caption).foregroundStyle(.secondary)

                        HStack {
                            Button { Task { await backend.cgRefresh() } } label: {
                                Label("Read current status", systemImage: "arrow.clockwise")
                            }.disabled(backend.cgBusy || !backend.tunnelUp)
                            if backend.cgBusy { ProgressView().controlSize(.small) }
                            Spacer()
                        }

                        if backend.cgList.isEmpty {
                            Text("(group list not read yet; tap 'Read current status')")
                                .font(.caption).foregroundStyle(.secondary)
                        } else {
                            ForEach(backend.cgList.indices, id: \.self) { i in
                                let g = backend.cgList[i]
                                let id = (g["id"] as? String) ?? ""
                                let st = backend.cgState(id)
                                HStack(alignment: .top, spacing: 8) {
                                    Circle().fill(stateColor(st)).frame(width: 8, height: 8)
                                        .padding(.top, 5)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text((g["title"] as? String) ?? id)
                                            .font(.callout).bold()
                                        Text((g["desc"] as? String) ?? "")
                                            .font(.caption2).foregroundStyle(.secondary)
                                            .fixedSize(horizontal: false, vertical: true)
                                    }
                                    Spacer()
                                    Text(stateText(st)).font(.caption)
                                        .foregroundStyle(stateColor(st))
                                    Button("Enable") {
                                        backend.cgPicked = id
                                        Task { await backend.cgApply(id) }
                                    }.disabled(backend.cgBusy || !backend.tunnelUp || st == "on")
                                    Button("Roll back") {
                                        backend.cgPicked = id
                                        Task { await backend.cgRevert(id) }
                                    }.disabled(backend.cgBusy || !backend.tunnelUp || st == "off")
                                }
                                .padding(.vertical, 4)
                                Divider()
                            }
                        }

                        ScrollView {
                            Text(backend.cgMsg)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading).padding(10)
                        }
                        .frame(height: 130)
                        .background(Color(nsColor: .textBackgroundColor),
                                    in: RoundedRectangle(cornerRadius: 8))
                    }.padding(6)
                } label: { Label("B. Library patch groups (GUI / VAPI / Utils + service stubs)",
                                 systemImage: "wrench.and.screwdriver") }

                // ───────────────────────── C. SR display enhancement
                GroupBox {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("How it works: 18 dd patches + 10 hooks in libApVizGodot + an injected lane_smooth code page"
                             + " (stable grey lane base, lane lines fade smoothly), and the ap_visualization.zip resource pack "
                             + "changes shaders and three color schemes (Type 4 horizontal-line fix). Upstream ships scripts only, no artifacts,"
                             + " so it is built in place on the car (only a few dozen KB come back; the 155 MB resource pack is not moved)."
                             + " apviz keeps running throughout the build; it only stops for the few seconds of the final mount swap."
                             + " Intersection bird's-eye: the original build also patches 3 code blocks (the 0x141b10 decision block + two trampolines),"
                             + " switching to the SR bird's-eye view (pose 0x13) when the left+right lane count sum is >= the threshold and the stop-line distance is 0-25 m;"
                             + " the fsd-cn build has no matching sites, so intersection bird's-eye is automatically safely skipped on enable (junc_supported=false),"
                             + " and the rest of the SR enhancement applies as usual.")
                            .font(.caption).foregroundStyle(.secondary)

                        HStack(spacing: 8) {
                            chip(srFlags["md_lib"] as? Bool ?? false, "lib mounted")
                            chip(srFlags["md_zip"] as? Bool ?? false, "zip mounted")
                            chip(srFlags["svc"] as? Bool ?? false, "apviz running")
                            chip(srFlags["xpin_off"] as? Bool ?? false, "xpin off")
                            chip(srFlags["junc"] as? Bool ?? false,
                                 (srFlags["junc_supported"] as? Bool ?? true) ? "Intersection bird's-eye" : "Intersection bird's-eye (skipped in this build)")
                            Spacer()
                            Button { Task { await backend.srRefresh() } } label: {
                                Label("Read current status", systemImage: "arrow.clockwise")
                            }.disabled(backend.srBusy || !backend.tunnelUp)
                        }

                        if !(srFlags["junc_supported"] as? Bool ?? true) {
                            Text("This build does not support intersection bird's-eye: enabling the SR enhancement automatically safely skips that part,"
                                 + " applying only the 18 patches / hooks / code page and resource pack; the intersection bird's-eye threshold selection will have no effect.")
                                .font(.caption).foregroundStyle(.orange)
                        }

                        Picker("Intersection bird's-eye threshold (left+right lane count sum)", selection: $backend.srSide) {
                            Text("Off").tag(0)
                            Text(">= 2 lanes").tag(2)
                            Text(">= 3 lanes").tag(3)
                        }
                        .pickerStyle(.segmented).frame(maxWidth: 420)
                        .disabled(!(srFlags["junc_supported"] as? Bool ?? true))
                        .help("When the left+right lane count sum reaches this value and the stop-line distance is 0-25 m, automatically switch to the SR bird's-eye view")

                        HStack(spacing: 10) {
                            Button { Task { await backend.srApply() } } label: {
                                Label("Enable SR enhancement in one tap", systemImage: "play.circle.fill")
                            }.buttonStyle(.borderedProminent)
                             .disabled(backend.srBusy || !backend.tunnelUp)

                            Button { Task { await backend.srRevert() } } label: {
                                Label("Roll back to stock", systemImage: "arrow.uturn.backward")
                            }.disabled(backend.srBusy || !backend.tunnelUp)

                            if backend.srBusy { ProgressView().controlSize(.small) }
                            Spacer()
                        }

                        ScrollView {
                            Text(backend.srMsg)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading).padding(10)
                        }
                        .frame(height: 110)
                        .background(Color(nsColor: .textBackgroundColor),
                                    in: RoundedRectangle(cornerRadius: 8))
                    }.padding(6)
                } label: { Label("C. SR display enhancement (libApVizGodot + ap_visualization)",
                                 systemImage: "road.lanes") }

                // ───────────────────────── D. EAP without a module
                let eflags = (backend.eapStatus["flags"] as? [String: Any]) ?? [:]
                GroupBox {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("How it works: non-AMD 300.12 must first enable the summon 'do not auto-restart on config change' patch and confirm the mount;"
                             + " a resident keepalive checks and writes back every 5 seconds, and start-on-boot is hooked at the end of /home/tesla/fixip.sh."
                             + " FSD-specific switches are deliberately untouched (measured to cause DAS_autopilotState=Unavailable).")
                            .font(.caption).foregroundStyle(.secondary)

                        HStack(spacing: 8) {
                            chip(eflags["eap_running"] as? Bool ?? false, "keepalive running")
                            chip(eflags["eap_enhanced"] as? Bool ?? false, "VAPI Enhanced")
                            chip(eflags["eap_hook"] as? Bool ?? false, "Start on boot")
                            chip(eflags["eap_summon"] as? Bool ?? false, "Summon ready")
                            chip(eflags["eap_autopark"] as? Bool ?? false, "Autopark")
                            Spacer()
                            Button { Task { await backend.eapRefresh() } } label: {
                                Label("Read current status", systemImage: "arrow.clockwise")
                            }.disabled(backend.eapBusy || !backend.tunnelUp)
                        }
                        if (eflags["eap_vapi_gaveup"] as? Bool ?? false) {
                            HStack {
                                Text("VAPI keeps being wiped back; keepalive has backed off and stopped writing (to prevent a restart loop)")
                                    .font(.caption).padding(.horizontal, 8).padding(.vertical, 4)
                                    .background(Color.orange.opacity(0.16), in: Capsule())
                                    .foregroundStyle(Color.orange)
                                    .fixedSize(horizontal: false, vertical: true)
                                Spacer()
                            }
                        }

                        HStack(spacing: 10) {
                            Button { Task { await backend.eapApply() } } label: {
                                Label("Enable EAP", systemImage: "play.circle.fill")
                            }.buttonStyle(.borderedProminent)
                             .disabled(backend.eapBusy || !backend.tunnelUp)
                            Button { Task { await backend.eapRevert() } } label: {
                                Label("Disable and restore", systemImage: "arrow.uturn.backward")
                            }.disabled(backend.eapBusy || !backend.tunnelUp)
                            if backend.eapBusy { ProgressView().controlSize(.small) }
                            Spacer()
                        }

                        ScrollView {
                            Text(backend.eapMsg)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading).padding(10)
                        }
                        .frame(height: 100)
                        .background(Color(nsColor: .textBackgroundColor),
                                    in: RoundedRectangle(cornerRadius: 8))
                    }.padding(6)
                } label: { Label("D. EAP without a module (sdv switch method)", systemImage: "steeringwheel") }

                // ───────────────────────── E. One-tap restore after a car reboot
                GroupBox {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("After a car reboot, bind-mounts / xpin / flag files are all lost, but /home persists: every enable is recorded in "
                             + "/home/tesla/.trs_state.json; after a reboot, tap here to replay the list (Sentry playback / full capability unlock / library patch groups / SR / EAP).")
                            .font(.caption).foregroundStyle(.secondary)
                        HStack(spacing: 10) {
                            Button { Task { await backend.restoreShow() } } label: {
                                Label("View record", systemImage: "list.bullet")
                            }.disabled(backend.restoreBusy || !backend.tunnelUp)
                            Button { Task { await backend.restoreRun() } } label: {
                                Label("Restore installed patches in one tap", systemImage: "arrow.clockwise.circle.fill")
                            }.buttonStyle(.borderedProminent)
                             .disabled(backend.restoreBusy || !backend.tunnelUp)
                            if backend.restoreBusy { ProgressView().controlSize(.small) }
                            Spacer()
                        }
                        ScrollView {
                            Text(backend.restoreMsg)
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading).padding(10)
                        }
                        .frame(height: 110)
                        .background(Color(nsColor: .textBackgroundColor),
                                    in: RoundedRectangle(cornerRadius: 8))
                    }.padding(6)
                } label: { Label("E. One-tap restore after a car reboot", systemImage: "clock.arrow.circlepath") }

                Text("Note: xpin, bind-mounts, and flag files / patch copies stop working after a car reboot and must be re-run;"
                     + " firmware updates overwrite QtCarServer / libQtCarGUI / libApVizGodot and patch offsets may change;"
                     + " first check whether the status above is 'Unknown'. Sentry playback live view (Live Camera) also has an app-side region check, which this page does not cover.")
                    .font(.caption2).foregroundStyle(.secondary)
            }
            .padding(20)
        }
        .onAppear {
            if backend.mcuStatus.isEmpty { Task { await backend.mcuRefresh() } }
            if backend.cgList.isEmpty { Task { await backend.cgRefresh() } }
            if backend.srStatus.isEmpty { Task { await backend.srRefresh() } }
            if backend.eapStatus.isEmpty { Task { await backend.eapRefresh() } }
            // ROOTSSH_SCROLL=bottom: for screenshot debugging, scroll to the bottom (all section C)
            if ProcessInfo.processInfo.environment["ROOTSSH_SCROLL"] == "bottom" {
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) {
                    for w in NSApp.windows {
                        for sv in Self._scrollViews(w.contentView) {
                            let maxY = sv.documentView?.frame.height ?? 0
                            sv.contentView.scroll(to: NSPoint(x: 0, y: max(0, maxY - sv.bounds.height)))
                            sv.reflectScrolledClipView(sv.contentView)
                        }
                    }
                }
            }
        }
    }

    /// SwiftUI's ScrollView is an NSScrollView in AppKit; find it recursively.
    private static func _scrollViews(_ v: NSView?) -> [NSScrollView] {
        guard let v = v else { return [] }
        var out: [NSScrollView] = []
        if let sv = v as? NSScrollView { out.append(sv) }
        for c in v.subviews { out += _scrollViews(c) }
        return out
    }
}

// MARK: - App
@main
struct RootSSHApp: App {
    init() {
        // Hidden subcommand: write the disk as RootSSH.app itself (so TCC attribution is this App).
        // Usage: RootSSH --write-tail /dev/rdiskN "IP1 IP2" [--no-root-check]
        let a = CommandLine.arguments
        if a.count >= 3, a[1] == "--write-tail" {
            let ips = a.count >= 4 ? a[3] : ""
            print(DiskWriter.runJSON(dev: a[2], cmd: RootSSHApp.triggerCmd(ips)))
            exit(0)
        }
        // 300.12 LVM trigger drive: write the 128 MiB image to the whole disk (generated by lvm_usb.py --build, includes REV_HOSTS)
        if a.count >= 4, a[1] == "--write-lvm" {
            print(DiskWriter.runLVMJSON(dev: a[2], img: a[3]))
            exit(0)
        }
        if a.count >= 2, a[1] == "--write-probe" {
            // Only probe whether the whole-disk device can be opened for writing, without writing any bytes; also report the signing identity
            let dev = a.count >= 3 ? a[2] : ""
            let r = DiskWriter.openRW(dev)
            let s = DiskWriter.signatureInfo()
            let euid = geteuid()
            var hint = ""
            if r.fd == nil {
                if euid == 0 {
                    hint = "Still rejected as root -> this App's Full Disk Access grant is invalid or not in effect."
                         + " With ad-hoc signing, CDHash changes on every rebuild, so the old grant entry shows as checked but does not match."
                         + " First delete all RootSSH entries in 'Full Disk Access', re-add the current App, then quit completely and reopen."
                } else {
                    hint = "Not currently root (euid=\(euid)). Whole-disk devices always return EPERM for non-root; run with administrator privileges."
                }
            }
            let exe = DiskWriter.esc(Bundle.main.executablePath ?? "")
            let cd = DiskWriter.esc(s.cdhash)
            let bid = DiskWriter.esc(s.id)
            let pp = DiskWriter.esc(r.path)
            let er = DiskWriter.esc(r.errs.joined(separator: "; "))
            let ht = DiskWriter.esc(hint)
            let okv = (r.fd != nil)
            let isroot = (euid == 0)
            var j = "{"
            j += "\"euid\": \(euid), "
            j += "\"is_root\": \(isroot), "
            j += "\"exe\": \"\(exe)\", "
            j += "\"cdhash\": \"\(cd)\", "
            j += "\"adhoc\": \(s.adhoc), "
            j += "\"bundle_id\": \"\(bid)\", "
            // Geometry: which of ioctl dual-node / IOKit / diskutil read it, and what errno the other gave
            let gd = DiskWriter.geometryDiag(dev)
            let gsrc = DiskWriter.esc(gd.g?.source ?? "")
            let gerr = DiskWriter.esc(gd.err)
            let gtotal = gd.g?.total ?? 0
            let gbps = gd.g?.bps ?? 0
            j += "\"ok\": \(okv), "
            j += "\"path\": \"\(pp)\", "
            j += "\"errs\": \"\(er)\", "
            j += "\"geom_source\": \"\(gsrc)\", "
            j += "\"geom_err\": \"\(gerr)\", "
            j += "\"geom_total\": \(gtotal), "
            j += "\"geom_bps\": \(gbps), "
            j += "\"hint\": \"\(ht)\"}"
            print(j)
            if let f = r.fd { close(f) }
            exit(0)
        }
    }

    /// Identical to trigger_cmd in make_usb.py
    static func triggerCmd(_ ips: String) -> String {
        let list = ips.split(separator: " ").joined(separator: " ")
        return "/bin/sh -c 'for H in \(list); do "
             + "curl -fsS -m 3 -o /home/tesla/fixip.sh http://$H:8000/fixip.sh && break; "
             + "done; chmod 755 /home/tesla/fixip.sh && sh /home/tesla/fixip.sh'"
    }

    var body: some Scene {
        WindowGroup { ContentView() }
            .defaultSize(width: 1220, height: 800)
            .windowResizability(.contentMinSize)
    }
}
