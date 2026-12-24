"""One-label DYMO transport tests. No connections to a real printer."""
import struct
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import call, patch

from PIL import Image

from label_printer import dymo

CONFIG = SimpleNamespace(ip="192.168.10.5", port=9100, roll="99010")
LOCK = b"\x1bA\x01"
STATUS = b"\x1bA\x00"


def reply(state=0, job=0, head=0, bay=8):
    data = bytearray(32)
    data[0] = state
    data[1:5] = job.to_bytes(4, "little")
    data[8] = head
    data[10] = bay
    return bytes(data)


class RasterTests(unittest.TestCase):
    def test_header_orientation_bit_polarity_and_padding(self):
        image = Image.new("1", (2, 9), 1)
        image.putpixel((0, 8), 0)
        image.putpixel((1, 0), 0)
        expected = bytes.fromhex(
            "1b73 78563412 1b65 1b69 1b4c0000 1b6e0100 "
            "1b440102 02000000 10000000 8000 0080 1b47 1b45 1b51"
        )
        self.assertEqual(dymo.encode(image, 0x12345678), expected)

    def test_printable_samples(self):
        for roll in dymo.ROLLS:
            with self.subTest(roll=roll):
                sample = dymo.sample(roll)
                self.assertEqual(sample.getextrema(), (0, 255))
                payload = dymo.encode(sample, 1)
                lines, dots = struct.unpack_from("<II", payload, 22)
                self.assertLessEqual(dots, 672)
                self.assertEqual(lines, sample.width)
                self.assertEqual(dots, (sample.height + 7) // 8 * 8)
                self.assertEqual(len(payload), 30 + lines * dots // 8 + 6)

    def test_oversize_or_nonbinary_rejected(self):
        for image in [Image.new("1", (1, 673)), Image.new("L", (1, 20))]:
            with self.assertRaises(ValueError):
                dymo.encode(image, 1)


class TransportTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(socket, "create_connection")
        self.connect = patcher.start()
        self.addCleanup(patcher.stop)
        self.conn = self.connect.return_value.__enter__.return_value

    def test_fragmented_status_only(self):
        data = reply(bay=7)
        self.conn.recv.side_effect = [data[:1], data[1:16], data[16:]]
        info = dymo.run(CONFIG)
        self.connect.assert_called_once_with((CONFIG.ip, CONFIG.port), timeout=4)
        self.conn.sendall.assert_called_once_with(STATUS)
        self.assertTrue(info["ready"])
        self.assertEqual(info["media"], "low")

    def test_print_supplied_image_once(self):
        self.conn.recv.side_effect = [reply(), reply(state=1, job=12)]
        image = Image.new("1", dymo.image_size(CONFIG.roll), 1)
        image.putpixel((20, 40), 0)
        with patch.object(dymo.secrets, "randbelow", return_value=11):
            result = dymo.run(CONFIG, True, image)
        self.assertEqual(result["job"], 12)
        self.assertEqual(self.conn.sendall.call_args_list, [
            call(LOCK), call(dymo.encode(image, 12)), call(STATUS)])

    def test_wrong_size_rejected_before_connection(self):
        with self.assertRaises(dymo.PrinterError):
            dymo.run(CONFIG, True, dymo.sample("99012"))
        self.connect.assert_not_called()

    def test_invalid_or_busy_status_never_sends_print_or_unlock(self):
        for packet in [reply(state=5), reply(job=777), reply(head=9),
                       reply(bay=255), TimeoutError(), b""]:
            with self.subTest(packet=packet):
                self.conn.reset_mock()
                self.conn.recv.side_effect = [packet]
                with self.assertRaises(dymo.PrinterError):
                    dymo.run(CONFIG, True)
                self.conn.sendall.assert_called_once_with(LOCK)

    def test_empty_roll_and_overheat_release_lock(self):
        for packet in [reply(bay=5), reply(head=1), reply(bay=9)]:
            self.conn.reset_mock()
            self.conn.recv.side_effect = [packet]
            with self.assertRaisesRegex(dymo.PrinterError, "not ready"):
                dymo.run(CONFIG, True)
            self.assertEqual(self.conn.sendall.call_args_list, [call(LOCK), call(b"\x1bQ")])

    def test_lost_reply_or_reported_error_never_retries(self):
        for packet in [TimeoutError(), reply(state=2), reply(bay=9), b""]:
            self.connect.reset_mock()
            self.conn.recv.side_effect = [reply(), packet]
            with self.assertRaisesRegex(dymo.PrinterError, "Print outcome unknown"):
                dymo.run(CONFIG, True)
            self.assertEqual(self.connect.call_count, 1)
            self.assertEqual(self.conn.sendall.call_count, 3)

    def test_partial_send_never_retries(self):
        self.conn.recv.side_effect = [reply()]
        self.conn.sendall.side_effect = [None, BrokenPipeError()]
        with self.assertRaisesRegex(dymo.PrinterError, "Print outcome unknown"):
            dymo.run(CONFIG, True)
        self.assertEqual(self.connect.call_count, 1)
        self.assertEqual(self.conn.sendall.call_count, 2)
