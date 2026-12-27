import socket
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from label_printer import dymo450, snmp
from label_printer.common import PrinterError


def response(state=3, flags=b"", index=1):
    # Reproduce the print server's empty error string and index 1 status.
    field = snmp.tlv
    def binding(column, value):
        oid = bytes([43, 6, 1, 2, 1, 25, 3, 5, 1, column, index])
        return field(48, field(6, oid) + value)
    items = binding(1, field(2, bytes([state]))) + binding(2, field(4, flags))
    pdu = field(2, b"\x01\0\0\0") + snmp.ZERO * 2 + field(48, items)
    return field(48, snmp.ZERO + field(4, b"public") + field(162, pdu))


class Dymo450Tests(unittest.TestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(ip="192.168.10.8", port=9100, roll="99010")
        self.udp = self.enterContext(patch.object(socket, "socket")).return_value.__enter__.return_value
        self.tcp = self.enterContext(patch.object(socket, "create_connection"))
        self.enterContext(patch.object(snmp.secrets, "randbelow", return_value=0))

        self.sleep = self.enterContext(patch.object(dymo450, "bounded_sleep"))

    def test_alternating_status_allows_one_write(self):
        self.udp.recv.side_effect = [response(), response(2), response()]
        self.assertTrue(dymo450.run(self.cfg)["ready"])
        result = dymo450.run(self.cfg, True)
        self.assertEqual(result["diagnostics"]["snmp_states"], [2, 3])
        self.sleep.assert_called_once_with(1)
        self.tcp.return_value.__enter__.return_value.sendall.assert_called_once()
        self.assertFalse(result["confirmed"])

    def test_unknown_stops_on_reported_error(self):
        self.udp.recv.side_effect = [response(2, flags=b"\x40"), response()]
        with self.assertRaises(PrinterError):
            dymo450.run(self.cfg, True)
        self.sleep.assert_not_called()
        self.tcp.assert_not_called()

    def test_third_status_observation_can_be_idle(self):
        self.udp.recv.side_effect = [response(2), response(2), response()]
        status = dymo450.run(self.cfg)
        self.assertTrue(status["ready"])
        self.assertEqual(status["diagnostics"]["snmp_states"], [2, 2, 3])
        self.tcp.assert_not_called()

    def test_idle_then_power_off_between_check_and_print(self):
        self.udp.recv.side_effect = [response()] + [response(2)] * 3
        self.assertTrue(dymo450.run(self.cfg)["ready"])
        self.udp.connect.assert_called_once_with((self.cfg.ip, 161))
        packet = self.udp.send.call_args.args[0]
        self.assertEqual(packet.count(bytes([43, 6, 1, 2, 1])), 2)
        with self.assertRaises(PrinterError) as error:
            dymo450.run(self.cfg, True)
        self.assertEqual(error.exception.code, "not_ready")
        self.assertEqual(error.exception.status["state"], 2)
        self.assertEqual(error.exception.diagnostics["snmp_states"], [2, 2, 2])
        self.tcp.assert_not_called()

    def test_block_invalid_busy_and_error(self):
        for reply in [response(1), response(4), response(5), response(flags=b"\x40"),
                      response(6), response(index=2), b"", TimeoutError()]:
            self.udp.recv.side_effect = [reply]
            with self.assertRaises(PrinterError) as error:
                dymo450.run(self.cfg, True)
            self.assertFalse(error.exception.uncertain)
        self.tcp.assert_not_called()

    def test_single_unconfirmed_job(self):
        self.udp.recv.return_value = response()
        result = dymo450.run(self.cfg, True)
        self.assertFalse(result["confirmed"])
        self.tcp.assert_called_once_with((self.cfg.ip, 9100), timeout=4)
        conn = self.tcp.return_value.__enter__.return_value
        conn.sendall.assert_called_once_with(dymo450.encode(dymo450.sample("99010"), "99010"))
        conn.recv.assert_not_called()
        self.udp.send.assert_called_once()

    def test_failed_write_is_uncertain_and_never_retried(self):
        self.udp.recv.return_value = response(flags=b"\0")
        conn = self.tcp.return_value.__enter__.return_value
        conn.sendall.side_effect = TimeoutError()
        with self.assertRaises(PrinterError) as error:
            dymo450.run(self.cfg, True)
        self.assertTrue(error.exception.uncertain)
        conn.sendall.assert_called_once()

    def test_11354_feeds_short_edge_and_preserves_preview_orientation(self):
        image = Image.new("1", dymo450.image_size("11354"), 1)
        self.assertEqual(image.size, (672, 319))
        image.putpixel((0, 0), 0)
        image.putpixel((671, 1), 0)
        data = dymo450.encode(image, "11354")
        header = b"\x1bh\x1be\x1bL" + (437).to_bytes(2, "big") + b"\x1bB\0\x1bD\x54"
        first = b"\x16\x80" + bytes(83)
        second = b"\x16" + bytes(83) + b"\x01"
        blank = b"\x16" + bytes(84)
        self.assertEqual(data, header + first + second + blank * 317 + b"\x1bE")

    def test_address_rolls_keep_their_rotation(self):
        for roll, stride, limit in [("99010", 42, 1110), ("99012", 54, 1110), ("99014", 80, 1252)]:
            image = Image.new("1", dymo450.image_size(roll), 1)
            image.putpixel((0, image.height-1), 0)
            data = dymo450.encode(image, roll)
            header = b"\x1bh\x1be\x1bL" + limit.to_bytes(2, "big") + b"\x1bB\0\x1bD" + bytes([stride])
            first = b"\x16\x80" + bytes(stride-1)
            blank = b"\x16" + bytes(stride)
            self.assertEqual(data, header + first + blank * (image.width-1) + b"\x1bE")
