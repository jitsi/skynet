"""
URL validation utilities.
"""

import ipaddress
import socket
from urllib.parse import urlparse

from skynet.logs import get_logger

log = get_logger(__name__)

ALLOWED_SCHEMES = {'https'}
MAX_URL_DEPTH = 3
MAX_URLS_PER_REQUEST = 10

BLOCKED_NETWORKS = [
    # "This network" (RFC 1122)
    ipaddress.ip_network('0.0.0.0/8'),
    # IPv4 private networks (RFC 1918)
    ipaddress.ip_network('10.0.0.0/8'),
    ipaddress.ip_network('172.16.0.0/12'),
    ipaddress.ip_network('192.168.0.0/16'),
    # Shared address space / CGNAT (RFC 6598)
    ipaddress.ip_network('100.64.0.0/10'),
    # Loopback
    ipaddress.ip_network('127.0.0.0/8'),
    # Link-local, includes cloud metadata endpoints
    ipaddress.ip_network('169.254.0.0/16'),
    # IETF protocol assignments (RFC 6890)
    ipaddress.ip_network('192.0.0.0/24'),
    # Benchmarking (RFC 2544)
    ipaddress.ip_network('198.18.0.0/15'),
    # Multicast, reserved and broadcast
    ipaddress.ip_network('224.0.0.0/4'),
    ipaddress.ip_network('240.0.0.0/4'),
    # IPv6 equivalents
    ipaddress.ip_network('::/128'),
    ipaddress.ip_network('::1/128'),
    ipaddress.ip_network('64:ff9b:1::/48'),
    ipaddress.ip_network('100::/64'),
    ipaddress.ip_network('fc00::/7'),
    ipaddress.ip_network('fe80::/10'),
    ipaddress.ip_network('ff00::/8'),
]

# IPv6 prefixes that carry an IPv4 address in their last 32 bits.
NAT64_NETWORK = ipaddress.ip_network('64:ff9b::/96')  # RFC 6052
IPV4_COMPATIBLE_NETWORK = ipaddress.ip_network('::/96')  # deprecated, RFC 4291


class URLValidationError(ValueError):
    """Raised when URL validation fails."""


def validate_url_scheme(url: str) -> None:
    """
    Validate that the URL uses an allowed scheme.

    Args:
        url: The URL to validate.

    Raises:
        URLValidationError: If the scheme is not allowed.
    """
    parsed = urlparse(url)

    if not parsed.scheme:
        raise URLValidationError(f"URL '{url}' has no scheme. Only {ALLOWED_SCHEMES} are allowed.")

    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise URLValidationError(f"URL scheme '{parsed.scheme}' is not allowed. Only {ALLOWED_SCHEMES} are allowed.")


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """Return the IPv4 address an IPv6 address stands for, if it carries one."""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip in NAT64_NETWORK or (ip in IPV4_COMPATIBLE_NETWORK and int(ip) > 1):
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def _is_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # Membership tests across address families are always False, so only
    # compare against networks of the same family.
    if any(ip.version == network.version and ip in network for network in BLOCKED_NETWORKS):
        return True
    return not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified


def is_private_ip(ip_str: str) -> bool:
    """
    Check if an IP address is in a private/reserved range.

    IPv6 forms that wrap an IPv4 address (IPv4-mapped, NAT64, 6to4,
    IPv4-compatible) are judged by the IPv4 address they carry.

    Args:
        ip_str: The IP address as a string.

    Returns:
        True if the IP is private/reserved, False otherwise.
    """
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        # If we can't parse it as an IP, it's not a valid IP
        return False

    if ip.version == 6:
        embedded = _embedded_ipv4(ip)
        if embedded is not None:
            return _is_blocked(embedded)

    return _is_blocked(ip)


def resolve_hostname(hostname: str) -> list[str]:
    """
    Resolve a hostname to its IP addresses.

    Args:
        hostname: The hostname to resolve.

    Returns:
        List of IP addresses the hostname resolves to.

    Raises:
        URLValidationError: If the hostname cannot be resolved.
    """
    try:
        # getaddrinfo returns a list of 5-tuples with address info
        # We extract just the IP addresses (index 4, first element)
        addr_info = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
        return list(set(info[4][0] for info in addr_info))
    except socket.gaierror as e:
        raise URLValidationError(f"Cannot resolve hostname '{hostname}': {e}")


def validate_url_host(url: str) -> None:
    """
    Validate that the URL's host does not resolve to a private IP.

    Args:
        url: The URL to validate.

    Raises:
        URLValidationError: If the host resolves to a private IP.
    """
    parsed = urlparse(url)
    hostname = parsed.hostname

    if not hostname:
        raise URLValidationError(f"URL '{url}' has no hostname.")

    # First check if the hostname is already an IP address
    if is_private_ip(hostname):
        raise URLValidationError(f"URL host '{hostname}' is a private/reserved IP address.")

    # Resolve the hostname and check all resolved IPs
    resolved_ips = resolve_hostname(hostname)

    for ip in resolved_ips:
        if is_private_ip(ip):
            raise URLValidationError(f"URL host '{hostname}' resolves to private/reserved IP address '{ip}'.")


def validate_url(url: str) -> None:
    """
    Perform full validation on a URL.

    Args:
        url: The URL to validate.

    Raises:
        URLValidationError: If the URL fails any validation check.
    """
    validate_url_scheme(url)
    validate_url_host(url)


def validate_urls(urls: list[str]) -> None:
    """
    Validate a list of URLs.

    Args:
        urls: The list of URLs to validate.

    Raises:
        URLValidationError: If any URL fails validation or if there are too many URLs.
    """
    if len(urls) > MAX_URLS_PER_REQUEST:
        raise URLValidationError(f"Too many URLs provided ({len(urls)}). Maximum allowed is {MAX_URLS_PER_REQUEST}.")

    for url in urls:
        validate_url(url)


__all__ = [
    'ALLOWED_SCHEMES',
    'MAX_URL_DEPTH',
    'MAX_URLS_PER_REQUEST',
    'URLValidationError',
    'validate_url',
    'validate_urls',
    'validate_url_scheme',
    'validate_url_host',
    'is_private_ip',
]
