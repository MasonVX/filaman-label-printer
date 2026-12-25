"""Brother QL-720NW, 300 dpi, single-page raster jobs."""
import struct
import time
from typing import NamedTuple

from PIL import Image

from . import snmp
from .common import PrinterError, exchange, make_sample, read_packet, send_bytes


class Stock(NamedTuple):
    width: int
    length: int  # Zero in the protocol for continuous tape.
    pins: int
    lines: int
    right: int


# Brother Raster Command Reference, sections 2.3 and 2.4.
ROLLS = {
    "DK-11201": Stock(29, 90, 306, 991, 6),
    "DK-11208": Stock(38, 90, 413, 991, 12),
    "DK-11202": Stock(62, 100, 696, 1109, 12),
    "DK-22205": Stock(62, 0, 696, 1111, 12),  # 100 mm including two 35-dot margins
}
RASTER = b"\x1bia\x01"
QUERY = b"\x1biS"


def image_size(roll):
    stock = ROLLS[roll]
    return stock.lines, stock.pins


def sample(roll):
    stock = ROLLS[roll]
    return make_sample(roll, stock.width, stock.length or 100, image_size(roll))


def encode(image, roll):
    stock = ROLLS[roll]
    if image.size != image_size(roll) or image.mode != "1":
        raise PrinterError("wrong_size")
    # Portrait raster, rightmost dot first. White is zero on the wire.
    canvas = Image.new("1", (720, stock.lines), 1)
    canvas.paste(image.transpose(Image.Transpose.ROTATE_90).transpose(
        Image.Transpose.FLIP_LEFT_RIGHT), (stock.right, 0))
    data = canvas.tobytes().translate(bytes(range(255, -1, -1)))
    job = bytearray(bytes(200) + b"\x1b@" + RASTER)
    job += b"\x1biz" + struct.pack("<BBBBIBB", 0x4e if stock.length else 0x46,
                                  0x0b if stock.length else 0x0a, stock.width,
                                  stock.length, stock.lines, 0, 0)
    # Auto-cut one page, cut at end, normal resolution, then PackBits.
    job += b"\x1biM\x40\x1biA\x01\x1biK\x08\x1bid"
    job += struct.pack("<H", 0 if stock.length else 35) + b"M\x02"
    for i in range(0, len(data), 90):
        row = data[i:i+90]
        # One literal block of 90 bytes or a zero-raster command.
        job += b"g\x00\x5b\x59" + row if any(row) else b"Z"
    job += b"\x1a"
    return bytes(job)


def parse(packet, roll):
    if packet[:5] != b"\x80\x20B47":
        raise PrinterError("wrong_model")
    stock = ROLLS[roll]
    first, second, width, kind = packet[8:12]
    length, state, phase = packet[17:20]
    match = (kind, width, length) == (0x4b if stock.length else 0x4a, stock.width, stock.length)
    media = "ready" if match else "mismatch"
    if second & 16:
        media = "cover_open"
    elif first & 4:
        media = "jammed"
    elif first & 2:
        media = "empty"
    elif first & 1 or not kind:
        media = "missing"
    return dict(ready=not (first or second or state or phase) and match,
                state=state, phase=phase, media=media, errors=[first, second],
                width=width, length=length)


def run(config, printing=False, image=None):
    roll = config.roll
    if printing:
        payload = encode(sample(roll) if image is None else image, roll)
    if getattr(config, "snmp", False):
        return exchange(config, payload if printing else None, communicate,
                        before=check_snmp, after=snmp.monitor)
    return exchange(config, payload if printing else None, communicate)


def check_snmp(config, trace):
    return snmp.check(config, ROLLS[config.roll], trace)


def communicate(conn, config, payload, trace):
    roll = config.roll
    # Explicit opt-in only. Never resend a timed-out job in another mode.
    if getattr(config, "raw_only", False) or getattr(config, "snmp", False):
        if payload is None:
            return {"tcp_only": True, "ready": None}
        trace.step("send_label")
        send_bytes(conn, payload, trace, label=True)
        return {"confirmed": False, "message": "Data sent. Printing is unconfirmed."}
    trace.step("send_query")
    send_bytes(conn, RASTER + QUERY, trace)
    trace.step("wait_status")
    info = parse(read_packet(conn, time.monotonic() + 5, trace), roll)
    trace.step("check_status")
    if info["state"] not in (0, 2):
        raise PrinterError("unexpected_status", info)
    if payload is None:
        return info
    if not info["ready"]:
        raise PrinterError("roll_mismatch" if info["media"] == "mismatch" else "not_ready", info)
    trace.step("send_label")
    send_bytes(conn, payload, trace, label=True)
    trace.step("wait_completion")
    deadline = time.monotonic() + 20
    while True:
        reply = parse(read_packet(conn, deadline, trace), roll)
        if any(reply["errors"]) or reply["state"] not in (1, 5, 6):
            raise PrinterError("unexpected_status", reply)
        if reply["state"] == 1:
            return {"confirmed": True, "message": "Printer reported completion."}
