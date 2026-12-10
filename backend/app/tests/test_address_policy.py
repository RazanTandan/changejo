import ipaddress

import pytest

from app.services.address_policy import AddressPolicy, BlockedDestinationError, is_public_address

POLICY = AddressPolicy()


@pytest.mark.parametrize(
    "address",
    [
        # loopback
        "127.0.0.1",
        "127.255.255.254",
        "::1",
        # private
        "10.0.0.1",
        "172.16.0.1",
        "172.31.255.255",
        "192.168.1.1",
        "fc00::1",
        "fd12:3456::1",
        # link-local (incl. cloud metadata)
        "169.254.169.254",
        "169.254.0.1",
        "fe80::1",
        "fd00:ec2::254",  # AWS IPv6 metadata
        # carrier-grade NAT (also used by some cloud metadata services)
        "100.64.0.1",
        "100.100.100.200",
        # unspecified / broadcast / reserved / documentation / benchmarking
        "0.0.0.0",  # noqa: S104
        "0.1.2.3",
        "::",
        "255.255.255.255",
        "240.0.0.1",
        "192.0.2.1",
        "198.51.100.1",
        "203.0.113.1",
        "198.18.0.1",
        "2001:db8::1",
        # multicast
        "224.0.0.1",
        "239.255.255.250",
        "ff02::1",
        # IPv6 forms wrapping IPv4
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "::ffff:169.254.169.254",
        "2002:7f00:1::",  # 6to4 of 127.0.0.1
        "2002:5db8:d70e::",  # 6to4 even of a public IPv4: blocked outright
        "64:ff9b::7f00:1",  # NAT64 of 127.0.0.1
        "64:ff9b:1::a00:1",
    ],
)
def test_non_public_addresses_are_blocked(address: str) -> None:
    assert is_public_address(ipaddress.ip_address(address)) is False
    with pytest.raises(BlockedDestinationError):
        POLICY.check_address(address, 443)


@pytest.mark.parametrize(
    "address",
    ["93.184.215.14", "8.8.8.8", "1.1.1.1", "2606:4700:4700::1111", "::ffff:8.8.8.8"],
)
def test_public_addresses_are_allowed(address: str) -> None:
    assert is_public_address(ipaddress.ip_address(address)) is True
    POLICY.check_address(address, 443)


def test_link_local_with_zone_id_is_blocked() -> None:
    assert is_public_address(ipaddress.ip_address("fe80::1%eth0")) is False


@pytest.mark.parametrize("port", [22, 25, 3306, 5432, 6379, 8000, 9200])
def test_ports_outside_allow_list_are_blocked(port: int) -> None:
    with pytest.raises(BlockedDestinationError, match=f"Port {port} is not allowed"):
        POLICY.check_address("93.184.215.14", port)


@pytest.mark.parametrize("port", [80, 443, 8080, 8443])
def test_default_ports_are_allowed(port: int) -> None:
    POLICY.check_address("93.184.215.14", port)


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "LOCALHOST",
        "localhost.",
        "foo.localhost",
        "printer.local",
        "db.internal",
        "nas.home.arpa",
        "router.lan",
        "intranet",  # single label
        "router",
    ],
)
def test_local_hostnames_are_blocked(host: str) -> None:
    with pytest.raises(BlockedDestinationError):
        POLICY.check_hostname(host)


@pytest.mark.parametrize("host", ["example.com", "docs.python.org", "93.184.215.14", "::1"])
def test_ordinary_hostnames_pass_hostname_check(host: str) -> None:
    # IP literals pass here; their *address* is checked separately.
    POLICY.check_hostname(host)


def test_test_endpoint_allow_list_is_exact() -> None:
    policy = AddressPolicy(test_allowed_endpoints=frozenset({("127.0.0.1", 5555)}))
    policy.check_address("127.0.0.1", 5555)
    with pytest.raises(BlockedDestinationError):
        policy.check_address("127.0.0.1", 5556)  # same IP, other port
    with pytest.raises(BlockedDestinationError):
        policy.check_address("127.0.0.2", 5555)
    # The default policy allows no endpoints at all.
    assert AddressPolicy().test_allowed_endpoints == frozenset()
