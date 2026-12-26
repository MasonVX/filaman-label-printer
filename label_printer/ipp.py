"""On-demand DNS-SD discovery and IPP printer inspection."""
import asyncio
import re
import socket
import ssl
import struct
from ipaddress import IPv4Address, IPv4Network
from urllib.parse import urlsplit

import httpx
from zeroconf import IPVersion, ServiceStateChange
from zeroconf.asyncio import AsyncServiceBrowser, AsyncZeroconf

NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
SERVICES = ["_ipp._tcp.local.", "_ipps._tcp.local."]
ATTRIBUTES = ("printer-make-and-model", "printer-state", "document-format-supported",
              "media-ready", "media-supported", "printer-resolution-supported",
              "printer-is-accepting-jobs", "operations-supported", "pwg-raster-document-type-supported",
              "pwg-raster-document-resolution-supported", "printer-state-reasons")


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
    """Read flat printer or job attributes, ignoring unsupported value types."""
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
        if group != (2 if job else 4) or name not in attrs:
            continue
        if tag == 0x21 and name == "job-id" and len(raw) == 4:
            attrs[name].append(int.from_bytes(raw, "big"))
        elif job and tag == 0x44 and name == "job-state-reasons":
            attrs[name].append(raw.decode(errors="replace"))
        elif tag == 0x22 and name == "printer-is-accepting-jobs" and len(raw) == 1:
            attrs[name].append(bool(raw[0]))
        elif tag in (0x41, 0x42, 0x44, 0x49) and not job and name not in ("printer-state", "printer-is-accepting-jobs"):
            attrs[name].append(raw.decode(errors="replace"))
        elif tag == 0x23 and name in ("printer-state", "operations-supported", "job-state") and len(raw) == 4:
            attrs[name].append(int.from_bytes(raw, "big"))
        elif tag == 0x32 and name.endswith("resolution-supported") and len(raw) == 9:
            x, y, unit = struct.unpack(">IIB", raw)
            attrs[name].append(f"{x} × {y} {'dpi' if unit == 3 else 'dpcm'}")
    raise ValueError


class InvalidReply(ValueError):
    """The service responded, but did not return usable IPP attributes."""


def inspection_error(exc):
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
        if isinstance(cause, ssl.SSLError):
            return "ippTls", ""
        if isinstance(cause, ConnectionRefusedError):
            return "ippRefused", ""
        cause = cause.__cause__ or cause.__context__
    if isinstance(exc, httpx.ConnectError):
        return "ippConnect", ""
    return "ippFailed", ""


async def inspect(address, ip=None):
    scheme, host, port, path = endpoint(address)
    if ip is None:
        addresses = await asyncio.get_running_loop().getaddrinfo(
            host, port, family=socket.AF_INET, type=socket.SOCK_STREAM)
        ip = next((a[4][0] for a in addresses if lan(a[4][0])), None)
    if not ip or not lan(ip):
        raise ValueError
    async with httpx.AsyncClient(trust_env=False, timeout=4) as client:
        return await read_printer(client, scheme, host, port, path, ip)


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
    elif {"image/pwg-raster", "application/pdf"}.intersection(attrs["document-format-supported"]):
        driver = "ipp"
    return dict(ip=ip, uri=uri, model=model, driver=driver, attributes=attrs)


async def exchange(client, scheme, host, port, path, ip, payload):
    # Pin the LAN address while preserving the DNS-SD hostname for TLS and IPP.
    authority = f"{host}:{port}"
    transport = "https" if scheme == "ipps" else "http"
    async with client.stream("POST", f"{transport}://{ip}:{port}{path}",
                             headers={"Host": authority, "Content-Type": "application/ipp",
                                      "Accept-Encoding": "identity"},
                             extensions={"sni_hostname": host}, content=payload) as response:
        response.raise_for_status()
        data = bytearray()
        async for chunk in response.aiter_raw():
            data.extend(chunk)
            if len(data) > 262144:
                raise InvalidReply("> 256 KiB")
    return bytes(data)


async def find_printers(start, end):
    """Check one small batch using only the standard IPP print resource."""
    async def check(ip):
        try:
            result = await asyncio.wait_for(
                read_printer(client, "ipp", ip, 631, "/ipp/print", ip), timeout=1.5)
        except (ValueError, OSError, httpx.HTTPError):
            return None
        return dict(ip=ip, uri=result["uri"], name=result["model"], driver=result["driver"])

    async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(1.5, connect=0.8)) as client:
        results = await asyncio.gather(*(check(str(IPv4Address(i))) for i in range(start, end)))
    return [printer for printer in results if printer]
