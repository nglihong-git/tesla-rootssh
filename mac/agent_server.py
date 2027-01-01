# -*- coding: utf-8 -*-
import os, time, threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import sshkey

ROOT = Path(__file__).resolve().parent
# Run-time mutable files must be written to the app's private directory, never into the App bundle (writing to the bundle breaks the code signature seal,
# After this TCC no longer recognizes "Full Disk Access" authorization → privilege escalation writing to disk is still EPERM). See sshkey.run_dir()
RUNDIR = Path(sshkey.run_dir())
LOG = RUNDIR / 'agent_srv.log'
JOB = RUNDIR / 'job.txt'
RESD = RUNDIR / 'remote'
RESD.mkdir(parents=True, exist_ok=True)
if not JOB.exists():
    JOB.write_text('', encoding='utf-8')

_LOG_LOCK = threading.Lock()

def log(msg):
    with _LOG_LOCK:  # ThreadingHTTPServer: multiple threads write the same file concurrently, must serialize
        with LOG.open('a', encoding='utf-8') as f:
            f.write(f"{datetime.now().strftime('%H:%M:%S')} {msg}\n")

class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def _ip(self):
        try:
            return self.client_address[0]
        except Exception:
            return '?'
    def _send(self, code, body=b'', ctype='text/plain'):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        ip = self._ip()
        path = self.path.split('?', 1)[0]
        log(f'GET {self.path} <- {ip}')
        try:
            if path.startswith('/a.sh'):
                b = (ROOT / 'a.sh').read_bytes()
                self._send(200, b)
                log(f'  -> /a.sh {len(b)}B to {ip}')
            elif path.startswith('/fixip.sh'):
                fp = RUNDIR / 'fixip.sh'
                if not fp.exists():
                    msg = (f'fixip.sh does not exist: {fp}. First click "Make USB drive and start SSH in one click" / "Start SSH channel only" in the UI'
                           f'(this generates fixip.sh with the selected NIC IP), or run make_fixip.py manually')
                    log('  -> 404 /fixip.sh ' + msg)
                    self._send(404, msg.encode('utf-8'))
                else:
                    b = fp.read_bytes()
                    self._send(200, b)
                    log(f'  -> /fixip.sh {len(b)}B to {ip}  (car has fetched the trigger script)')
            elif path.startswith('/ping') or path.startswith('/health'):
                self._send(200, b'ok')
            else:
                self._send(404)
                log(f'  -> 404 {path} (from {ip})')
        except Exception as e:
            log(f'ERR GET {path} {e}')
            try: self._send(500, str(e).encode('utf-8'))
            except Exception: pass
    def do_POST(self):
        ip = self._ip()
        n = int(self.headers.get('Content-Length', '0') or 0)
        data = self.rfile.read(n) if n else b''
        path = self.path.split('?', 1)[0]
        if path.startswith('/poll'):
            j = ''
            try:
                if JOB.exists():
                    j = JOB.read_text(encoding='utf-8').strip()
                    if j:
                        JOB.write_text('', encoding='utf-8')
                        log(f'POLL <- {ip} -> JOB: ' + j)
            except Exception as e:
                log('ERR job ' + str(e))
            self._send(200, j.encode('utf-8'))
        elif path.startswith('/res'):
            f = RESD / f"{datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]}_res.txt"
            f.write_bytes(data)
            log(f'POST /res <- {ip} {len(data)}B saved={f.name}')
            self._send(200, b'ok')
        else:
            self._send(404)
            log(f'POST 404 {path} (from {ip})')
    def log_message(self, fmt, *args):
        pass

if __name__ == '__main__':
    log('READY port=8000 bind=0.0.0.0(waiting for the car to fetch fixip.sh)')
    try:
        ThreadingHTTPServer(('0.0.0.0', 8000), H).serve_forever()
    except Exception as e:
        log(f'FATAL failed to start on port 8000: {e} (may be in use / no permission)')
        raise