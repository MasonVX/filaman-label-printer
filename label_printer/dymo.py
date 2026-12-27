"""DYMO LabelWriter 550 Series Technical Reference, pp. 4–15."""
import secrets
import struct
import time

from PIL import Image

from .common import PrinterError, exchange, dots, make_sample, read_packet, send_bytes, bounded_sleep

ROLLS = {"99010": (28, 89), "99012": (36, 89), "99014": (54, 101)}
MEDIA = ["unknown", "cover_open", "missing", "misloaded", "unrecognized",
         "empty", "very_low", "low", "ready", "jammed", "rejected"]


def image_size(roll):
    height, length = ROLLS[roll]
    # Keep clear of the leading/trailing non-printable areas.
    return dots(length - 14), dots(height)


def sample(roll):
    return make_sample(roll, *ROLLS[roll], image_size(roll))


def raster_data(image):
    # Feed left to right, bit 7 is the bottom dot. Pad at the top in white.
    pins = (image.height + 7) // 8 * 8
    if not 0 < pins <= 672 or image.width < 1 or image.mode != "1":
        raise ValueError("Invalid print raster")
    raster = Image.new("1", (pins, image.width), 1)
    raster.paste(image.transpose(Image.Transpose.ROTATE_270))
    data = bytes(b ^ 255 for b in raster.tobytes())
    return pins, data


def encode(image, job_id):
    pins, data = raster_data(image)
    # As in DYMO's LW5xx_Linux LabelWriterDriverV2: normal density,
    # graphics mode, die-cut media, one-based label index, bottom alignment.
    return (b"\x1bs" + struct.pack("<I", job_id) + b"\x1be\x1bi\x1bL\x00\x00\x1bn\x01\x00"
            + b"\x1bD\x01\x02" + struct.pack("<II", image.width, pins)
            + data + b"\x1bG\x1bE\x1bQ")


def status(conn, lock, trace, roll):
    send_bytes(conn, bytes([27, 65, lock]), trace)
    trace.step("wait_completion" if trace.print_started else "wait_status")
    result = read_packet(conn, time.monotonic() + 5, trace)
    trace.step("check_status")
    state, job, _, _, head, _, bay = struct.unpack_from("<BIHBBBB", result)
    if state > 5 or head > 2 or bay >= len(MEDIA):
        raise PrinterError("invalid_status")
    # LW550 Technical Reference pp. 14–15. Unknown regional SKU formats
    # are not sufficient evidence to reject a compatible roll.
    raw_sku = bytes(result[11:23]).strip(b" \x00")
    sku = raw_sku.decode("ascii") if raw_sku.isalnum() else None
    mismatch = sku in ROLLS and sku != roll
    error_id, remaining = struct.unpack_from("<IH", result, 23)
    voltage = result[30] & 0x0f
    return dict(state=state, job=job, head=head, media=MEDIA[bay], sku=sku,
                mismatch=mismatch, error_id=error_id, voltage=voltage,
                remaining=remaining if remaining or bay == 5 else None,
                ready=state == head == job == error_id == 0 and bay in (6, 7, 8)
                and voltage != 4 and not mismatch)


def initial_status(conn, lock, trace, roll):
    trace.step("send_query")
    info = status(conn, lock, trace, roll)
    # Status 4 is documented during wake-up. Retry only after an explicit
    # busy reply without an active job, never on a lost response or after send.
    if info["state"] == 4 and not info["job"] and not info["error_id"]:
        trace.step("wake_wait")
        bounded_sleep(3)
        trace.step("send_query")
        info = status(conn, lock, trace, roll)
    return info


def run(config, printing=False, image=None):
    if printing:
        if image is None:
            image = sample(config.roll)
        if image.size != image_size(config.roll) or image.mode != "1":
            raise PrinterError("wrong_size")
        job = secrets.randbelow(0xffffffff) + 1
        payload = (job, encode(image, job))
    return exchange(config, payload if printing else None, communicate)


def communicate(conn, config, payload, trace):
    info = initial_status(conn, int(payload is not None), trace, config.roll)
    if payload is None:
        return info
    if info["job"] or info["state"] in (1, 4, 5):
        raise PrinterError("printer_busy", info)
    if info["state"]:
        raise PrinterError("not_ready", info)
    if not info["ready"]:
        # Release only our own idle lock. Never end another host's job.
        send_bytes(conn, b"\x1bQ", trace)
        raise PrinterError("roll_mismatch" if info["mismatch"] else "not_ready", info)
    # One label only. Inter-label ESC A 2 is for multi-page jobs.
    trace.step("send_label")
    job, data = payload
    send_bytes(conn, data, trace, label=True)
    trace.step("send_query")
    reply = status(conn, 0, trace, config.roll)
    if (reply["state"] not in (0, 1) or reply["job"] not in (0, job)
            or reply["error_id"] or reply["voltage"] == 4
            or reply["head"] != 0 or reply["media"] not in MEDIA[5:9]):
        raise PrinterError("unexpected_status", reply)
    return dict(job=job, message="Job sent. Check the label and QR code at the printer.")
