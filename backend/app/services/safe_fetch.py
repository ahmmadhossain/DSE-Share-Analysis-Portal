"""Guarded HTTPS download for user-supplied URLs (POST /data/import-url and DSE_CSV_URL).

Without a guard the server would fetch any address it can reach on behalf of whoever calls the API (server-side
request forgery): services on localhost, the private network, or a cloud metadata endpoint such as 169.254.169.254.
This module accepts https:// only, resolves the host name, and refuses the request when any address it resolves to is
not a public (globally routable) one. Every redirect is checked the same way, so a public URL cannot bounce the
download to an internal address or to plain http://.

Set ALLOW_PRIVATE_IMPORT_URLS=true to allow private and loopback addresses, e.g. a file server on your own LAN."""

from __future__ import annotations

import ipaddress
import socket
import urllib.parse
import urllib.request

USER_AGENT = "dse-portal/2.0"


class UnsafeUrlError(ValueError):
    """The URL is not https:// or points at an address that is not public."""


def _is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def check_url(url: str, allow_private: bool = False) -> None:
    """Raise UnsafeUrlError unless `url` is https:// and (unless allow_private) its host resolves only to public
    addresses. A host name that does not resolve raises OSError (socket.gaierror)."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise UnsafeUrlError(f"invalid URL: {exc}") from None
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise UnsafeUrlError("only https:// URLs are accepted")
    if parts.username or parts.password:
        raise UnsafeUrlError("URLs with a user name or password are not accepted")
    if allow_private:
        return
    infos = socket.getaddrinfo(parts.hostname, port or 443, proto=socket.IPPROTO_TCP)
    for info in infos:
        ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        if not _is_public(ip):
            raise UnsafeUrlError(
                f"{parts.hostname} resolves to a private or reserved address ({ip}); only public hosts are accepted "
                "(set ALLOW_PRIVATE_IMPORT_URLS=true to allow addresses on your own network)"
            )


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_private: bool):
        self.allow_private = allow_private

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(urllib.parse.urljoin(req.full_url, newurl), self.allow_private)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_url(url: str, timeout: float = 120, allow_private: bool = False):
    """urllib.request.urlopen for an untrusted URL: https only, public hosts only, redirects re-checked."""
    check_url(url, allow_private)
    opener = urllib.request.build_opener(_CheckedRedirects(allow_private))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return opener.open(req, timeout=timeout)
