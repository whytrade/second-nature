"""Run the server on every address of this computer, IPv6 and IPv4 on one socket
(scripts/start.sh). Who is served is decided per request by ``backend/reach.py``:
until the owner picks This network, everyone but this computer is refused.

A plain ``uvicorn --host ::`` listens on IPv6 only (127.0.0.1 and IPv4 phones would
not reach it), so the socket is made here and handed over. Without IPv6, IPv4 only.
PORT (default 8000) picks the port."""

from __future__ import annotations

import errno
import os
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def listener(port: int) -> tuple[socket.socket, str]:
    try:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        host = "::"
    except OSError:
        sock, host = socket.socket(socket.AF_INET, socket.SOCK_STREAM), "0.0.0.0"
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.listen(2048)
    return sock, host


def main() -> int:
    port = int(os.environ.get("PORT") or 8000)
    try:
        sock, host = listener(port)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            print(f"address already in use: port {port}", file=sys.stderr)
            return 1
        raise
    # before the app is imported: it reads where it listens (backend/reach.py)
    os.environ["BIND_HOST"], os.environ["PORT"] = host, str(port)
    import uvicorn  # noqa: PLC0415

    config = uvicorn.Config("backend.main:app", log_level="warning", access_log=False)
    uvicorn.Server(config).run(sockets=[sock])
    return 0


if __name__ == "__main__":
    sys.exit(main())
