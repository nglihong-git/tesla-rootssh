using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace TeslaRootSSH;

internal static class PageFiles
{
    private static string curPath = "/home/tesla";
    private static string? openedFile;

    public static Control Build()
    {
        var root = new Panel { Dock = DockStyle.Fill, BackColor = Ui.Bg };
        int y = 12;
        void Add(Control c) => root.Controls.Add(c);

        var h1 = Ui.H1("File Manager"); h1.Location = new Point(16, y); Add(h1); y += 52;
        var sub = Ui.Sub1("Browse / edit / export / upload car files (tunnel must be connected). A .bak backup is made before saving."); sub.Location = new Point(16, y); Add(sub); y += 40;

        var up = Ui.Btn("↑ Up", 142); up.Location = new Point(16, y); Add(up);
        var refresh = Ui.Btn("Refresh", 108); refresh.Location = new Point(170, y); Add(refresh);
        var path = new TextBox { Location = new Point(290, y), Width = 520, Text = curPath }; Add(path);
        var go = Ui.Btn("Go", 108); go.Location = new Point(825, y); Add(go);
        var export = Ui.Btn("Export sel.", 153); export.Location = new Point(945, y); Add(export);
        var upload = Ui.Btn("Upload...", 153); upload.Location = new Point(1110, y); Add(upload);
        y += 52;

        var split = new SplitContainer
        {
            Location = new Point(16, y), Width = 1220, Height = 520,
            Orientation = Orientation.Vertical, SplitterDistance = 340, BackColor = Ui.Bg
        };
        var list = new ListView
        {
            Dock = DockStyle.Fill, View = View.Details, FullRowSelect = true, GridLines = true,
            BackColor = Color.FromArgb(24, 24, 26), ForeColor = Color.Gainsboro, BorderStyle = BorderStyle.FixedSingle
        };
        list.Columns.Add("Name", 250); list.Columns.Add("Type", 80); list.Columns.Add("Size", 90);
        split.Panel1.Controls.Add(list);

        var editor = new TextBox
        {
            Dock = DockStyle.Fill, Multiline = true, ScrollBars = ScrollBars.Both,
            BackColor = Color.FromArgb(20, 20, 22), ForeColor = Color.Gainsboro,
            Font = new Font("Consolas", 9.5F), WordWrap = false, AcceptsReturn = true
        };
        split.Panel2.Controls.Add(editor);
        Add(split);
        y += 736;

        var save = Ui.Primary("Save (.bak first)", 272); save.Location = new Point(16, y); Add(save);
        var revert = Ui.Btn("Restore .bak", 153); revert.Location = new Point(300, y); Add(revert);
        var status = Ui.Sub1(""); status.Location = new Point(470, y + 7); Add(status);
        y += 60;
        var opened = Ui.Sub1("No file open"); opened.Location = new Point(16, y); Add(opened);

        void SetStatus(string t) => status.Text = t;

        async void LoadDir()
        {
            var p = path.Text.Trim();
            if (p == "") p = "/";
            list.Items.Clear();
            SetStatus("Reading...");
            var (rc, o) = await Backend.SshRunAsync($"ls -la {Shq(p)} 2>&1", 20000);
            list.Items.Clear();
            if (rc != 0 || o.Contains("Permission denied") || o.Contains("Connection refused") || o.Contains("No such file"))
            {
                var msg = o.Replace("\r", "").Split('\n').FirstOrDefault(l => l.Trim() != "") ?? "";
                SetStatus(rc == 124 ? "Read timed out (tunnel not connected?)" : "Read failed (check the tunnel connection)");
                list.Items.Add(new ListViewItem(new[] { msg.Trim(), "", "" }));
                return;
            }
            foreach (var raw in o.Replace("\r", "").Split('\n'))
            {
                var line = raw.TrimEnd();
                if (line == "" || line.StartsWith("total ")) continue;
                var f = line.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
                if (f.Length < 9) continue;
                var name = string.Join(" ", f, 8, f.Length - 8);
                if (name == "." || name == "..") continue;
                var isDir = line[0] == 'd' || line[0] == 'l';
                var size = f[4];
                var it = new ListViewItem(new[] { name, isDir ? "Directory" : "File", size });
                it.Tag = name;
                list.Items.Add(it);
            }
            curPath = p;
            SetStatus($"{list.Items.Count} items");
        }

        async void OpenFile(string name)
        {
            var full = curPath.TrimEnd('/') + "/" + name;
            openedFile = full;
            opened.Text = "Open: " + full;
            SetStatus("Loading...");
            var (rc, o) = await Backend.SshRunAsync($"cat {Shq(full)}", 30000);
            if (rc != 0) { SetStatus("Read failed"); editor.Text = o; return; }
            editor.Text = o.Replace("\r\n", "\n").Replace("\n", "\r\n");
            SetStatus($"{o.Length} bytes");
        }

        up.Click += (s, e) =>
        {
            var p = path.Text.TrimEnd('/');
            var i = p.LastIndexOf('/');
            path.Text = i > 0 ? p.Substring(0, i) : "/";
            LoadDir();
        };
        refresh.Click += (s, e) => LoadDir();
        go.Click += (s, e) => LoadDir();
        path.KeyDown += (s, e) => { if (e.KeyCode == Keys.Enter) { e.SuppressKeyPress = true; LoadDir(); } };

        list.DoubleClick += (s, e) =>
        {
            if (list.SelectedItems.Count == 0) return;
            var it = list.SelectedItems[0];
            var name = it.Tag as string ?? it.Text;
            if (it.SubItems[1].Text == "Directory")
            {
                path.Text = curPath.TrimEnd('/') + "/" + name;
                LoadDir();
            }
            else OpenFile(name);
        };

        save.Click += async (s, e) =>
        {
            if (openedFile == null) { SetStatus("Double-click a file to open it first"); return; }
            if (!ServiceMgr.PortUp(2200)) { SetStatus("Tunnel not connected"); return; }
            SetStatus("Saving...");
            var tmp = Path.Combine(Path.GetTempPath(), "trs_edit_" + Guid.NewGuid().ToString("N") + ".txt");
            try
            {
                File.WriteAllText(tmp, editor.Text, new UTF8Encoding(false));
                var (rc, o) = Backend.Scp(tmp, $"root@127.0.0.1:{openedFile}.trs_new", true);
                if (rc != 0) { SetStatus("Upload failed: " + o.Trim()); return; }
                var cmd = $"cp -a {Shq(openedFile)} {Shq(openedFile + ".bak")} 2>/dev/null; mv -f {Shq(openedFile + ".trs_new")} {Shq(openedFile)} && echo __OK__";
                var (rc2, o2) = await Backend.SshRunAsync(cmd, 30000);
                SetStatus(o2.Contains("__OK__") ? "Saved (original backed up as .bak)" : "Save failed: " + o2.Trim());
            }
            finally { try { File.Delete(tmp); } catch { } }
        };

        revert.Click += async (s, e) =>
        {
            if (openedFile == null) { SetStatus("Open a file first"); return; }
            var (rc, o) = await Backend.SshRunAsync(
                $"if [ -f {Shq(openedFile + ".bak")} ]; then cp -a {Shq(openedFile + ".bak")} {Shq(openedFile)} && echo __OK__; else echo __NOBAK__; fi", 30000);
            SetStatus(o.Contains("__OK__") ? "Restored .bak" : "No .bak backup");
            if (o.Contains("__OK__")) OpenFile(Path.GetFileName(openedFile));
        };

        export.Click += (s, e) =>
        {
            if (list.SelectedItems.Count == 0) { SetStatus("Select a file first"); return; }
            var name = list.SelectedItems[0].Tag as string ?? list.SelectedItems[0].Text;
            if (list.SelectedItems[0].SubItems[1].Text == "Directory") { SetStatus("Directories cannot be exported"); return; }
            var full = curPath.TrimEnd('/') + "/" + name;
            using var dlg = new SaveFileDialog { FileName = name };
            if (dlg.ShowDialog() != DialogResult.OK) return;
            var (rc, o) = Backend.Scp($"root@127.0.0.1:{full}", dlg.FileName, false);
            SetStatus(rc == 0 ? "Exported to " + dlg.FileName : "Export failed: " + o.Trim());
        };

        upload.Click += (s, e) =>
        {
            using var dlg = new OpenFileDialog { Multiselect = false };
            if (dlg.ShowDialog() != DialogResult.OK) return;
            var name = Path.GetFileName(dlg.FileName);
            var (rc, o) = Backend.Scp(dlg.FileName, $"root@127.0.0.1:{curPath.TrimEnd('/')}/{name}", true);
            SetStatus(rc == 0 ? "Uploaded " + name : "Upload failed: " + o.Trim());
            if (rc == 0) LoadDir();
        };

        // Read once automatically on first entry
        LoadDir();
        return root;
    }

    private static string Shq(string s) => "'" + s.Replace("'", "'\\''") + "'";
}
