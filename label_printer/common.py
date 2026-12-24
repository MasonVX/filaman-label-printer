"""Shared 300 dpi preview and printer transport helpers."""
import time

from PIL import Image, ImageDraw, ImageFont

ERRORS = {
    "wrong_model": "Expected a Brother QL-720NW status response.",
    "roll_mismatch": "The loaded roll does not match the selected profile.",
    "incomplete": "Incomplete response from the printer.",
    "invalid_status": "Invalid printer status response.",
    "wrong_size": "The label does not fit the selected roll.",
    "printer_busy": "The printer is busy or waking up.",
    "not_ready": "The printer is not ready.",
    "unexpected_status": "Unexpected print job status.",
    "timeout": "The connection or status check timed out.",
    "disconnected": "Could not connect to the printer or the connection was interrupted.",
}


def dots(mm):
    return round(mm * 300 / 25.4)


def make_sample(roll, height, length, size):
    image = Image.new("1", size, 1)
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


class PrinterError(Exception):
    def __init__(self, code, status=None, uncertain=False):
        self.code = code
        self.status = status
        self.uncertain = uncertain
        message = ERRORS[code]
        if uncertain:
            message += " Print outcome unknown. Check the printer before trying again."
        super().__init__(message)


def read_packet(conn, deadline):
    result = bytearray()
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
    return result
