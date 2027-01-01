#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fill fixip.template.sh with this machine's IP/MAC + local keys to generate the car-side fixip.sh.

Keys are no longer shipped with the repo / release artifacts: they are generated locally on first run (see sshkey.py),
and here only the public key and the id_rev private key are rendered into the delivered script.
"""
import os
import sys
from netinfo import pc_ips, pc_mac
import sshkey

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    args = sys.argv[1:]
    sel = []
    if '--nics' in args:
        i = args.index('--nics')
        if i + 1 < len(args):
            sel = args[i + 1].split()
    auto = pc_ips()
    ips = []
    for x in sel + auto:
        if x not in ips:
            ips.append(x)
    mac = pc_mac() or ''
    if not ips:
        sys.exit('[!] no LAN IPv4 found, check the network connection')
    tpl_path = os.path.join(HERE, 'fixip.template.sh')
    tpl = open(tpl_path, encoding='utf-8').read()
    out = (tpl.replace('__PC_IPS__', ' '.join(ips)).replace('__PC_MAC__', mac)
              .replace('__AUTHORIZED_KEY__', sshkey.pubkey('id_tesla'))
              .replace('__ID_REV_PRIV__', sshkey.privkey('id_rev')))
    dst = os.path.join(sshkey.run_dir(), 'fixip.sh')
    open(dst, 'w', encoding='utf-8').write(out)
    os.chmod(dst, 0o755)
    print('[+] generated fixip.sh')
    print('    PC_IPS =', ' '.join(ips))
    print('    PC_MAC =', mac)
    print('    ssh key directory =', sshkey.key_dir())


if __name__ == '__main__':
    main()
