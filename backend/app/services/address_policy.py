"""Which network destinations the fetcher may contact.

Rule: only *globally routable* (public internet) unicast addresses are allowed.
Everything else is refused: loopback, private networks (10/8, 172.16/12,
192.168/16, fc00::/7), link-local (169.254/16 incl. cloud metadata, fe80::/10),
carrier-grade NAT (100.64/10), multicast, unspecified (0.0.0.0, ::),
reserved and documentation ranges, and IPv6 forms that embed an IPv4 address
(IPv4-mapped, 6to4, NAT64), which could smuggle a private IPv4 destination.

Classification uses Python's ``ipaddress`` module (IANA special-purpose
registries), never string prefixes.
"""

import ipaddress
from dataclasses import dataclass, field

type IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# IPv6 ranges that wrap an IPv4 address. Blocked outright: a public website
# has no reason to be reached only through these, and the embedded IPv4
# could be private.
_EMBEDDED_IPV4_NETWORKS = (
    ipaddress.IPv6Network("2002::/16"),  # 6to4
    ipaddress.IPv6Network("64:ff9b::/96"),  # NAT64 well-known prefix
    ipaddress.IPv6Network("64:ff9b:1::/48"),  # NAT64 local-use prefix
)

# Hostnames that always mean "this machine" or "the local/internal network".
_BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost"})
_BLOCKED_HOSTNAME_SUFFIXES = (
    ".localhost",
    ".local",
    ".localdomain",
    ".internal",
    ".intranet",
    ".lan",
    ".home.arpa",
    ".corp",
)


class BlockedDestinationError(Exception):
    """The destination is not a public address. ``str()`` is safe to show users."""


@dataclass(frozen=True)
class AddressPolicy:
    allowed_ports: frozenset[int] = frozenset({80, 443, 8080, 8443})
    # Test-only escape hatch: exact (ip, port) pairs that may be contacted even
    # though they are not public (used to reach local test servers). Never
    # configurable from the environment; empty in the running application.
    test_allowed_endpoints: frozenset[tuple[str, int]] = field(default_factory=frozenset)

    def check_hostname(self, host: str) -> None:
        """Reject hostnames that obviously name the local machine or network."""
        name = host.lower().rstrip(".")
        if name in _BLOCKED_HOSTNAMES or name.endswith(_BLOCKED_HOSTNAME_SUFFIXES):
            raise BlockedDestinationError("Local or internal hostnames are not allowed")
        if _is_ip_literal(name):
            return
        if "." not in name:
            # Single-label names (e.g. "router", "intranet") are resolved via
            # local search domains, i.e. inside your network.
            raise BlockedDestinationError("Hostname must be a fully qualified domain name")

    def check_address(self, address: str, port: int) -> None:
        """Raise if ``address`` (an IP string) on ``port`` may not be contacted."""
        ip = ipaddress.ip_address(address)
        if (ip.compressed, port) in self.test_allowed_endpoints:
            return
        # Address first: "private address" is the more important message.
        if not is_public_address(ip):
            raise BlockedDestinationError(
                "Destination resolves to a private, local, or reserved network address"
            )
        if port not in self.allowed_ports:
            allowed = ", ".join(str(p) for p in sorted(self.allowed_ports))
            raise BlockedDestinationError(f"Port {port} is not allowed (allowed: {allowed})")


def is_public_address(ip: IPAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:  # ::ffff:a.b.c.d -> judge the IPv4 part
            return is_public_address(ip.ipv4_mapped)
        if any(ip in net for net in _EMBEDDED_IPV4_NETWORKS):
            return False
        if ip.scope_id:
            return False
    return ip.is_global and not ip.is_multicast


def _is_ip_literal(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True
