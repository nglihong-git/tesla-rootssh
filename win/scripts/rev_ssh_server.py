import asyncio
import logging
import os
import sys

import asyncssh

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)
import sshkey  # locally generated host_rev_key / id_rev.pub (not in the repo)

LOG = os.path.join(sshkey.run_dir(), "rev_ssh.log")  # not in App bundle (breaks signature seal, see sshkey.run_dir)
sshkey.ensure()
HOST_KEY = sshkey.path("host_rev_key")
AUTH_PUB_FILE = sshkey.path("id_rev.pub")
ALLOWED_PORTS = {2200, 2201}
with open(AUTH_PUB_FILE, "r", encoding="ascii") as _f:
    AUTHORIZED_PUB = asyncssh.import_public_key(_f.read()).public_data

logging.basicConfig(
    filename=LOG,
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    encoding="utf-8",
)

class RevSSHServer(asyncssh.SSHServer):
    def connection_made(self, conn):
        logging.info("connection made from %s", conn.get_extra_info("peername"))

    def connection_lost(self, exc):
        logging.info("connection lost: %r", exc)

    def begin_auth(self, username):
        return True

    def public_key_auth_supported(self):
        return True

    def validate_public_key(self, username, key):
        try:
            key_ok = key.public_data == AUTHORIZED_PUB
            fp = key.get_fingerprint() if hasattr(key, "get_fingerprint") else "?"
        except Exception:
            key_ok = False
            fp = "?"
        ok = username == "rev" and key_ok
        logging.info("auth key user=%s ok=%s fp=%s", username, ok, fp)
        return ok

    def server_requested(self, listen_host, listen_port):
        logging.info("server_requested %s:%s", listen_host, listen_port)
        if listen_host in ("127.0.0.1", "localhost", "::1") and listen_port in ALLOWED_PORTS:
            logging.info("  -> accept remote-forward %s:%s(tunnel will map to this machine -> 2200 available)",
                         listen_host, listen_port)
            return True
        logging.warning("  -> reject remote-forward %s:%s(not 127.0.0.1 or port not in %s)",
                        listen_host, listen_port, ALLOWED_PORTS)
        return False

async def main():
    logging.info("starting reverse SSH server on 0.0.0.0:2222(waiting for the car to connect back)")
    try:
        await asyncssh.create_server(
            RevSSHServer,
            "0.0.0.0",
            2222,
            server_host_keys=[HOST_KEY],
            reuse_address=True,
            encoding=None,
        )
    except Exception as exc:
        logging.exception("bind 0.0.0.0:2222 failed (port in use / no permission?): %s", exc)
        raise
    logging.info("listening 0.0.0.0:2222")
    await asyncio.Future()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        logging.exception("server crashed: %s", exc)
        raise