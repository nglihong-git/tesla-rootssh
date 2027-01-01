using System;
using System.IO;
using System.Text;

namespace TeslaRootSSH;

// Generate the car-side fixip.sh: replace __PC_IPS__ / __PC_MAC__ in
// fixip.template.sh with the selected NIC's IP / MAC. The Windows build used to
// skip this step (macOS does it in make_fixip.py), so agent_server.py could not
// read fixip.sh, the car's GET /fixip.sh 404'd, and the tunnel never came up.
public static class Fixip
{
    public static string TemplatePath => Path.Combine(Backend.ScriptsDir, "fixip.template.sh");
    // output to runtime dir (agent_server.py reads there too, see sshkey.run_dir)
    public static string OutputPath => Path.Combine(Backend.RunDir, "fixip.sh");

    public static bool Ensure(string ips, string mac, out string err)
    {
        err = "";
        try
        {
            if (!File.Exists(TemplatePath)) { err = "Missing template " + TemplatePath; return false; }
            if (string.IsNullOrWhiteSpace(ips)) ips = ServiceMgr.LocalIps();
            if (string.IsNullOrWhiteSpace(ips)) { err = "No usable LAN IP (check the PC network connection)"; return false; }

            var tpl = File.ReadAllText(TemplatePath, Encoding.UTF8);

            // Keys are no longer shipped with the repo / release artifacts: they are
            // generated locally on first run (sshkey.py), and only the public key and
            // the id_rev private key are rendered into the delivered fixip.sh.
            var (krc, ko) = Backend.RunPython("sshkey.py", "--json", 60000);
            if (krc != 0) { err = "Failed to generate SSH keys: " + ko.Trim(); return false; }
            string pub, revPriv;
            try
            {
                using var doc = System.Text.Json.JsonDocument.Parse(ko);
                pub = doc.RootElement.GetProperty("id_tesla_pub").GetString() ?? "";
                revPriv = doc.RootElement.GetProperty("id_rev_priv").GetString() ?? "";
            }
            catch (Exception ex) { err = "Failed to parse sshkey.py output: " + ex.Message; return false; }
            if (pub.Length == 0 || revPriv.Length == 0) { err = "sshkey.py returned an empty key"; return false; }

            var txt = tpl.Replace("__PC_IPS__", ips).Replace("__PC_MAC__", mac ?? "")
                        .Replace("__AUTHORIZED_KEY__", pub).Replace("__ID_REV_PRIV__", revPriv);
            // The car's /bin/sh does not accept CRLF: normalize to LF; write no BOM (a BOM'd #!/bin/sh reports not found)
            txt = txt.Replace("\r\n", "\n").Replace("\r", "\n");
            File.WriteAllText(OutputPath, txt, new UTF8Encoding(false));
            return true;
        }
        catch (Exception ex) { err = ex.Message; return false; }
    }
}
