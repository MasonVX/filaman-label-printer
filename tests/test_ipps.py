"""Loopback-only TLS integration. No physical printer or stored private key."""
import asyncio
import hashlib
import shutil
import ssl
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from label_printer import ipp


@unittest.skipUnless(shutil.which("openssl"), "requires openssl for temporary certificates")
class SecurePrinter(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cert = Path(tmp.name) / "cert.pem"
        self.key = Path(tmp.name) / "key.pem"
        self.received = []

    def certificate(self):
        subprocess.run(["openssl", "req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                        "-nodes", "-x509", "-days", "1", "-subj", "/CN=printer.local",
                        "-keyout", str(self.key), "-out", str(self.cert)], check=True, capture_output=True)
        self.context.load_cert_chain(self.cert, self.key)
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(self.cert.read_text())).hexdigest()

    async def serve(self, reader, writer):
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
            size = next(int(line.split(b":")[1]) for line in headers.lower().splitlines()
                        if line.startswith(b"content-length:"))
            self.received.append(await reader.readexactly(size))
            reply = (bytes.fromhex("010100000000000104")
                     + ipp.field(0x49, b"document-format-supported", b"image/pwg-raster") + b"\x03")
            writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "
                         + str(len(reply)).encode() + b"\r\n\r\n" + reply)
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def test_self_signed_pin_and_replacement(self):
        # The server expects the untrusted handshake to be closed by the client.
        asyncio.get_running_loop().set_debug(False)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        pin = self.certificate()
        server = await asyncio.start_server(self.serve, "127.0.0.1", 0, ssl=self.context)
        async with server, ipp.printer_client(None, 3) as client:
            port = server.sockets[0].getsockname()[1]
            target = "ipps", "printer.local", port, "/ipp/print", "127.0.0.1"
            candidate = await ipp.probe(client, *target, preview=True)
            self.assertEqual(candidate["trust_required"], "ippSelfSigned")
            self.assertEqual(candidate["fingerprint"], pin)
            self.assertEqual(self.received, [])
            async with ipp.printer_client(pin, 3) as trusted:
                result = await ipp.probe(trusted, *target, preview=True)
                self.assertEqual(result["driver"], "ipp")
                self.assertEqual(len(self.received), 1)
                new_pin = self.certificate()
                with self.assertRaises(ipp.CertificateChanged):
                    await ipp.exchange(trusted, *target, b"must not arrive")
                changed = await ipp.probe(trusted, *target, preview=True)
                self.assertEqual(changed["trust_required"], "ippCertChanged")
                self.assertEqual(changed["fingerprint"], new_pin)
                self.assertNotEqual(pin, new_pin)
                self.assertEqual(len(self.received), 1)


class Upgrade(unittest.IsolatedAsyncioTestCase):
    async def test_upgrade_on_426_only(self):
        target = ("printer.local", 631, "/ipp/print", "10.1.2.3")
        for code in (404, 426):
            error = httpx.HTTPStatusError("upgrade", request=httpx.Request("POST", "http://printer.local"),
                                          response=httpx.Response(code))
            with patch.object(ipp, "read_printer", side_effect=[error, {"driver": "ipp"}]) as read:
                if code == 426:
                    result = await ipp.probe(None, "ipp", *target)
                    self.assertEqual(result["driver"], "ipp")
                    self.assertEqual(read.await_args.args, (None, "ipps", *target))
                else:
                    with self.assertRaises(httpx.HTTPStatusError):
                        await ipp.probe(None, "ipp", *target)
                    read.assert_awaited_once()

    async def test_range_returns_certificate_candidate_without_approval(self):
        exc = ssl.SSLCertVerificationError("self signed")
        exc.verify_code = 18
        tls = httpx.ConnectError("untrusted")
        tls.__cause__ = exc
        error = httpx.HTTPStatusError("upgrade", request=httpx.Request("POST", "http://printer.local"),
                                      response=httpx.Response(426))
        with patch.object(ipp, "read_printer", side_effect=[error, tls]), patch.object(ipp, "peer_digest") as get:
            result = await ipp.find_printers(0x0a000003, 0x0a000004)
            self.assertEqual(result, [dict(ip="10.0.0.3", uri="ipps://10.0.0.3:631/ipp/print",
                                           trust_required="ippSelfSigned")])
            get.assert_not_called()
