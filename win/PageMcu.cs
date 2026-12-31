using System;
using System.Collections.Generic;
using System.Drawing;
using System.Text.Json;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace TeslaRootSSH;

internal static class PageMcu
{
    // Group id → (title, description, row controls)
    private sealed class GroupRow
    {
        public string Id = "", Title = "", Desc = "";
        public Label Dot = null!, State = null!;
        public Button Apply = null!, Revert = null!;
        public Panel Row = null!;
    }

    public static Control Build()
    {
        var root = new Panel { Dock = DockStyle.Fill, BackColor = Ui.Bg, AutoScroll = true };
        int y = 16;
        void Add(Control c) => root.Controls.Add(c);

        var h1 = Ui.H1("Car Patches"); h1.Location = new Point(20, y); Add(h1); y += 36;
        var sub = Ui.Sub1("All of these modify the car's own binaries / libraries, bind-mount the result over the original, and restart the service; "
                        + "the /usr originals are untouched, and everything is lost on car reboot and must be re-run.");
        sub.Location = new Point(20, y); Add(sub); y += 24;
        var sub2 = Ui.Sub1("Prerequisite: USB root done on page 1 and the SSH tunnel (:2200) connected.");
        sub2.Location = new Point(20, y); Add(sub2); y += 30;

        // =============== A. Sentry playback ===============
        var ga = MakeGroup("A. Dashcam remote playback (QtCarServer)", ref y); Add(ga);
        var pa = new Panel { Location = new Point(8, 20), Width = 1060, Height = 330 };
        ga.Controls.Add(pa);
        // One extra row for the "no headlight flash" buttons, so size to content (MakeGroup's fixed 330 height would clip the output box)
        ga.Height = 20 + pa.Height + 12;
        y += (ga.Height - 330);

        var subA = Ui.Sub1("How it works: QtCarServer and libQtCarGUI each carry a copy of hasMobileDashcamViewer / "
                         + "mobileDashcamViewerEnabled, hard-coded \"CN → false\"; this patches seven byte sites and bypasses xpin. "
                         + "If the GUI copy is left alone, DashCamManager::remoteFeaturesChanged() calls clearSentinel and deletes the flag file "
                         + "(the flag chip greys out after a while and the app can no longer view remote video).");
        subA.Location = new Point(0, 0); subA.MaximumSize = new Size(1040, 0); pa.Controls.Add(subA);

        var chipXpin = Chip("xpin off", 0, 26); pa.Controls.Add(chipXpin);
        var chipBin = Chip("Patch file present", 110, 26); pa.Controls.Add(chipBin);
        var chipMount = Chip("bind-mounted", 220, 26); pa.Controls.Add(chipMount);
        var chipFlag = Chip("Flag file", 350, 26); pa.Controls.Add(chipFlag);
        var chipGui = Chip("GUI guard", 450, 26); pa.Controls.Add(chipGui);
        var chipLive = Chip("Live Sentry", 540, 26); pa.Controls.Add(chipLive);
        var chipNf = Chip("No headlight flash", 630, 26); pa.Controls.Add(chipNf);
        var chipWf = Chip("Unlock all capabilities", 710, 26); pa.Controls.Add(chipWf);
        var liveInfo = Ui.Sub1(""); liveInfo.Location = new Point(820, 30); pa.Controls.Add(liveInfo);
        var bLive = Ui.Btn("Live Sentry", 90); bLive.Location = new Point(500, 66); pa.Controls.Add(bLive);
        var bLiveRevert = Ui.Btn("Rollback live", 90); bLiveRevert.Location = new Point(596, 66); pa.Controls.Add(bLiveRevert);
        var bWf = Ui.Primary("Unlock all", 100); bWf.Location = new Point(700, 66); pa.Controls.Add(bWf);
        var bWfRevert = Ui.Btn("Rollback unlock", 100); bWfRevert.Location = new Point(808, 66); pa.Controls.Add(bWfRevert);

        var bStatus = Ui.Btn("Read status", 100); bStatus.Location = new Point(0, 66); pa.Controls.Add(bStatus);
        var bApply = Ui.Primary("Enable", 100); bApply.Location = new Point(108, 66); pa.Controls.Add(bApply);
        var bRevert = Ui.Btn("Rollback", 80); bRevert.Location = new Point(216, 66); pa.Controls.Add(bRevert);
        var bLocate = Ui.Btn("Locate offsets (after firmware change)", 190); bLocate.Location = new Point(304, 66); pa.Controls.Add(bLocate);

        // Second row: no headlight flash (short-circuit at the headlightTimerTick entry; shares the QtCarServer copy with section A / unlock-all)
        var bNf = Ui.Btn("No flash", 90); bNf.Location = new Point(0, 100); pa.Controls.Add(bNf);
        var bNfRevert = Ui.Btn("Rollback no-flash", 100); bNfRevert.Location = new Point(96, 100); pa.Controls.Add(bNfRevert);
        var nfHint = Ui.Sub1("Replaces 3 bytes at the headlightTimerTick entry with 31 c0 c3 (xor eax,eax; ret, located by symbol name); "
                           + "only the headlight flash when the camera opens is disabled; approach lights / welcome lighting / high beam / turn signals stay stock.");
        nfHint.Location = new Point(300, 106); nfHint.MaximumSize = new Size(740, 0); pa.Controls.Add(nfHint);
        var spin = Spin(202, 108); pa.Controls.Add(spin);

        var locateBox = OutBox(new Point(0, 138), 1044, 78, false); pa.Controls.Add(locateBox);
        var output = OutBox(new Point(0, 224), 1044, 90, true); pa.Controls.Add(output);

        // =============== B. Library patch groups ===============
        var groupList = LoadGroups();
        var gb = MakeGroup("B. Library patch groups (GUI / VAPI / Utils + service stubs)", ref y); Add(gb);
        var pb = new Panel { Location = new Point(8, 20), Width = 1060, Height = 200 };
        gb.Controls.Add(pb);

        var subB = Ui.Sub1("The six groups share copies such as /home/tesla/car-menu/libGUI.patch (offsets do not overlap, so enabling / rolling back one does not affect the others); "
                         + "every write uses absolute target bytes and first verifies the stock bytes, aborting on mismatch; "
                         + "entries that cannot be 100% confirmed under fsd-cn are skipped safely and listed in the result.");
        subB.Location = new Point(0, 0); subB.MaximumSize = new Size(1040, 0); pb.Controls.Add(subB);
        int subBH = subB.PreferredHeight;
        int bStatusY = subBH + 8;

        var bCgStatus = Ui.Btn("Read status", 100); bCgStatus.Location = new Point(0, bStatusY); pb.Controls.Add(bCgStatus);
        var cgSpin = Spin(112, bStatusY + 8); pb.Controls.Add(cgSpin);

        var rows = new List<GroupRow>();
        int ry = bStatusY + 40;
        foreach (var (id, title, desc) in groupList)
        {
            var row = new GroupRow { Id = id, Title = title, Desc = desc };
            row.Row = new Panel { Location = new Point(0, ry), Width = 1044, Height = 70 };

            row.Dot = new Label
            {
                Text = "●", AutoSize = true, Font = new Font("Microsoft YaHei UI", 10F),
                ForeColor = Ui.Sub, Location = new Point(0, 6)
            };
            row.Row.Controls.Add(row.Dot);

            var t = new Label
            {
                Text = title, AutoSize = true, ForeColor = Ui.Fg,
                Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Bold), Location = new Point(18, 2)
            };
            row.Row.Controls.Add(t);

            var d = new Label
            {
                Text = desc, AutoSize = true, ForeColor = Ui.Sub,
                Font = new Font("Microsoft YaHei UI", 8.5F), Location = new Point(18, 24),
                MaximumSize = new Size(760, 0)
            };
            row.Row.Controls.Add(d);
            // When long text wraps, grow the row height by the actual PreferredHeight so the last line does not crowd/overlap the separator
            int rh = Math.Max(70, 24 + d.PreferredHeight + 10);
            row.Row.Height = rh;

            row.State = new Label
            {
                Text = "Unknown", AutoSize = true, ForeColor = Ui.Sub,
                Font = new Font("Microsoft YaHei UI", 9F), Location = new Point(800, 6)
            };
            row.Row.Controls.Add(row.State);

            row.Apply = Ui.Btn("Enable", 60); row.Apply.Location = new Point(880, 2); row.Row.Controls.Add(row.Apply);
            row.Revert = Ui.Btn("Rollback", 60); row.Revert.Location = new Point(946, 2); row.Row.Controls.Add(row.Revert);

            var sep = new Panel
            {
                Location = new Point(0, rh - 4), Width = 1044, Height = 1,
                BackColor = Color.FromArgb(52, 54, 60)
            };
            row.Row.Controls.Add(sep);

            pb.Controls.Add(row.Row);
            rows.Add(row);
            ry += rh + 4;
        }

        var cgOut = OutBox(new Point(0, ry + 6), 1044, 130, true);
        pb.Controls.Add(cgOut);
        // Text line count + group count decide the real height; grow dynamically to avoid vertical overlap
        pb.Height = ry + 6 + 130 + 14;
        gb.Height = 20 + pb.Height + 12;
        y += (gb.Height - 330);

        // =============== C. SR display enhancement ===============
        var gc = MakeGroup("C. SR display enhancement (libApVizGodot + ap_visualization)", ref y); Add(gc);
        var pc = new Panel { Location = new Point(8, 20), Width = 1060, Height = 360 };
        gc.Controls.Add(pc);

        var subC = Ui.Sub1("How it works: libApVizGodot gets 18 dd patches + 10 hooks + an injected lane_smooth code page (stable grey lane fill, "
                         + "lane markings fading in/out smoothly), and ap_visualization.zip gets shader changes and three color schemes (Type 4 cross-line fix). "
                         + "Built in place on the car (only the 8 KB ELF header + zip entries come back, a few dozen KB); apviz keeps running throughout, "
                         + "stopping only for the few seconds of the final mount swap. Intersection bird's-eye: the stock build also patches 3 code blocks (the 0x141b10 decision block + two trampolines); "
                          + "fsd-cn builds skip the intersection bird's-eye automatically and safely (junc_supported=false), while the rest of the SR enhancement still applies.");
        subC.Location = new Point(0, 0); subC.MaximumSize = new Size(1040, 0); pc.Controls.Add(subC);
        int cTop = subC.PreferredHeight + 8;

        var sLib = Chip("lib mounted", 0, cTop); pc.Controls.Add(sLib);
        var sZip = Chip("zip mounted", 110, cTop); pc.Controls.Add(sZip);
        var sSvc = Chip("apviz running", 220, cTop); pc.Controls.Add(sSvc);
        var sXpin = Chip("xpin off", 340, cTop); pc.Controls.Add(sXpin);
        var sJunc = Chip("Intersection bird's-eye", 460, cTop); pc.Controls.Add(sJunc);

        int cRowY = cTop + 30;
        var sideLabel = Ui.Text("Bird's-eye threshold"); sideLabel.Location = new Point(0, cRowY); pc.Controls.Add(sideLabel);
        var sideBox = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Width = 130,
            Location = new Point(110, cRowY - 3), BackColor = Color.FromArgb(58, 60, 66), ForeColor = Color.White,
            FlatStyle = FlatStyle.Flat };
        sideBox.Items.AddRange(new object[] { "Off", "≥ 2 lanes", "≥ 3 lanes" });
        sideBox.SelectedIndex = 1;
        pc.Controls.Add(sideBox);
        var sideHint = Ui.Sub1("When the left+right lane count reaches this value and the stop line is 0-25 m away, switch automatically to the SR bird's-eye view (pose 0x13)");
        sideHint.Location = new Point(260, cRowY); sideHint.MaximumSize = new Size(780, 0); pc.Controls.Add(sideHint);
        const string sideHintDefault = "When the left+right lane count reaches this value and the stop line is 0-25 m away, switch automatically to the SR bird's-eye view (pose 0x13)";

        // Reserve two lines of hint height so a wrapped sideHint does not cover the buttons
        int cBtnY = cRowY + 42;
        var bSrRefresh = Ui.Btn("Read status", 100); bSrRefresh.Location = new Point(0, cBtnY); pc.Controls.Add(bSrRefresh);
        var bSrApply = Ui.Primary("Enable SR enhancement", 150); bSrApply.Location = new Point(108, cBtnY); pc.Controls.Add(bSrApply);
        var bSrRevert = Ui.Btn("Rollback to stock", 110); bSrRevert.Location = new Point(266, cBtnY); pc.Controls.Add(bSrRevert);
        var cSpin = Spin(386, cBtnY + 8); pc.Controls.Add(cSpin);

        var srOut = OutBox(new Point(0, cBtnY + 42), 1044, 120, true); pc.Controls.Add(srOut);
        pc.Height = cBtnY + 42 + 120 + 12;
        gc.Height = 20 + pc.Height + 12;
        y += (gc.Height - 330);

        // =============== D. EAP without module (sdv switch method) ===============
        var gd = MakeGroup("D. EAP without module (sdv switch method)", ref y); Add(gd);
        var pd = new Panel { Location = new Point(8, 20), Width = 1060, Height = 240 };
        gd.Controls.Add(pd);

        var subD = Ui.Sub1("How it works: on non-AMD 300.12, first enable the summon \"no auto-restart on config change\" patch and confirm the mount; "
                         + "a resident keepalive re-checks and rewrites every 5 seconds (gateway reports fall back to Basic), and autostart-on-boot hangs off the end of /home/tesla/fixip.sh. "
                         + "FSD-only switches are deliberately untouched (measured to cause DAS_autopilotState=Unavailable).");
        subD.Location = new Point(0, 0); subD.MaximumSize = new Size(1040, 0); pd.Controls.Add(subD);

        var dKa = Chip("keepalive running", 0, 40); pd.Controls.Add(dKa);
        var dVapi = Chip("VAPI Enhanced", 150, 40); pd.Controls.Add(dVapi);
        var dHook = Chip("Autostart on boot", 290, 40); pd.Controls.Add(dHook);
        var dSummon = Chip("Summon ready", 390, 40); pd.Controls.Add(dSummon);
        var dAutopark = Chip("Autopark", 500, 40); pd.Controls.Add(dAutopark);
        var dGaveup = Chip("VAPI reverted - writes stopped", 610, 40); pd.Controls.Add(dGaveup); dGaveup.Visible = false;

        var bEapRefresh = Ui.Btn("Read status", 100); bEapRefresh.Location = new Point(0, 78); pd.Controls.Add(bEapRefresh);
        var bEapApply = Ui.Primary("Enable EAP", 110); bEapApply.Location = new Point(108, 78); pd.Controls.Add(bEapApply);
        var bEapRevert = Ui.Btn("Disable + restore", 110); bEapRevert.Location = new Point(226, 78); pd.Controls.Add(bEapRevert);
        var eSpin = Spin(346, 86); pd.Controls.Add(eSpin);
        var eapOut = OutBox(new Point(0, 120), 1044, 100, true); pd.Controls.Add(eapOut);

        // =============== E. One-click restore after car reboot ===============
        var ge = MakeGroup("E. One-click restore after car reboot", ref y); Add(ge);
        var pe = new Panel { Location = new Point(8, 20), Width = 1060, Height = 210 };
        ge.Controls.Add(pe);

        var subE = Ui.Sub1("A car reboot loses all bind-mounts / xpin / flag files, but /home survives: every enable on this page is recorded in "
                         + "/home/tesla/.trs_state.json, and after a reboot this replays the list as recorded (Sentry playback / unlock-all / library patch groups / SR / EAP).");
        subE.Location = new Point(0, 0); subE.MaximumSize = new Size(1040, 0); pe.Controls.Add(subE);

        var bRestoreStat = Ui.Btn("View record", 100); bRestoreStat.Location = new Point(0, 48); pe.Controls.Add(bRestoreStat);
        var bRestore = Ui.Primary("Restore installed patches", 170); bRestore.Location = new Point(108, 48); pe.Controls.Add(bRestore);
        var rSpin = Spin(290, 56); pe.Controls.Add(rSpin);
        var restoreOut = OutBox(new Point(0, 88), 1044, 110, true); pe.Controls.Add(restoreOut);

        // =============== Footer note ===============
        y += 8;
        var note = Ui.Sub1("Note: xpin, bind-mounts, flag files / patch copies stop working after a car reboot and must be re-run; "
                         + "a firmware update overwrites QtCarServer / libQtCarGUI / libApVizGodot, patch offsets may move, "
                         + "and status will show \"Unknown\". The Sentry live view (Live Camera) has a separate app-side region check that this page does not cover.");
        note.Location = new Point(20, y); Add(note);
        note.MaximumSize = new Size(1040, 0);

        // =============== Behavior ===============
        void SetBusy(Button[] bs, Label sp, bool b)
        {
            foreach (var x in bs) x.Enabled = !b;
            sp.Text = b ? "Working..." : "";
        }

        static void Show(TextBox tb, string s) => tb.Text = s.Replace("\r\n", "\n").Replace("\n", "\r\n");

        var bsA = new[] { bStatus, bApply, bRevert, bLocate, bLive, bLiveRevert, bWf, bWfRevert, bNf, bNfRevert };
        var bsB = new[] { bCgStatus };
        var bsC = new[] { bSrRefresh, bSrApply, bSrRevert };
        var bsD = new[] { bEapRefresh, bEapApply, bEapRevert };
        var bsE = new[] { bRestoreStat, bRestore };

        // ── D. EAP
        async Task<string> RunEap(string arg, string busyText, bool updateOutput = true, int timeoutMs = 120000)
        {
            SetBusy(bsD, eSpin, true);
            if (updateOutput) Show(eapOut, busyText);
            var (rc, o) = await Task.Run(() => Backend.RunPython("eap_mod.py", arg, timeoutMs));
            string text = rc != 0 && o.Length > 0 && !o.Contains("{") ? o : Friendly(o);
            if (updateOutput) Show(eapOut, text);
            if (arg == "--status")
            {
                var fl = Flags(o);
                if (fl != null)
                {
                    ChipSet(dKa, "keepalive running", fl.GetValueOrDefault("eap_running"));
                    ChipSet(dVapi, "VAPI Enhanced", fl.GetValueOrDefault("eap_enhanced"));
                    ChipSet(dHook, "Autostart on boot", fl.GetValueOrDefault("eap_hook"));
                    ChipSet(dSummon, "Summon ready", fl.GetValueOrDefault("eap_summon"));
                    ChipSet(dAutopark, "Autopark", fl.GetValueOrDefault("eap_autopark"));
                    bool gaveup = fl.GetValueOrDefault("eap_vapi_gaveup");
                    dGaveup.Visible = gaveup;
                    if (gaveup)
                    {
                        dGaveup.Text = "⚠ VAPI reverted - writes stopped (to prevent a reboot loop)";
                        dGaveup.ForeColor = Color.FromArgb(230, 160, 60);
                        dGaveup.BackColor = Color.FromArgb(60, 46, 30);
                    }
                }
            }
            SetBusy(bsD, eSpin, false);
            return text;
        }

        bEapRefresh.Click += async (s, e) => await RunEap("--status", "Reading EAP status...");
        bEapApply.Click += async (s, e) =>
        {
            string res = await RunEap("--apply", "Enabling EAP (writing sdv + starting keepalive + hooking autostart)...", true, 300000);
            await RunEap("--status", "Refreshing status...", false);
            Show(eapOut, res);
        };
        bEapRevert.Click += async (s, e) =>
        {
            if (MessageBox.Show("Disable the EAP keepalive and restore the original switch values?", "Confirm rollback",
                    MessageBoxButtons.OKCancel, MessageBoxIcon.Warning) != DialogResult.OK) return;
            string res = await RunEap("--revert", "Disabling and restoring...", true, 300000);
            await RunEap("--status", "Refreshing status...", false);
            Show(eapOut, res);
        };

        // -- E. One-click restore
        async Task RunRestore(string arg, string busyText, int timeoutMs = 120000)
        {
            SetBusy(bsE, rSpin, true);
            Show(restoreOut, busyText);
            var (rc, o) = await Task.Run(() => Backend.RunPython("restore.py", arg, timeoutMs));
            _ = rc;
            Show(restoreOut, arg == "--status" ? RestoreText(o) : Friendly(o));
            SetBusy(bsE, rSpin, false);
        }

        // ── A
        async Task<string> RunA(string arg, string busyText, bool updateOutput = true, int timeoutMs = 120000)
        {
            SetBusy(bsA, spin, true);
            if (updateOutput) Show(output, busyText);
            var (rc, o) = await Task.Run(() => Backend.RunPython("mcu_mod.py", arg, timeoutMs));
            string text = rc != 0 && o.Length > 0 && !o.Contains("{") ? o : Friendly(o);
            if (updateOutput) Show(output, text);
            if (arg == "--status")
            {
                var flags = Flags(o);
                if (flags != null)
                {
                    ChipSet(chipXpin, "xpin off", flags.GetValueOrDefault("xpin_off"));
                    ChipSet(chipBin, "Patch file present", flags.GetValueOrDefault("patched_bin"));
                    ChipSet(chipMount, "bind-mounted", flags.GetValueOrDefault("bind_mounted"));
                    ChipSet(chipFlag, "Flag file", flags.GetValueOrDefault("flag_file"));
                    ChipSet(chipGui, "GUI guard", flags.GetValueOrDefault("gui_guarded"));
                    ChipSet(chipLive, "Live Sentry", flags.GetValueOrDefault("live_ready"));
                    ChipSet(chipNf, "No headlight flash", flags.GetValueOrDefault("noflash_ready"));
                    ChipSet(chipWf, "Unlock all capabilities", flags.GetValueOrDefault("webcam_full_ready"));

                    // When Live Sentry is not ready, mark exactly which half is unmet (run not de-gated/mounted / camera switch not on)
                    bool gated = flags.GetValueOrDefault("live_gated_off");
                    bool cam = flags.GetValueOrDefault("live_cam_dv");
                    bool ready = flags.GetValueOrDefault("live_ready");
                    if (ready)
                    {
                        liveInfo.Text = "";
                    }
                    else
                    {
                        liveInfo.Text = $"run mounted: {(gated ? "yes" : "no")}  camera switch: {(cam ? "yes" : "no")}";
                        liveInfo.ForeColor = Color.FromArgb(230, 160, 60);
                        if (updateOutput)
                        {
                            Show(output, output.Text + "\r\n\r\nLive Sentry not ready: " + (gated
                                ? "hermes-livestream run is mounted, but GUI_mobileCameraAccessEnabled did not read back true; retry \"Live Sentry\"."
                                : "hermes-livestream run is not de-gated/mounted yet; click \"Live Sentry\" or \"Enable\" (status refreshes automatically on success)."));
                        }
                    }
                }
            }
            SetBusy(bsA, spin, false);
            return text;
        }

        bStatus.Click += async (s, e) => await RunA("--status", "Reading car status...");
        bApply.Click += async (s, e) =>
        {
            string res = await RunA("--apply", "Patching and restarting QtCarServer / qtcar, about 40 seconds...", true, 300000);
            await RunA("--status", "Refreshing status...", false);
            Show(output, res);
        };
        bRevert.Click += async (s, e) =>
        {
            if (MessageBox.Show("Roll back Sentry playback? This restores the GUI patch, unmounts the bind-mount, deletes the patch and flag files, restores xpin, and re-enables the stock version.",
                    "Confirm rollback", MessageBoxButtons.OKCancel, MessageBoxIcon.Warning) != DialogResult.OK) return;
            string res = await RunA("--revert", "Rolling back...", true, 300000);
            await RunA("--status", "Refreshing status...", false);
            Show(output, res);
        };
        bLive.Click += async (s, e) =>
        {
            string res = await RunA("--live", "Enabling the live view (de-gating hermes-livestream)...", true, 300000);
            await RunA("--status", "Refreshing status...", false);
            Show(output, res);
        };
        bLiveRevert.Click += async (s, e) =>
        {
            string res = await RunA("--live-revert", "Rolling back the live view...", true, 300000);
            await RunA("--status", "Refreshing status...", false);
            Show(output, res);
        };
        bWf.Click += async (s, e) =>
        {
            string res = await RunA("--webcam-full", "Unlocking the capability functions in all three libraries by symbol name and restarting, about 30-60 seconds...", true, 300000);
            await RunA("--status", "Refreshing status...", false);
            Show(output, res);
        };
        bWfRevert.Click += async (s, e) =>
        {
            if (MessageBox.Show("Roll back \"Unlock all capabilities\"? This unmounts all three libraries, deletes the copies, restores xpin, and restarts the stock version.",
                    "Confirm rollback", MessageBoxButtons.OKCancel, MessageBoxIcon.Warning) != DialogResult.OK) return;
            string res = await RunA("--webcam-full-revert", "Rolling back unlock-all...", true, 300000);
            await RunA("--status", "Refreshing status...", false);
            Show(output, res);
        };
        bNf.Click += async (s, e) =>
        {
            string res = await RunA("--noflash", "Short-circuiting the headlightTimerTick entry and restarting QtCarServer...", true, 300000);
            await RunA("--status", "Refreshing status...", false);
            Show(output, res);
        };
        bNfRevert.Click += async (s, e) =>
        {
            if (MessageBox.Show("Roll back \"No headlight flash\"? This restores the headlightTimerTick entry to the stock bytes (the copy is kept while section A / unlock-all still uses it).",
                    "Confirm rollback", MessageBoxButtons.OKCancel, MessageBoxIcon.Warning) != DialogResult.OK) return;
            string res = await RunA("--noflash-revert", "Rolling back no-headlight-flash...", true, 300000);
            await RunA("--status", "Refreshing status...", false);
            Show(output, res);
        };
        bLocate.Click += async (s, e) =>
        {
            SetBusy(bsA, spin, true);
            locateBox.Visible = true;
            Show(locateBox, "Pulling QtCarServer from the car and locating offsets...");
            var (rc, o) = await Task.Run(() => Backend.RunPython("mcu_mod.py", "--locate", 300000));
            _ = rc;
            Show(locateBox, LocateText(o));
            SetBusy(bsA, spin, false);
        };

        // -- B (group list loads from car_patch.py --list first; status/results are filled back from JSON)
        void ApplyRowState(string id, string state)
        {
            foreach (var r in rows)
            {
                if (r.Id != id) continue;
                r.State.Text = StateText(state);
                r.State.ForeColor = StateColor(state);
                r.Dot.ForeColor = StateColor(state);
                r.Apply.Enabled = state != "on";
                r.Revert.Enabled = state != "off";
            }
        }

        async Task RefreshCg(bool updateOutput = true)
        {
            SetBusy(bsB, cgSpin, true);
            if (updateOutput) Show(cgOut, "Reading patch status for each group...");
            var (rc, o) = await Task.Run(() => Backend.RunPython("car_patch.py", "--status"));
            _ = rc;
            if (updateOutput) Show(cgOut, Friendly(o));
            var groups = GroupStates(o);
            if (groups != null)
                foreach (var kv in groups) ApplyRowState(kv.Key, kv.Value);
            SetBusy(bsB, cgSpin, false);
        }

        bCgStatus.Click += async (s, e) => await RefreshCg(true);

        foreach (var r in rows)
        {
            var row = r;
            row.Apply.Click += async (s, e) =>
            {
                SetBusy(bsB, cgSpin, true);
                Show(cgOut, "Enabling " + row.Title + " (patch + bind-mount + restart service)...");
                var (rc, o) = await Task.Run(() => Backend.RunPython("car_patch.py", "--apply --id " + row.Id, 300000));
                string res = rc != 0 && o.Length > 0 && !o.Contains("{") ? o : Friendly(o);
                Show(cgOut, res);
                await RefreshCg(false);
                Show(cgOut, res);
            };
            row.Revert.Click += async (s, e) =>
            {
                if (MessageBox.Show("Roll back \"" + row.Title + "\"? This restores this group's patch bytes and, if no other group is using it, unmounts and deletes the copy.",
                        "Confirm rollback", MessageBoxButtons.OKCancel, MessageBoxIcon.Warning) != DialogResult.OK) return;
                SetBusy(bsB, cgSpin, true);
                Show(cgOut, "Rolling back " + row.Title + "...");
                var (rc, o) = await Task.Run(() => Backend.RunPython("car_patch.py", "--revert --id " + row.Id, 300000));
                string res = rc != 0 && o.Length > 0 && !o.Contains("{") ? o : Friendly(o);
                Show(cgOut, res);
                await RefreshCg(false);
                Show(cgOut, res);
            };
        }

        // ── C
        async Task RefreshSr(bool updateOutput = true)
        {
            SetBusy(bsC, cSpin, true);
            if (updateOutput) Show(srOut, "Reading SR enhancement status...");
            var (rc, o) = await Task.Run(() => Backend.RunPython("sr_enhance.py", "--status"));
            _ = rc;
            if (updateOutput) Show(srOut, Friendly(o));
            var flags = Flags(o);
            if (flags != null)
            {
                ChipSet(sLib, "lib mounted", flags.GetValueOrDefault("md_lib"));
                ChipSet(sZip, "zip mounted", flags.GetValueOrDefault("md_zip"));
                ChipSet(sSvc, "apviz running", flags.GetValueOrDefault("svc"));
                ChipSet(sXpin, "xpin off", flags.GetValueOrDefault("xpin_off"));
                // Missing key defaults to true, matching macOS's `?? true`
                bool juncSupported = !flags.TryGetValue("junc_supported", out var js) || js;
                sideBox.Enabled = juncSupported;
                if (juncSupported)
                {
                    ChipSet(sJunc, "Intersection bird's-eye", flags.GetValueOrDefault("junc"));
                    sideHint.Text = sideHintDefault;
                }
                else
                {
                    sJunc.Text = "○ Intersection bird's-eye (skipped in this build)";
                    sJunc.ForeColor = Ui.Sub;
                    sJunc.BackColor = Color.FromArgb(44, 45, 49);
                    sideHint.Text = "This build does not support the intersection bird's-eye: enabling the SR enhancement skips that part automatically and safely, the rest of the SR enhancement is unaffected, and the threshold selection has no effect";
                }
            }
            SetBusy(bsC, cSpin, false);
        }

        bSrRefresh.Click += async (s, e) => await RefreshSr(true);
        bSrApply.Click += async (s, e) =>
        {
            SetBusy(bsC, cSpin, true);
            Show(srOut, "Building in place on the car (reading the ELF header + zip entries, a few dozen KB back)... usually 20-40 seconds");
            int side = sideBox.SelectedIndex;   // 0 off / 1 → 2 / 2 → 3
            side = side == 0 ? 0 : side + 1;
            var (rc, o) = await Task.Run(() => Backend.RunPython("sr_enhance.py", "--apply --side " + side, 300000));
            string res = rc != 0 && o.Length > 0 && !o.Contains("{") ? o : Friendly(o);
            Show(srOut, res);
            await RefreshSr(false);
            Show(srOut, res);
        };
        bSrRevert.Click += async (s, e) =>
        {
            if (MessageBox.Show("Roll back the SR enhancement? This unmounts, deletes the copies, and restarts apviz, returning the car to the stock SR display.",
                    "Confirm rollback", MessageBoxButtons.OKCancel, MessageBoxIcon.Warning) != DialogResult.OK) return;
            SetBusy(bsC, cSpin, true);
            Show(srOut, "Rolling back the SR enhancement...");
            var (rc, o) = await Task.Run(() => Backend.RunPython("sr_enhance.py", "--revert", 300000));
            string res = rc != 0 && o.Length > 0 && !o.Contains("{") ? o : Friendly(o);
            Show(srOut, res);
            await RefreshSr(false);
            Show(srOut, res);
        };

        bRestoreStat.Click += async (s, e) => await RunRestore("--status", "Reading the installed record...");
        bRestore.Click += async (s, e) =>
        {
            await RunRestore("--restore", "Replaying the installed patches from the record (bind-mount / library patches / SR / EAP)...", 300000);
            await RunA("--status", "Refreshing status...");
            await RefreshCg(true);
            await RefreshSr(true);
            await RunEap("--status", "Refreshing status...");
        };

        return root;
    }

    private static List<(string id, string title, string desc)> LoadGroups()
    {
        try
        {
            var (rc, o) = Backend.RunPython("car_patch.py", "--list", 10000);
            if (rc == 0 && !string.IsNullOrWhiteSpace(o))
            {
                int i = o.IndexOf('{');
                if (i >= 0)
                {
                    using var doc = JsonDocument.Parse(o.Substring(i));
                    if (doc.RootElement.TryGetProperty("groups", out var gs)
                        && gs.ValueKind == JsonValueKind.Array)
                    {
                        var list = new List<(string, string, string)>();
                        foreach (var g in gs.EnumerateArray())
                        {
                            string id = g.TryGetProperty("id", out var v1) ? v1.GetString() ?? "" : "";
                            string title = g.TryGetProperty("title", out var v2) ? v2.GetString() ?? "" : "";
                            string desc = g.TryGetProperty("desc", out var v3) ? v3.GetString() ?? "" : "";
                            if (id != "") list.Add((id, title, desc));
                        }
                        if (list.Count > 0) return list;
                    }
                }
            }
        }
        catch { }
        return new List<(string, string, string)>(GroupSeed());
    }

    /// Group list fallback (matches car_patch.py --list)
    private static IEnumerable<(string id, string title, string desc)> GroupSeed()
    {
        yield return ("vent", "Passenger vent shutoff / vehicle welcome animation",
            "Makes VehicleUtils::supportsVentShutoff() always return true, so the passenger vent can be shut off in the China region too; supportsVehicleIntro() works only on the stock build (fsd-cn no longer has that symbol, skipped safely, vent shutoff unaffected).");
        yield return ("theater", "Theater / video in all gears / theater fullscreen / custom horn",
            "Unlocks theater tappability and video playback in all gears, plus the in-gear theater fullscreen button (symbol-located, works on both builds); Boombox has 9 sites adapted for both builds (on fsd-cn they correspond to sites inside ExternalSpeakerSettings / ExternalSoundDropdown, with jump distances corrected for that build's layout).");
        yield return ("drivemodes", "Acceleration modes / traction control / TLSSC / auto shift / AP speed limit / USS ten zones",
            "Traction slider / TLSSC (GUI+VAPI) / auto shift (GUI+VAPI + FEATURE_autoshiftDREnabled, rollback restores the original value) / AP speed limit / USS ten zones (symbol/dual-build table adaptation); auto shift, like EAP/A, requires the summon config-restart protection to be mounted; acceleration modes have 4 sites adapted for both builds, and TLSSC country approval on fsd-cn is an explicit country comparison (no 1-byte bitmap), so isStopsApprovedCountryCode is made always true to cover CN; the USS ten-zone RUBBERBAND_status change is already satisfied stock on fsd-cn and is skipped safely.");
        yield return ("drivemodes30012", "AMD 300.12 acceleration / traction / TLSSC / auto shift / AP / USS",
            "Function-entry patches relocated via the 300.12 .dynsym; for the AMD 2026.26.300.12 build only. AP/USS are candidate entries.");
        yield return ("theater30012", "AMD 300.12 theater / video in all gears / in-gear fullscreen / Boombox",
            "On 300.12 the three theater entries are relocated via .dynsym, with an added boomboxAllowed candidate gate; the original 9 internal Boombox sites are not yet adapted site by site.");
        yield return ("summon30012", "AMD 300.12 Smart Summon distance 10000m",
            "The two Travel/Proximity float writes in readDasSmartSummonMessage are pinned to 10000.0f; config-change restart is already covered by the EAP Utils patch.");
        yield return ("otahide", "Disable OTA / hide update popup and icon",
            "canUpdate always returns 0 (blocking the countdown and gostaged); on fsd-cn 4 sites are relocated by .dynsym symbol, and on the stock build the last 3 are in-function sites (ScheduleStatusBarItem::updateAvailableChanged / SoftwareUpdateStatusItem::updateIcon / SoftwareUpdateManager::gearChanged).");
        yield return ("summon", "Smart Summon distance limit 10000m / no auto-restart on config change",
            "readDasSmartSummonMessage pins the Travel/Proximity limits to 10000.0f; the config-change trigger is always true, so config changes no longer restart the QtCar process (dual-build adaptation: fsd-cn is an SSE instruction stream, and the two float writes and the Utils quit call site are located from the stock disassembly).");
        yield return ("fsd", "FSD control / unlock all FSD capabilities",
            "All 12 FSD-related checks in VehicleUtils / DasUtils always return true (12 sites each in GUI + VAPI, 24 total): FSD control, approved region, FSD app, allow FSD control, allow auto-enable FSD, park-start FSD, FSD panel start, park-start preference, FSD destination behavior, DAS park start, DAS full self-driving, DAS full self-driving enable.");
        yield return ("noelon", "Disable backend services / block the remote-execution surface",
            "Replaces the run entry of the backend / logging / livestream services actually present on the car (keeping hermes-livestream for the live view) with a sleep stub, and rewrites the parameter names in odin's three network scripts so the remote-execution chain stops working.");
    }

    private static string StateText(string s) => s switch
    {
        "on" => "Enabled",
        "off" => "Not enabled",
        "staged" => "Patched, not mounted",
        "partial" => "Partial",
        _ => "Unknown"
    };

    private static Color StateColor(string s) => s switch
    {
        "on" => Ui.Accent,
        "staged" => Color.FromArgb(230, 160, 60),
        "partial" => Color.FromArgb(230, 160, 60),
        _ => Ui.Sub
    };

    private static Dictionary<string, bool>? Flags(string raw)
    {
        int i = raw.IndexOf('{');
        if (i < 0) return null;
        try
        {
            using var doc = JsonDocument.Parse(raw.Substring(i));
            if (!doc.RootElement.TryGetProperty("flags", out var f)
                || f.ValueKind != JsonValueKind.Object) return null;
            var d = new Dictionary<string, bool>();
            foreach (var p in f.EnumerateObject())
                d[p.Name] = p.Value.ValueKind == JsonValueKind.True;
            return d;
        }
        catch { return null; }
    }

    /// Extract "groups": { id: { state: "on|off|staged|partial|unknown" } }
    private static Dictionary<string, string>? GroupStates(string raw)
    {
        int i = raw.IndexOf('{');
        if (i < 0) return null;
        try
        {
            using var doc = JsonDocument.Parse(raw.Substring(i));
            if (!doc.RootElement.TryGetProperty("groups", out var g)
                || g.ValueKind != JsonValueKind.Object) return null;
            var outd = new Dictionary<string, string>();
            foreach (var p in g.EnumerateObject())
            {
                string st = "unknown";
                if (p.Value.TryGetProperty("state", out var s)
                    && s.ValueKind == JsonValueKind.String)
                    st = s.GetString() ?? "unknown";
                outd[p.Name] = st;
            }
            return outd;
        }
        catch { return null; }
    }

    private static GroupBox MakeGroup(string title, ref int y)
    {
        var box = new GroupBox
        {
            Text = title, Location = new Point(20, y), Width = 1080, Height = 330,
            ForeColor = Ui.Sub, Font = new Font("Microsoft YaHei UI", 9F)
        };
        y += 338;
        return box;
    }

    private static TextBox OutBox(Point at, int w, int h, bool fill) => new()
    {
        Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Both,
        Location = at, Width = w, Height = h, Visible = fill,
        BackColor = Color.FromArgb(20, 20, 22), ForeColor = Color.Gainsboro,
        Font = new Font("Consolas", 9F), WordWrap = false,
        Text = fill ? "Click \"Read status\" to see the car's current state" : ""
    };

    private static Label Spin(int x, int y) => new()
    {
        Text = "", AutoSize = true, ForeColor = Ui.Accent, Location = new Point(x, y)
    };

    private static Label Chip(string text, int x, int y)
    {
        var l = new Label
        {
            AutoSize = true, Font = new Font("Microsoft YaHei UI", 9F),
            Padding = new Padding(6, 3, 6, 3), Location = new Point(x, y),
            ForeColor = Ui.Sub, BackColor = Color.FromArgb(44, 45, 49)
        };
        l.Text = text;
        return l;
    }

    private static void ChipSet(Label l, string text, bool on)
    {
        l.Text = (on ? "● " : "○ ") + text;
        l.ForeColor = on ? Ui.Accent : Ui.Sub;
        l.BackColor = on ? Color.FromArgb(34, 60, 46) : Color.FromArgb(44, 45, 49);
    }

    // Convert car_patch / sr_enhance / mcu_mod JSON into readable text (aligned with macOS's mcuFriendly)
    private static string Friendly(string raw)
    {
        int i = raw.IndexOf('{');
        if (i < 0) return raw.Length > 400 ? raw.Substring(raw.Length - 400) : raw;
        try
        {
            using var doc = JsonDocument.Parse(raw.Substring(i));
            var r = doc.RootElement;
            var sb = new System.Text.StringBuilder();
            if (r.TryGetProperty("msg", out var m) && m.ValueKind == JsonValueKind.String)
                sb.Append(m.GetString());
            if (r.TryGetProperty("steps", out var steps) && steps.ValueKind == JsonValueKind.Array)
            {
                foreach (var st in steps.EnumerateArray())
                {
                    bool ok = st.TryGetProperty("ok", out var okv) && okv.ValueKind == JsonValueKind.True;
                    string name = st.TryGetProperty("step", out var sn) ? sn.GetString() ?? "" : "";
                    string det = st.TryGetProperty("detail", out var sd) ? sd.GetString() ?? "" : "";
                    sb.Append('\n').Append(ok ? "✅ " : "❌ ").Append(name);
                    if (det != "") sb.Append("  — ").Append(det);
                }
            }
            if (r.TryGetProperty("checks", out var checks) && checks.ValueKind == JsonValueKind.Array)
            {
                foreach (var c in checks.EnumerateArray())
                {
                    bool ok = c.TryGetProperty("ok", out var okv) && okv.ValueKind == JsonValueKind.True;
                    sb.Append('\n').Append(ok ? "✅ " : "❌ ").Append("patch #");
                    sb.Append(c.TryGetProperty("id", out var id) ? id.GetInt32() : 0);
                    sb.Append(" expected ").Append(c.TryGetProperty("expect", out var ex) ? ex.GetString() : "");
                    sb.Append(" got ").Append(c.TryGetProperty("got", out var gt) ? gt.GetString() : "");
                }
            }
            if (r.TryGetProperty("missing", out var miss) && miss.ValueKind == JsonValueKind.Array)
            {
                var items = new List<string>();
                foreach (var x in miss.EnumerateArray()) items.Add(x.GetString() ?? "");
                if (items.Count > 0) sb.Append("\n⚠️ ").Append(string.Join("; ", items));
            }
            if (r.TryGetProperty("groups", out var groups) && groups.ValueKind == JsonValueKind.Object)
            {
                foreach (var gp in groups.EnumerateObject())
                {
                    if (gp.Value.ValueKind != JsonValueKind.Object
                        || !gp.Value.TryGetProperty("skipped", out var sk)
                        || sk.ValueKind != JsonValueKind.Array) continue;
                    var subs = new List<string>();
                    foreach (var x in sk.EnumerateArray())
                    {
                        string sub = x.TryGetProperty("sub", out var sv) ? sv.GetString() ?? "" : "";
                        if (sub != "") subs.Add(sub);
                    }
                    if (subs.Count == 0) continue;
                    var order = new List<string>();
                    var counts = new Dictionary<string, int>();
                    foreach (var s in subs)
                    {
                        if (!counts.ContainsKey(s)) { order.Add(s); counts[s] = 0; }
                        counts[s]++;
                    }
                    var merged = new List<string>();
                    foreach (var s in order) merged.Add(counts[s] > 1 ? s + " ×" + counts[s] : s);
                    if (sb.Length > 0) sb.Append('\n');
                    sb.Append("⚠️ ").Append(gp.Name).Append(" safely skipped ").Append(subs.Count).Append(" item(s)");
                    sb.Append(": ").Append(string.Join("; ", merged));
                }
            }
            var outText = sb.ToString();
            return outText == "" ? "(nothing returned)" : outText;
        }
        catch { return raw.Length > 400 ? raw.Substring(raw.Length - 400) : raw; }
    }

    private static string RestoreText(string raw)
    {
        int i = raw.IndexOf('{');
        if (i < 0) return raw;
        try
        {
            using var doc = JsonDocument.Parse(raw.Substring(i));
            var r = doc.RootElement;
            if (!r.TryGetProperty("state", out var st) || st.ValueKind != JsonValueKind.Object)
                return Friendly(raw);
            var sb = new System.Text.StringBuilder();
            bool mcu = st.TryGetProperty("mcu", out var v1) && v1.ValueKind == JsonValueKind.True;
            bool wf = st.TryGetProperty("webcam_full", out var v2) && v2.ValueKind == JsonValueKind.True;
            bool live = st.TryGetProperty("live", out var v3) && v3.ValueKind == JsonValueKind.True;
            bool eap = st.TryGetProperty("eap", out var v4) && v4.ValueKind == JsonValueKind.True;
            bool nf = st.TryGetProperty("noflash", out var v5) && v5.ValueKind == JsonValueKind.True;
            sb.Append("Sentry playback: ").Append(mcu ? "recorded" : "—");
            sb.Append("   Unlock all capabilities: ").Append(wf ? "recorded" : "—");
            sb.Append("   No headlight flash: ").Append(nf ? "recorded" : "—");
            sb.Append("   Live Sentry: ").Append(live ? "recorded" : "—");
            sb.Append("   EAP: ").Append(eap ? "recorded" : "—").AppendLine();
            if (st.TryGetProperty("groups", out var g) && g.ValueKind == JsonValueKind.Array)
            {
                var gs = new List<string>();
                foreach (var x in g.EnumerateArray()) gs.Add(x.GetString() ?? "");
                sb.Append("Library patch groups: ").AppendLine(gs.Count == 0 ? "(none)" : string.Join(", ", gs));
            }
            int sr = st.TryGetProperty("sr", out var sv) && sv.ValueKind == JsonValueKind.Number ? sv.GetInt32() : 0;
            sb.Append("SR enhancement: ").Append(sr > 0 ? "threshold ≥ " + sr + " lanes" : "not recorded");
            return sb.ToString();
        }
        catch { return Friendly(raw); }
    }

    private static string LocateText(string raw)
    {
        int i = raw.IndexOf('{');
        if (i < 0) return raw;
        try
        {
            using var doc = JsonDocument.Parse(raw.Substring(i));
            var r = doc.RootElement;
            bool ok = r.TryGetProperty("ok", out var okv) && okv.ValueKind == JsonValueKind.True;
            if (!ok)
                return "Locate failed: " + (r.TryGetProperty("msg", out var m) ? m.GetString() : "unknown reason");
            var sb = new System.Text.StringBuilder();
            sb.Append("Source: ").Append(r.TryGetProperty("source", out var src) ? src.GetString() : "?");
            if (r.TryGetProperty("note", out var nt) && nt.ValueKind == JsonValueKind.String
                && !string.IsNullOrEmpty(nt.GetString()))
                sb.Append(" (").Append(nt.GetString()).Append(")");
            if (r.TryGetProperty("patches", out var ps) && ps.ValueKind == JsonValueKind.Array)
            {
                foreach (var p in ps.EnumerateArray())
                {
                    sb.Append("\r\n#").Append(p.TryGetProperty("id", out var id) ? id.GetInt32() : 0);
                    sb.Append(' ').Append(p.TryGetProperty("what", out var w) ? w.GetString() : "");
                    sb.AppendFormat("  offset {0} (0x{0:X})  {1} → {2}",
                        p.TryGetProperty("offset", out var off) ? off.GetInt32() : 0,
                        p.TryGetProperty("old", out var od) ? od.GetString() : "",
                        p.TryGetProperty("new", out var nw) ? nw.GetString() : "");
                }
            }
            return sb.ToString();
        }
        catch { return raw; }
    }
}
