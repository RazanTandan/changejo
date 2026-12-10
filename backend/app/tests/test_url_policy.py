import pytest

from app.services.url_policy import InvalidUrlError, normalize_url


def norm(url: str, max_length: int = 2048) -> str:
    return normalize_url(url, max_length=max_length).url


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://example.com", "https://example.com/"),
        ("  https://Example.COM/Path?q=1  ", "https://example.com/Path?q=1"),
        ("HTTP://example.com:80/a", "http://example.com/a"),
        ("https://example.com:443/", "https://example.com/"),
        ("https://example.com:8443/x", "https://example.com:8443/x"),
        ("https://example.com/page#section", "https://example.com/page"),
        ("https://example.com./", "https://example.com/"),
        ("https://bücher.example/", "https://xn--bcher-kva.example/"),
        ("http://[2001:db8::1]:8080/", "http://[2001:db8::1]:8080/"),
        ("http://93.184.215.14/", "http://93.184.215.14/"),
    ],
)
def test_valid_urls_are_normalized(raw: str, expected: str) -> None:
    assert norm(raw) == expected


def test_parsed_parts() -> None:
    parsed = normalize_url("https://Example.com:8443/x", max_length=2048)
    assert (parsed.scheme, parsed.host, parsed.port) == ("https", "example.com", 8443)


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("", "required"),
        ("   ", "required"),
        ("ftp://example.com/", "Only http"),
        ("file:///etc/passwd", "Only http"),
        ("javascript:alert(1)", "Only http"),
        ("gopher://example.com/", "Only http"),
        ("example.com", "Only http"),
        ("https://user:pass@example.com/", "credentials"),
        ("https://user@example.com/", "credentials"),
        ("https://", "hostname"),
        ("https:///path", "hostname"),
        ("https://exa mple.com/", "spaces"),
        ("https://example.com/\nx", "control"),
        ("https://example.com\\@evil.com/", "backslash"),
        ("https://example.com:0/", "port"),
        ("https://example.com:99999/", "port"),
        ("https://example.com:abc/", "port"),
        ("https://-bad-.example/", "hostname"),
        ("https://exa$mple.com/", "hostname"),
        ("https://a..b.com/", "hostname"),
        ("http://[fe80::1%25eth0]/", "zone"),
    ],
)
def test_invalid_urls_are_rejected(raw: str, message: str) -> None:
    with pytest.raises(InvalidUrlError, match=message):
        norm(raw)


def test_url_length_limit() -> None:
    long_url = "https://example.com/" + "a" * 100
    with pytest.raises(InvalidUrlError, match="longer than"):
        norm(long_url, max_length=64)


@pytest.mark.parametrize(
    "raw",
    [
        "http://2130706433/",  # decimal form of 127.0.0.1
        "http://0x7f000001/",  # hex form
        "http://0x7f.1/",  # mixed hex/short form
        "http://0177.0.0.1/",  # octal-looking leading zero
        "http://127.1/",  # shortened dotted form
        "http://10.1/",
    ],
)
def test_non_standard_ip_spellings_are_rejected(raw: str) -> None:
    # Resolvers turn these into IP addresses (often 127.0.0.1); only the
    # standard dotted form is accepted so the address is always visible.
    with pytest.raises(InvalidUrlError, match="IP address"):
        norm(raw)


@pytest.mark.parametrize(
    "raw", ["https://example.com/", "https://v2.example.co.uk/", "https://123.example/"]
)
def test_digits_inside_hostnames_are_still_fine(raw: str) -> None:
    assert norm(raw) == raw
