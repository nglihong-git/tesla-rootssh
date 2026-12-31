using System;
using System.Collections.Generic;
using System.Drawing;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace TeslaRootSSH;

internal static class PageCmd
{
    public static Control Build()
    {
        var root = new Panel { Dock = DockStyle.Fill, BackColor = Ui.Bg, AutoScroll = true };
        int y = 16;
        void Add(Control c) => root.Controls.Add(c);

        var h1 = Ui.H1("Custom Command"); h1.Location = new Point(20, y); Add(h1); y += 52;
        var sub = Ui.Sub1("Enter any single-line Linux command, press Enter or click \"Send (Enter)\", and it runs on the car over SSH with output/errors shown live."); sub.Location = new Point(20, y); Add(sub); y += 43;

        Add(new Label { Text = "Quick fill:", AutoSize = true, ForeColor = Ui.Sub, Location = new Point(20, y + 4) });
        var input = new TextBox { Location = new Point(20, y + 52), Width = 820 };
        int bx = 130;
        foreach (var (t, c) in new[]
        {
            ("System info", "cat /proc/version"), ("Disk space", "df"),
            ("Memory info", "cat /proc/meminfo"), ("Config table", "/usr/local/bin/ldvs | head -n 30")
        })
        {
            var b = Ui.Btn(t, 84); b.Location = new Point(bx, y); Add(b);
            b.Click += (s, e) => { input.Text = c; input.Focus(); input.SelectionStart = c.Length; };
            bx += 150;
        }
        y += 52; Add(input);
        var send = Ui.Primary("Send (Enter)", 187); send.Location = new Point(855, y); Add(send);
        var stop = Ui.Btn("Stop", 119); stop.Location = new Point(1055, y); Add(stop);
        var clr = Ui.Btn("Clear", 119); clr.Location = new Point(1185, y); Add(clr);
        y += 58;

        var output = new TextBox
        {
            Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Both,
            Location = new Point(20, y), Width = 1220, Height = 460,
            BackColor = Color.FromArgb(20, 20, 22), ForeColor = Color.Gainsboro,
            Font = new Font("Consolas", 9F), WordWrap = false
        };
        Add(output);
        y += 620;
        var hint = Ui.Sub1("If the tunnel is not connected you will see an ssh error; first click \"One-click build\" or \"Start SSH tunnel only\" on page 1.");
        hint.Location = new Point(20, y); Add(hint);

        var history = new List<string>();
        var hpos = 0;
        var cts = new CancellationTokenSource();
        var running = false;

        void Print(string t) => output.AppendText(t.Replace("\r\n", "\n").Replace("\n", "\r\n"));

        async void Send()
        {
            var c = input.Text.Trim();
            if (c == "" || running) return;
            history.Add(c); hpos = history.Count;
            Print($"\r\n$ {c}\r\n");
            input.Clear();
            running = true; send.Enabled = false;
            try
            {
                var (rc, o) = await Backend.SshRunAsync(c, 60000);
                if (cts.IsCancellationRequested) { Print("[stopped]\r\n"); }
                else
                {
                    Print(o);
                    if (!o.EndsWith("\n")) Print("\r\n");
                    if (rc != 0) Print($"[exit code {rc}]\r\n");
                }
            }
            catch (Exception ex) { Print("[error] " + ex.Message + "\r\n"); }
            finally { running = false; send.Enabled = true; cts = new CancellationTokenSource(); }
        }

        send.Click += (s, e) => Send();
        input.KeyDown += (s, e) =>
        {
            if (e.KeyCode == Keys.Enter) { e.SuppressKeyPress = true; Send(); }
            else if (e.KeyCode == Keys.Up && history.Count > 0)
            {
                e.SuppressKeyPress = true;
                hpos = Math.Max(0, hpos - 1);
                input.Text = history[hpos]; input.SelectionStart = input.Text.Length;
            }
            else if (e.KeyCode == Keys.Down && history.Count > 0)
            {
                e.SuppressKeyPress = true;
                hpos = Math.Min(history.Count, hpos + 1);
                input.Text = hpos < history.Count ? history[hpos] : "";
                input.SelectionStart = input.Text.Length;
            }
        };
        stop.Click += (s, e) => { cts.Cancel(); Print("\r\n[stop requested]\r\n"); };
        clr.Click += (s, e) => output.Clear();
        return root;
    }
}
