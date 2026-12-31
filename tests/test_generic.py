import struct
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from label_printer import generic, ipp
from label_printer.common import PrinterError


class GenericPrinter(unittest.TestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(ip="10.0.0.9", ipp_uri="ipps://printer.local:8631/queue",
                                   port=8631, roll="A4")
        self.attrs = {name: [] for name in ipp.ATTRIBUTES}
        self.attrs.update({"media-supported": ["iso_a4_210x297mm", "na_letter_8.5x11in"],
                           "media-ready": ["iso_a4_210x297mm"], "printer-state": [3],
                           "printer-is-accepting-jobs": [True], "operations-supported": [2, 11],
                           "document-format-supported": [generic.PWG]})
        reply = dict(uri=self.cfg.ipp_uri, attributes=self.attrs, model="Test")
        read = patch.object(ipp, "read_printer", return_value=reply)
        self.read = read.start()
        self.addCleanup(read.stop)
        packet = bytes.fromhex("010100000000000102") + ipp.field(0x21, b"job-id", bytes.fromhex("00000017")) + b"\x03"
        send = patch.object(ipp, "exchange", return_value=packet)
        self.send = send.start()
        self.addCleanup(send.stop)

    def test_ql810w_urf_print_one_grayscale_page(self):
        self.cfg.roll = "38x90"
        name = "om_brother-label-38x90mm_38x90mm"
        self.attrs.update({"document-format-supported": ["application/octet-stream", "image/urf"],
                           "printer-resolution-supported": ["300 × 300 dpi"],
                           "media-ready": [], "media-supported": [name]})
        self.assertEqual(generic.run(self.cfg)["format"], "image/urf")
        generic.run(self.cfg, True)
        self.send.assert_awaited_once()
        request, header = self.send.await_args.args[-1].split(b"UNIRAST\0")
        self.assertIn(name.encode(), request)
        self.assertIn(b"image/urf", request)
        self.assertEqual(struct.unpack_from(">I4B8x3I", header), (1, 8, 0, 1, 4, 449, 1063, 300))

    def test_ql810w_empty_loaded_media_is_not_a_mismatch(self):
        # The printer includes media-ready with a zero-length keyword.
        self.cfg.roll = "38x90"
        name = b"om_brother-label-38x90mm_38x90mm"
        packet = (bytes.fromhex("010100000000000104")
                  + ipp.field(0x44, b"media-supported", name)
                  + ipp.field(0x44, b"media-ready", b"")
                  + ipp.field(0x44, b"", b"  \x00")
                  + b"\x03")
        attrs = ipp.parse(packet)
        self.attrs.update({"media-ready": attrs["media-ready"], "media-supported": attrs["media-supported"],
                           "document-format-supported": ["image/urf"],
                           "printer-resolution-supported": ["300 × 300 dpi"]})
        self.assertTrue(generic.run(self.cfg)["ready"])
        generic.run(self.cfg, True)
        self.send.assert_awaited_once()
        self.assertIn(name, self.send.await_args.args[-1])

    def test_real_loaded_media_mismatch_survives_empty_values(self):
        self.cfg.roll = "38x90"
        packet = (bytes.fromhex("010100000000000104")
                  + ipp.field(0x44, b"media-ready", b"")
                  + ipp.field(0x44, b"", b"om_brother-label-29x90mm_29x90mm")
                  + b"\x03")
        self.attrs.update({"media-ready": ipp.parse(packet)["media-ready"],
                           "media-supported": ["om_brother-label-38x90mm_38x90mm"]})
        with self.assertRaises(PrinterError) as err:
            generic.run(self.cfg, True)
        self.assertEqual(err.exception.code, "ippMediaMismatch")
        self.send.assert_not_awaited()

    def test_stock_change_blocks_job_without_snmp_override(self):
        self.cfg.roll = "38x90"
        self.cfg.ipp_snmp = True
        self.attrs.update({"media-ready": [], "media-supported": ["label_38x90mm", "label_29x90mm"],
                           "media-col-ready": [{"media-size": {"x-dimension": 3800, "y-dimension": 9000}}]})
        with patch.object(generic.snmp, "read") as read:
            self.assertEqual(generic.run(self.cfg)["loaded_media"], ["38 × 90 mm"])
            self.attrs["media-col-ready"] = [{"media-size-name": "label_29x90mm"}]
            with self.assertRaises(PrinterError) as err:
                generic.run(self.cfg, True)
            self.assertEqual(err.exception.code, "ippMediaMismatch")
            self.assertEqual(err.exception.status["media_source"], "media-col-ready")
            self.assertEqual(err.exception.status["loaded_media"], ["29 × 90 mm"])
            read.assert_not_called()
        self.send.assert_not_awaited()

    def test_status_distinguishes_queue_from_model(self):
        self.attrs["printer-make-and-model"] = ["Brother QL-810W"]
        status = generic.run(self.cfg)
        self.assertEqual(status["diagnostics"]["ipp_identity"], {
            "printer-name": "", "printer-make-and-model": "Brother QL-810W"})
        self.attrs["printer-name"] = ["  Etiketten\nNord "]
        self.assertEqual(generic.run(self.cfg)["diagnostics"]["ipp_identity"]["printer-name"],
                         "Etiketten Nord")

    def test_auto_fixed_then_roll_change(self):
        self.cfg.roll = "auto"
        self.cfg.auto_length = 80
        self.attrs.update({"media-ready": [], "media-supported": ["label_38x90mm", "label_29x90mm"],
                           "media-col-ready": [{"media-size": {"x-dimension": 2900, "y-dimension": 9000}}]})
        self.cfg.preview_roll = generic.run(self.cfg)["resolved_roll"]
        self.assertEqual(self.cfg.preview_roll, "29x90")
        self.attrs["media-col-ready"] = [{"media-size-name": "label_38x90mm"}]
        with self.assertRaises(PrinterError) as err:
            generic.run(self.cfg, True)
        self.assertEqual(err.exception.code, "ippMediaMismatch")
        self.send.assert_not_awaited()
        self.cfg.preview_roll = generic.run(self.cfg)["resolved_roll"]
        generic.run(self.cfg, True)
        self.assertIn(b"label_38x90mm", self.send.await_args.args[-1])

    def test_auto_continuous_requires_explicit_length_and_width(self):
        self.cfg.roll = "auto"
        self.cfg.auto_length = None
        self.cfg.ipp_snmp = True
        self.attrs.update({"media-ready": [], "media-supported": ["label_62x100mm",
                           "roll_min_12x12.7mm", "roll_max_62x1000mm"]})
        with patch.object(generic.snmp, "read", return_value="62mm"):
            with self.assertRaises(PrinterError) as err:
                generic.run(self.cfg)
            self.assertEqual(err.exception.code, "ippAutoLength")
            self.cfg.auto_length = 80.25
            self.cfg.preview_roll = generic.run(self.cfg)["resolved_roll"]
            self.assertEqual(self.cfg.preview_roll, "roll-62x80.25")
            generic.run(self.cfg, True)
            self.assertIn(b"media-col", self.send.await_args.args[-1])
        self.cfg.ipp_snmp = False
        for ready in ([], ["label_29x90mm"], ["label_62x100mm", "label_29x90mm"]):
            self.attrs["media-ready"] = ready
            with self.assertRaises(PrinterError) as err:
                generic.run(self.cfg, True)
            self.assertEqual(err.exception.code, "ippAutoMissing")
        self.send.assert_awaited_once()

    def test_optional_snmp_fallback_and_partial_width(self):
        self.cfg.roll = "roll-62x75"
        self.attrs.update({"media-ready": [], "media-supported": ["roll_min_12x12.7mm", "roll_max_62x1000mm"]})
        with patch.object(generic.snmp, "read", return_value='62mm / 2.4"') as read:
            self.assertFalse(generic.run(self.cfg)["media_reported"])
            read.assert_not_called()
            self.cfg.ipp_snmp = True
            status = generic.run(self.cfg)
            self.assertEqual(status["media_source"], "SNMP")
            self.assertTrue(status["width_only"])
            self.assertTrue(status["ready"])
            read.return_value = "29mm"
            with self.assertRaises(PrinterError):
                generic.run(self.cfg, True)
            read.side_effect = PrinterError("snmp_unavailable")
            self.assertFalse(generic.run(self.cfg)["media_reported"])
        self.send.assert_not_awaited()

    def test_urf_resolution_and_color(self):
        self.attrs["document-format-supported"] = ["image/urf"]
        self.attrs["urf-supported"] = ["W8,RS600,CP1"]
        self.assertEqual(generic.choose_format(self.attrs), ("image/urf", 600, "W8"))
        for tokens in (["SRGB24", "RS300"], ["W8", "RS203"], []):
            self.attrs["urf-supported"] = tokens
            with self.assertRaises(PrinterError):
                generic.choose_format(self.attrs)
        self.attrs.update({"urf-supported": ["W8", "RS600"],
                           "printer-resolution-supported": ["300 × 300 dpi"]})
        with self.assertRaises(PrinterError):
            generic.choose_format(self.attrs)

    def test_continuous_job_uses_media_collection(self):
        self.cfg.roll = "roll-62x80.25"
        self.attrs.update({"document-format-supported": ["image/urf"],
                           "urf-supported": ["W8", "RS300-600"],
                           "media-ready": [], "media-supported": ["roll_min_12x12.7mm", "roll_max_62x1000mm"]})
        generic.run(self.cfg, True)
        wire = self.send.await_args.args[-1]
        self.assertIn(ipp.field(0x34, b"media-col", b""), wire)
        for key, n in [(b"x-dimension", 6200), (b"y-dimension", 8025)]:
            self.assertIn(ipp.field(0x4a, b"", key) + ipp.field(0x21, b"", struct.pack(">I", n)), wire)
        self.assertNotIn(b"custom_", wire)
        self.cfg.roll = "roll-63x80"
        with self.assertRaises(PrinterError):
            generic.run(self.cfg, True)
        self.send.assert_awaited_once()

    def check_job(self, result, confirmed):
        trace = result.pop("diagnostics")
        self.assertEqual(trace["stage"], "done")
        self.assertTrue(trace["print_started"])
        self.assertEqual(result, dict(job=23, confirmed=confirmed))

    def test_pwg_preflight_and_one_job(self):
        self.assertTrue(generic.run(self.cfg)["ready"])
        self.send.assert_not_awaited()
        self.check_job(generic.run(self.cfg, True), False)
        self.send.assert_awaited_once()
        args = self.send.await_args.args
        self.assertEqual(args[1:-1], ("ipps", "printer.local", 8631, "/queue", "10.0.0.9"))
        request, header = args[-1].split(b"RaS2", 1)
        self.assertIn(b"iso_a4_210x297mm", request)
        self.assertEqual(request[:8], bytes.fromhex("0101000200000001"))
        self.assertEqual(struct.unpack_from(">II", header, 372), (2480, 3508))
        self.assertEqual(struct.unpack_from(">I", header, 400), (18,))

    def test_pdf_and_rotated_label(self):
        self.cfg.roll = "62x100"
        self.attrs.update({"document-format-supported": [generic.PDF],
                           "media-ready": ["roll_62x100mm"], "media-supported": []})
        generic.run(self.cfg, True, generic.sample(self.cfg.roll))
        self.assertIn(b"\x03%PDF-", self.send.await_args.args[-1])

    def test_decline_before_sending(self):
        for key, value, code in [
            ("media-ready", ["na_letter_8.5x11in"], "ippMediaMismatch"),
            ("printer-is-accepting-jobs", [False], "not_ready"),
            ("printer-state", [4], "not_ready"),
            ("operations-supported", [11], "ippFormat"),
            ("document-format-supported", ["application/octet-stream"], "ippFormat"),
            ("pwg-raster-document-type-supported", ["srgb_8"], "ippFormat")]:
            with self.subTest(key=key), patch.dict(self.attrs, {key:value}):
                with self.assertRaises(PrinterError) as err:
                    generic.run(self.cfg, True)
                self.assertEqual(err.exception.code, code)
        self.send.assert_not_awaited()

    def test_response_lost_never_retry(self):
        self.send.side_effect = httpx.ReadTimeout("timeout")
        with self.assertRaises(PrinterError) as err:
            generic.run(self.cfg, True)
        self.assertTrue(err.exception.uncertain)
        self.send.assert_awaited_once()

    def test_rejection(self):
        self.send.return_value = bytes.fromhex("0101040b0000000103")
        with self.assertRaises(PrinterError) as err:
            generic.run(self.cfg, True)
        self.assertFalse(err.exception.uncertain)
        self.assertEqual(err.exception.code, "ippRejected")

    def test_black_raster_resolution(self):
        self.attrs.update({"pwg-raster-document-type-supported":["black_1"],
                           "pwg-raster-document-resolution-supported":["600 × 600 dpi"]})
        fmt = generic.choose_format(self.attrs)
        self.assertEqual(fmt, (generic.PWG, 600, "black_1"))
        doc = generic.document(generic.sample("4x6"), "4x6", "na_index-4x6_4x6in", *fmt)
        self.assertEqual(struct.unpack_from(">II", doc, 376), (2400, 3600))

    @staticmethod
    def job_response(state, reason, job=23):
        return (bytes.fromhex("010100000000000102")
                + ipp.field(0x21, b"job-id", struct.pack(">I", job))
                + ipp.field(0x23, b"job-state", struct.pack(">I", state))
                + ipp.field(0x44, b"job-state-reasons", reason.encode()) + b"\x03")

    def test_follow_one_job_until_confirmed(self):
        self.attrs["operations-supported"].append(9)
        self.send.side_effect = [self.send.return_value, self.job_response(5, "job-printing"),
                                 self.job_response(9, "job-completed-successfully")]
        with patch("asyncio.sleep") as sleep:
            self.check_job(generic.run(self.cfg, True), True)
        self.assertEqual([call.args for call in sleep.await_args_list], [(0.5,), (0.5,)])
        requests = [call.args[-1] for call in self.send.await_args_list]
        self.assertEqual([data[3] for data in requests], [2, 9, 9])
        self.assertIn(ipp.field(0x21, b"job-id", struct.pack(">I", 23)), requests[1])

    def test_accepted_job_not_confirmed(self):
        self.attrs["operations-supported"].append(9)
        for response in (self.job_response(7, "job-canceled-by-user"),
                         self.job_response(8, "aborted-by-system"),
                         self.job_response(9, "job-completed-with-errors"),
                         self.job_response(9, "job-completed-with-warnings"),
                         self.job_response(9, "job-completed-successfully", 24),
                         httpx.ReadTimeout("expired"), b"invalid"):
            with self.subTest(response=response), patch("asyncio.sleep"):
                self.send.reset_mock()
                self.send.side_effect = [self.send.return_value, response]
                self.check_job(generic.run(self.cfg, True), False)
                self.assertEqual(self.send.await_count, 2)

    def test_confirmation_respects_deadline(self):
        self.attrs["operations-supported"].append(9)
        with patch.object(generic, "remaining_timeout", side_effect=[6, 15, 0.1]):
            self.check_job(generic.run(self.cfg, True), False)
        self.send.assert_awaited_once()

    def test_changed_certificate_blocks_print(self):
        self.cfg.certificate_sha256 = "ab" * 32
        self.read.side_effect = ipp.CertificateChanged()
        with self.assertRaises(PrinterError) as err:
            generic.run(self.cfg, True)
        self.assertEqual(err.exception.code, "ippCertChanged")
        self.assertFalse(err.exception.uncertain)
        self.send.assert_not_awaited()


class RasterCompression(unittest.TestCase):
    def test_lossless_w8_boundaries(self):
        for row in [bytes(range(256)), b"a" * 129, b"\n" * 256, b"a" + b"b"*127 + b"c",
                    b"abc" * 100 + b"x"*256, bytes(range(129)) + b"z"*4]:
            encoded = bytearray()
            generic.compact_row(encoded, row)
            stream = iter(encoded)
            pixels = bytearray()
            for code in stream:
                self.assertNotEqual(code, 128)
                if code < 128:
                    pixels.extend([next(stream)] * (1 + code))
                else:
                    pixels.extend(next(stream) for _ in range(257 - code))
            self.assertEqual(pixels, row)


class Submission(unittest.IsolatedAsyncioTestCase):
    async def test_slow_print_response_uses_submission_timeout(self):
        import asyncio
        from label_printer.common import Trace

        requests = []
        async def receive(reader, writer):
            try:
                headers = await reader.readuntil(b"\r\n\r\n")
                size = int(headers.lower().split(b"content-length: ")[1].splitlines()[0])
                requests.append(await reader.readexactly(size))
                await asyncio.sleep(0.2)
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                await writer.drain()
            finally:
                writer.close()

        server = await asyncio.start_server(receive, "127.0.0.1", 0)
        async with server, ipp.printer_client(None, 0.1) as client:
            port = server.sockets[0].getsockname()[1]
            trace = Trace(SimpleNamespace(ip="127.0.0.1", port=port))
            reply = await ipp.exchange(client, "ipp", "localhost", port, "/ipp/print",
                                       "127.0.0.1", b"sample", submission=trace, timeout=2)
            self.assertEqual(trace.stage, "ippResponse")
            self.assertEqual(requests, [b"sample"])
            self.assertEqual(reply, b"ok")
