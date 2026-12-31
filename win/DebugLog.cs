using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Text;
using System.Windows.Forms;

namespace TeslaRootSSH;

// Debug log window: shows the tails of both backend logs (reverse SSH / HTTP)
// plus port status in one place, for diagnosing "car tunnel 2200 never connects".
// At a glance you can see:
//   - whether the car ever fetched fixip.sh (GET /fixip.sh <- <car IP> in agent_srv.log)
//   - whether the car reverse-connected to 2222, passed auth, and had its tunnel
//     forwarding accepted (rev_ssh.log)
//   - backend crashes/tracebacks (rev.out / agent.out)
internal static class DebugLog
{
    public static void Show(IWin32Window owner)
    {
        var f = new Form
        {
            Text = "Debug log - reverse SSH tunnel diagnostics",
            Size = new Size(940, 720),
            StartPosition = FormStartPosition.CenterParent,
            BackColor = Ui.Bg,
            ForeColor = Color.White,
            MinimizeBox = false
        };

        var top = new Panel { Dock = DockStyle.Top, Height = 92, BackColor = Ui.Bg };
        var info = new Label
        {
            Location = new Point(12, 8),
            Size = new Size(900, 44),
            ForeColor = Color.Gainsboro,
            Font = new Font("Consolas", 9F)
        };
        var btnRef = Ui.Btn("Refresh", 136); btnRef.Location = new Point(12, 56);
        var btnOpen = Ui.Btn("Open log folder", 238); btnOpen.Location = new Point(100, 56);
        var hint = Ui.Sub1("Hint: car never fetched fixip.sh = USB trigger/network not getting through; fetched but no reverse-connect to 2222 = firewall or wrong IP; reverse-connected but auth ok=False = key mismatch.");
        hint.Location = new Point(250, 62);
        top.Controls.Add(info); top.Controls.Add(btnRef); top.Controls.Add(btnOpen); top.Controls.Add(hint);

        var tb = new TextBox
        {
            Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Both, Dock = DockStyle.Fill,
            BackColor = Color.FromArgb(20, 20, 22), ForeColor = Color.Gainsboro,
            Font = new Font("Consolas", 9F), WordWrap = false, BorderStyle = BorderStyle.FixedSingle
        };

        void Refresh2()
        {
            try { info.Text = ServiceMgr.DiagSummary(); } catch (Exception e) { info.Text = "Diagnostics failed: " + e.Message; }
            try
            {
                tb.Text = ReadTails();
                tb.SelectionStart = tb.TextLength;
                tb.ScrollToCaret();
            }
            catch (Exception e) { tb.Text = "Failed to read logs: " + e.Message; }
        }

        btnRef.Click += (s, e) => Refresh2();
        btnOpen.Click += (s, e) =>
        {
            try { System.Diagnostics.Process.Start("explorer.exe", "\"" + Backend.ScriptsDir + "\""); }
            catch (Exception ex) { MessageBox.Show("Failed to open: " + ex.Message); }
        };

        var timer = new System.Windows.Forms.Timer { Interval = 2000 };
        timer.Tick += (s, e) => Refresh2();
        timer.Start();
        f.FormClosed += (s, e) =>
        {
            timer.Stop();
            timer.Dispose();
            info.Font.Dispose();
            tb.Font.Dispose();
        };

        f.Controls.Add(tb);
        f.Controls.Add(top);
        Refresh2();
        try { f.ShowDialog(owner); }
        finally { f.Dispose(); }
    }

    private static string ReadTails()
    {
        var sb = new StringBuilder();
        sb.AppendLine("========== Reverse SSH server log rev_ssh.log (car reverse-connect / auth / tunnel setup) ==========");
        sb.Append(Tail(Path.Combine(Backend.ScriptsDir, "rev_ssh.log"), 300));
        sb.AppendLine();
        sb.AppendLine("========== HTTP server log agent_srv.log (whether the car fetched fixip.sh) ==========");
        sb.Append(Tail(Path.Combine(Backend.ScriptsDir, "agent_srv.log"), 300));
        sb.AppendLine();
        sb.AppendLine("========== Backend process output rev.out / agent.out (crashes / tracebacks) ==========");
        sb.Append("--- rev.out ---\r\n"); sb.Append(Tail(Path.Combine(Backend.ScriptsDir, "rev.out"), 120));
        sb.Append("--- agent.out ---\r\n"); sb.Append(Tail(Path.Combine(Backend.ScriptsDir, "agent.out"), 120));
        return sb.ToString();
    }

    // Open with FileShare.ReadWrite to avoid clashing with the backend writing the log
    private static string Tail(string path, int lines)
    {
        try
        {
            if (!File.Exists(path)) return "(no such file: " + Path.GetFileName(path) + ")\r\n";
            var all = new List<string>();
            using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
            using (var sr = new StreamReader(fs, Encoding.UTF8))
            {
                string? l;
                while ((l = sr.ReadLine()) != null) all.Add(l);
            }
            if (all.Count == 0) return "(empty)\r\n";
            int start = Math.Max(0, all.Count - lines);
            var sb = new StringBuilder();
            for (int i = start; i < all.Count; i++) sb.AppendLine(all[i]);
            return sb.ToString();
        }
        catch (Exception e) { return "(read failed: " + e.Message + ")\r\n"; }
    }
}
