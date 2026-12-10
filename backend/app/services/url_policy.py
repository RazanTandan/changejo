"""URL syntax validation and normalization.

This is the *first* line of defence: it checks the URL's shape (scheme,
hostname, port, no credentials, length). It does NOT decide whether the
destination is safe to contact; the safe fetcher (Milestone 3) resolves the
hostname and blocks private/internal addresses on every request and redirect.
"""

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import SplitResult, urlsplit, urlunsplit

ALLOWED_SCHEMES = frozenset({"http", "https"})
DEFAULT_PORTS = {"http": 80, "https": 443}
_NUMERIC_LABEL = re.compile(r"\d+|0x[0-9a-f]*")


class InvalidUrlError(ValueError):
    """The URL is malformed or not allowed. ``str(error)`` is safe to show users."""


@dataclass(frozen=True)
class ParsedUrl:
    url: str  # normalized form
    scheme: str
    host: str  # lowercase, IDNA-encoded (ASCII); IPv6 without brackets
    port: int  # explicit or default


def normalize_url(raw: str, *, max_length: int) -> ParsedUrl:
    """Validate ``raw`` and return a normalized form.

    Normalization: trims surrounding whitespace, lowercases scheme and host,
    converts international domain names to ASCII, removes default ports and the
    #fragment (never sent to servers), and uses "/" for an empty path.
    """
    candidate = raw.strip()
    if not candidate:
        raise InvalidUrlError("URL is required")
    if len(candidate) > max_length:
        raise InvalidUrlError(f"URL is longer than {max_length} characters")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in candidate):
        raise InvalidUrlError("URL must not contain spaces or control characters")
    if "\\" in candidate:
        raise InvalidUrlError("URL must not contain backslashes")

    try:
        parts = urlsplit(candidate)
    except ValueError as exc:
        raise InvalidUrlError("URL is malformed") from exc

    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise InvalidUrlError("Only http:// and https:// URLs are supported")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise InvalidUrlError("URLs with embedded credentials are not allowed")

    host = _normalize_host(parts)
    port = _validate_port(parts, scheme)

    netloc = f"[{host}]" if ":" in host else host
    if port != DEFAULT_PORTS[scheme]:
        netloc = f"{netloc}:{port}"
    path = parts.path or "/"
    normalized = urlunsplit((scheme, netloc, path, parts.query, ""))
    if len(normalized) > max_length:
        raise InvalidUrlError(f"URL is longer than {max_length} characters")

    return ParsedUrl(url=normalized, scheme=scheme, host=host, port=port)


def _normalize_host(parts: SplitResult) -> str:
    hostname = parts.hostname  # lowercased, brackets removed for IPv6
    if not hostname:
        raise InvalidUrlError("URL must include a hostname")

    # IP literal (IPv4 or IPv6)?
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None:
        if address.version == 6 and getattr(address, "scope_id", None):
            raise InvalidUrlError("IPv6 zone identifiers are not allowed")
        return address.compressed

    hostname = hostname.rstrip(".")
    # Real top-level domains are never numeric. A numeric or hex last label
    # means a non-standard IP spelling (e.g. 2130706433, 0x7f.1, 127.1) that
    # resolvers silently turn into an address such as 127.0.0.1.
    last_label = hostname.rsplit(".", 1)[-1]
    if _NUMERIC_LABEL.fullmatch(last_label):
        raise InvalidUrlError("IP address must be written in standard form (e.g. 93.184.215.14)")
    try:
        ascii_host = hostname.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise InvalidUrlError("URL hostname is invalid") from exc
    if not ascii_host or len(ascii_host) > 253:
        raise InvalidUrlError("URL hostname is invalid")
    for label in ascii_host.split("."):
        if not label or len(label) > 63 or label.startswith("-") or label.endswith("-"):
            raise InvalidUrlError("URL hostname is invalid")
        if not all(ch.isascii() and (ch.isalnum() or ch in "-_") for ch in label):
            raise InvalidUrlError("URL hostname is invalid")
    return ascii_host


def _validate_port(parts: SplitResult, scheme: str) -> int:
    try:
        port = parts.port
    except ValueError as exc:
        raise InvalidUrlError("URL port is invalid") from exc
    if port is None:
        return DEFAULT_PORTS[scheme]
    if not 1 <= port <= 65535:
        raise InvalidUrlError("URL port is invalid")
    return port
