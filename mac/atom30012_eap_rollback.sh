#!/bin/sh
# Atom 300.12 EAP experimental path: Mac-side rollback entry (via the reverse SSH tunnel 127.0.0.1:2200).
#
# Rolls back by default:
#   1) stop the keepalive pointed to by /tmp/eap-keepalive.pid; delete the pid file
#   2) restore the original values from /home/thirdparty/eap-patch/original.properties with sdv
#   3) remove the EAP keepalive hook from /home/tesla/fixip.sh
#   4) write the disabled sentinel, clear the .vapi.* backoff state
#   5) unmount libQtCarUtils' Atom guard bind-mount, restore xpin, delete the separate copy
#   6) restart qtcar / qtcar-vehicle; clear the eap mark in /home/tesla/.trs_state.json
#
# Usage:
#   ./atom30012_eap_rollback.sh              # roll back
#   ./atom30012_eap_rollback.sh --status     # read-only view of the current state
#   ./atom30012_eap_rollback.sh --guard-only-revert  # undo a guard-only test
#
# Note: needs the page 1 services running and tunnel 2200 connected; does not depend on the GUI.
set -u
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ -n "${PYTHON:-}" ]; then
  PY="$PYTHON"
elif [ -x "$HERE/.venv/bin/python" ]; then
  PY="$HERE/.venv/bin/python"          # in the source repo, provided by build.sh's dependency environment
else
  PY="/usr/bin/python3"                # the installed RootSSH.app uses the system Python + _vendor
fi
if [ -d "$HERE/_vendor" ]; then
  PYTHONPATH="$HERE/_vendor${PYTHONPATH:+:$PYTHONPATH}"
  export PYTHONPATH
fi

case "${1:-}" in
  ""|--revert|revert)
    exec "$PY" "$HERE/eap_mod.py" --revert
    ;;
  --status|status)
    exec "$PY" "$HERE/eap_mod.py" --status
    ;;
  --guard-only-revert|guard-only-revert)
    exec "$PY" "$HERE/eap_mod.py" --guard-only-revert
    ;;
  -h|--help|help)
    sed -n '1,30p' "$0"
    ;;
  *)
    echo "Usage: $0 [--status|--revert]" >&2
    exit 2
    ;;
esac
