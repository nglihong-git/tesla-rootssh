# -*- coding: utf-8 -*-
"""Get this machine's (PC) LAN IPv4 list and MAC, for generating fixip.sh / the trigger command. Cross-platform (macOS/Linux)."""
import re
import subprocess


def get_interfaces():
    """Return [(ifname, ipv4, mac)], only interfaces that have IPv4."""
    out = subprocess.run(['ifconfig'], capture_output=True, text=True).stdout
    res = []
    cur = mac = ip = None
    for line in out.splitlines():
        m = re.match(r'^([A-Za-z0-9_.\-]+):\s', line)
        if m:
            if cur and ip:
                res.append((cur, ip, mac))
            cur, mac, ip = m.group(1), None, None
            em = re.search(r'ether ([0-9a-f:]{17})', line)
            if em:
                mac = em.group(1)
            continue
        em = re.search(r'ether ([0-9a-f:]{17})', line)
        if em:
            mac = em.group(1)
        im = re.search(r'\binet (\d+\.\d+\.\d+\.\d+) ', line)
        if im:
            ip = im.group(1)
    if cur and ip:
        res.append((cur, ip, mac))
    return res


def _private(ip):
    """RFC1918 private address: 10/8, 172.16-31/12, 192.168/16."""
    p = ip.split('.')
    try:
        a, b = int(p[0]), int(p[1])
    except (ValueError, IndexError):
        return False
    if a == 10:
        return True
    if a == 172 and 16 <= b <= 31:
        return True
    if a == 192 and b == 168:
        return True
    return False


def _usable(ip):
    return not (ip.startswith('127.') or ip.startswith('169.254.') or ip == '0.0.0.0')


def primary_ip():
    """Private IP of the interface holding the default route (most likely on the same subnet as the car)."""
    try:
        out = subprocess.run(['route', '-n', 'get', 'default'],
                             capture_output=True, text=True).stdout
        m = re.search(r'interface:\s*(\S+)', out)
        if m:
            ifc = m.group(1)
            for name, ip, _ in get_interfaces():
                if name == ifc and _usable(ip) and _private(ip):
                    return ip
    except Exception:
        pass
    return None


def pc_ips():
    """PC IPv4 list to try: default-route NIC first, then other private addresses (excluding public/loopback/link-local)."""
    allp = [ip for _, ip, _ in get_interfaces() if _usable(ip) and _private(ip)]
    prim = primary_ip()
    out = []
    if prim:
        out.append(prim)
    for ip in allp:
        if ip not in out:
            out.append(ip)
    return out


def pc_mac():
    """MAC of the default-route interface (the NIC visible in the car's ARP table); falls back to the first private-IP NIC."""
    prim = primary_ip()
    for name, ip, mac in get_interfaces():
        if ip == prim and mac:
            return mac.lower()
    for _, ip, mac in get_interfaces():
        if _usable(ip) and _private(ip) and mac:
            return mac.lower()
    return None


def list_nics():
    """For the UI NIC dropdown: return [{name, ip, mac, private}], listing only NICs with IPv4."""
    out = []
    for name, ip, mac in get_interfaces():
        if not _usable(ip):
            continue
        out.append({'name': name, 'ip': ip, 'mac': (mac or '').lower(),
                    'private': _private(ip)})
    return out


if __name__ == '__main__':
    import sys
    import json
    if '--json' in sys.argv:
        print(json.dumps(list_nics(), ensure_ascii=False))
        sys.exit(0)
    print('primary:', primary_ip())
    print('IPs    :', pc_ips())
    print('MAC    :', pc_mac())
    for ifc in get_interfaces():
        print('  ', ifc)
