"""On-demand DNS-SD discovery and IPP printer inspection."""
import asyncio
import hashlib
import re
import socket
import ssl
import struct
from ipaddress import IPv4Address, IPv4Network
from urllib.parse import urlsplit

import aiohttp
import httpx
from zeroconf import IPVersion, ServiceStateChange
from zeroconf.asyncio import AsyncServiceBrowser, AsyncZeroconf

NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
SERVICES = ["_ipp._tcp.local.", "_ipps._tcp.local."]
FORMATS = {"image/pwg-raster", "application/pdf", "image/urf"}
ATTRIBUTES = ("printer-make-and-model", "printer-name", "printer-state", "document-format-supported",
              "media-col-ready", "media-ready", "media-supported", "printer-resolution-supported",
              "printer-is-accepting-jobs", "operations-supported", "pwg-raster-document-type-supported",
              "pwg-raster-document-resolution-supported", "printer-state-reasons", "urf-supported", "media-col-supported")


def lan(ip):
    return any(IPv4Address(ip) in net for net in NETWORKS)


def endpoint(address):
    if not address or re.search(r'[\s\x00-\x1f\\?#@]', address):
        raise ValueError
    url = urlsplit(address if "://" in address else "ipp://" + address)
    host = url.hostname or ""
    if (url.scheme not in ("ipp", "ipps") or url.port == 0
            or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", host)):
        raise ValueError
    path = url.path or "/ipp/print"
    if not re.fullmatch(r"/[a-zA-Z0-9._~%/+:-]*", path) or ".." in path.split("/"):
        raise ValueError
    return url.scheme, host, url.port or 631, path


async def discover():
    services = set()

    def changed(zeroconf, service_type, name, state_change):
        if state_change == ServiceStateChange.Removed:
            services.discard((service_type, name))
        elif len(services) < 64:
            services.add((service_type, name))

    async with AsyncZeroconf(ip_version=IPVersion.V4Only) as zc:
        browser = AsyncServiceBrowser(zc.zeroconf, SERVICES, handlers=[changed])
        try:
            await asyncio.sleep(2)
        finally:
            await browser.async_cancel()
        infos = await asyncio.gather(*(zc.async_get_service_info(kind, name, timeout=1200)
                                       for kind, name in sorted(services)))
    results = {}
    for info in infos:
        if not info or not info.port:
            continue
        scheme = "ipps" if info.type == SERVICES[1] else "ipp"
        path = (info.properties.get(b"rp") or b"ipp/print").decode(errors="replace").lstrip("/")
        for ip in info.parsed_addresses(IPVersion.V4Only):
            if not lan(ip):
                continue
            host = (info.server or "").rstrip(".") or ip
            uri = f"{scheme}://{host}:{info.port}/{path}"
            try:
                endpoint(uri)
            except ValueError:
                continue
            results[ip, uri] = dict(name=info.name.removesuffix("." + info.type), ip=ip, uri=uri)
    return list(results.values())


def field(tag, name, value):
    return bytes([tag]) + struct.pack(">H", len(name)) + name + struct.pack(">H", len(value)) + value


def operation(uri, code):
    return (struct.pack(">BBHIB", 1, 1, code, 1, 1)
            + field(0x47, b"attributes-charset", b"utf-8")
            + field(0x48, b"attributes-natural-language", b"en")
            + field(0x45, b"printer-uri", uri.encode()))


def query(uri):
    return (operation(uri, 11) + b"".join(field(0x44, b"" if i else b"requested-attributes", key.encode())
                       for i, key in enumerate(ATTRIBUTES)) + b"\x03")


def parse(data, job=False):
    """Read printer or job attributes, including nested loaded media sizes."""
    if len(data) < 9 or data[0] not in (1, 2) or data[2] or data[4:8] != b"\0\0\0\1":
        raise ValueError
    pos = 8

    def read():
        nonlocal pos
        size = int.from_bytes(data[pos:pos+2], "big")
        pos += 2 + size
        if pos > len(data):
            raise ValueError
        return data[pos-size:pos]

    def collection(depth=0):
        """Read a bounded IPP collection, retaining only media-related members."""
        nonlocal pos
        if depth > 8:
            raise ValueError
        item = {}
        member = ""
        while pos < len(data):
            tag = data[pos]
            pos += 1
            if tag < 16 or read():
                raise ValueError
            value = read()
            if tag == 0x37:  # endCollection
                if value:
                    raise ValueError
                return item
            if tag == 0x4a:  # memberAttrName
                member = value.decode("ascii")
            elif tag == 0x34:
                nested = collection(depth + 1)
                if member == "media-size":
                    item[member] = nested
            elif member in ("x-dimension", "y-dimension") and tag == 0x21 and len(value) == 4:
                item[member] = int.from_bytes(value, "big", signed=True)
            elif member in ("media-size-name", "media-key", "media-type") and tag in (0x42, 0x44):
                item[member] = value.decode(errors="replace").strip(" \x00")
        raise ValueError

    attrs = {"job-id": [], "job-state": [], "job-state-reasons": []} if job else {key: [] for key in ATTRIBUTES}
    group, name = None, ""
    while pos < len(data):
        tag = data[pos]
        pos += 1
        if tag == 3:
            if not any(attrs.values()):
                raise ValueError
            return attrs
        if tag < 16:
            group, name = tag, ""
            continue
        name = read().decode("ascii") or name
        raw = read()
        if tag == 0x34:
            item = collection()
            if not job and group == 4 and name == "media-col-ready" and item:
                attrs[name].append(item)
            continue
        if group != (2 if job else 4) or name not in attrs or name == "media-col-ready":
            continue
        if tag == 0x21 and name == "job-id" and len(raw) == 4:
            attrs[name].append(int.from_bytes(raw, "big"))
        elif job and tag == 0x44 and name == "job-state-reasons":
            attrs[name].append(raw.decode(errors="replace"))
        elif tag == 0x22 and name == "printer-is-accepting-jobs" and len(raw) == 1:
            attrs[name].append(bool(raw[0]))
        elif tag in (0x41, 0x42, 0x44, 0x49) and not job and name not in ("printer-state", "printer-is-accepting-jobs"):
            value = raw.decode(errors="replace")
            if name in ("media-ready", "media-supported"):
                # Some printers return an empty keyword instead of omitting media-ready.
                value = value.strip(" \t\r\n\x00")
                if not value:
                    continue
            attrs[name].append(value)
        elif tag == 0x23 and name in ("printer-state", "operations-supported", "job-state") and len(raw) == 4:
            attrs[name].append(int.from_bytes(raw, "big"))
        elif tag == 0x32 and name.endswith("resolution-supported") and len(raw) == 9:
            x, y, unit = struct.unpack(">IIB", raw)
            attrs[name].append(f"{x} × {y} {'dpi' if unit == 3 else 'dpcm'}")
    raise ValueError


class InvalidReply(ValueError):
    """The service responded, but did not return usable IPP attributes."""


class CertificateChanged(ValueError):
    """The peer no longer presents the certificate the admin approved."""


def inspection_error(exc):
    if isinstance(exc, CertificateChanged):
        return "ippCertChanged", ""
    if isinstance(exc, InvalidReply):
        return "ippReply", str(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        return "ippHttp", f"HTTP {exc.response.status_code}"
    if isinstance(exc, socket.gaierror):
        return "ippDns", ""
    if isinstance(exc, httpx.ConnectTimeout):
        return "ippConnectTimeout", ""
    if isinstance(exc, httpx.ReadTimeout):
        return "ippReadTimeout", ""
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "timeout", ""
    if isinstance(exc, ValueError):
        return "ippAddressError", ""
    cause = exc
    seen = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, ssl.SSLCertVerificationError) and getattr(cause, "verify_code", None) == 18:
            return "ippSelfSigned", ""
        if isinstance(cause, ssl.SSLError):
            return "ippTls", ""
        if isinstance(cause, ConnectionRefusedError):
            return "ippRefused", ""
        cause = cause.__cause__ or cause.__context__
    if isinstance(exc, httpx.ConnectError):
        return "ippConnect", ""
    return "ippFailed", ""


def printer_client(pin, timeout):
    if not pin:
        return httpx.AsyncClient(trust_env=False, timeout=timeout)
    # A separate pool for exactly one approved certificate. aiohttp checks the
    # peer's DER fingerprint on each new connection before sending HTTP bytes.
    connector = aiohttp.TCPConnector(ssl=aiohttp.Fingerprint(bytes.fromhex(pin)))
    return aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=timeout),
                                 auto_decompress=False, trust_env=False)


async def peer_digest(ip, port, host):
    # Handshake only. This socket never carries HTTP, IPP or print data.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    _, writer = await asyncio.open_connection(ip, port, ssl=context, server_hostname=host)
    try:
        cert = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
        return hashlib.sha256(cert).hexdigest()
    finally:
        writer.close()


async def probe(client, scheme, host, port, path, ip, *, preview=False):
    if scheme == "ipp":
        try:
            return await read_printer(client, scheme, host, port, path, ip)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 426:
                raise
    uri = f"ipps://{host}:{port}{path}"
    try:
        return await read_printer(client, "ipps", host, port, path, ip)
    except (httpx.ConnectError, CertificateChanged) as exc:
        code, _ = inspection_error(exc)
        if code not in ("ippSelfSigned", "ippCertChanged"):
            raise
        candidate = dict(uri=uri, ip=ip, trust_required=code)
        if preview:
            candidate["fingerprint"] = await peer_digest(ip, port, host)
        return candidate


async def inspect(address, ip=None, pin=None):
    scheme, host, port, path = endpoint(address)
    if ip is None:
        addresses = await asyncio.get_running_loop().getaddrinfo(
            host, port, family=socket.AF_INET, type=socket.SOCK_STREAM)
        ip = next((a[4][0] for a in addresses if lan(a[4][0])), None)
    if not ip or not lan(ip):
        raise ValueError
    if pin and scheme != "ipps":
        raise ValueError
    async with printer_client(pin, 4) as client:
        return await probe(client, scheme, host, port, path, ip, preview=True)


async def read_printer(client, scheme, host, port, path, ip):
    uri = f"{scheme}://{host}:{port}{path}"
    data = await exchange(client, scheme, host, port, path, ip, query(uri))
    try:
        attrs = parse(data)
    except ValueError:
        if len(data) >= 8 and data[0] in (1, 2) and data[2] and data[4:8] == b"\0\0\0\1":
            raise InvalidReply(f"IPP 0x{data[2:4].hex()}") from None
        raise InvalidReply(f"{len(data)} B") from None
    model = (attrs["printer-make-and-model"] or [""])[0]
    driver = None
    if re.search(r"\bBrother\s+QL-720NW\b", model, re.I):
        driver = "ql720nw"
    elif re.search(r"\bDYMO\s+LabelWriter\s+550\s+Turbo\b", model, re.I):
        driver = "550t"
    elif FORMATS.intersection(attrs["document-format-supported"]):
        driver = "ipp"
    # A queue name is for display only. Match dedicated drivers by model.
    name = " ".join((attrs["printer-name"] or [""])[0].replace("\x00", " ").split())
    display = (name or " ".join(model.replace("\x00", " ").split()))[:80].strip()
    return dict(ip=ip, uri=uri, model=model, ipp_name=display, driver=driver, attributes=attrs)


async def exchange(client, scheme, host, port, path, ip, payload, *, submission=None, timeout=None):
    # Pin the LAN address while preserving the DNS-SD hostname for TLS and IPP.
    authority = f"{host}:{port}"
    transport = "https" if scheme == "ipps" else "http"
    headers = {"Host": authority, "Content-Type": "application/ipp", "Accept-Encoding": "identity"}
    url = f"{transport}://{ip}:{port}{path}"
    options = {}
    extensions = {"sni_hostname": host}
    if submission is not None:
        # Keep the print response separate from subsequent job polling.
        headers["Connection"] = "close"
        options["timeout"] = timeout

        async def record_upload(event, info):
            if event.endswith(".send_request_body.complete"):
                submission.step("ippResponse")

        extensions["trace"] = record_upload
    if isinstance(client, aiohttp.ClientSession):
        if scheme != "ipps":
            raise ValueError
        try:
            async with client.post(url, headers=headers, data=payload, server_hostname=host,
                                   allow_redirects=False, **options) as response:
                if not 200 <= response.status < 300:
                    raise httpx.HTTPStatusError("IPPS", request=httpx.Request("POST", url),
                                                response=httpx.Response(response.status))
                return await read_body(response.content.iter_chunked(16384))
        except aiohttp.ServerFingerprintMismatch as exc:
            raise CertificateChanged from exc
        except aiohttp.ClientError as exc:
            raise httpx.TransportError("IPPS") from exc
    async with client.stream("POST", url, headers=headers,
                             extensions=extensions, content=payload, **options) as response:
        response.raise_for_status()
        return await read_body(response.aiter_raw())


async def read_body(chunks):
    data = bytearray()
    async for chunk in chunks:
        data.extend(chunk)
        if len(data) > 262144:
            raise InvalidReply("> 256 KiB")
    return bytes(data)


async def find_printers(start, end):
    """Check one small batch using only the standard IPP print resource."""
    async def check(ip):
        try:
            result = await asyncio.wait_for(
                probe(client, "ipp", ip, 631, "/ipp/print", ip), timeout=2.5)
        except (ValueError, OSError, httpx.HTTPError):
            return None
        if result.get("trust_required"):
            return result
        return dict(ip=ip, uri=result["uri"], name=result.get("ipp_name") or result["model"], driver=result["driver"])

    async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(1.5, connect=0.8)) as client:
        results = await asyncio.gather(*(check(str(IPv4Address(i))) for i in range(start, end)))
    return [printer for printer in results if printer]
