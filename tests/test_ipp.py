import socket
import struct
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from label_printer import ipp


def response(model=b"Brother QL-720NW"):
    def attr(tag, name, value):
        return struct.pack(">BH", tag, len(name)) + name + struct.pack(">H", len(value)) + value

    return (struct.pack(">BBHIB", 1, 1, 0, 1, 4)
            + attr(0x41, b"printer-make-and-model", model)
            + attr(0x23, b"printer-state", struct.pack(">I", 3))
            + attr(0x32, b"printer-resolution-supported", struct.pack(">IIB", 300, 300, 3))
            + attr(0x44, b"media-ready", b"roll_62x100mm")
            + attr(0x49, b"document-format-supported", b"application/pdf")
            + attr(0x49, b"", b"image/pwg-raster") + b"\x03")


class IppTests(unittest.IsolatedAsyncioTestCase):
    async def test_inspect_pins_address_and_uses_ipp(self):
        def answer(request):
            self.assertEqual(str(request.url), "https://192.168.1.4:8631/printers/QL")
            self.assertEqual(request.headers["host"], "label.local:8631")
            self.assertEqual(request.extensions["sni_hostname"], "label.local")
            self.assertEqual(request.headers["content-type"], "application/ipp")
            self.assertEqual(request.content[:8], bytes.fromhex("0101000b00000001"))
            self.assertIn(b"ipps://label.local:8631/printers/QL", request.content)
            return httpx.Response(200, stream=httpx.ByteStream(response()))

        client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        with patch.object(httpx, "AsyncClient", return_value=client):
            result = await ipp.inspect("ipps://label.local:8631/printers/QL", "192.168.1.4")
        self.assertEqual(result["driver"], "ql720nw")
        self.assertEqual(result["ipp_name"], "Brother QL-720NW")
        attrs = result["attributes"]
        self.assertEqual(attrs["printer-state"], [3])
        self.assertEqual(attrs["printer-resolution-supported"], ["300 × 300 dpi"])
        self.assertEqual(attrs["document-format-supported"], ["application/pdf", "image/pwg-raster"])
        self.assertEqual(attrs["media-ready"], ["roll_62x100mm"])

    async def test_queue_name_is_display_only(self):
        packet = response(b"Brother QL-810W")[:-1] + ipp.field(
            0x42, b"printer-name", b"  Brother QL-720NW\n North\x00") + b"\x03"
        with patch.object(ipp, "exchange", return_value=packet) as exchange:
            result = await ipp.read_printer(None, "ipp", "label.local", 631, "/ipp/print", "10.0.0.1")
        self.assertIn(b"printer-name", exchange.await_args.args[-1])
        self.assertEqual(result["ipp_name"], "Brother QL-810W")
        self.assertEqual(result["driver"], "ipp")
        self.assertEqual(result["model"], "Brother QL-810W")

    async def test_queue_name_fallback_without_model(self):
        for name, expected in [(b"  BRW123\n North\x00", "BRW123 North"), (b" ", "")]:
            packet = response(b" \x00")[:-1] + ipp.field(0x42, b"printer-name", name) + b"\x03"
            with patch.object(ipp, "exchange", return_value=packet):
                result = await ipp.read_printer(None, "ipp", "label.local", 631, "/ipp/print", "10.0.0.1")
            self.assertEqual(result["ipp_name"], expected)

    async def test_manual_lookup(self):
        for model, driver in [(b"DYMO LabelWriter 550 Turbo", "550t"), (b"Brother QL-820NWB", "ipp")]:
            def answer(request):
                self.assertEqual(str(request.url), "http://10.1.1.1:631/ipp/print")
                return httpx.Response(200, stream=httpx.ByteStream(response(model)))

            client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
            with patch.object(httpx, "AsyncClient", return_value=client), patch.object(
                    socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("10.1.1.1", 631))]):
                self.assertEqual((await ipp.inspect("label.local"))["driver"], driver)

    async def test_invalid_targets(self):
        for address in ("", "http://host", "ipp://x@host", "ipp://foo:0", "ipp://host/x?y", "x\ny"):
            with self.assertRaises(ValueError):
                ipp.endpoint(address)
        for ip in ("127.0.0.1", "169.254.1.2", "203.0.113.1"):
            with self.assertRaises(ValueError):
                await ipp.inspect("label.local", ip)

    def test_media_col_ready_including_multiple_trays(self):
        def stock(name, x, y):
            return (ipp.field(0x34, name, b"")
                    + ipp.field(0x4a, b"", b"media-size")
                    + ipp.field(0x34, b"", b"")
                    + ipp.field(0x4a, b"", b"x-dimension")
                    + ipp.field(0x21, b"", struct.pack(">i", x))
                    + ipp.field(0x4a, b"", b"y-dimension")
                    + ipp.field(0x21, b"", struct.pack(">i", y))
                    + ipp.field(0x37, b"", b"") * 2)
        self.assertIn(b"media-col-ready", ipp.query("ipp://printer.local/ipp/print"))
        wire = (bytes.fromhex("010100000000000104")
                + stock(b"media-col-ready", 2900, 9000) + stock(b"", 6200, 10000)
                + ipp.field(0x44, b"media-ready", b"") + b"\x03")
        attrs = ipp.parse(wire)
        self.assertEqual(attrs["media-col-ready"], [
            {"media-size": {"x-dimension": 2900, "y-dimension": 9000}},
            {"media-size": {"x-dimension": 6200, "y-dimension": 10000}}])
        self.assertEqual(attrs["media-ready"], [])
        with self.assertRaises(ValueError):
            ipp.parse(wire[:-16] + b"\x03")

    def test_bad_reply(self):
        for data in (b"", response()[:-1], response()[:-12], b"\1\1\4"+response()[3:],
                     response()[:7]+b"\x02"+response()[8:]):
            with self.assertRaises(ValueError):
                ipp.parse(data)

    async def test_discovery(self):
        kind = ipp.SERVICES[1]
        info = Mock(type=kind, port=8631, properties={b"rp": b"/print"}, server="label.local.")
        info.name = "My printer." + kind
        info.parsed_addresses.return_value = ["127.0.0.1", "172.16.0.4"]
        zc = AsyncMock()
        zc.__aenter__.return_value.async_get_service_info.return_value = info

        def browse(zc, types, handlers):
            self.assertEqual(types, ["_ipp._tcp.local.", "_ipps._tcp.local."])
            handlers[0](zc, kind, info.name, ipp.ServiceStateChange.Added)
            return AsyncMock()

        with patch.object(ipp, "AsyncZeroconf", return_value=zc), patch.object(
                ipp, "AsyncServiceBrowser", browse), patch.object(ipp.asyncio, "sleep", AsyncMock()):
            self.assertEqual(await ipp.discover(), [
                dict(name="My printer", ip="172.16.0.4", uri="ipps://label.local:8631/print")])

    async def test_range_only_includes_valid_ipp_replies(self):
        def answer(request):
            self.assertEqual(request.url.port, 631)
            self.assertEqual(request.url.path, "/ipp/print")
            self.assertEqual(request.content[:8], bytes.fromhex("0101000b00000001"))
            if request.url.host == "10.0.0.1":
                raise httpx.ConnectTimeout("unreachable")
            if request.url.host == "10.0.0.2":
                return httpx.Response(200, stream=httpx.ByteStream(b"other service"))
            return httpx.Response(200, stream=httpx.ByteStream(response(b"Brother HL-L2350DW series")))

        client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        with patch.object(httpx, "AsyncClient", return_value=client):
            self.assertEqual(await ipp.find_printers(0x0a000001, 0x0a000004), [
                dict(name="Brother HL-L2350DW series", ip="10.0.0.3",
                     uri="ipp://10.0.0.3:631/ipp/print", driver="ipp")])
