#!/usr/bin/env python3
"""Tesla U disk mode switch.

root mode  : write the 128MiB LVM root image (B_66030 + agent) to the whole disk.
dashcam mode: erase the whole disk to exFAT for Tesla Dashcam.

The LVM root boot requires a raw PV at LBA 0 and an agent at absolute LBA 131072,
so a partition table / dual partition cannot be used with this image.
"""
import argparse, json, os, subprocess, sys
from pathlib import Path
HERE = os.path.dirname(os.path.abspath(__file__))

def run(cmd, timeout=600):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout or '') + (p.stderr or '')

def list_disks():
    rc, out = run(['diskutil', 'list', 'external', 'physical'])
    print(out)

def dashcam(dev, yes):
    if not yes:
        print(json.dumps({'ok': False, 'msg': '--yes required; this will erase the whole disk'}, ensure_ascii=False)); return 1
    if not dev.startswith('/dev/disk'):
        print(json.dumps({'ok': False, 'msg': '/dev/diskN required'}, ensure_ascii=False)); return 1
    rc, out = run(['diskutil', 'eraseDisk', 'ExFAT', 'TESLA_DASH', 'MBR', dev], timeout=900)
    folder = ''
    if rc == 0:
        run(['diskutil', 'mount', dev], timeout=60)
        folder = '/Volumes/TESLA_DASH/TeslaCam'
        Path(folder).mkdir(parents=True, exist_ok=True)
    print(json.dumps({'ok': rc == 0, 'mode': 'dashcam', 'device': dev, 'teslacam': folder, 'output': out[-1500:]}, ensure_ascii=False))
    return 0 if rc == 0 else 1

def root(dev, ips, port, yes):
    cmd = [sys.executable, os.path.join(HERE, 'lvm_usb.py'), '--device', dev, '--port', str(port)]
    if ips:
        cmd += ['--ips', ips]
    if yes:
        cmd += ['--yes']
    rc, out = run(cmd, timeout=900)
    print(out)
    return rc

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--list', action='store_true')
    ap.add_argument('--dashcam', metavar='DEV')
    ap.add_argument('--root', metavar='DEV')
    ap.add_argument('--ips', default='')
    ap.add_argument('--port', type=int, default=2222)
    ap.add_argument('--yes', action='store_true')
    a = ap.parse_args()
    if a.list: list_disks(); return 0
    if a.dashcam: return dashcam(a.dashcam, a.yes)
    if a.root: return root(a.root, a.ips, a.port, a.yes)
    ap.print_help(); return 0
if __name__ == '__main__':
    sys.exit(main())
