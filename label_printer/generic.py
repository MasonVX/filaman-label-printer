"""One IPP Print-Job per label. No system queue or automatic retry."""
import asyncio
import io
import re
import struct

import httpx
from PIL import Image

from . import ipp, snmp, media as stock
from .common import PrinterError, Trace, dots, make_sample, remaining_timeout
from .media import ROLLS, dimensions, media_name

URF = "image/urf"
SHEETS = ("A4", "Letter")
PWG = "image/pwg-raster"
PDF = "application/pdf"


def image_size(roll):
    w, h = (62, 100) if roll in SHEETS else dimensions(roll)
    return dots(max(w, h)), dots(min(w, h))


def sample(roll):
    w, h = image_size(roll)
    return make_sample(roll.removeprefix("roll-"), round(h*25.4/300), round(w*25.4/300), (w, h))


def urf_resolution(attrs):
    # Some printers omit urf-supported. Use the advertised printer resolution
    # in that case, and never assume support for an explicitly excluded mode.
    tokens = {word.strip().upper() for item in attrs.get("urf-supported", [])
              for word in item.split(",")}
    colors = ("W", "SRGB", "ADOBERGB", "DEVRGB", "DEVW", "DEVCMYK", "CPRGB")
    if any(t.startswith(colors) for t in tokens) and "W8" not in tokens:
        return None
    rates = {rate for t in tokens if t.startswith("RS") for rate in t[2:].split("-")}
    resolutions = attrs["printer-resolution-supported"]
    for dpi in (300, 600):
        if rates and str(dpi) not in rates:
            continue
        if resolutions and f"{dpi} × {dpi} dpi" not in resolutions:
            continue
        if rates or resolutions:
            return dpi
    return None


def choose_format(attrs):
    formats = attrs["document-format-supported"]
    types = attrs["pwg-raster-document-type-supported"]
    resolutions = attrs["pwg-raster-document-resolution-supported"] or attrs["printer-resolution-supported"]
    if PWG in formats:
        for dpi in (300, 600):
            if resolutions and f"{dpi} × {dpi} dpi" not in resolutions:
                continue
            for kind in ("sgray_8", "black_1"):
                if not types or kind in types:
                    return PWG, dpi, kind
    if PDF in formats:
        return PDF, 300, None
    if URF in formats:
        dpi = urf_resolution(attrs)
        if dpi:
            return URF, dpi, "W8"
    raise PrinterError("ippFormat")


def pwg(page, dpi, kind, media):
    # PWG Raster v2, one monochrome page. Offsets follow cups_page_header2_t.
    width, height = page.size
    bits, space = (1, 3) if kind == "black_1" else (8, 18)
    stride = (width * bits + 7) // 8
    header = bytearray(1796)
    header[:9] = b"PwgRaster"
    struct.pack_into(">II", header, 276, dpi, dpi)
    struct.pack_into(">I", header, 340, 1)
    struct.pack_into(">II", header, 352, round(width*72/dpi), round(height*72/dpi))
    struct.pack_into(">8I", header, 372, width, height, 0, bits, bits, stride, 0, space)
    struct.pack_into(">I", header, 420, 1)
    struct.pack_into(">7I", header, 452, 1, 1, 1, 0, 0, width, height)
    name = media.encode()[:63]
    header[1732:1732+len(name)] = name
    out = bytearray(b"RaS2") + header
    pixels = page.tobytes("raw", "1;I") if bits == 1 else page.convert("L").tobytes()
    return compress_rows(out, pixels, stride)


def urf(page, dpi):
    # Apple Raster: one grayscale, single-sided page, normal quality.
    header = struct.pack(">8sI4B8x3I8x", b"UNIRAST\0", 1, 8, 0, 1, 4,
                         page.width, page.height, dpi)
    return compress_rows(bytearray(header), page.convert("L").tobytes(), page.width, compact=True)


# Apple Raster W8 has one byte per pixel. Split at solid runs so a small
# glyph does not turn 128 mostly white pixels into a literal block.
_RUN = re.compile(rb"(.)\1{2,127}", re.DOTALL)


def compact_row(out, row):
    start = 0
    for run in _RUN.finditer(row):
        literals(out, row[start:run.start()])
        out.extend((run.end() - run.start() - 1, row[run.start()]))
        start = run.end()
    literals(out, row[start:])


def literals(out, data):
    for i in range(0, len(data), 128):
        block = data[i:i+128]
        out.append(0 if len(block) == 1 else 257 - len(block))
        out.extend(block)


def compress_rows(out, pixels, stride, *, compact=False):
    # Repeat identical rows up to 256 times. Encode each line in blocks of <=128 bytes.
    pos = 0
    while pos < len(pixels):
        row = pixels[pos:pos+stride]
        pos += stride
        repeat = 0
        while repeat < 255 and pixels[pos:pos+stride] == row:
            repeat += 1
            pos += stride
        out.append(repeat)
        if compact:
            compact_row(out, row)
            continue
        for i in range(0, stride, 128):
            block = row[i:i+128]
            if block.count(block[:1]) == len(block):
                out.extend((len(block)-1, block[0]))
            else:
                out.append(257-len(block))
                out.extend(block)
    return bytes(out)


def document(image, roll, media, fmt, dpi, kind):
    if image.size != image_size(roll):
        raise PrinterError("wrong_size")
    size = tuple(round(mm*dpi/25.4) for mm in dimensions(roll))
    if roll in SHEETS:
        page = Image.new("1", size, 1)
        offset = round(10*dpi/25.4)
        page.paste(image.resize(tuple(n*dpi//300 for n in image.size), Image.Resampling.NEAREST),
                   (offset, offset))
    else:
        oriented = image.transpose(Image.Transpose.ROTATE_90) if size[1] > size[0] else image
        page = oriented.resize(size, Image.Resampling.NEAREST)
    if fmt == URF:
        return urf(page, dpi)
    if fmt == PWG:
        return pwg(page, dpi, kind, media)
    out = io.BytesIO()
    page.save(out, "PDF", resolution=dpi)
    return out.getvalue()


def media_collection(roll):
    # IPP collection member names are separate tags. Dimensions use 1/100 mm.
    width, length = dimensions(roll)
    def member(name):
        return ipp.field(0x4a, b"", name)
    def number(mm):
        return ipp.field(0x21, b"", struct.pack(">I", round(mm * 100)))
    end = ipp.field(0x37, b"", b"")
    return (ipp.field(0x34, b"media-col", b"") + member(b"media-size")
            + ipp.field(0x34, b"", b"") + member(b"x-dimension") + number(width)
            + member(b"y-dimension") + number(length) + end + end)


def print_job(uri, fmt, media, data, *, custom_roll=None):
    stock = media_collection(custom_roll) if custom_roll else ipp.field(0x44, b"media", media.encode())
    return (ipp.operation(uri, 2)
            + ipp.field(0x42, b"job-name", b"FilaMan")
            + ipp.field(0x22, b"ipp-attribute-fidelity", b"\x01")
            + ipp.field(0x49, b"document-format", fmt.encode())
            + b"\x02" + stock
            + ipp.field(0x21, b"copies", struct.pack(">I", 1)) + b"\x03" + data)


def job_query(uri, job):
    return (ipp.operation(uri, 9)
            + ipp.field(0x21, b"job-id", struct.pack(">I", job))
            + ipp.field(0x44, b"requested-attributes", b"job-id")
            + ipp.field(0x44, b"", b"job-state")
            + ipp.field(0x44, b"", b"job-state-reasons") + b"\x03")


async def confirm_job(client, target, info, reply, job):
    """A failed status lookup must never cause a second Print-Job."""
    operations = info["attributes"]["operations-supported"]
    payload = job_query(info["uri"], job)
    try:
        # Leave time for the client API to persist the accepted job outcome.
        async with asyncio.timeout(remaining_timeout(20.5) - 0.5):
            while reply["job-id"] == [job]:
                state = reply["job-state"]
                if state == [9]:
                    reasons = set(reply["job-state-reasons"])
                    return reasons in ({"job-completed-successfully"}, {"completed-successfully"})
                if state in ([7], [8]) or (operations and 9 not in operations):
                    return False
                await asyncio.sleep(0.5)
                response = await ipp.exchange(client, *target, payload)
                reply = ipp.parse(response, job=True)
    except (TimeoutError, httpx.HTTPError, OSError, ValueError):
        pass
    return False


async def detect_media(attrs, ip, use_snmp=False):
    sizes, source = stock.loaded_sizes(attrs)
    if not sizes and use_snmp:
        try:
            name = await asyncio.to_thread(snmp.read, ip, None, 1, fields=snmp.MEDIA_FIELDS)
            size = stock.snmp_size(name)
            if size:
                return [size], "SNMP"
        except PrinterError:
            # Optional lookup only. A timeout does not establish a mismatch.
            pass
    return sizes, source


def media_info(sizes, source):
    return dict(loaded_media=stock.describe(sizes), media_source=source,
                width_only=bool(sizes) and all(y is None for x, y in sizes))


async def execute(config, printing, image):
    ip = str(config.ip)
    scheme, host, _, path = ipp.endpoint(config.ipp_uri or ip)
    target = scheme, host, config.port, path, ip
    trace = Trace(config)
    trace.stage = "ippPreflight"
    details = {"received": None}

    def diagnostics():
        return {**trace.report(), **details}

    try:
        async with ipp.printer_client(getattr(config, "certificate_sha256", None), 5) as client:
            info = await asyncio.wait_for(ipp.read_printer(client, *target), remaining_timeout(6))
            attrs = info["attributes"]
            if not printing:
                details["ipp_identity"] = {
                    key: " ".join((attrs.get(key) or [""])[0].replace("\x00", " ").split())[:255]
                    for key in ("printer-name", "printer-make-and-model")
                }
            if attrs["operations-supported"] and 2 not in attrs["operations-supported"]:
                raise PrinterError("ippFormat")
            fmt, dpi, kind = choose_format(attrs)
            names = attrs["media-supported"] or attrs["media-ready"]
            trace.step("ippMediaCheck")
            sizes, source = await detect_media(attrs, ip, getattr(config, "ipp_snmp", False))
            detected = media_info(sizes, source)
            roll = config.roll
            if roll == "auto":
                roll = stock.automatic_profile(names, sizes, config.auto_length)
                if not roll:
                    width = detected["width_only"] and len(set(sizes)) == 1 and stock.roll_range(names)
                    raise PrinterError("ippAutoLength" if width else "ippAutoMissing", detected)
                if printing and roll != config.preview_roll:
                    raise PrinterError("ippMediaMismatch", dict(selected_media=config.preview_roll, **detected))
            media = media_name(roll, names)
            custom = roll.startswith("roll-")
            if not media or (sizes and not stock.matches(roll, sizes)):
                raise PrinterError("ippMediaMismatch", dict(selected_media=roll, **detected))
            if custom and attrs.get("media-col-supported") and "media-size" not in attrs["media-col-supported"]:
                raise PrinterError("ippMediaMismatch", dict(
                    selected_media=roll, no_media_size=True))
            state = (attrs["printer-state"] or [0])[0]
            status = dict(ipp=True, model=info["model"], ipp_name=info.get("ipp_name"),
                          state=state, format=fmt,
                          resolved_roll=roll, media=media, media_reported=bool(sizes), **detected, dpi=dpi, reasons=attrs["printer-state-reasons"],
                          ready=state == 3 and attrs["printer-is-accepting-jobs"] == [True])
            if not printing:
                trace.step("done")
                return dict(status, diagnostics=diagnostics())
            if not status["ready"]:
                raise PrinterError("not_ready", status)
            trace.step("ippEncode")
            data = document(image if image is not None else sample(roll),
                            roll, media, fmt, dpi, kind)
            payload = print_job(info["uri"], fmt, media, data,
                                custom_roll=roll if custom else None)
            timeout = remaining_timeout(15)
            details.update(request_bytes=len(payload), document_format=fmt, roll=roll)
            trace.step("ippSubmit")
            trace.print_started = True
            response = await asyncio.wait_for(
                ipp.exchange(client, *target, payload, submission=trace, timeout=timeout), timeout)
            details["received"] = len(response)
            if response[:1] in (b"\x01", b"\x02") and response[2:3] in (b"\x04", b"\x05") and response[4:8] == b"\0\0\0\1":
                raise PrinterError("ippRejected")
            reply = ipp.parse(response, job=True)
            if len(reply["job-id"]) != 1 or not 0 < reply["job-id"][0] <= 0x7fffffff:
                raise ValueError
            job = reply["job-id"][0]
            trace.step("ippConfirm")
            confirmed = await confirm_job(client, target, info, reply, job)
            trace.step("done")
            return dict(job=job, confirmed=confirmed, diagnostics=diagnostics())
    except PrinterError as exc:
        exc.diagnostics = diagnostics()
        raise
    except ipp.CertificateChanged as exc:
        raise PrinterError("ippCertChanged") from exc
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise PrinterError("timeout", uncertain=trace.print_started, diagnostics=diagnostics()) from exc
    except (httpx.HTTPError, OSError, ValueError) as exc:
        raise PrinterError("disconnected", uncertain=trace.print_started, diagnostics=diagnostics()) from exc


def run(config, printing=False, image=None):
    return asyncio.run(execute(config, printing, image))
