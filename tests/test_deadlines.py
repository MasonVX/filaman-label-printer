import socket
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from label_printer import brother, dymo, snmp
from label_printer.common import deadline_at, remaining_timeout, PrinterError
from test_brother import packet
from test_dymo import reply


class DeadlineTests(unittest.TestCase):
    def test_expired_budget_never_connects(self):
        config = SimpleNamespace(ip="192.168.10.8", port=9100, roll="DK-11201")
        with patch.object(socket, "create_connection") as connect:
            with deadline_at(time.monotonic() - 1), self.assertRaises(PrinterError) as caught:
                brother.run(config, True)
        connect.assert_not_called()
        self.assertEqual(caught.exception.code, "timeout")
        self.assertFalse(caught.exception.uncertain)

    def test_expiry_before_label_is_not_an_uncertain_print(self):
        config = SimpleNamespace(ip="192.168.10.8", port=9100, roll="DK-11201")
        clock = [100.0]
        with patch("label_printer.common.time.monotonic", side_effect=lambda: clock[0]), \
                patch.object(socket, "create_connection") as connect:
            conn = connect.return_value.__enter__.return_value

            def receive(_):
                clock[0] = 102
                return packet()

            conn.recv.side_effect = receive
            with deadline_at(101), self.assertRaises(PrinterError) as caught:
                brother.run(config, True)
        self.assertFalse(caught.exception.uncertain)
        self.assertEqual(conn.sendall.call_count, 1)

    def test_wakeup_cannot_exceed_budget(self):
        config = SimpleNamespace(ip="192.168.10.8", port=9100, roll="99010")
        with patch("label_printer.common.time.monotonic", return_value=100), \
                patch("label_printer.common.time.sleep") as sleep, \
                patch.object(socket, "create_connection") as connect:
            conn = connect.return_value.__enter__.return_value
            conn.recv.return_value = reply(state=4)
            with deadline_at(101), self.assertRaises(PrinterError) as caught:
                dymo.run(config, True)
        sleep.assert_called_once_with(1)
        self.assertEqual(caught.exception.code, "timeout")
        self.assertFalse(caught.exception.uncertain)
        conn.sendall.assert_called_once_with(b"\x1bA\x01")

    def test_snmp_expired_budget_does_not_open_socket(self):
        with patch.object(socket, "socket") as sock:
            with deadline_at(time.monotonic() - 1), self.assertRaises(TimeoutError):
                snmp.read("192.168.10.8", SimpleNamespace(received=0))
        sock.assert_not_called()

    def test_nested_budget_restores_context(self):
        with deadline_at(time.monotonic() + 10):
            with deadline_at(time.monotonic() - 1), self.assertRaises(TimeoutError):
                remaining_timeout(5)
            self.assertEqual(remaining_timeout(5), 5)
        self.assertEqual(remaining_timeout(5), 5)
