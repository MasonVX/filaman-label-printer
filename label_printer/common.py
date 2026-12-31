"""Shared 300 dpi preview and printer transport helpers."""
import errno
import socket
import time
from contextlib import contextmanager
from contextvars import ContextVar

from PIL import Image, ImageDraw, ImageFont

ERRORS = {
    "ippCertChanged": "Printer certificate changed. Printing blocked. Verify the new fingerprint in Find printers.",
    "ippAutoMissing": "Cannot identify a single supported size. Select the media manually.",
    "ippAutoLength": "Only the width is known. Enter a supported length for continuous media or select a fixed size manually.",
    "ippMediaMismatch": "The selected size is not reported as supported or loaded.",
    "ippFormat": "No compatible IPP print format or resolution.",
    "ippRejected": "The printer rejected the IPP job.",
    "snmp_invalid": "Invalid SNMP response.",
    "snmp_objects": "The printer did not provide all required SNMP objects.",
    "snmp_unavailable": "No SNMP reply. Check UDP 161 and read access from the FilaMan server.",
    "wrong_model": "Expected a Brother QL-720NW status response.",
    "roll_mismatch": "The loaded roll does not match the selected profile.",
    "incomplete": "Incomplete response from the printer.",
    "invalid_status": "Invalid printer status response.",
    "wrong_size": "The label does not fit the selected roll.",
    "printer_busy": "The printer is busy or waking up.",
    "not_ready": "The printer is not ready.",
    "unexpected_status": "Unexpected print job status.",
    "timeout": "Timed out.",
    "disconnected": "Could not connect to the printer or the connection was interrupted.",
}

_deadline = ContextVar("printer_deadline", default=None)


@contextmanager
def deadline_at(absolute_monotonic):
    """Apply a total time budget to transport operations in this worker."""
    token = _deadline.set(absolute_monotonic)
    try:
        yield
    finally:
        _deadline.reset(token)


def remaining_timeout(limit):
    deadline = _deadline.get()
    if deadline is None:
        return limit
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return min(limit, remaining)


def bounded_sleep(seconds):
    duration = remaining_timeout(seconds)
    time.sleep(duration)
    if duration < seconds:
        raise TimeoutError
    remaining_timeout(seconds)


def send_bytes(conn, data, trace, *, label=False):
    # Check the budget before marking a possibly partial print as started.
    timeout = remaining_timeout(5)
    if _deadline.get() is not None:
        conn.settimeout(timeout)
    if label:
        trace.print_started = True
    conn.sendall(data)


def dots(mm):
    return round(mm * 300 / 25.4)


def make_sample(roll, height, length, size):
    image = Image.new("1", size, 1)
    width = image.width
    draw = ImageDraw.Draw(image)
    small = image.height < 310 or width < 500
    margin = dots(1) if small else dots(4)
    draw.rounded_rectangle((margin, margin, width-margin, image.height-margin),
                           radius=16, outline=0, width=3)
    # Static QR "FilaMan TEST" with four modules of quiet zone.
    qr = Image.frombytes("1", (29, 29), bytes.fromhex(
        "fffffff8fffffff8fffffff8fffffff8f01bc078f7db5f78f4565178f456d178f4565178f7d15f78f0154078fff47ff8f41f41f8f6e96778f48ce8f8f3eba178fe0ab6f8fff723f8f01d7cf8f7d339f8f4566e78f45225f8f45439f8f7d8b9f8f01334f8fffffff8fffffff8fffffff8fffffff8"))
    if small:
        # Keep whole QR modules and the quiet zone on small die-cut stock.
        side = min(7, (image.height - 2*margin - 12) // 29) * 29
        left = width - margin - 6 - side
        image.paste(qr.resize((side, side), Image.Resampling.NEAREST), (left, (image.height-side)//2))
        if left > 160:
            draw.text((margin+6, image.height//2), "FilaMan", fill=0,
                      font=ImageFont.load_default(28), anchor="lm")
        return image
    code = qr.resize((qr.width*7, qr.height*7), Image.Resampling.NEAREST)
    image.paste(code, (width-margin-12-code.width, (image.height-code.height)//2))
    if width < dots(60):
        for offset, size, line in [(-55, 37, "FilaMan"), (0, 22, f"TEST   {roll}"),
                                   (40, 21, f"{height} x {length} mm")]:
            draw.text((margin+16, image.height//2+offset), line, fill=0,
                      font=ImageFont.load_default(size), anchor="lm")
        return image
    for offset, size, line in [
        (-64, 56, "FilaMan"),
        (4, 33, "PLA  /  1.75 mm  /  1000 g"),
        (64, 26, f"TEST   {roll}    {height} x {length} mm")]:
        draw.text((margin+32, image.height//2+offset), line, fill=0,
                  font=ImageFont.load_default(size), anchor="lm")
    return image


class PrinterError(Exception):
    def __init__(self, code, status=None, uncertain=False, diagnostics=None):
        self.diagnostics = diagnostics
        self.code = code
        self.status = status
        self.uncertain = uncertain
        message = ERRORS[code]
        if uncertain:
            message += " Print outcome unknown. Check the printer before trying again."
        super().__init__(message)


def read_packet(conn, deadline, trace):
    result = bytearray()
    while len(result) < 32:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        conn.settimeout(remaining_timeout(remaining))
        chunk = conn.recv(32 - len(result))
        if not chunk:
            raise PrinterError("incomplete")
        result.extend(chunk)
        trace.received += len(chunk)
    conn.settimeout(remaining_timeout(5))
    return result


class Trace:
    """Bounded, per-request timings. Never retain payloads or raw replies."""

    def __init__(self, config):
        self.target = f"{config.ip}:{config.port}"
        self.started = self.since = time.monotonic()
        self.stage = "connect"
        self.steps = []
        self.snmp_states = []
        self.received = 0
        self.print_started = False

    def step(self, stage):
        now = time.monotonic()
        if len(self.steps) < 12:
            self.steps.append({"stage": self.stage, "ms": round((now-self.since)*1000)})
        self.stage, self.since = stage, now

    def report(self, error=None):
        now = time.monotonic()
        return dict(target=self.target, steps=self.steps, stage=self.stage,
                    elapsed_ms=round((now-self.started)*1000),
                    stage_ms=round((now-self.since)*1000), received=self.received,
                    network_error=errno.errorcode.get(getattr(error, "errno", None)),
                    print_started=self.print_started,
                    **({"snmp_states": self.snmp_states.copy()} if self.snmp_states else {}))


def exchange(config, payload, communicate, *, before=None, after=None):
    trace = Trace(config)
    try:
        if before:
            trace.stage = "snmp_status"
            trace.target = f"{config.ip}:161 UDP"
            status = before(config, trace)
            if payload is None:
                trace.step("done")
                return {**status, "diagnostics": trace.report()}
            if not status["ready"]:
                code = "roll_mismatch" if status["media"] == "mismatch" else "not_ready"
                raise PrinterError(code, status)
            trace.step("connect")
            trace.target += f" / {config.port} TCP"
        with socket.create_connection((str(config.ip), config.port), timeout=remaining_timeout(4)) as conn:
            result = communicate(conn, config, payload, trace)
        if after:
            trace.step("snmp_counter")
            result.update(after(config, trace, status["counter"]))
        trace.step("done")
        return {**result, "diagnostics": trace.report()}
    except PrinterError as exc:
        raise PrinterError(exc.code, exc.status, trace.print_started, trace.report()) from exc
    except OSError as exc:
        code = "timeout" if isinstance(exc, TimeoutError) else "disconnected"
        raise PrinterError(code, uncertain=trace.print_started, diagnostics=trace.report(exc)) from exc
