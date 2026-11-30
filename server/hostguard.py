"""SSRF protection for user-supplied database hosts.

A user could point a connection at the server's own network (localhost, private ranges, cloud
metadata at 169.254.169.254). We resolve the hostname ourselves, require every address to be public,
and the caller connects to the *checked IP* (libpq `hostaddr`), so DNS cannot change the answer
between the check and the connection (DNS rebinding). Internal hosts can be allowed explicitly with
DB_ALLOWED_HOSTS (host names, IPs or CIDR ranges).
"""
import ipaddress
import socket


class HostBlocked(ValueError):
    """The host is invalid, unresolvable, or not allowed."""


def _resolve(host: str, port: int) -> list[str]:
    """DNS lookup (a module-level function so tests can replace it)."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in infos))


def _normalize(host: str) -> str:
    return host.strip().strip("[]").rstrip(".").lower()


def _parse_allowlist(entries) -> tuple[set[str], list]:
    names, networks = set(), []
    for raw in entries or ():
        entry = _normalize(raw)
        if not entry:
            continue
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            names.add(entry)
    return names, networks


def resolve_safe(host: str, port: int, allow=()) -> list[str]:
    """Return the vetted IP addresses for `host`, or raise HostBlocked."""
    name = _normalize(host)
    if not name or len(name) > 253 or any(ch in name for ch in " /\\@#?%\t\r\n"):
        raise HostBlocked("That is not a valid host name.")
    if not (1 <= int(port) <= 65535):
        raise HostBlocked("The port must be between 1 and 65535.")
    names, networks = _parse_allowlist(allow)

    try:
        ips = [str(ipaddress.ip_address(name))]                # an IP literal
    except ValueError:
        try:
            ips = _resolve(name, int(port))
        except OSError as e:
            raise HostBlocked(f"Could not resolve the host name ({e.__class__.__name__}).") from e
    if not ips:
        raise HostBlocked("Could not resolve the host name.")

    for ip in ips:
        addr = ipaddress.ip_address(ip)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped                            # ::ffff:10.0.0.1 is still 10.0.0.1
        allowed = name in names or any(addr in net for net in networks)
        if not allowed and not addr.is_global:
            raise HostBlocked(
                f"{name} points to a private or internal address ({ip}), which is not allowed. "
                "Use a publicly reachable database host.")
    return ips
