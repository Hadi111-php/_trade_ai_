"""Network guard for the offline HyperFlow package.

Blocks every outbound TCP connection and DNS lookup whose target is not loopback
or a UNIX socket. Blocked calls raise OfflineViolation (an OSError), so feed
threads fail and report instead of reaching an exchange. Enforced at the socket
layer, so it also covers code in the app that was not written for offline use.

Limitation: UDP sendto() without connect() is not intercepted.
"""
from __future__ import annotations

import ipaddress
import socket

_installed = False
_orig_connect = socket.socket.connect
_orig_connect_ex = socket.socket.connect_ex
_orig_getaddrinfo = socket.getaddrinfo


class OfflineViolation(OSError):
    """Raised when offline mode blocks an outbound network attempt."""


def _is_local_host(host) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host in ("localhost", "", None):
        return True
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return False


def _check_address(address) -> None:
    if isinstance(address, (str, bytes)):  # AF_UNIX path
        return
    host = address[0]
    if not _is_local_host(host):
        raise OfflineViolation(f"OFFLINE_BLOCKED outbound connection to {host!r}")


def _guarded_connect(self, address):
    if self.family != socket.AF_UNIX:
        _check_address(address)
    return _orig_connect(self, address)


def _guarded_connect_ex(self, address):
    if self.family != socket.AF_UNIX:
        try:
            _check_address(address)
        except OfflineViolation:
            return 101  # ENETUNREACH
    return _orig_connect_ex(self, address)


def _guarded_getaddrinfo(host, *args, **kwargs):
    if not _is_local_host(host):
        raise OfflineViolation(f"OFFLINE_BLOCKED DNS lookup for {host!r}")
    return _orig_getaddrinfo(host, *args, **kwargs)


def install() -> None:
    """Install the guard once for this process."""
    global _installed
    if _installed:
        return
    socket.socket.connect = _guarded_connect
    socket.socket.connect_ex = _guarded_connect_ex
    socket.getaddrinfo = _guarded_getaddrinfo
    _installed = True


def is_installed() -> bool:
    return _installed
