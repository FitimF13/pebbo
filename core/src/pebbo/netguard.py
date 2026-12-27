"""Runtime outbound connection guard.

Pebbo is local first: the process may only talk to loopback, private network addresses
and hosts the owner explicitly enabled. This guard enforces that at the socket level, so a
dependency with a forgotten telemetry call or a public default server cannot leak data.

The question for a name leaves the computer before any connection does, so a name nobody entered
is refused before a resolver is asked (decision 201). Names and addresses are two checks: a name
that may be looked up opens no address (:func:`allow_names`).
"""

from __future__ import annotations

import ipaddress
import socket
import sys
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import Any

from loguru import logger

_lock = threading.Lock()
_allowed_hosts: set[str] = set()
_allowed_ips: set[str] = set()
# Names of services at home. They may be looked up, and that is all: what they lead to is checked
# like any other address.
_home_names: set[str] = set()
# The one name that the running code looks up for the owner right now, see looking_up().
_looking_up: ContextVar[str] = ContextVar("looking_up", default="")
_installed = False
# What the guard calls after its own check. install() takes whatever is in place at that moment,
# so a stricter guard, such as the one around the tests, stays in force underneath.
_original_connect: Callable[..., Any] = socket.socket.connect
_original_connect_ex: Callable[..., Any] = socket.socket.connect_ex
_original_sendto: Callable[..., Any] = socket.socket.sendto
_original_getaddrinfo: Callable[..., Any] = socket.getaddrinfo
# The same for the other functions that look something up, by owner and name.
_originals: dict[tuple[Any, str], Callable[..., Any]] = {}

# On Windows, asyncio's default event loop connects and sends datagrams through the IOCP
# proactor (ConnectEx, WSASendTo), which bypasses the socket methods above. Guard it too.
if sys.platform == "win32":
    from asyncio.windows_events import IocpProactor

    _original_proactor_connect: Callable[..., Any] = IocpProactor.connect
    _original_proactor_sendto: Callable[..., Any] = IocpProactor.sendto


class OutboundConnectionBlocked(ConnectionRefusedError):
    """Raised when code tries to reach a host that is not allowed."""


def is_local_address(address: str) -> bool:
    """Return whether an IP address is not on the public internet.

    This covers loopback, private and link-local ranges, multicast, and the shared address
    space that private networks such as Headscale or Tailscale use (100.64.0.0/10).
    """
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not ip.is_global or ip.is_multicast


# Where a service at home can be: this computer, the private and link-local ranges, and the
# shared address space of private VPNs such as Headscale or Tailscale.
_HOME_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "100.64.0.0/10",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)


def is_home_address(address: str) -> bool:
    """Return whether an IP address can belong to a computer at home.

    Narrower than :func:`is_local_address`, for addresses Pebbo itself sends requests to: an
    exact list of ranges, so multicast, broadcast, unspecified, reserved and documentation
    addresses are not part of it.
    """
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in network for network in _HOME_NETWORKS)


def _text(host: Any) -> str | None:
    """A host as text. The system takes bytes for one as well."""
    if isinstance(host, bytes | bytearray):
        return bytes(host).decode("ascii", "replace")
    return host if isinstance(host, str) else None


def _target_host(address: Any) -> str | None:
    if isinstance(address, tuple) and address:
        return _text(address[0])
    return None  # Unix sockets and other families carry no network host.


def _host_allowed(host: str) -> bool:
    """Match exact host names, or a suffix when the allowed entry starts with a dot."""
    host = host.lower().rstrip(".")
    return any(host == entry or (entry.startswith(".") and host.endswith(entry)) for entry in _allowed_hosts)


def _check(address: Any) -> None:
    host = _target_host(address)
    if host is None:
        return
    if is_local_address(host):
        _check_name(host)  # It can begin like an address and still be a name.
        return
    with _lock:
        allowed = host in _allowed_ips or _host_allowed(host)
    if not allowed:
        logger.warning("Blocked outbound connection to {}", host)
        raise OutboundConnectionBlocked(
            f"Outbound connection to {host} is not allowed by Pebbo's network guard."
        )


def plain_name(name: str) -> str:
    """One spelling for a name, with other letters than ASCII written as the resolver gets them."""
    if not name.isascii():
        with suppress(UnicodeError):  # The system refuses to look such a name up.
            name = name.encode("idna").decode("ascii")
    return name.lower().rstrip(".")


def _name_allowed(name: str) -> bool:
    """Whether a name may be looked up: this computer's own, or one somebody entered."""
    if name.lower() in ("localhost", socket.gethostname().lower()):
        return True
    plain = plain_name(name)
    if not plain:
        return False
    with _lock:
        return plain == _looking_up.get() or plain in _home_names or _host_allowed(name)


def _refuse_look_up(host: str) -> OutboundConnectionBlocked:
    logger.warning("Blocked looking up {}", host)
    return OutboundConnectionBlocked(f"Looking up {host} is not allowed by Pebbo's network guard.")


def _check_name(host: Any) -> None:
    """Refuse a name nobody entered, before anyone is asked for it. An address asks nobody."""
    name = _text(host)
    if not name:
        return  # No host at all, or something the system refuses by itself.
    try:
        ipaddress.ip_address(name)
    except ValueError:
        if not _name_allowed(name):
            raise _refuse_look_up(name) from None


def _check_reverse(host: Any) -> None:
    """Refuse to ask whose address this is. Pebbo never needs it, and it tells who is contacted."""
    name = _text(host)
    if name is None or name.lower() == "localhost":
        return  # An empty name is not left out: it stands for this computer's own addresses.
    try:
        loopback = ipaddress.ip_address(name).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise _refuse_look_up(name)


def _guarded_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
    name = _text(host)  # HTTP clients ask for a name as bytes as well.
    _check_name(name)
    if name and not isinstance(host, str) and "\N{REPLACEMENT CHARACTER}" in name:
        raise _refuse_look_up(name)  # Not a name as it was written, so nobody allowed it.
    results = _original_getaddrinfo(host, *args, **kwargs)
    if name:
        with _lock:
            if _host_allowed(name):
                _allowed_ips.update(str(entry[4][0]) for entry in results)
    return results


def _guarded_connect(self: socket.socket, address: Any) -> Any:
    _check(address)
    return _original_connect(self, address)


def _guarded_connect_ex(self: socket.socket, address: Any) -> Any:
    _check(address)
    return _original_connect_ex(self, address)


def _guarded_sendto(self: socket.socket, data: Any, *args: Any) -> Any:
    _check(args[-1] if args else None)
    return _original_sendto(self, data, *args)


def _guarded_gethostbyname(host: Any) -> Any:
    _check_name(host)
    return _originals[socket, "gethostbyname"](host)


def _guarded_gethostbyname_ex(host: Any) -> Any:
    _check_name(host)
    return _originals[socket, "gethostbyname_ex"](host)


def _guarded_gethostbyaddr(host: Any) -> Any:
    _check_reverse(host)
    return _originals[socket, "gethostbyaddr"](host)


def _guarded_getnameinfo(address: Any, flags: int) -> Any:
    host = _target_host(address)
    _check_name(host)
    if not flags & socket.NI_NUMERICHOST:
        _check_reverse(host)
    return _originals[socket, "getnameinfo"](address, flags)


def _guarded_bind(self: socket.socket, address: Any) -> Any:
    _check_name(_target_host(address))  # The system looks up a name here as well.
    return _originals[socket.socket, "bind"](self, address)


def _guarded_sendmsg(self: socket.socket, buffers: Any, *args: Any) -> Any:
    _check(args[2] if len(args) > 2 else None)
    return _originals[socket.socket, "sendmsg"](self, buffers, *args)


# Installed in addition to the functions that connect. Windows has no sendmsg.
_LOOKUPS: list[tuple[Any, str, Callable[..., Any]]] = [
    (socket, "gethostbyname", _guarded_gethostbyname),
    (socket, "gethostbyname_ex", _guarded_gethostbyname_ex),
    (socket, "gethostbyaddr", _guarded_gethostbyaddr),
    (socket, "getnameinfo", _guarded_getnameinfo),
    (socket.socket, "bind", _guarded_bind),
]
if hasattr(socket.socket, "sendmsg"):
    _LOOKUPS.append((socket.socket, "sendmsg", _guarded_sendmsg))


if sys.platform == "win32":

    def _guarded_proactor_connect(self: Any, conn: socket.socket, address: Any) -> Any:
        _check(address)
        return _original_proactor_connect(self, conn, address)

    def _guarded_proactor_sendto(
        self: Any, conn: socket.socket, buf: Any, flags: int = 0, addr: Any = None
    ) -> Any:
        _check(addr)
        return _original_proactor_sendto(self, conn, buf, flags, addr)


def install(allowed_hosts: Iterable[str] = ()) -> None:
    """Install the guard for the whole process. Further hosts can be allowed later."""
    global _installed, _original_connect, _original_connect_ex, _original_sendto, _original_getaddrinfo
    allow(allowed_hosts)
    with _lock:
        if _installed:
            return
        _original_getaddrinfo = socket.getaddrinfo
        _original_connect = socket.socket.connect
        _original_connect_ex = socket.socket.connect_ex
        _original_sendto = socket.socket.sendto
        socket.getaddrinfo = _guarded_getaddrinfo
        socket.socket.connect = _guarded_connect  # type: ignore[method-assign,assignment]
        socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign,assignment]
        socket.socket.sendto = _guarded_sendto  # type: ignore[method-assign,assignment]
        if sys.platform == "win32":
            global _original_proactor_connect, _original_proactor_sendto
            _original_proactor_connect = IocpProactor.connect
            _original_proactor_sendto = IocpProactor.sendto
            IocpProactor.connect = _guarded_proactor_connect  # type: ignore[method-assign]
            IocpProactor.sendto = _guarded_proactor_sendto  # type: ignore[method-assign]
        for owner, name, guarded in _LOOKUPS:
            _originals[owner, name] = getattr(owner, name)
            setattr(owner, name, guarded)
        _installed = True


def allow(hosts: Iterable[str]) -> None:
    """Allow additional host names, for example while downloading models.

    An entry starting with a dot, such as ``.hf.co``, allows every subdomain.
    """
    with _lock:
        _allowed_hosts.update(host.lower() for host in hosts)


def revoke(hosts: Iterable[str]) -> None:
    """Withdraw previously allowed host names and the addresses they resolved to."""
    with _lock:
        for host in hosts:
            _allowed_hosts.discard(host.lower())
        _allowed_ips.clear()


def allow_names(names: Iterable[str]) -> None:
    """Let the names of services at home be looked up. Exact names only, without subdomains.

    Other than :func:`allow` this opens no address: one that leads outside the home network stays
    blocked.
    """
    with _lock:
        _home_names.update(plain for name in names if (plain := plain_name(name)))


def revoke_names(names: Iterable[str]) -> None:
    """Withdraw what :func:`allow_names` allowed, from now on."""
    with _lock:
        _home_names.difference_update(plain_name(name) for name in names)


@contextmanager
def looking_up(name: str) -> Iterator[None]:
    """Let this one name be looked up inside the block, by nobody else.

    For code that looks up the host of an address the owner entered and checks the result itself.
    Like :func:`allow_names` it opens no address.
    """
    before = _looking_up.set(plain_name(name))
    try:
        yield
    finally:
        _looking_up.reset(before)


def uninstall() -> None:
    """Put back what was there before the guard. Only meant for tests.

    A function that someone else replaced in the meantime is left alone.
    """
    global _installed
    with _lock:
        _allowed_hosts.clear()
        _allowed_ips.clear()
        _home_names.clear()
        if not _installed:
            return
        restore: list[tuple[Any, str, Any, Any]] = [
            (socket, "getaddrinfo", _guarded_getaddrinfo, _original_getaddrinfo),
            (socket.socket, "connect", _guarded_connect, _original_connect),
            (socket.socket, "connect_ex", _guarded_connect_ex, _original_connect_ex),
            (socket.socket, "sendto", _guarded_sendto, _original_sendto),
        ]
        if sys.platform == "win32":
            restore += [
                (IocpProactor, "connect", _guarded_proactor_connect, _original_proactor_connect),
                (IocpProactor, "sendto", _guarded_proactor_sendto, _original_proactor_sendto),
            ]
        restore += [(owner, name, guarded, _originals[owner, name]) for owner, name, guarded in _LOOKUPS]
        for owner, name, guarded, original in restore:
            if getattr(owner, name) is guarded:
                setattr(owner, name, original)
        _installed = False
