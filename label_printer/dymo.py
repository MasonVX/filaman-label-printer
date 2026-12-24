"""DYMO LabelWriter 550 Series Technical Reference, pp. 4–15."""
import secrets
import socket
import struct
import time

from PIL import Image, ImageDraw, ImageFont

ROLLS = {"99010": (28, 89), "99012": (36, 89), "99014": (54, 101)}
MEDIA = ["unknown", "cover_open", "missing", "misloaded", "unrecognized",
         "empty", "very_low", "low", "ready", "jammed", "rejected"]
ERRORS = {
    "incomplete": "Incomplete response from the DYMO printer.",
    "invalid_status": "Invalid DYMO status response.",
    "wrong_size": "The label does not fit the selected roll.",
    "printer_busy": "The printer is busy or waking up.",
    "not_ready": "The printer is not ready.",
    "unexpected_status": "Unexpected print job status.",
    "timeout": "The connection or status check timed out.",
    "disconnected": "Could not connect to the printer or the connection was interrupted.",
}


def dots(mm):
    return round(mm * 300 / 25.4)


def image_size(roll):
    height, length = ROLLS[roll]
    # Keep clear of the leading/trailing non-printable areas.
    return dots(length - 14), dots(height)


def sample(roll):
    height, length = ROLLS[roll]
    image = Image.new("1", image_size(roll), 1)
    width = image.width
    draw = ImageDraw.Draw(image)
    margin = dots(4)
    draw.rounded_rectangle((margin, margin, width-margin, image.height-margin),
                           radius=16, outline=0, width=3)
    # Static QR "FilaMan TEST" with four modules of quiet zone.
    qr = Image.frombytes("1", (29, 29), bytes.fromhex(
        "fffffff8fffffff8fffffff8fffffff8f01bc078f7db5f78f4565178f456d178f4565178f7d15f78f0154078fff47ff8f41f41f8f6e96778f48ce8f8f3eba178fe0ab6f8fff723f8f01d7cf8f7d339f8f4566e78f45225f8f45439f8f7d8b9f8f01334f8fffffff8fffffff8fffffff8fffffff8"))
    code = qr.resize((qr.width*7, qr.height*7), Image.Resampling.NEAREST)
    image.paste(code, (width-margin-12-code.width, (image.height-code.height)//2))
    for offset, size, line in [
        (-64, 56, "FilaMan"),
        (4, 33, "PLA  /  1.75 mm  /  1000 g"),
        (64, 26, f"TEST   {roll}    {height} x {length} mm")]:
        draw.text((margin+32, image.height//2+offset), line, fill=0,
                  font=ImageFont.load_default(size), anchor="lm")
    return image


def encode(image, job_id):
    # Feed left to right, bit 7 is the bottom dot. Pad at the top in white.
    pins = (image.height + 7) // 8 * 8
    if not 0 < pins <= 672 or image.width < 1 or image.mode != "1":
        raise ValueError("Invalid print raster")
    raster = Image.new("1", (pins, image.width), 1)
    raster.paste(image.transpose(Image.Transpose.ROTATE_270))
    data = bytes(b ^ 255 for b in raster.tobytes())
    # As in DYMO's LW5xx_Linux LabelWriterDriverV2: normal density,
    # graphics mode, die-cut media, one-based label index, bottom alignment.
    return (b"\x1bs" + struct.pack("<I", job_id) + b"\x1be\x1bi\x1bL\x00\x00\x1bn\x01\x00"
            + b"\x1bD\x01\x02" + struct.pack("<II", image.width, pins)
            + data + b"\x1bG\x1bE\x1bQ")


class PrinterError(Exception):
    def __init__(self, code, status=None, uncertain=False):
        self.code = code
        self.status = status
        self.uncertain = uncertain
        message = ERRORS[code]
        if uncertain:
            message += " Print outcome unknown. Check the printer before trying again."
        super().__init__(message)


def status(conn, lock):
    conn.sendall(bytes([27, 65, lock]))
    result = bytearray()
    deadline = time.monotonic() + 5
    while len(result) < 32:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        conn.settimeout(remaining)
        chunk = conn.recv(32 - len(result))
        if not chunk:
            raise PrinterError("incomplete")
        result.extend(chunk)
    conn.settimeout(5)
    state, job, _, _, head, _, bay = struct.unpack_from("<BIHBBBB", result)
    if state > 5 or head > 2 or bay >= len(MEDIA):
        raise PrinterError("invalid_status")
    return dict(state=state, job=job, head=head, media=MEDIA[bay],
                ready=state == head == job == 0 and bay in (6, 7, 8))


def run(config, printing=False, image=None):
    if printing:
        if image is None:
            image = sample(config.roll)
        if image.size != image_size(config.roll) or image.mode != "1":
            raise PrinterError("wrong_size")
        job = secrets.randbelow(0xffffffff) + 1
        payload = encode(image, job)
    sent = False
    try:
        with socket.create_connection((str(config.ip), config.port), timeout=4) as conn:
            if not printing:
                return status(conn, 0)
            info = status(conn, 1)
            if info["state"] or info["job"]:
                raise PrinterError("printer_busy")
            if not info["ready"]:
                # Release only our own idle lock. Never end another host's job.
                conn.sendall(b"\x1bQ")
                raise PrinterError("not_ready", info)
            # One label only. Inter-label ESC A 2 is for multi-page jobs.
            sent = True
            conn.sendall(payload)
            reply = status(conn, 0)
            if (reply["state"] not in (0, 1) or reply["job"] not in (0, job)
                    or reply["head"] != 0 or reply["media"] not in MEDIA[5:9]):
                raise PrinterError("unexpected_status", reply)
            return dict(job=job, message="Job sent. Check the label and QR code at the printer.")
    except PrinterError as exc:
        if not sent:
            raise
        raise PrinterError(exc.code, exc.status, uncertain=True) from exc
    except OSError as exc:
        code = "timeout" if isinstance(exc, TimeoutError) else "disconnected"
        raise PrinterError(code, uncertain=sent) from exc
