#!/bin/sh
# Start all PC-side services: generate fixip.sh + HTTP:8000 + reverse SSH:2222
# Usage: ./run.sh          Start
#       ./run.sh stop     Stop
cd "$(dirname "$0")" || exit 1
PY=.venv/bin/python

stop() {
    [ -f .agent.pid ] && kill "$(cat .agent.pid)" 2>/dev/null && rm -f .agent.pid
    [ -f .rev.pid ]   && kill "$(cat .rev.pid)"   2>/dev/null && rm -f .rev.pid
    # Fallback: kill by script name
    pkill -f "agent_server.py" 2>/dev/null
    pkill -f "rev_ssh_server.py" 2>/dev/null
    echo "[*] Stopped"
}

if [ "$1" = "stop" ]; then stop; exit 0; fi

if [ ! -x "$PY" ]; then
    echo "[!] Virtual environment not found, run this first:"
    echo "    python3 -m venv .venv && .venv/bin/pip install asyncssh"
    exit 1
fi

stop >/dev/null 2>&1

echo "[*] Generating fixip.sh ..."
$PY make_fixip.py || exit 1

echo "[*] Starting agent_server.py (HTTP :8000) ..."
$PY agent_server.py >/dev/null 2>&1 & echo $! > .agent.pid

echo "[*] Starting rev_ssh_server.py (reverse SSH :2222) ..."
$PY rev_ssh_server.py >/dev/null 2>&1 & echo $! > .rev.pid

sleep 1.5
echo "[*] Currently listening:"
if command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:8000 -iTCP:2222 -sTCP:LISTEN 2>/dev/null | awk 'NR==1||/LISTEN/'
fi
echo ""
echo "Next steps:"
echo "  1) Create the disk and write it to the USB drive:  sudo $PY make_usb.py --device /dev/rdiskN --yes"
echo "     (first use diskutil list to find your USB drive, and confirm it is a 512-byte-sector drive)"
echo "  2) Plug the USB drive into the car USB port, wait 3-5 seconds, then unplug it"
echo "  3) Once the tunnel is up, connect with:   ./connect.sh"
echo "  Stop the services:            ./run.sh stop"
