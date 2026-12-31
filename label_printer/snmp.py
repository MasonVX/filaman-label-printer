"""Read-only SNMPv1 for dedicated drivers and optional IPP media lookup."""
import re
import secrets
import socket
import time

from .common import PrinterError, remaining_timeout, bounded_sleep

# HOST-RESOURCES-MIB and Printer-MIB. All suffix arcs below fit in one octet.
FIELDS = tuple(
    (b"\x2b\x06\x01\x02\x01" + bytes(suffix), tag)
    for suffix, tag in [
        ((25, 3, 2, 1, 3, 1), 4),       # hrDeviceDescr
        ((25, 3, 5, 1, 1, 1), 2),       # hrPrinterStatus
        ((25, 3, 5, 1, 2, 1), 4),       # hrPrinterDetectedErrorState
        ((43, 8, 2, 1, 12, 1, 1), 4),   # prtInputMediaName
        ((43, 10, 2, 1, 4, 1, 1), 65),  # prtMarkerLifeCount
    ]
)
MEDIA_FIELDS = FIELDS[3:4]  # prtInputMediaName.1.1 only
DYMO_FIELDS = FIELDS[1:3]  # Only hrPrinterStatus.1 and hrPrinterDetectedErrorState.1
COMMUNITY = b"public"
ZERO = b"\x02\x01\x00"


def tlv(tag, data):
    n = len(data)
    length = bytes([n]) if n < 128 else b"\x82" + n.to_bytes(2, "big")
    return bytes([tag]) + length + data


def request(request_id, fields=FIELDS):
    bindings = b"".join(tlv(48, tlv(6, oid) + b"\x05\x00") for oid, _ in fields)
    pdu = tlv(2, request_id) + ZERO * 2 + tlv(48, bindings)
    return tlv(48, ZERO + tlv(4, COMMUNITY) + tlv(160, pdu))


class Reader:
    """Bounded BER reader for definite-length responses with fixed nesting."""
    def __init__(self, data):
        self.data = data

    def take(self, n):
        if len(self.data) < n:
            raise ValueError
        value, self.data = self.data[:n], self.data[n:]
        return value

    def read(self, tag):
        actual, size = self.take(2)
        if actual != tag:
            raise ValueError
        if size >= 128:
            if size not in (129, 130):
                raise ValueError
            size = int.from_bytes(self.take(size - 128), "big")
        return self.take(size)

    def number(self, tag=2):
        value = self.read(tag)
        if not 1 <= len(value) <= 5:
            raise ValueError
        return int.from_bytes(value, "big", signed=True)

    def last(self, tag):
        child = Reader(self.read(tag))
        if self.data:
            raise ValueError
        return child


def decode(data, request_id, fields=FIELDS):
    message = Reader(data).last(48)
    if message.number() != 0 or message.read(4) != COMMUNITY:
        raise ValueError
    response = message.last(162)
    if response.number() != int.from_bytes(request_id, "big"):
        raise ValueError
    if response.number() or response.number():
        raise PrinterError("snmp_objects")
    bindings = response.last(48)
    values = []
    for oid, tag in fields:
        item = Reader(bindings.read(48))
        if item.read(6) != oid:
            raise ValueError
        values.append(item.read(tag) if tag == 4 else item.number(tag))
        if item.data:
            raise ValueError
    if bindings.data:
        raise ValueError
    if fields == MEDIA_FIELDS:
        return values[0][:128].decode("ascii", "replace").strip(" \x00")
    if fields == DYMO_FIELDS:
        state, flags = values
        # The print server returns an empty OCTET STRING even when idle.
        if state not in range(1, 6) or len(flags) > 8:
            raise ValueError
        return dict(state=state, flags=flags.hex(), media="unknown",
                    ready=state == 3 and not any(flags))
    model, state, flags, media, count = values
    if model.strip(b" \x00").upper() != b"BROTHER QL-720NW":
        raise PrinterError("wrong_model")
    if state not in range(1, 6) or not 1 <= len(flags) <= 8 or not 0 <= count < 2**32:
        raise ValueError
    name = media.decode("ascii", "replace").strip(" \x00")[:80]
    match = re.match(r"^(\d{1,3})\s*(?:mm)?\s*[xX]\s*(\d{1,3})\s*mm\b", name, re.I)
    width = re.match(r"^(\d{1,3})\s*mm\b", name, re.I)
    return dict(model="Brother QL-720NW", state=state, flags=flags.hex(), stock=name,
                width=int(match[1]) if match else int(width[1]) if width else None,
                length=int(match[2]) if match else None, counter=count)


def read(ip, trace, timeout=4, *, fields=FIELDS):
    remaining_timeout(timeout)
    request_id = (secrets.randbelow(0x7f000000) + 0x01000000).to_bytes(4, "big")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(remaining_timeout(timeout))
            sock.connect((str(ip), 161))
            sock.settimeout(remaining_timeout(timeout))
            sock.send(request(request_id, fields))
            sock.settimeout(remaining_timeout(timeout))
            data = sock.recv(4096)
        if trace is not None:
            trace.received += len(data)
        return decode(data, request_id, fields)
    except ValueError as exc:
        raise PrinterError("snmp_invalid") from exc
    except TimeoutError:
        # A total budget expiry must propagate as a timeout.
        remaining_timeout(timeout)
        raise PrinterError("snmp_unavailable")
    except OSError as exc:
        raise PrinterError("snmp_unavailable") from exc


def check(config, stock, trace):
    info = read(config.ip, trace)
    compatible = info["width"] == stock.width and (
        info["length"] is None or info["length"] == stock.length)
    info["media"] = "unknown" if not info["width"] else "ready" if compatible else "mismatch"
    info["ready"] = compatible and info["state"] == 3 and not int(info["flags"], 16)
    return info


def monitor(config, trace, before):
    # A printer-wide counter cannot identify a specific user's label.
    deadline = time.monotonic() + 10
    current = before
    for _ in range(8):
        bounded_sleep(1)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        status = read(config.ip, trace, min(remaining, 3))
        current = status["counter"]
        if int(status["flags"], 16):
            raise PrinterError("unexpected_status", status)
        if current != before:
            break
    return {"confirmed": False, "counter_before": before, "counter_after": current}
