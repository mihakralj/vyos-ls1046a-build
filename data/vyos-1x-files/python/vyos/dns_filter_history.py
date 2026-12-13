import collections
import ipaddress
import re
import threading
import time


MAX_FRAME = 65_535
MAX_EVENTS = 1_024
MAX_AGE = 15 * 60
MAX_HISTORY_REPLY = 320 * 1024
_POLICY_ID = re.compile(r'frontier-[a-z0-9][a-z0-9-]{0,31}\Z')


def _read_varint(data, offset):
    value = 0
    shift = 0
    while offset < len(data) and shift < 70:
        byte = data[offset]
        offset += 1
        if shift == 63 and byte > 1:
            raise ValueError('Overflowing protobuf varint')
        value |= (byte & 0x7f) << shift
        if byte < 0x80:
            return value, offset
        shift += 7
    raise ValueError('Malformed protobuf varint')


def _fields(data):
    offset = 0
    while offset < len(data):
        key, offset = _read_varint(data, offset)
        number, wire_type = key >> 3, key & 7
        if not 0 < number < (1 << 29):
            raise ValueError('Invalid protobuf field number')
        if wire_type == 0:
            value, offset = _read_varint(data, offset)
        elif wire_type == 1:
            end = offset + 8
            if end > len(data):
                raise ValueError('Truncated protobuf fixed64 value')
            value, offset = data[offset:end], end
        elif wire_type == 2:
            length, offset = _read_varint(data, offset)
            end = offset + length
            if end > len(data):
                raise ValueError('Truncated protobuf field')
            value, offset = data[offset:end], end
        elif wire_type == 5:
            end = offset + 4
            if end > len(data):
                raise ValueError('Truncated protobuf fixed32 value')
            value, offset = data[offset:end], end
        else:
            raise ValueError('Unsupported protobuf wire type')
        yield number, wire_type, value


def _text(value):
    return value.decode('ascii', 'strict')


def _nested_fields(data, wanted):
    return {number: value for number, wire_type, value in _fields(data)
            if wanted.get(number) == wire_type}


def _mask_address(value):
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    bits = 24 if address.version == 4 else 56
    return str(ipaddress.ip_network((address, bits), strict=False))


def parse_response(data):
    """Decode only Recursor responses containing an owned RPZ NXDOMAIN hit."""
    if not 0 < len(data) <= MAX_FRAME:
        raise ValueError('Invalid protobuf message length')
    message = _nested_fields(data, {1: 0, 6: 2, 9: 0, 12: 2, 13: 2})
    if message.get(1) != 2 or not isinstance(message.get(13), bytes):
        return None
    response = {}
    tagged = False
    for number, wire_type, value in _fields(message[13]):
        if number == 4 and wire_type == 2 and value == b'frontier-dns-block':
            tagged = True
        elif (number, wire_type) in ((1, 0), (3, 2), (5, 0), (10, 0)):
            response[number] = value
    policy = response.get(3)
    if (response.get(1) != 3 or response.get(10) != 3
            or not isinstance(policy, bytes) or not tagged):
        return None
    policy_name = _text(policy)
    if (policy_name == 'frontier-allow'
            or not _POLICY_ID.fullmatch(policy_name)):
        return None
    question = _nested_fields(message.get(12, b''), {1: 2, 2: 0})
    qname = question.get(1)
    if not isinstance(qname, bytes):
        return None
    qname = _text(qname).rstrip('.').lower()
    if not qname or len(qname) > 253:
        return None
    qname = ''.join(char if ' ' < char < '\x7f' and char != '\\' else f'\\{ord(char):03d}'
                    for char in qname)
    raw_client = message.get(6)
    client = _mask_address(raw_client) if isinstance(raw_client, bytes) and len(raw_client) in (4, 16) else None
    now = int(time.time())
    timestamp = response.get(5, message.get(9, now))
    if not 0 <= timestamp <= now + 60:
        timestamp = now
    qtype = question.get(2, 0)
    return {
        'timestamp': timestamp,
        'qname': qname,
        'qtype': qtype if 1 <= qtype <= 65_535 else None,
        'policy': policy_name.removeprefix('frontier-'),
        'client': client,
    }


class EventRing:
    def __init__(self, maximum=MAX_EVENTS, max_age=MAX_AGE):
        self._events = collections.deque(maxlen=maximum)
        self._lock = threading.Lock()
        self._max_age = max_age
        self._dropped = 0

    def add(self, event, now=None):
        if event is None:
            return
        with self._lock:
            timestamp = time.monotonic() if now is None else now
            self._expire(timestamp)
            if len(self._events) == self._events.maxlen:
                self._dropped += 1
            self._events.append({**event, '_received_at': timestamp})

    def record_drop(self):
        with self._lock:
            self._dropped += 1

    def _expire(self, now):
        cutoff = now - self._max_age
        while self._events and self._events[0]['_received_at'] <= cutoff:
            self._events.popleft()

    def expire(self):
        with self._lock:
            self._expire(time.monotonic())

    def snapshot(self, count=20, now=None):
        if not 1 <= count <= 200:
            raise ValueError('Invalid history count')
        with self._lock:
            self._expire(time.monotonic() if now is None else now)
            events = list(self._events)[-count:]
            events.reverse()
            return {'version': 1, 'available': True, 'dropped': self._dropped,
                    'exporter_dropped': None,
                    'events': [{key: value for key, value in event.items()
                                if key != '_received_at'} for event in events]}
