import socket
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from label_printer import brother
from label_printer.common import PrinterError


def packet(state=0, width=29, length=90, media=0x4b, model=0x37, error=0):
    data = bytearray(32)
    data[:5] = bytes([128, 32, 66, 52, model])
    data[8:12] = bytes([error, 0, width, media])
    data[17:19] = bytes([length, state])
    return bytes(data)


class BrotherTests(unittest.TestCase):
    def setUp(self):
        self.config = SimpleNamespace(ip="192.168.10.8", port=9100, roll="DK-11201")
        connection = patch.object(socket, "create_connection")
        self.connect = connection.start()
        self.addCleanup(connection.stop)
        self.conn = self.connect.return_value.__enter__.return_value

    def test_fragmented_status(self):
        data = packet()
        self.conn.recv.side_effect = [data[:7], data[7:]]
        self.assertTrue(brother.run(self.config)["ready"])
        self.conn.sendall.assert_called_once_with(b"\x1bia\x01\x1biS")

    def test_no_print_for_other_model_stock_or_error(self):
        for data in [packet(model=54), packet(width=38), packet(media=74),
                     packet(error=16), packet(error=4), b"", TimeoutError()]:
            with self.subTest(data=data):
                self.conn.reset_mock()
                self.conn.recv.side_effect = [data]
                with self.assertRaises(PrinterError) as err:
                    brother.run(self.config, True)
                self.assertFalse(err.exception.uncertain)
                self.assertEqual(self.conn.sendall.call_count, 1)

    def test_wait_for_completion(self):
        self.conn.recv.side_effect = [packet(), packet(6), packet(5), packet(1)]
        brother.run(self.config, True)
        self.assertEqual(self.conn.recv.call_count, 4)
        self.assertEqual(self.conn.sendall.call_count, 2)

    def test_uncertain_job_is_not_repeated(self):
        for data in [packet(2), b"", TimeoutError()]:
            self.conn.reset_mock()
            self.conn.recv.side_effect = [packet(), data]
            with self.assertRaises(PrinterError) as err:
                brother.run(self.config, True)
            self.assertTrue(err.exception.uncertain)
            self.assertEqual(self.conn.sendall.call_count, 2)

    def test_all_stock_profiles(self):
        for roll, width, length, lines, pins in [
                ("DK-11201", 29, 90, 991, 306), ("DK-11208", 38, 90, 991, 413),
                ("DK-11202", 62, 100, 1109, 696), ("DK-22205", 62, 0, 1111, 696)]:
            with self.subTest(roll=roll):
                sample = brother.sample(roll)
                self.assertEqual(sample.size, (lines, pins))
                info = packet(width=width, length=length, media=75 if length else 74)
                self.assertTrue(brother.parse(info, roll)["ready"])
                job = brother.encode(sample, roll)
                header = job.index(b"\x1biz") + 3
                self.assertEqual(job[header+1:header+4], bytes([11 if length else 10, width, length]))
                self.assertEqual(int.from_bytes(job[header+4:header+8], "little"), lines)
                self.assertIn(b"\x1bid" + bytes([0 if length else 35, 0]), job)
                offset = job.index(b"M\x02") + 2
                for _ in range(lines):
                    if job[offset] == 90:
                        offset += 1
                    else:
                        self.assertEqual(job[offset:offset+4], b"g\x00\x5b\x59")
                        offset += 94
                self.assertEqual(job[offset:], b"\x1a")

    def test_orientation_and_offset(self):
        image = Image.new("1", (991, 306), 1)
        image.putpixel((990, 305), 0)
        data = brother.encode(image, "DK-11201").split(b"M\x02", 1)[1]
        self.assertEqual(data, b"g\x00\x5b\x59\x02" + bytes(89) + b"Z"*990 + b"\x1a")

    def test_connection_diagnostics(self):
        import errno
        for error, name in [(TimeoutError(), None),
                            (ConnectionRefusedError(errno.ECONNREFUSED, "refused"), "ECONNREFUSED")]:
            self.connect.side_effect = error
            with self.assertRaises(PrinterError) as caught:
                brother.run(self.config)
            trace = caught.exception.diagnostics
            self.assertEqual(trace["stage"], "connect")
            self.assertEqual(trace["network_error"], name)
            self.assertEqual(trace["received"], 0)
            self.assertFalse(trace["print_started"])
            self.conn.sendall.assert_not_called()

    def test_incomplete_status_diagnostics(self):
        self.conn.recv.side_effect = [packet()[:12], TimeoutError()]
        with self.assertRaises(PrinterError) as caught:
            brother.run(self.config, True)
        trace = caught.exception.diagnostics
        self.assertEqual(trace["stage"], "wait_status")
        self.assertEqual(trace["received"], 12)
        self.assertEqual([s["stage"] for s in trace["steps"]], ["connect", "send_query"])
        self.assertFalse(trace["print_started"])
        self.assertFalse(caught.exception.uncertain)

    def test_confirmation_diagnostics(self):
        self.conn.recv.side_effect = [packet(), packet(6), TimeoutError()]
        with self.assertRaises(PrinterError) as caught:
            brother.run(self.config, True)
        trace = caught.exception.diagnostics
        self.assertEqual(trace["stage"], "wait_completion")
        self.assertEqual(trace["received"], 64)
        self.assertTrue(trace["print_started"])
        self.assertTrue(caught.exception.uncertain)

    def test_raw_check_only_connects(self):
        self.config.raw_only = True
        result = brother.run(self.config)
        self.assertTrue(result["tcp_only"])
        self.assertIsNone(result["ready"])
        self.conn.sendall.assert_not_called()
        self.conn.recv.assert_not_called()
        self.assertFalse(result["diagnostics"]["print_started"])

    def test_raw_sends_one_unconfirmed_job(self):
        self.config.raw_only = True
        image = brother.sample(self.config.roll)
        result = brother.run(self.config, True, image)
        self.conn.sendall.assert_called_once_with(brother.encode(image, self.config.roll))
        self.conn.recv.assert_not_called()
        self.assertFalse(result["confirmed"])
        self.assertEqual([x["stage"] for x in result["diagnostics"]["steps"]],
                         ["connect", "send_label"])

    def test_raw_send_failure_is_not_retried(self):
        self.config.raw_only = True
        self.conn.sendall.side_effect = TimeoutError()
        with self.assertRaises(PrinterError) as caught:
            brother.run(self.config, True)
        self.assertTrue(caught.exception.uncertain)
        self.conn.sendall.assert_called_once()
