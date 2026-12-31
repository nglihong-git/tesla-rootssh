using System;
using System.Drawing;
using System.Windows.Forms;

namespace TeslaRootSSH;

public class MainForm : Form
{
    private readonly TabControl tabs = new();

    public MainForm()
    {
        Text = "Tesla One-Click Root + SSH Tunnel";
        Width = 1280;
        Height = 920;
        StartPosition = FormStartPosition.CenterScreen;
        MinimumSize = new Size(1100, 760);
        Font = new Font("Segoe UI", 9F);
        BackColor = Color.FromArgb(30, 31, 34);
        AutoScaleMode = AutoScaleMode.Dpi;
        AutoScaleDimensions = new SizeF(96F, 96F);

        tabs.Dock = DockStyle.Fill;
        tabs.Font = new Font("Segoe UI", 9.5F);

        tabs.TabPages.Add(Wrap("1. USB Drive / SSH Tunnel", PageHome.Build()));
        tabs.TabPages.Add(Wrap("2. Car Config Switches", PageConfig.Build()));
        tabs.TabPages.Add(Wrap("3. Custom Command", PageCmd.Build()));
        tabs.TabPages.Add(Wrap("4. File Manager", PageFiles.Build()));
        tabs.TabPages.Add(Wrap("5. AI Assist", PageAI.Build()));
        tabs.TabPages.Add(Wrap("6. Car Patches", PageMcu.Build()));
        Controls.Add(tabs);

        // TRS_PAGE=1..6 selects the start page (for debugging/screenshots, same as ROOTSSH_PAGE on macOS)
        var env = Environment.GetEnvironmentVariable("TRS_PAGE");
        if (int.TryParse(env, out var pi) && pi >= 1 && pi <= tabs.TabPages.Count)
            tabs.SelectedIndex = pi - 1;
    }

    private static TabPage Wrap(string title, Control content)
    {
        var p = new TabPage(title)
        {
            Padding = new Padding(8),
            BackColor = Color.FromArgb(30, 31, 34),
            ForeColor = Color.Gainsboro
        };
        content.Dock = DockStyle.Fill;
        p.Controls.Add(content);
        return p;
    }
}

internal static class Ui
{
    public static readonly Color Bg = Color.FromArgb(30, 31, 34);
    public static readonly Color Card = Color.FromArgb(38, 40, 44);
    public static readonly Color Fg = Color.Gainsboro;
    public static readonly Color Sub = Color.FromArgb(160, 162, 168);
    public static readonly Color Accent = Color.FromArgb(76, 175, 120);

    public static Label H1(string t) => new() { Text = t, AutoSize = true, Font = new Font("Segoe UI", 16F, FontStyle.Bold), ForeColor = Color.White };
    public static Label Sub1(string t) => new() { Text = t, AutoSize = true, ForeColor = Sub, Font = new Font("Segoe UI", 9F) };
    public static Label Text(string t) => new() { Text = t, AutoSize = true, ForeColor = Fg };
    public static Label Group(string t) => new() { Text = t, AutoSize = true, ForeColor = Color.FromArgb(120, 190, 180), Font = new Font("Segoe UI", 9.5F, FontStyle.Bold) };
    public static Button Btn(string t, int w = 0) { var b = new Button { Text = t, AutoSize = w == 0, Height = 42, ForeColor = Color.White, BackColor = Color.FromArgb(58, 60, 66), FlatStyle = FlatStyle.Flat }; if (w > 0) b.Width = w; b.FlatAppearance.BorderColor = Color.FromArgb(80, 82, 88); return b; }
    public static Button Primary(string t, int w = 0) { var b = Btn(t, w); b.BackColor = Color.FromArgb(46, 160, 100); return b; }
}
