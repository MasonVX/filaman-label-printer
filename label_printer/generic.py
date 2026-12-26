"""One IPP Print-Job per label. No system queue or automatic retry."""
import asyncio
import io
import struct

import httpx
from PIL import Image

from . import ipp
from .common import PrinterError, dots, make_sample, remaining_timeout

# Page width and height in mm. Sheet profiles keep the label at 100 x 62 mm.
ROLLS = {"A4": (210, 297), "Letter": (215.9, 279.4), "4x6": (101.6, 152.4),
         "62x100": (62, 100), "29x90": (29, 90)}
SHEETS = ("A4", "Letter")
PWG = "image/pwg-raster"
PDF = "application/pdf"


def image_size(roll):
    w, h = (62, 100) if roll in SHEETS else ROLLS[roll]
    return dots(h), dots(w)


def sample(roll):
    w, h = image_size(roll)
    return make_sample(roll, round(h*25.4/300), round(w*25.4/300), (w, h))


def media_name(roll, names):
    aliases = {"A4": "a4", "Letter": "letter", "4x6": "na_index-4x6_4x6in"}
    w, h = ROLLS[roll]
    for name in names:
        if name.lower() == aliases.get(roll) or name.endswith((f"_{w}x{h}mm", f"_{w/25.4:g}x{h/25.4:g}in")):
            return name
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
    size = tuple(round(mm*dpi/25.4) for mm in ROLLS[roll])
    if roll in SHEETS:
        page = Image.new("1", size, 1)
        offset = round(10*dpi/25.4)
        page.paste(image.resize(tuple(n*dpi//300 for n in image.size), Image.Resampling.NEAREST),
                   (offset, offset))
    else:
        page = image.transpose(Image.Transpose.ROTATE_90).resize(size, Image.Resampling.NEAREST)
    if fmt == PWG:
        return pwg(page, dpi, kind, media)
    out = io.BytesIO()
    page.save(out, "PDF", resolution=dpi)
    return out.getvalue()


def print_job(uri, fmt, media, data):
    return (ipp.operation(uri, 2)
            + ipp.field(0x42, b"job-name", b"FilaMan")
            + ipp.field(0x22, b"ipp-attribute-fidelity", b"\x01")
            + ipp.field(0x49, b"document-format", fmt.encode())
            + b"\x02" + ipp.field(0x44, b"media", media.encode())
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


async def execute(config, printing, image):
    ip = str(config.ip)
    scheme, host, _, path = ipp.endpoint(config.ipp_uri or ip)
    target = scheme, host, config.port, path, ip
    started = False
    try:
        async with ipp.printer_client(getattr(config, "certificate_sha256", None), 5) as client:
            info = await asyncio.wait_for(ipp.read_printer(client, *target), remaining_timeout(6))
            attrs = info["attributes"]
            if attrs["operations-supported"] and 2 not in attrs["operations-supported"]:
                raise PrinterError("ippFormat")
            fmt, dpi, kind = choose_format(attrs)
            media = media_name(config.roll, attrs["media-supported"] or attrs["media-ready"])
            if not media or (attrs["media-ready"] and not media_name(config.roll, attrs["media-ready"])):
                raise PrinterError("ippMediaMismatch")
            state = (attrs["printer-state"] or [0])[0]
            status = dict(ipp=True, model=info["model"], state=state, format=fmt,
                          media=media, dpi=dpi, reasons=attrs["printer-state-reasons"],
                          ready=state == 3 and attrs["printer-is-accepting-jobs"] == [True])
            if not printing:
                return status
            if not status["ready"]:
                raise PrinterError("not_ready", status)
            data = document(image if image is not None else sample(config.roll),
                            config.roll, media, fmt, dpi, kind)
            payload = print_job(info["uri"], fmt, media, data)
            timeout = remaining_timeout(15)
            started = True
            response = await asyncio.wait_for(ipp.exchange(client, *target, payload), timeout)
            if response[:1] in (b"\x01", b"\x02") and response[2:3] in (b"\x04", b"\x05") and response[4:8] == b"\0\0\0\1":
                raise PrinterError("ippRejected")
            reply = ipp.parse(response, job=True)
            if len(reply["job-id"]) != 1 or not 0 < reply["job-id"][0] <= 0x7fffffff:
                raise ValueError
            job = reply["job-id"][0]
            confirmed = await confirm_job(client, target, info, reply, job)
            return dict(job=job, confirmed=confirmed)
    except ipp.CertificateChanged as exc:
        raise PrinterError("ippCertChanged") from exc
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise PrinterError("timeout", uncertain=started) from exc
    except (httpx.HTTPError, OSError, ValueError) as exc:
        raise PrinterError("disconnected", uncertain=started) from exc


def run(config, printing=False, image=None):
    return asyncio.run(execute(config, printing, image))
