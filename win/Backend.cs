using System;
using System.Diagnostics;
using System.IO;
using System.Text;

namespace TeslaRootSSH;

// Invoke external processes / the python backend
public static class Backend
{
    public static string BaseDir = AppContext.BaseDirectory;

    // Backend scripts directory (py backend + runtime, extracted to BaseDir when the exe runs)
    public static string ScriptsDir => Path.Combine(BaseDir, "scripts");
    public static string RuntimeDir => Path.Combine(ScriptsDir, "runtime");

    // Writable runtime dir: fixip.sh / *.log / *.out / job.txt / remote all go here,
    // not scripts/ (same convention as mac sshkey.run_dir(): %APPDATA%\TeslaRootSSH\run).
    public static string RunDir
    {
        get
        {
            var d = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
                "TeslaRootSSH", "run");
            Directory.CreateDirectory(d);
            return d;
        }
    }

    // Python executable (prefer the embedded runtime, else the system one)
    public static string PythonExe
    {
        get
        {
            var embedded = Path.Combine(RuntimeDir, "python.exe");
            if (File.Exists(embedded)) return embedded;
            return "python";
        }
    }

    public static (int code, string output) RunShell(string cmd, string? env = null, int timeoutMs = 30000)
    {
        try
        {
            var psi = new ProcessStartInfo
            {
                FileName = "cmd.exe",
                Arguments = "/c " + cmd,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                UseShellExecute = false,
                CreateNoWindow = true,
                StandardOutputEncoding = Encoding.UTF8,
                StandardErrorEncoding = Encoding.UTF8
            };
            if (env != null) psi.EnvironmentVariables["PYTHONPATH"] = env;
            using var p = Process.Start(psi)!;
            string o = p.StandardOutput.ReadToEnd();
            string e = p.StandardError.ReadToEnd();
            if (!p.WaitForExit(timeoutMs)) { try { p.Kill(true); } catch { } return (124, o + e); }
            return (p.ExitCode, o + e);
        }
        catch (Exception ex) { return (1, ex.Message); }
    }

    public static (int code, string output) RunPython(string script, string args = "", int timeoutMs = 120000)
    {
        var psi = new ProcessStartInfo
        {
            FileName = PythonExe,
            Arguments = "\"" + Path.Combine(ScriptsDir, script) + "\" " + args,
            WorkingDirectory = ScriptsDir,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };
        try
        {
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            psi.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";   // no __pycache__ in scripts/
            using var p = Process.Start(psi)!;
            var oTask = p.StandardOutput.ReadToEndAsync();
            var eTask = p.StandardError.ReadToEndAsync();
            if (!p.WaitForExit(timeoutMs))
            {
                try { p.Kill(true); } catch { }
                return (124, "Timed out");
            }
            string o = oTask.Result;
            string e = eTask.Result;
            return (p.ExitCode, string.IsNullOrWhiteSpace(o) ? e : o);
        }
        catch (Exception ex) { return (1, ex.Message); }
    }

    // -- Car SSH (tunnel port 2200) --
    public static string SshExe
    {
        get
        {
            var sys = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "OpenSSH", "ssh.exe");
            return File.Exists(sys) ? sys : "ssh.exe";
        }
    }

    // Locally generated id_tesla (not in the repo / release artifacts; see scripts/sshkey.py)
    public static string TeslaKey
    {
        get
        {
            var p = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
                "TeslaRootSSH", "ssh", "id_tesla");
            if (!File.Exists(p)) RunPython("sshkey.py", "", 60000);  // generated on first run
            return p;
        }
    }

    public static (int code, string output) SshRun(string command, int timeoutMs = 30000)
    {
        var psi = new ProcessStartInfo
        {
            FileName = SshExe,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };
        foreach (var a in new[]
        {
            "-i", TeslaKey, "-p", "2200",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=NUL",
            "-o", "ConnectTimeout=6",
            "-o", "BatchMode=yes",
            "root@127.0.0.1", command
        }) psi.ArgumentList.Add(a);
        try
        {
            using var p = Process.Start(psi)!;
            var o = p.StandardOutput.ReadToEndAsync();
            var e = p.StandardError.ReadToEndAsync();
            if (!p.WaitForExit(timeoutMs)) { try { p.Kill(true); } catch { } return (124, "Timed out"); }
            var txt = o.Result + e.Result;
            return (p.ExitCode, txt);
        }
        catch (Exception ex) { return (1, ex.Message); }
    }

    // Async execution (keeps the UI responsive)
    public static Task<(int code, string output)> SshRunAsync(string command, int timeoutMs = 30000)
        => Task.Run(() => SshRun(command, timeoutMs));

    // scp upload/download (file manager page)
    public static (int code, string output) Scp(string src, string dst, bool up)
    {
        var scp = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "OpenSSH", "scp.exe");
        var psi = new ProcessStartInfo
        {
            FileName = File.Exists(scp) ? scp : "scp.exe",
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };
        foreach (var a in new[]
        {
            "-i", TeslaKey, "-P", "2200",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=NUL",
            "-o", "ConnectTimeout=6",
            src, dst
        }) psi.ArgumentList.Add(a);
        try
        {
            using var p = Process.Start(psi)!;
            var o = p.StandardOutput.ReadToEnd();
            var e = p.StandardError.ReadToEnd();
            p.WaitForExit(120000);
            return (p.ExitCode, o + e);
        }
        catch (Exception ex) { return (1, ex.Message); }
    }
}
