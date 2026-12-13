import ipaddress
import unittest
from unittest.mock import patch


from vyos import dns_filter_history as history


def varint(value):
    encoded = bytearray()
    while value > 0x7f:
        encoded.append((value & 0x7f) | 0x80)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def field(number, wire_type, value):
    key = varint((number << 3) | wire_type)
    if wire_type == 0:
        return key + varint(value)
    return key + varint(len(value)) + value


def blocked_response(policy='frontier-hagezi', rcode=3, tagged=True):
    question = field(1, 2, b'ads.example.') + field(2, 0, 1)
    response = field(1, 0, rcode) + field(3, 2, policy.encode()) + field(10, 0, 3)
    if tagged:
        response += field(4, 2, b'frontier-dns-block')
    return b''.join((
        field(1, 0, 2),
        field(6, 2, ipaddress.ip_address('192.0.2.129').packed),
        field(9, 0, 1_700_000_000),
        field(12, 2, question),
        field(13, 2, response),
    ))


class DNSFilterHistoryTests(unittest.TestCase):
    def test_parse_owned_nxdomain_and_mask_client(self):
        event = history.parse_response(blocked_response())
        self.assertEqual(event, {
            'timestamp': 1_700_000_000,
            'qname': 'ads.example',
            'qtype': 1,
            'policy': 'hagezi',
            'client': '192.0.2.0/24',
        })

    def test_ignore_unrelated_response_classes(self):
        self.assertIsNone(history.parse_response(blocked_response(rcode=0)))
        self.assertIsNone(history.parse_response(blocked_response('other-policy')))
        self.assertIsNone(history.parse_response(blocked_response('frontier-allow')))
        self.assertIsNone(history.parse_response(blocked_response(tagged=False)))

    def test_event_ring_expires_and_counts_overflow(self):
        ring = history.EventRing(maximum=2, max_age=10)
        ring.add({'qname': 'one'}, now=100)
        ring.add({'qname': 'two'}, now=105)
        ring.add({'qname': 'three'}, now=106)
        snapshot = ring.snapshot(now=106)
        self.assertEqual(snapshot['dropped'], 1)
        self.assertEqual([item['qname'] for item in snapshot['events']], ['three', 'two'])
        self.assertEqual(ring.snapshot(now=120)['events'], [])

    def test_reject_malformed_protobuf_varints_and_truncated_fields(self):
        with self.assertRaises(ValueError):
            history.parse_response(b'\x80')
        with self.assertRaises(ValueError):
            history.parse_response(b'\x0a\x05x')
        with self.assertRaises(ValueError):
            history.parse_response(b'\x08' + b'\xff' * 9 + b'\x02')
        with self.assertRaises(ValueError):
            history.parse_response(bytes(history.MAX_FRAME + 1))

    def test_idle_housekeeping_removes_expired_events_from_memory(self):
        ring = history.EventRing(max_age=10)
        ring.add({'qname': 'expired'}, now=100)
        ring.add({'qname': 'recent'}, now=109)
        with patch.object(history.time, 'monotonic', return_value=110):
            ring.expire()
        self.assertEqual([item['qname'] for item in ring._events], ['recent'])

    def test_distinguishes_local_drops_from_unknown_exporter_loss(self):
        ring = history.EventRing()
        ring.record_drop()
        snapshot = ring.snapshot()
        self.assertEqual(snapshot['dropped'], 1)
        self.assertIsNone(snapshot['exporter_dropped'])


if __name__ == '__main__':
    unittest.main()
