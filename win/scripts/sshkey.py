#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local SSH keys: id_tesla for car root login, id_rev / host_rev_key for the reverse tunnel.

The repo no longer carries any private keys: on first use, generate an ed25519 key pair locally with ssh-keygen, stored in the
app-private directory (mac: ~/Library/Application Support/TeslaRootSSH/ssh;
win: %APPDATA%\\TeslaRootSSH\\ssh). Only public keys are written into fixip.sh / ssh_agent.sh for delivery.
"""
import json
import os
import subprocess

NAMES = ("id_tesla", "id_rev", "host_rev_key")


def appdata_dir():
    """App-private directory (mac: ~/Library/Application Support/TeslaRootSSH; win: %APPDATA%\\TeslaRootSSH)."""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "TeslaRootSSH")
    return os.path.expanduser("~/Library/Application Support/TeslaRootSSH")


def key_dir():
    return os.path.join(appdata_dir(), "ssh")


def run_dir():
    """Writable directory at runtime: logs / job.txt / remote / fixip.sh / disk writing diagnostics may all write here.

Cannot be written into the App bundle (Contents/Resources/scripts): any extra files in the bundle will break it
    Code signing seal (codesign reports "a sealed resource is missing or invalid"),
    macOS's TCC subsequently no longer recognizes the "Full Disk Access" authorization, and writing to /dev/rdiskN still results in EPERM after privilege escalation.
    """
    d = os.path.join(appdata_dir(), "run")
    os.makedirs(d, exist_ok=True)
    return d


def _keygen_exe():
    """Windows' bundled OpenSSH is in System32\\OpenSSH; macOS/Linux use ssh-keygen from PATH directly."""
    if os.name == "nt":
        p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                         "System32", "OpenSSH", "ssh-keygen.exe")
        if os.path.exists(p):
            return p
    return "ssh-keygen"


def ensure():
    """Fill in any missing keys (leave existing ones untouched), return the ssh directory."""
    d = key_dir()
    os.makedirs(d, exist_ok=True)
    for name in NAMES:
        priv = os.path.join(d, name)
        if os.path.exists(priv):
            continue
        subprocess.run([_keygen_exe(), "-q", "-t", "ed25519", "-N", "", "-C", name,
                        "-f", priv], check=True, capture_output=True)
    return d


def path(name):
    """Absolute path of a key file (name may include .pub)."""
    return os.path.join(key_dir(), name)


def pubkey(name="id_tesla"):
    """One-line public key (ssh-ed25519 AAAA...)."""
    ensure()
    with open(path(name + ".pub"), encoding="ascii") as f:
        return f.read().strip()


def privkey(name="id_rev"):
    """Full private key text (OpenSSH format)."""
    ensure()
    with open(path(name), encoding="ascii") as f:
        return f.read().strip()


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true",
                    help="Output JSON (for C# / other scripts to substitute placeholders in the fixip / ssh_agent templates)")
    a = ap.parse_args()
    d = ensure()
    if a.json:
        print(json.dumps({"dir": d, "id_tesla": path("id_tesla"),
                          "id_tesla_pub": pubkey("id_tesla"),
                          "id_rev_priv": privkey("id_rev")}))
    else:
        print(d)


if __name__ == "__main__":
    main()
