import socket
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from label_printer import brother, snmp
from label_printer.common import PrinterError


def response(request_id, stock=b'62mm / 2.4"', state=3, flags=b'\0',
             counter=398, model=b'Brother QL-720NW', error=0):
    # Fixed instance IDs from the QL-720NW. Use long-form BER lengths like Net-SNMP.
    def field(tag, data):
        return bytes([tag, 130, 0, len(data)]) + data

    def binding(oid, tag, data):
        return field(48, field(6, bytes([43, 6, 1, 2, 1, *oid])) + field(tag, data))

    items = (binding([25, 3, 2, 1, 3, 1], 4, model) +
             binding([25, 3, 5, 1, 1, 1], 2, bytes([state])) +
             binding([25, 3, 5, 1, 2, 1], 4, flags) +
             binding([43, 8, 2, 1, 12, 1, 1], 4, stock) +
             binding([43, 10, 2, 1, 4, 1, 1], 65, counter.to_bytes(4, "big")))
    pdu = field(2, request_id) + field(2, bytes([error])) + field(2, b'\0') + field(48, items)
    return field(48, field(2, b'\0') + field(4, b'public') + field(162, pdu))


class SnmpTests(unittest.TestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(ip="192.168.10.8", port=9100, roll="DK-22205", snmp=True)
        self.rid = b'\x01\0\0\0'
        self.udp = self.enterContext(patch.object(socket, 'socket')).return_value.__enter__.return_value
        self.tcp = self.enterContext(patch.object(socket, 'create_connection'))
        self.enterContext(patch.object(snmp.secrets, 'randbelow', return_value=0))
        self.enterContext(patch.object(snmp.time, 'sleep'))

    def test_media_name_only(self):
        field = snmp.tlv
        oid = bytes([43, 6, 1, 2, 1, 43, 8, 2, 1, 12, 1, 1])
        binding = field(48, field(6, oid) + field(4, b"29 x 90 mm"))
        pdu = field(2, self.rid) + snmp.ZERO * 2 + field(48, binding)
        self.udp.recv.return_value = field(48, snmp.ZERO + field(4, b"public") + field(162, pdu))
        self.assertEqual(snmp.read(self.cfg.ip, None, 1, fields=snmp.MEDIA_FIELDS), "29 x 90 mm")
        request = self.udp.send.call_args.args[0]
        self.assertIn(oid, request)
        self.assertEqual(request.count(bytes([43, 6, 1, 2, 1])), 1)

    def test_device_observations(self):
        self.udp.recv.return_value = response(self.rid)
        result = brother.run(self.cfg)
        self.tcp.assert_not_called()
        self.udp.connect.assert_called_once_with((self.cfg.ip, 161))
        self.assertEqual(self.udp.send.call_args.args[0], snmp.request(self.rid))
        self.assertTrue(result['ready'])
        self.assertEqual((result['state'], result['flags'], result['counter']), (3, '00', 398))
        self.assertEqual(result['width'], 62)
        self.assertIsNone(result['length'])
        self.assertNotIn('public', str(result['diagnostics']))

    def test_block_before_tcp(self):
        for result in [response(self.rid, state=4), response(self.rid, flags=b'\x80'),
                       response(self.rid, stock=b'29mm / 1.1"'),
                       response(self.rid, stock=b'62 x 100 mm'), response(self.rid, stock=b'?'),
                       response(self.rid, model=b'Other'), response(self.rid, error=2),
                       response(b'\x01\0\0\x01'), response(self.rid)[:-1], TimeoutError()]:
            self.udp.recv.side_effect = [result]
            with self.assertRaises(PrinterError) as caught:
                brother.run(self.cfg, True)
            self.assertFalse(caught.exception.uncertain)
            self.tcp.assert_not_called()

    def test_print_counter_is_indirect(self):
        self.udp.recv.side_effect = [response(self.rid), response(self.rid, counter=399)]
        result = brother.run(self.cfg, True)
        self.assertEqual((result['counter_before'], result['counter_after']), (398, 399))
        self.assertFalse(result['confirmed'])
        conn = self.tcp.return_value.__enter__.return_value
        conn.sendall.assert_called_once()
        conn.recv.assert_not_called()

    def test_missing_post_print_reply_is_uncertain(self):
        self.udp.recv.side_effect = [response(self.rid), TimeoutError()]
        with self.assertRaises(PrinterError) as caught:
            brother.run(self.cfg, True)
        self.assertTrue(caught.exception.uncertain)
        self.assertEqual(caught.exception.diagnostics['stage'], 'snmp_counter')
        self.tcp.return_value.__enter__.return_value.sendall.assert_called_once()

    def test_stalled_counter_no_resend(self):
        self.udp.recv.return_value = response(self.rid)
        result = brother.run(self.cfg, True)
        self.assertFalse(result['confirmed'])
        self.assertEqual(result['counter_after'], 398)
        self.tcp.return_value.__enter__.return_value.sendall.assert_called_once()
