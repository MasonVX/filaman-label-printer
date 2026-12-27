"""LabelWriter 450 Turbo via DYMO Print Server (450 Technical Reference, pp. 8–19)."""
from . import snmp
from .common import PrinterError, bounded_sleep, dots, exchange, make_sample, send_bytes
from .dymo import ROLLS as SHARED_ROLLS, raster_data

ROLLS = {**SHARED_ROLLS, "11354": (32, 57)}


def image_size(roll):
    height, length = ROLLS[roll]
    return dots(length - 14), dots(height)


def sample(roll):
    return make_sample(roll, *ROLLS[roll], image_size(roll))


def encode(image, roll):
    if image.mode != "1" or image.size != image_size(roll):
        raise PrinterError("wrong_size")
    pins, data = raster_data(image)
    stride = pins // 8
    # 300 x 300 dpi, normal density. Allow extra travel for gap detection.
    limit = dots(ROLLS[roll][1] + 5)
    header = (b"\x1bh\x1be\x1bL" + limit.to_bytes(2, "big")
              + b"\x1bB\x00\x1bD" + bytes([stride]))
    # One uncompressed SYN line per feed step, one final feed to the tear bar.
    lines = (b"\x16" + data[i:i+stride] for i in range(0, len(data), stride))
    return header + b"".join(lines) + b"\x1bE"


def check_status(config, trace):
    # Some print servers alternate idle and unknown on consecutive GETs.
    # Retry only before connecting to RAW, never after a write.
    for attempt in range(3):
        if attempt:
            bounded_sleep(1)
        info = snmp.read(config.ip, trace, fields=snmp.DYMO_FIELDS)
        trace.snmp_states.append(info["state"])
        if info["state"] != 2 or any(bytes.fromhex(info["flags"])):
            break
    return info


def communicate(conn, config, payload, trace):
    trace.step("send_label")
    send_bytes(conn, payload, trace, label=True)
    return {"confirmed": False, "message": "Data sent. Printing is unconfirmed."}


def run(config, printing=False, image=None):
    payload = None
    if printing:
        payload = encode(sample(config.roll) if image is None else image, config.roll)
    return exchange(config, payload, communicate, before=check_status)
