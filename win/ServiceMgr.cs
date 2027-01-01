using System;
using System.Diagnostics;
using System.IO;
using System.Security.Principal;
using System.Collections.Generic;
using System.Text;

namespace TeslaRootSSH;

public static class ServiceMgr
{
    public static Process? Agent, Rev;
    private static readonly object _logLock = new();

    public static bool IsAdmin()
    {
        try
        {
            using var id = WindowsIdentity.GetCurrent();
            var p = new WindowsPrincipal(id);
            return p.IsInRole(WindowsBuiltInRole.Administrator);
        }
        catch { return false; }
    }

    public static string LocalIps()
    {
        var ips = new System.Collections.Generic.List<string>();
        foreach (var ni in System.Net.NetworkInformation.NetworkInterface.GetAllNetworkInterfaces())
        {
            if (ni.OperationalStatus != System.Net.NetworkInformation.OperationalStatus.Up) continue;
            if (ni.NetworkInterfaceType == System.Net.NetworkInformation.NetworkInterfaceType.Loopback) continue;
            foreach (var ua in ni.GetIPProperties().UnicastAddresses)
                if (ua.Address.AddressFamily == System.Net.Sockets.AddressFamily.InterNetwork)
                {
                    var s = ua.Address.ToString();
                    if (!s.StartsWith("169.254")) ips.Add(s);
                }
        }
        return string.Join(" ", ips);
    }

    public static void Start(out string msg) => Start(out msg, null, null);

    // ips / mac: the selected NIC (passed in from PageHome); empty means all local LAN IPs.
    // Generate fixip.sh before starting HTTP, so agent_server can serve it when the car GETs /fixip.sh.
    public static void Start(out string msg, string? ips, string? mac)
    {
        Stop();
        if (!File.Exists(Backend.PythonExe)) { msg = "Embedded python not found: " + Backend.PythonExe; return; }
        try
        {
            if (!Fixip.Ensure(ips ?? "", mac ?? "", out var ferr))
            {
                msg = "Failed to generate fixip.sh: " + ferr;
                return;
            }
            Agent = Launch("agent_server.py", "agent.out");
            Rev = Launch("rev_ssh_server.py", "rev.out");
            msg = "Backend services started (fixip.sh generated): HTTP 8000 / reverse SSH 2222";
        }
        catch (Exception ex) { msg = "Failed to start: " + ex.Message; }
    }

    private static Process Launch(string script, string logName)
    {
        var logPath = Path.Combine(Backend.RunDir, logName);
        var psi = new ProcessStartInfo
        {
            FileName = Backend.PythonExe,
            Arguments = "\"" + Path.Combine(Backend.ScriptsDir, script) + "\"",
            WorkingDirectory = Backend.ScriptsDir,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };
        psi.EnvironmentVariables["PYTHONUTF8"] = "1";
        psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
        psi.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";   // no __pycache__ in scripts/
        try { File.WriteAllText(logPath, $"=== {DateTime.Now:yyyy-MM-dd HH:mm:ss} start {script} (python={Backend.PythonExe}) ===\r\n"); } catch { }
        var p = new Process { StartInfo = psi };
        p.OutputDataReceived += (s, e) => { if (e.Data != null) AppendLog(logPath, e.Data); };
        p.ErrorDataReceived += (s, e) => { if (e.Data != null) AppendLog(logPath, e.Data); };
        p.Start();
        p.BeginOutputReadLine();
        p.BeginErrorReadLine();
        return p;
    }

    private static void AppendLog(string path, string line)
    {
        try { lock (_logLock) File.AppendAllText(path, line + "\r\n", Encoding.UTF8); } catch { }
    }

    // Debug summary: local IPs, listening state of the three ports, whether the python path exists
    public static string DiagSummary()
    {
        var sb = new StringBuilder();
        sb.AppendLine($"Local IP: {LocalIps()}");
        var ps = ListeningPorts();
        sb.AppendLine($"HTTP 8000: {(ps.Contains(8000) ? "listening ✓" : "not listening ✗")}    "
                      + $"Reverse SSH 2222: {(ps.Contains(2222) ? "listening ✓" : "not listening ✗")}    "
                      + $"Car tunnel 2200: {(ps.Contains(2200) ? "connected ✓" : "not connected ✗")}");
        sb.AppendLine($"python: {Backend.PythonExe}  exists={(File.Exists(Backend.PythonExe) ? "yes" : "no")}    "
                      + $"scripts: {Backend.ScriptsDir}");
        return sb.ToString();
    }

    public static void Stop()
    {
        try { Agent?.Kill(true); } catch { }
        try { Rev?.Kill(true); } catch { }
        Agent = null; Rev = null;
        // Orphans beyond our handles: python left over from a previous run still
        // holds 8000/2222 (after an app restart Agent/Rev are null, so Kill cannot
        // reach them); killing only the two processes we started never clears them.
        foreach (var (port, pid) in Listeners())
        {
            if (port != 8000 && port != 2222) continue;
            try
            {
                using var p = Process.GetProcessById(pid);
                if (!p.ProcessName.StartsWith("python", StringComparison.OrdinalIgnoreCase)) continue;
                // Kill only our own embedded python (Backend.PythonExe): never kill some
                // other Python service of the user's that happens to hold :8000. If the
                // executable path cannot be obtained (permissions etc.), skip it.
                string exe;
                try { exe = p.MainModule?.FileName ?? ""; }
                catch { continue; }
                if (string.IsNullOrEmpty(exe)) continue;
                string want = Path.GetFullPath(Backend.PythonExe);
                if (!string.Equals(Path.GetFullPath(exe), want, StringComparison.OrdinalIgnoreCase))
                    continue;
                p.Kill(true);
            }
            catch { }
        }
        // Wait for the ports to actually free up (up to 1.5s), or the status refreshed right after stopping still says "connected"
        for (int i = 0; i < 15; i++)
        {
            var lp = ListeningPorts();
            if (!lp.Contains(8000) && !lp.Contains(2222)) break;
            System.Threading.Thread.Sleep(100);
        }
    }

    // Relaunch ourselves as administrator (the user confirms the UAC prompt)
    public static void RelaunchElevated()
    {
        var psi = new ProcessStartInfo
        {
            FileName = Environment.ProcessPath!,
            UseShellExecute = true,
            Verb = "runas",
            WorkingDirectory = AppContext.BaseDirectory
        };
        Process.Start(psi);
        System.Windows.Forms.Application.Exit();
    }

    // All local TCP LISTENING (port, PID) pairs. Parse the port exactly from the
    // local address string; findstr :2200 must not be used, as that is a substring
    // match and :22000 (Syncthing etc.) would count as 2200, leaving the status
    // bar stuck on "tunnel connected" even after stopping the services.
    private static IEnumerable<(int port, int pid)> Listeners()
    {
        var (_, o) = Backend.RunShell("netstat -ano");
        foreach (var raw in o.Split('\n'))
        {
            var f = raw.Trim().Split(new[] { ' ', '\t' }, StringSplitOptions.RemoveEmptyEntries);
            if (f.Length < 5) continue;
            if (!string.Equals(f[0], "TCP", StringComparison.OrdinalIgnoreCase)) continue;
            if (!string.Equals(f[3], "LISTENING", StringComparison.OrdinalIgnoreCase)) continue;
            int c = f[1].LastIndexOf(':');
            if (c < 0 || !int.TryParse(f[1].Substring(c + 1), out var port)) continue;
            if (!int.TryParse(f[4], out var pid)) continue;
            yield return (port, pid);
        }
    }

    public static HashSet<int> ListeningPorts()
    {
        var s = new HashSet<int>();
        foreach (var (port, _) in Listeners()) s.Add(port);
        return s;
    }

    public static bool PortUp(int port) => ListeningPorts().Contains(port);
}
