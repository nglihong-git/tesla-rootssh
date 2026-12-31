#!/usr/bin/env python3
"""Car config toggle backend (page 2).

- Built-in config catalog catalog.tsv (key\tcategory\tmodule\tChinese description\tdefault\t...)
- Read current car values: run `ldvs` over the reverse SSH tunnel
- Write a value: run `sdv <key> <value>`, then read back with ldvs to verify
- Initial-read backup is written on first read to ~/Library/Application Support/TeslaRootSSH/backups/initial_config.json
- Every change is logged to backups/config_changes.csv

Called by the SwiftUI app as a subprocess, outputs JSON.
"""
import os
import sys
import re
import json
import csv
import subprocess
import argparse
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
CATALOG = os.path.join(ROOT, "catalog.tsv")
if os.name == "nt":
    # Windows: backups go in %APPDATA%; do not create ~/Library in the user directory
    BACKUP = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "TeslaRootSSH", "backups")
    # Subprocess output defaults to ANSI (CP936) encoding, Chinese would become ????; force UTF-8
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8")
        except Exception:
            pass
else:
    BACKUP = os.path.expanduser("~/Library/Application Support/TeslaRootSSH/backups")
import sshkey  # locally generated id_tesla (not in the repo)
SSH_PORT = "2200"


def ensure_backup():
    os.makedirs(BACKUP, exist_ok=True)


def shq(s):
    return "'" + str(s).replace("'", "'\\''") + "'"


def ssh_run(cmd, timeout=25):
    null = "NUL" if os.name == "nt" else "/dev/null"
    ssh = "ssh"
    if os.name == "nt":
        cand = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "OpenSSH", "ssh.exe")
        if os.path.exists(cand):
            ssh = cand
    args = [ssh, "-i", sshkey.ensure() and sshkey.path("id_tesla"), "-p", SSH_PORT,
            "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=" + null,
            "-o", "ConnectTimeout=6", "-o", "BatchMode=yes",
            "root@127.0.0.1", cmd]
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except Exception as e:
        return 1, "", str(e)


def tunnel_up():
    rc, o, _ = ssh_run("echo __OK__", timeout=6)
    return rc == 0 and "__OK__" in o


def load_catalog():
    items = []
    if not os.path.exists(CATALOG):
        return items
    with open(CATALOG, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line:
                continue
            p = line.split("\t")
            while len(p) < 7:
                p.append("")
            items.append(dict(key=p[0].strip(), kind=p[1].strip(), module=p[2].strip(),
                              desc=p[3].strip(), default=p[4].strip()))
    return items


def parse_ldvs(text):
    """ldvs output parsing: supports both formats -- CSV (`Name,Value` header + `key,value` per line)
    and the old key=value. The 2026.26.200.11 fsd-cn build's ldvs output is CSV (6036 lines);
    the old implementation only recognized `=`, dropping most keys and falling back to catalog defaults.
    """
    vals = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        # Newer cars' ldvs first prints a Name,Value header; data lines split key and value
        # at the first comma (the value itself may contain commas, equals signs, or spaces); a key containing whitespace/equals
        # is treated as a noise line and skipped. Older versions may still output only key=value, so keep the compat branch.
        if re.fullmatch(r"Name\s*,\s*Value", line, flags=re.IGNORECASE):
            continue
        if "," in line:
            k, _, v = line.partition(",")
            k, v = k.strip(), v.strip()
            if k and not any(ch.isspace() for ch in k) and "=" not in k:
                vals[k] = v
                continue
        if "=" in line:
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip()
            if k and not any(ch.isspace() for ch in k):
                vals[k] = v
    return vals


def read_live():
    rc, o, e = ssh_run(
        "printf '__TRS_BEGIN__\\n'; /usr/local/bin/ldvs; printf '\\n__TRS_END__\\n'",
        timeout=30)
    if rc != 0 or "__TRS_BEGIN__" not in o:
        return None, (e or "tunnel not connected or ldvs execution failed")
    body = o.split("__TRS_BEGIN__", 1)[1].split("__TRS_END__", 1)[0]
    return parse_ldvs(body), None


def initial_path():
    return os.path.join(BACKUP, "initial_config.json")


def changes_csv():
    return os.path.join(BACKUP, "config_changes.csv")


def load_initial():
    p = initial_path()
    if os.path.exists(p):
        try:
            return json.load(open(p, encoding="utf-8")).get("vals", {})
        except Exception:
            return {}
    return {}


def save_initial(vals):
    ensure_backup()
    p = initial_path()
    if not os.path.exists(p):
        json.dump({"ts": datetime.now().isoformat(), "vals": vals},
                  open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return p


def log_change(key, old, new, ok, note=""):
    ensure_backup()
    p = changes_csv()
    newfile = not os.path.exists(p)
    with open(p, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if newfile:
            w.writerow(["time", "key", "old", "new", "result", "note"])
        w.writerow([datetime.now().isoformat(timespec="seconds"),
                    key, old, new, "ok" if ok else "fail", note])


_BOOL_TRUE = frozenset(("true", "1", "on", "yes", "开"))
_BOOL_FALSE = frozenset(("false", "0", "off", "no", "关"))


def _bool_same(a, b):
    sa = str(a).strip().lower()
    sb = str(b).strip().lower()
    a_bool = sa in _BOOL_TRUE or sa in _BOOL_FALSE
    b_bool = sb in _BOOL_TRUE or sb in _BOOL_FALSE
    if a_bool and b_bool:
        return (sa in _BOOL_TRUE) == (sb in _BOOL_TRUE)
    return str(a).strip() == str(b).strip()


def write_item(key, value):
    """Write one item: sdv write -> read-back verify -> log. Returns a dict."""
    live, err = read_live()
    if live is None:
        return dict(ok=False, msg="cannot write while offline: " + (err or ""))
    old = live.get(key, "")
    cmd = ("printf '__TRS_SDV_BEGIN__\\n'; /usr/local/bin/sdv %s %s; "
           "echo \"__TRS_RC=$?\"; printf '__TRS_SDV_END__\\n'" % (shq(key), shq(value)))
    rc, o, e = ssh_run(cmd, timeout=25)
    m = None
    for tok in o.split():
        if tok.startswith("__TRS_RC="):
            m = tok
    sdv_rc = None
    if m:
        try:
            sdv_rc = int(m.split("=", 1)[1])
        except Exception:
            sdv_rc = None
    # Read-back verification
    live2, _ = read_live()
    now = live2.get(key, "") if live2 else ""
    ok = (sdv_rc == 0) and (now != "" or value == "") and (
        _bool_same(now, value) or str(now).strip() == str(value).strip())
    log_change(key, old, value, ok,
               "sdv_rc=%s readback=%s" % (sdv_rc, now))
    return dict(ok=ok, sdv_rc=sdv_rc, old=old, now=now, raw=o.strip()[:400])


def dump():
    items = load_catalog()
    up = tunnel_up()
    live = None
    err = None
    if up:
        live, err = read_live()
    if live is not None:
        save_initial(live)
    initial = load_initial()
    out = []
    editable = 0
    changed = 0
    live_missing = 0
    for it in items:
        k = it["key"]
        missing = False
        if live is not None and k in live:
            cur = live[k]
            src = "live"
        else:
            cur = it["default"]
            if live is not None:
                # This key is absent from the car's ldvs (e.g. fsd-cn lacks 20 catalog keys):
                # current falls back to the catalog default, but must be clearly marked, not passed off as a measured car value
                missing = True
                src = "default"
                live_missing += 1
            else:
                src = "offline"
        ini = initial.get(k, None)
        is_changed = (ini is not None and not missing and cur != "" and not _bool_same(cur, ini)
                      and str(cur).strip() != str(ini).strip())
        if is_changed:
            changed += 1
        editable += 1
        out.append(dict(key=k, kind=it["kind"], module=it["module"], desc=it["desc"],
                        default=it["default"], current=cur, initial=ini,
                        changed=is_changed, editable=True,
                        live_missing=missing, source=src))
    return dict(tunnel=up, offline=(live is None), error=err,
                total=len(items), editable=editable, changed=changed,
                live_missing=live_missing, items=out)


def export_csv(path):
    d = dump()
    ensure_backup()
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["Editable", "Raw key", "Current value", "Initial value", "Chinese description", "Module", "Category", "Key present on car"])
        for it in d["items"]:
            w.writerow(["Yes" if it["editable"] else "No", it["key"], it["current"],
                        it["initial"] if it["initial"] is not None else "",
                        it["desc"], it["module"], it["kind"],
                        "Includes default (key absent in this build)" if it.get("live_missing")
                        else ("-" if it.get("source") == "offline" else "Yes")])
    return dict(ok=True, path=path, count=len(d["items"]))


def probe():
    """Probe sdv/ldvs usage on a real car (to pin down the syntax)."""
    cmds = {
        "file": "file /usr/local/bin/sdv /usr/local/bin/ldvs 2>&1",
        "sdv_head": "head -c 400 /usr/local/bin/sdv 2>&1",
        "sdv_usage": "/usr/local/bin/sdv 2>&1 | head -40",
        "sdv_strings": "strings /usr/local/bin/sdv 2>/dev/null | grep -iE 'usage|set|value|das|config|vehicle' | head -30",
        "ldvs_head": "/usr/local/bin/ldvs 2>&1 | head -20",
    }
    res = {}
    for name, c in cmds.items():
        rc, o, e = ssh_run(c, timeout=20)
        res[name] = (o or e).strip()[:1500]
    return dict(tunnel=tunnel_up(), result=res)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dump", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--write", nargs=2, metavar=("KEY", "VALUE"))
    ap.add_argument("--restore", metavar="KEY")
    ap.add_argument("--export", metavar="PATH")
    ap.add_argument("--probe", action="store_true")
    a = ap.parse_args()

    if a.probe:
        print(json.dumps(probe(), ensure_ascii=False))
    elif a.dump:
        print(json.dumps(dump(), ensure_ascii=False))
    elif a.status:
        d = dump()
        print(json.dumps({k: d[k] for k in ("tunnel", "offline", "total", "editable", "changed")},
                         ensure_ascii=False))
    elif a.write:
        print(json.dumps(write_item(a.write[0], a.write[1]), ensure_ascii=False))
    elif a.restore:
        ini = load_initial()
        if a.restore not in ini:
            print(json.dumps(dict(ok=False, msg="no initial-read value"), ensure_ascii=False))
        else:
            print(json.dumps(write_item(a.restore, ini[a.restore]), ensure_ascii=False))
    elif a.export:
        print(json.dumps(export_csv(os.path.expanduser(a.export)), ensure_ascii=False))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
