"""Where it runs, and who reaches it: this computer, this network, or a server.

* **A server** (``APP_ENV=prod``): reachable from anywhere, behind TLS, sign-in by
  email. Who reaches it is the deployment's (the TLS proxy in front, ``PUBLIC_URL``);
  nothing here refuses anyone and nothing here switches.
* Otherwise the person at this computer chooses, in the app: **This computer** (the
  default) or **This network**. The choice is server-level, never a tenant's: one word
  in ``DATA_DIR/reach``. Anything but the word ``network`` there (missing, unreadable,
  garbled) is This computer: it fails closed.

The choice only means something where the server itself listens beyond loopback
(``BIND_HOST`` not loopback, as ``scripts/start.sh`` runs it); elsewhere (``make dev``)
how it was started decides and the app offers no switch.

**The gate** (``admits``, asked by ``main`` before any route or file): with the choice
This computer, every request whose peer is not loopback is refused; with This network,
a peer must be loopback or on the local network (private ranges, link-local, or this
computer's own IPv6 /64). The peer is the socket's own address, so no header can widen
it; a proxy on this computer (``make dev``'s web server) arrives as loopback and decides
for itself, and ``auth.is_this_machine`` still reads its forwarding headers for name-only
sign-in. Links and addresses follow the choice (``apply``) unless ``PUBLIC_URL`` is set.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from .config import settings

log = logging.getLogger(__name__)

COMPUTER, NETWORK, SERVER = "computer", "network", "server"
CHOICES = (COMPUTER, NETWORK)
FILE = "reach"
REFUSED = "Not open to other devices"


_lock = threading.Lock()
_choice: str | None = None  # read once from DATA_DIR/reach
_name: str | None = None  # this computer's network name, looked up once


def _path() -> Path:
    return Path(settings.data_dir) / FILE


def _read() -> str:
    try:
        word = _path().read_text(encoding="utf-8").strip()
    except OSError:
        return COMPUTER
    return NETWORK if word == NETWORK else COMPUTER


def choice() -> str:
    global _choice
    if _choice is None:
        _choice = _read()
    return _choice


def _ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(host.strip().strip("[]").split("%")[0])
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


def _loopback_host(host: str) -> bool:
    if host.strip().lower() in ("localhost", "testclient"):
        return True
    ip = _ip(host)
    return ip is not None and ip.is_loopback


def listens_beyond_loopback() -> bool:
    """Whether the server's own socket takes connections from other computers."""
    return not _loopback_host(settings.bind_host or "127.0.0.1")


def switchable() -> bool:
    """Whether the app itself can move between This computer and This network."""
    return settings.app_env != "prod" and listens_beyond_loopback()


def place() -> str:
    if settings.app_env == "prod":
        return SERVER
    if switchable():
        return choice()
    # started some other way (make dev): what its links name says where it is
    host = urlsplit(settings.public_url).hostname or "localhost"
    return COMPUTER if _loopback_host(host) else NETWORK


_LOCAL = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
              "fc00::/7", "fe80::/10")
)  # fmt: skip


_V6_SECONDS = 60.0  # how long the answer below is kept (it is asked on every IPv6 request)
_v6: tuple[float, ipaddress.IPv6Address | None] | None = None


def _own_v6() -> ipaddress.IPv6Address | None:
    """This computer's own global IPv6 address, if it has one (no packet is sent).
    Looked up at most once a minute."""
    global _v6
    now = time.monotonic()
    kept = _v6
    if kept is not None and now - kept[0] < _V6_SECONDS:
        return kept[1]
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as s:
            s.connect(("2001:db8::1", 9))
            ip = ipaddress.ip_address(s.getsockname()[0].split("%")[0])
    except OSError:
        ip = None
    own = ip if isinstance(ip, ipaddress.IPv6Address) and ip.is_global else None
    _v6 = (now, own)
    return own


def on_this_network(host: str) -> bool:
    ip = _ip(host)
    if ip is None:
        return False
    if ip.is_loopback or any(ip in net for net in _LOCAL):
        return True
    own = _own_v6() if isinstance(ip, ipaddress.IPv6Address) else None
    return own is not None and ip in ipaddress.ip_network(f"{own}/64", strict=False)


def admits(peer: str) -> bool:
    """May a connection from ``peer`` (the socket's address) be served at all?"""
    try:
        if not switchable():
            return True
        if choice() == NETWORK:
            return on_this_network(peer)
        return _loopback_host(peer)
    except Exception:  # noqa: BLE001 — never open by accident
        log.exception("reach check failed; refused")
        return False


# --- the addresses other devices use ------------------------------------------------


def _set_by_hand() -> set[str]:
    """What the operator set wins over what the choice would make it, unless it names
    this computer only (``.env.example``'s old default): that one could never be
    opened by another device, so the choice decides."""
    out = set()
    for f in ("public_url", "public_url_address"):
        value = getattr(settings, f)
        host = urlsplit(value).hostname or ""
        if f in settings.model_fields_set and value and not _loopback_host(host):
            out.add(f)
    return out

_EXPLICIT = _set_by_hand()


def lan_ip() -> str:
    """This computer's address on the local network (no packet is sent), or ''."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            ip = s.getsockname()[0]
    except OSError:
        return ""
    return ip if on_this_network(ip) and not _loopback_host(ip) else ""


def lan_name() -> str:
    """This computer's name on the local network (``<name>.local``), or ''."""
    global _name
    if _name is None:
        name = ""
        try:
            if sys.platform == "darwin":
                name = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True,
                                      text=True, timeout=2).stdout.strip()  # fmt: skip
            elif any(Path(p).exists() for p in ("/run/avahi-daemon/socket", "/var/run/avahi-daemon/socket")):
                name = socket.gethostname().split(".")[0]
        except (OSError, subprocess.SubprocessError):
            name = ""
        _name = f"{name.lower()}.local" if name and all(c.isalnum() or c == "-" for c in name) else ""
    return _name


def apply() -> None:
    """Point links at where the server is reached now. Only where the app itself
    switches and only for what ``PUBLIC_URL`` / ``PUBLIC_URL_ADDRESS`` leave unset."""
    if not switchable():
        return
    port = settings.port
    url, address = f"http://localhost:{port}", ""
    if choice() == NETWORK:
        ip, name = lan_ip(), lan_name()
        if name or ip:
            url = f"http://{name or ip}:{port}"
            address = f"http://{ip}:{port}" if name and ip else ""
    if "public_url" not in _EXPLICIT:
        settings.public_url = url
    if "public_url_address" not in _EXPLICIT:
        settings.public_url_address = address


def choose(word: str) -> None:
    """Keep the choice (written whole, then moved into place) and follow it now."""
    global _choice
    if word not in CHOICES:
        raise ValueError("unknown place")
    if not switchable():
        raise PermissionError("this server is not switched from the app")
    with _lock:
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{FILE}.{os.getpid()}")
        tmp.write_text(word + "\n", encoding="utf-8")
        os.replace(tmp, path)
        _choice = word
        apply()


def address() -> str | None:
    """The address other devices open, or None where only this computer can."""
    if place() == COMPUTER:
        return None
    if switchable():
        apply()  # the network may have handed out a new address since
    url = (settings.public_url_address or settings.public_url).rstrip("/")
    host = urlsplit(url).hostname or ""
    return None if _loopback_host(host) else url


def facts(*, may_change: bool) -> dict:
    """What the app says about it: ``{place, open_at, can_change}`` (``open_at``: the
    address other devices open, None where only this computer can)."""
    return {"place": place(), "open_at": address(), "can_change": may_change and switchable()}
