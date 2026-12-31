using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Text;
using System.Windows.Forms;

namespace TeslaRootSSH;

internal static class PageConfig
{
    private sealed record Row(string key, string kind, string module, string desc, string def, bool liveMissing);
    private static readonly List<Row> catalog = new();
    private static int missingCount = 0;
    private static bool offlineMode = false;

    public static Control Build()
    {
        var root = new Panel { Dock = DockStyle.Fill, BackColor = Ui.Bg, AutoScroll = true };
        int y = 16;
        void Add(Control c) => root.Controls.Add(c);
        

        var h1 = Ui.H1("Car Config Switches"); h1.Location = new Point(20, y); Add(h1); y += 52;
        var sub = Ui.Sub1("Once the SSH tunnel is connected, the full car config table is read automatically and turned into editable switches."); sub.Location = new Point(20, y); Add(sub); y += 43;

        var search = new TextBox { Location = new Point(70, y), Width = 260 }; Add(new Label { Text = "Search", AutoSize = true, ForeColor = Ui.Fg, Location = new Point(24, y + 4) }); Add(search);
        var kind = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Location = new Point(350, y), Width = 170 }; Add(kind);
        var mod = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Location = new Point(535, y), Width = 210 }; Add(mod);
        var onlyEdit = new CheckBox { Text = "Editable only", Checked = true, AutoSize = true, ForeColor = Ui.Fg, Location = new Point(760, y) }; Add(onlyEdit);
        var reload = Ui.Btn("Reload", 153); reload.Location = new Point(900, y); Add(reload);
        y += 49;

        var status = Ui.Sub1("Offline: built-in config table loaded; current car values are read automatically once the SSH tunnel connects"); status.Location = new Point(20, y); Add(status);
        var countLbl = Ui.Sub1(""); countLbl.Location = new Point(1080, y); Add(countLbl); y += 34;

        var grid = new DataGridView
        {
            Location = new Point(20, y), Width = 1220, Height = 340, Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right,
            AllowUserToAddRows = false, ReadOnly = true,
            SelectionMode = DataGridViewSelectionMode.FullRowSelect, MultiSelect = false,
            AutoSizeColumnsMode = DataGridViewAutoSizeColumnsMode.Fill,
            BackgroundColor = Color.FromArgb(24, 24, 26), ForeColor = Ui.Fg,
            GridColor = Color.FromArgb(60, 60, 64), BorderStyle = BorderStyle.FixedSingle,
            RowHeadersVisible = false, EnableHeadersVisualStyles = false
        };
        grid.ColumnHeadersDefaultCellStyle.BackColor = Color.FromArgb(40, 40, 44);
        grid.ColumnHeadersDefaultCellStyle.ForeColor = Color.Gainsboro;
        grid.DefaultCellStyle.BackColor = Color.FromArgb(30, 31, 34);
        grid.DefaultCellStyle.ForeColor = Color.Gainsboro;
        grid.DefaultCellStyle.SelectionBackColor = Color.FromArgb(46, 120, 90);
        grid.Columns.Add("edit", "Editable"); grid.Columns.Add("key", "Raw key"); grid.Columns.Add("cur", "Current value");
        grid.Columns.Add("desc", "Description"); grid.Columns.Add("mod", "Module");
        grid.Columns[0].FillWeight = 30; grid.Columns[1].FillWeight = 190;
        grid.Columns[2].FillWeight = 55; grid.Columns[3].FillWeight = 220; grid.Columns[4].FillWeight = 70;
        Add(grid); y += 452;

        var detail = Ui.Sub1("Select any item above to toggle / restore / export it."); detail.Location = new Point(20, y); detail.MaximumSize = new Size(1220, 0); Add(detail); y += 43;
        var bTrue = Ui.Primary("✓ On (true)", 204); bTrue.Location = new Point(20, y); Add(bTrue);
        var bFalse = Ui.Btn("Off (false)", 204); bFalse.Location = new Point(236, y); Add(bFalse);
        var bRestore = Ui.Btn("Restore initial", 221); bRestore.Location = new Point(452, y); Add(bRestore);
        var bRestoreAll = Ui.Btn("Restore all initial", 221); bRestoreAll.Location = new Point(685, y); Add(bRestoreAll);
        var bExport = Ui.Btn("Export table", 187); bExport.Location = new Point(918, y); Add(bExport);
        y += 58;
        var note = Ui.Sub1("Old values are recorded before any change; initial-read values are kept in backups. Some derived switches may revert automatically after a reboot."); note.Location = new Point(20, y); Add(note);

        LoadCatalog();
        kind.Items.Add("All categories"); foreach (var k in catalog.Select(r => r.kind).Distinct()) kind.Items.Add(k); kind.SelectedIndex = 0;
        mod.Items.Add("All modules"); foreach (var m in catalog.Select(r => r.module).Distinct().OrderBy(x => x)) mod.Items.Add(m); mod.SelectedIndex = 0;

        void Refresh()
        {
            string q = search.Text.Trim().ToLower();
            var rows = catalog.Where(r =>
                (kind.SelectedIndex <= 0 || r.kind == (string)kind.SelectedItem!) &&
                (mod.SelectedIndex <= 0 || r.module == (string)mod.SelectedItem!) &&
                (q == "" || r.key.ToLower().Contains(q) || r.desc.Contains(q) || r.module.Contains(q)));
            grid.Rows.Clear();
            foreach (var r in rows)
            {
                int idx = grid.Rows.Add("Yes", r.key,
                    r.liveMissing ? BoolText(r.def) + " [default]" : BoolText(r.def),
                    r.liveMissing ? r.desc + " (key absent in this build, showing default)" : r.desc,
                    r.module);
                grid.Rows[idx].Tag = r;
            }
            countLbl.Text = $"Showing {grid.Rows.Count}/{catalog.Count}" + (missingCount > 0 ? $"  {missingCount} absent in this build" : "");
        }
        search.TextChanged += (s, e) => Refresh();
        kind.SelectedIndexChanged += (s, e) => Refresh();
        mod.SelectedIndexChanged += (s, e) => Refresh();
        onlyEdit.CheckedChanged += (s, e) => Refresh();
        reload.Click += (s, e) =>
        {
            status.Text = "Reading...";
            LoadCatalog(); Refresh();
            status.Text = ServiceMgr.PortUp(2200)
                ? ("Connected: current values are the car's real values" + (missingCount > 0 ? $" ({missingCount} catalog keys absent in this build, shown as defaults)" : ""))
                : "Offline: built-in config table loaded; current car values are read automatically once the SSH tunnel connects";
        };
        grid.SelectionChanged += (s, e) =>
        {
            if (grid.SelectedRows.Count > 0)
            {
                var r = grid.SelectedRows[0];
                detail.Text = $"{r.Cells[1].Value}   [{r.Cells[4].Value}]   {r.Cells[3].Value}";
                if (r.Tag is Row row && row.liveMissing)
                    detail.Text += "\r\n⚠️ This build's ldvs does not have this key: the value shown is the catalog default, not a measured car value, and writing it may have no effect.";
            }
        };
        void WriteSel(string value)
        {
            if (grid.SelectedRows.Count == 0) { Msg("Select a row first"); return; }
            var key = grid.SelectedRows[0].Cells[1].Value?.ToString() ?? "";
            if (!ServiceMgr.PortUp(2200)) { Msg("Tunnel not connected: start the SSH tunnel on page 1 first"); return; }
            var (rc, o) = Backend.RunPython("car_config.py", $"--write \"{key}\" \"{value}\"");
            var good = rc == 0 && o.Contains("\"ok\": true");
            Msg(good ? $"{key} = {value} written successfully (verified by readback)" : $"Write failed: {o.Trim()}");
            if (good) grid.SelectedRows[0].Cells[2].Value = BoolText(value);
        }

        bTrue.Click += (s, e) => WriteSel("true");
        bFalse.Click += (s, e) => WriteSel("false");
        bRestore.Click += (s, e) =>
        {
            if (grid.SelectedRows.Count == 0) { Msg("Select a row first"); return; }
            var key = grid.SelectedRows[0].Cells[1].Value?.ToString() ?? "";
            if (!ServiceMgr.PortUp(2200)) { Msg("Tunnel not connected: start the SSH tunnel on page 1 first"); return; }
            var (rc, o) = Backend.RunPython("car_config.py", $"--restore \"{key}\"");
            Msg(rc == 0 && o.Contains("\"ok\": true") ? $"Restored {key} to its initial-read value" : $"Restore failed: {o.Trim()}");
            Refresh();
        };
        bRestoreAll.Click += (s, e) =>
        {
            if (!ServiceMgr.PortUp(2200)) { Msg("Tunnel not connected: start the SSH tunnel on page 1 first"); return; }
            if (MessageBox.Show("Restore all changed items to their initial-read values?", "Confirm", MessageBoxButtons.OKCancel) != DialogResult.OK) return;
            var keys = catalog.Select(r => r.key).ToList();
            int ok = 0, bad = 0;
            foreach (var k in keys)
            {
                var (rc, o) = Backend.RunPython("car_config.py", $"--restore \"{k}\"");
                if (rc == 0 && o.Contains("\"ok\": true")) ok++; else bad++;
            }
            Msg($"Restore complete: {ok} ok, {bad} failed");
            Refresh();
        };
        bExport.Click += (s, e) => Export(grid);
        Refresh();
        return root;
    }

    private static string BoolText(string v)
    {
        var l = (v ?? "").ToLower();
        if (l == "true" || l == "1") return "On (true)";
        if (l == "false" || l == "0") return "Off (false)";
        return v ?? "";
    }
    private static void Msg(string t) => MessageBox.Show(t, "Tesla Root SSH", MessageBoxButtons.OK, MessageBoxIcon.Information);

    private static void LoadCatalog()
    {
        catalog.Clear();
        missingCount = 0;
        offlineMode = true;
        // Try the car's real dump first (when the tunnel is connected, current is the car's actual value; live_missing marks keys absent in this build)
        try
        {
            var (rc, o) = Backend.RunPython("car_config.py", "--dump");
            if (rc == 0 && o.Contains("\"items\""))
            {
                using var doc = System.Text.Json.JsonDocument.Parse(o);
                // Only a dump that explicitly says offline=false counts as connected; in offline exports the "key present on car" column is "-" (same as macOS)
                offlineMode = !doc.RootElement.TryGetProperty("offline", out var om)
                              || om.ValueKind != System.Text.Json.JsonValueKind.False;
                foreach (var it in doc.RootElement.GetProperty("items").EnumerateArray())
                {
                    string G(string k) => it.TryGetProperty(k, out var v) && v.ValueKind == System.Text.Json.JsonValueKind.String ? (v.GetString() ?? "") : "";
                    bool missing = it.TryGetProperty("live_missing", out var lm) && lm.ValueKind == System.Text.Json.JsonValueKind.True;
                    var cur = G("current");
                    if (cur == "") cur = G("default");
                    catalog.Add(new Row(G("key"), G("kind"), G("module"), G("desc"), cur, missing));
                    if (missing) missingCount++;
                }
                if (catalog.Count > 0) return;
            }
        }
        catch { }

        var candidates = new[]
        {
            Path.Combine(Backend.ScriptsDir, "catalog.tsv"),
            Path.Combine(AppContext.BaseDirectory, "catalog.tsv"),
            "catalog.tsv",
            "/Users/zhaoyueyin/tesla-rootssh-win/catalog.tsv",
            "/Users/zhaoyueyin/tesla-rootssh-mac/catalog.tsv"
        };
        foreach (var p in candidates)
        {
            if (!File.Exists(p)) continue;
            foreach (var line in File.ReadAllLines(p, System.Text.Encoding.UTF8))
            {
                if (string.IsNullOrWhiteSpace(line)) continue;
                var a = line.Split('\t');
                if (a.Length < 4) continue;
                catalog.Add(new Row(a[0], a.Length > 1 ? a[1] : "", a.Length > 2 ? a[2] : "", a.Length > 3 ? a[3] : "", a.Length > 4 ? a[4] : "false", false));
            }
            break;
        }
    }

    private static void Export(DataGridView grid)
    {
        var sfd = new SaveFileDialog { FileName = "car-config.csv", Filter = "CSV|*.csv" };
        if (sfd.ShowDialog() == DialogResult.OK)
        {
            using var w = new StreamWriter(sfd.FileName, false, new UTF8Encoding(true));
            w.WriteLine("Editable,Raw key,Current value,Description,Module,Key present on car");
            foreach (DataGridViewRow r in grid.Rows)
            {
                string src = r.Tag is Row row && row.liveMissing ? "Includes default (key absent in this build)"
                           : (offlineMode ? "-" : "Yes");
                w.WriteLine($"{r.Cells[0].Value},{r.Cells[1].Value},{r.Cells[2].Value},{r.Cells[3].Value},{r.Cells[4].Value},{src}");
            }
            Msg("Exported: " + sfd.FileName);
        }
    }
}
