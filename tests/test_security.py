"""Security guards: URL downloads (SSRF), archive unpacking (decompression bombs) and the optional access keys."""

import socket
import unittest
import urllib.request
from unittest import mock

from app.services import safe_fetch


def _resolve_to(*ips):
    def fake(host, port, *args, **kwargs):
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]

    return fake


class SafeFetchTests(unittest.TestCase):
    def test_rejects_non_https(self):
        for url in ("http://example.com/x.csv", "file:///etc/passwd", "ftp://example.com/x", "gopher://x", "x.csv"):
            with self.assertRaises(safe_fetch.UnsafeUrlError, msg=url):
                safe_fetch.check_url(url)

    def test_rejects_credentials_in_url(self):
        with self.assertRaises(safe_fetch.UnsafeUrlError):
            safe_fetch.check_url("https://user:pw@example.com/x.csv", allow_private=True)

    def test_rejects_private_loopback_and_metadata_addresses(self):
        for ip in (
            "127.0.0.1",
            "10.0.0.5",
            "172.17.0.1",
            "192.168.1.10",
            "169.254.169.254",
            "0.0.0.0",
            "::1",
            "fd00::1",
            "::ffff:127.0.0.1",
        ):
            with mock.patch.object(socket, "getaddrinfo", _resolve_to(ip)):
                with self.assertRaises(safe_fetch.UnsafeUrlError, msg=ip):
                    safe_fetch.check_url("https://files.example.com/dse.csv")

    def test_rejects_when_any_resolved_address_is_private(self):
        with mock.patch.object(socket, "getaddrinfo", _resolve_to("93.184.216.34", "10.1.2.3")):
            with self.assertRaises(safe_fetch.UnsafeUrlError):
                safe_fetch.check_url("https://files.example.com/dse.csv")

    def test_accepts_public_https_host(self):
        with mock.patch.object(socket, "getaddrinfo", _resolve_to("93.184.216.34", "2606:2800:220:1::")):
            safe_fetch.check_url("https://files.example.com/dse.csv")

    def test_allow_private_skips_the_address_check(self):
        with mock.patch.object(socket, "getaddrinfo", _resolve_to("192.168.1.10")):
            safe_fetch.check_url("https://nas.local/dse.csv", allow_private=True)

    def test_redirect_to_private_address_is_refused(self):
        handler = safe_fetch._CheckedRedirects(allow_private=False)
        req = urllib.request.Request("https://files.example.com/dse.csv")
        with mock.patch.object(socket, "getaddrinfo", _resolve_to("169.254.169.254")):
            with self.assertRaises(safe_fetch.UnsafeUrlError):
                handler.redirect_request(req, None, 302, "Found", {}, "https://metadata.internal/latest")
        with self.assertRaises(safe_fetch.UnsafeUrlError):
            handler.redirect_request(req, None, 302, "Found", {}, "http://files.example.com/plain.csv")

    def test_download_to_refuses_before_connecting(self):
        from app.services import dse_csv

        with (
            mock.patch.object(socket, "getaddrinfo", _resolve_to("127.0.0.1")),
            mock.patch.object(urllib.request.OpenerDirector, "open", side_effect=AssertionError("must not connect")),
        ):
            with self.assertRaises(ValueError):
                dse_csv.download_to("https://localhost/x.csv", "unused.bin", 1000)


class ArchiveLimitTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.dir = tempfile.mkdtemp()

    def _path(self, name):
        import os

        return os.path.join(self.dir, name)

    def test_gzip_bomb_is_stopped_and_cleaned_up(self):
        import gzip
        import os

        from app.services import dse_csv

        src = self._path("bomb.csv.gz")
        with gzip.open(src, "wb") as fh:
            fh.write(b"0" * 5_000_000)  # ~5 KB compressed
        with self.assertRaises(ValueError):
            dse_csv.decompress_if_needed(src, max_bytes=1_000_000)
        self.assertFalse(os.path.exists(src + ".unpacked.csv"))

    def test_zip_bomb_is_stopped(self):
        import zipfile

        from app.services import dse_csv

        src = self._path("bomb.zip")
        with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("big.csv", b"0" * 5_000_000)
        with self.assertRaises(ValueError):
            dse_csv.decompress_if_needed(src, max_bytes=1_000_000)

    def test_archive_under_the_limit_unpacks(self):
        import gzip

        from app.services import dse_csv

        src = self._path("ok.csv.gz")
        with gzip.open(src, "wb") as fh:
            fh.write(b"Date,Scrip,Open,High,Low,Close,Volume\n")
        out = dse_csv.decompress_if_needed(src, max_bytes=1_000_000)
        self.assertTrue(out.read_text().startswith("Date,Scrip"))


class UiPasswordTests(unittest.TestCase):
    def test_password_check(self):
        import sys

        sys.path.insert(0, "frontend")
        try:
            from auth import password_ok
        except ImportError:  # streamlit is not installed in the backend test environment
            self.skipTest("streamlit not installed")
        finally:
            sys.path.remove("frontend")
        self.assertTrue(password_ok("open sesame", "open sesame"))
        self.assertFalse(password_ok("open", "open sesame"))
        self.assertFalse(password_ok("", ""))  # no password configured never counts as signed in


if __name__ == "__main__":
    unittest.main()
