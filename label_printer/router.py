import asyncio
import fcntl
import hashlib
import io
import time
from contextlib import contextmanager
from ipaddress import IPv4Address
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response, Header, Request, Query
from starlette.concurrency import run_in_threadpool
from PIL import Image, ImageOps
from pydantic import AfterValidator, UUID4, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.api.deps import RequirePermission, DBSession
from app.core.config import DATA_DIR
from . import access, brother, common, dymo, dymo450, generic, ipp, media, store
from .common import PrinterError, dots

router = APIRouter(prefix="/label-printer")
admin = APIRouter(dependencies=[RequirePermission("admin:plugins_manage")])
STATE = DATA_DIR / "plugin_state" / "label_printer.json"


DRIVERS = {"450t": dymo450, "550t": dymo, "ql720nw": brother, "ipp": generic}
# Both DYMO models share the same preview geometry and sample renderer.
BY_ROLL = {roll: driver for driver in DRIVERS.values() for roll in driver.ROLLS}

def validate_roll(roll):
    if roll not in BY_ROLL:
        media.dimensions(roll)
    return roll


Roll = Annotated[str, Field(max_length=32), AfterValidator(validate_roll)]
Fingerprint = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Literal[*DRIVERS]
    ip: IPv4Address
    port: int = Field(strict=True, ge=1, le=65535)
    roll: Literal["auto"] | Roll
    auto_length: float | None = Field(None, strict=True, ge=12, le=1000, multiple_of=0.01)
    printer_name: str | None = Field(None, max_length=80)
    ipp_name: str | None = Field(None, max_length=80)
    certificate_sha256: Fingerprint | None = None
    ipp_uri: str | None = Field(None, max_length=1024)
    snmp: bool = Field(False, strict=True)
    ipp_snmp: bool | None = Field(None, strict=True)
    raw_only: bool = Field(False, strict=True)

    @field_validator("printer_name", "ipp_name")
    @classmethod
    def clean_name(cls, value):
        return " ".join((value or "").split()) or None

    @model_validator(mode="after")
    def check_roll(self):
        if self.certificate_sha256 and (not self.ipp_uri or ipp.endpoint(self.ipp_uri)[0] != "ipps"):
            raise ValueError("Certificate trust requires IPPS.")
        if self.ipp_uri is not None:
            _, host, port, _ = ipp.endpoint(self.ipp_uri)
            if self.model != "ipp" or port != self.port or (
                    host.replace(".", "").isdigit() and host != str(self.ip)):
                raise ValueError("Check the IPP address and port.")
        if self.ipp_name and self.model != "ipp":
            raise ValueError("A detected name requires IPP.")
        if self.ipp_snmp and self.model != "ipp":
            raise ValueError("Optional media lookup requires IPP.")
        if self.model == "450t" and not self.snmp:
            raise ValueError("The DYMO Print Server requires SNMP.")
        if self.snmp and (self.model not in ("ql720nw", "450t") or self.raw_only):
            raise ValueError("SNMP requires a supported printer with send-only mode disabled.")
        if self.raw_only and self.model != "ql720nw":
            raise ValueError("Send-only mode requires the Brother QL-720NW.")
        if self.auto_length is not None and self.roll != "auto":
            raise ValueError("Automatic length requires automatic media selection.")
        if self.model == "ipp":
            if self.roll != "auto":
                media.dimensions(self.roll)
        elif self.roll not in DRIVERS[self.model].ROLLS:
            raise ValueError("Select a roll supported by this printer.")
        return self

    @field_validator("ip", mode="before")
    @classmethod
    def lan_only(cls, value):
        if isinstance(value, str) and ipp.lan(value):
            return value
        raise ValueError("Enter a private IPv4 address.")


class IppTarget(BaseModel):
    ipp_snmp: bool = Field(False, strict=True)
    certificate_sha256: Fingerprint | None = None
    address: str = Field(min_length=1, max_length=1024)
    ip: IPv4Address | None = None


@admin.post("/ipp/discover")
async def discover_printers():
    try:
        return await asyncio.wait_for(ipp.discover(), timeout=6)
    except OSError:
        raise HTTPException(503, detail={"code": "discoveryFailed"}) from None


class IppRange(BaseModel):
    start: IPv4Address
    end: IPv4Address
    offset: int = Field(default=0, strict=True, ge=0, le=255)


@admin.post("/ipp/range")
async def search_range(target: IppRange):
    first = int(target.start)
    total = int(target.end) - first + 1
    if not (ipp.lan(target.start) and ipp.lan(target.end) and target.offset < total <= 256):
        raise HTTPException(422, detail={"code": "invalidRange"})
    # The dialog requests the next batch only while it is still open and searching.
    done = min(total, target.offset + 16)
    printers = await ipp.find_printers(first + target.offset, first + done)
    return dict(printers=printers, done=done, total=total)


@admin.post("/ipp/inspect")
async def inspect_printer(target: IppTarget):
    started = time.monotonic()
    uri = None
    try:
        scheme, host, port, path = ipp.endpoint(target.address)
        uri = f"{scheme}://{host}:{port}{path}"
        ip = str(target.ip) if target.ip else None
        result = await asyncio.wait_for(ipp.inspect(target.address, ip, target.certificate_sha256), timeout=8)
        if result.get("trust_required"):
            return result
        attrs = result["attributes"]
        # A certificate approval must never silently select an unencrypted RAW driver.
        if target.certificate_sha256:
            formats = attrs["document-format-supported"]
            result["driver"] = "ipp" if ipp.FORMATS.intersection(formats) else None
        names = attrs["media-supported"] or attrs["media-ready"]
        supported = media.profiles(names)
        sizes, source = await generic.detect_media(
            attrs, result["ip"], target.ipp_snmp and result["driver"] == "ipp")
        result.update(generic.media_info(sizes, source))
        matching = [roll for roll in supported if media.matches(roll, sizes)]
        result["profiles"] = sorted(supported, key=lambda roll: roll not in matching)
        result["roll_range"] = media.roll_range(names)
        if len(matching) == 1 and media.dimensions(matching[0]) in sizes:
            result["loaded_profile"] = matching[0]
        if len(sizes) == 1 and result["width_only"] and result["roll_range"]:
            width = sizes[0][0]
            limits = result["roll_range"]
            if limits["min_width"] <= width <= limits["max_width"]:
                result["loaded_width"] = width
        return result
    except (ValueError, OSError, httpx.HTTPError) as exc:
        code, reason = ipp.inspection_error(exc)
        raise HTTPException(502, detail=dict(code=code, uri=uri, reason=reason,
                                            elapsed_ms=round((time.monotonic()-started)*1000))) from None


@admin.get("/config", response_model=Settings | None, response_model_exclude_none=True)
def config():
    try:
        return Settings.model_validate_json(STATE.read_bytes())
    except FileNotFoundError:
        return None


@admin.put("/config", response_model=Settings, response_model_exclude_none=True)
def save(settings: Settings):
    STATE.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with NamedTemporaryFile(dir=STATE.parent, delete=False) as tmp:
        tmp.write(settings.model_dump_json().encode())
    Path(tmp.name).replace(STATE)
    return settings


@admin.get("/preview/{roll}")
def preview(roll: Roll):
    return png(BY_ROLL.get(roll, generic).sample(roll))


def png(image):
    out = io.BytesIO()
    image.save(out, "PNG")
    return Response(out.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})


class PrintSettings(Settings):
    # A preview belongs to a concrete profile. Never persist it as a fallback.
    preview_roll: Roll | None = None

    @field_validator("preview_roll")
    @classmethod
    def validate_preview(cls, value):
        if value is not None:
            media.dimensions(value)
        return value

    def render_roll(self):
        if self.roll != "auto":
            return self.roll
        if not self.preview_roll:
            raise HTTPException(409, {"code": "stale", "message": "Reload the label preview."})
        return self.preview_roll


@admin.post("/test/{action}")
def test(action: Literal["status", "print"], settings: PrintSettings):
    if action == "print":
        settings.render_roll()
    return dispatch(settings, action == "print")


@contextmanager
def printer_lock():
    STATE.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with STATE.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise HTTPException(409, {"code": "locked", "message": "Another printer operation is in progress."})
        yield


def dispatch(settings, printing, image=None):
    with printer_lock():
        try:
            return DRIVERS[settings.model].run(settings, printing, image=image)
        except PrinterError as exc:
            raise HTTPException(502, {
                "code": exc.code, "message": str(exc),
                "status": exc.status, "uncertain": exc.uncertain,
                "diagnostics": exc.diagnostics,
            }) from exc


def fit(source, roll):
    canvas = Image.new("1", BY_ROLL.get(roll, generic).image_size(roll), 1)
    margin = dots(3)
    box = (canvas.width - 2*margin, canvas.height - 2*margin)
    fitted = ImageOps.contain(source.convert("L"), box, Image.Resampling.LANCZOS)
    black_white = fitted.point(lambda pixel: 255 if pixel >= 180 else 0, mode="1")
    canvas.paste(black_white, ((canvas.width-fitted.width)//2, (canvas.height-fitted.height)//2))
    return canvas


async def render(request, db, principal, spool_id, roll, preset_id):
    # Use FilaMan's existing renderer with the authenticated user's permissions.
    from app.api.v1.labels import render_spool_label
    response = await render_spool_label(
        spool_id=spool_id, request=request, db=db, principal=principal,
        format="png", width=1024, dpi=None, align="left", orientation="landscape",
        preset_id=preset_id, color="mono", threshold=200,
    )
    with Image.open(io.BytesIO(response.body)) as source:
        image = fit(source, roll)
    identity = f"{spool_id}/{roll}/{preset_id}/".encode() + image.tobytes()
    return image, hashlib.sha256(identity).hexdigest()


@admin.get("/spool/{spool_id}/preview")
async def spool_preview(spool_id: int, roll: Roll, request: Request, db: DBSession,
                        preset_id: int | None = Query(None, ge=0),
                        principal=RequirePermission("spools:read")):
    image, preview_id = await render(request, db, principal, spool_id, roll, preset_id)
    response = png(image)
    response.headers["X-Preview-Id"] = preview_id
    return response


@admin.post("/spool/{spool_id}/print")
async def spool_print(spool_id: int, settings: PrintSettings, request: Request, db: DBSession,
                      preview_id: str = Header(alias="X-Preview-Id"),
                      preset_id: int | None = Query(None, ge=0),
                      principal=RequirePermission("spools:read")):
    image, current_id = await render(request, db, principal, spool_id, settings.render_roll(), preset_id)
    if current_id != preview_id:
        raise HTTPException(409, {"code": "stale", "message": "The label changed. Reload the preview."})
    return await run_in_threadpool(dispatch, settings, True, image)


@admin.get("/access")
async def access_list(db: DBSession, response: Response, principal=RequirePermission("spools:read")):
    response.headers["Cache-Control"] = "no-store"
    return await access.overview(STATE, db, principal)


@admin.put("/access")
async def allow(grant: access.Grant, db: DBSession, principal=RequirePermission("spools:read")):
    await access.save(STATE, db, principal, grant)
    return {"ok": True}


@admin.delete("/access/{identity}")
def revoke(identity: str, principal=RequirePermission("admin:plugins_manage")):
    access.admin_id(principal)
    store.update(STATE, identity, None)
    return {"ok": True}


router.include_router(admin)


class PrintRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spool_id: int = Field(strict=True, gt=0, le=2**63-1)
    template_id: str = Field(min_length=1, max_length=128)
    request_id: UUID4


async def client_principal(request: Request, db: DBSession):
    # FilaMan registration leaves device scopes unset. As in FilaMan's tag
    # reader API, accept this native device principal only on client routes.
    # Each route still requires a separate identity-bound grant via authorize().
    principal = getattr(request.state, "principal", None)
    if principal and principal.auth_type == "device" and principal.scopes is None:
        return principal
    return await RequirePermission("spools:read").dependency(request=request, db=db)


@router.get("/capabilities")
async def capabilities(db: DBSession, response: Response, principal=Depends(client_principal)):
    response.headers["Cache-Control"] = "no-store"
    _, grant = await access.authorize(STATE, db, principal)
    available = await access.allowed(db, grant)
    settings = config()
    names = {"450t": "DYMO LabelWriter 450 Turbo", "550t": "DYMO LabelWriter 550 Turbo", "ql720nw": "Brother QL-720NW", "ipp": "IPP"}
    return dict(api_version=1, configured=settings is not None,
                printer_name=(settings.printer_name or settings.ipp_name or names[settings.model]) if settings else None,
                templates=access.options(available),
                default_template_id=grant["default"] if grant["default"] in available else None)


def problem(info):
    if info.get("mismatch") or info.get("media") == "mismatch":
        return "roll_mismatch"
    if info.get("ipp") and info.get("state") == 4:
        return "printer_busy"
    if (info.get("job") or ("head" in info and info.get("state") in (1, 4, 5))
            or ("flags" in info and info.get("state") in (4, 5)) or info.get("phase")):
        return "printer_busy"
    return "printer_error"


def failure(detail):
    code = detail["code"]
    if code in ("timeout", "disconnected") and (detail.get("diagnostics") or {}).get("stage") == "connect":
        return "printer_offline"
    if code in ("ippMediaMismatch", "ippAutoMissing", "ippAutoLength"):
        return "roll_mismatch"
    if code in ("printer_busy", "roll_mismatch", "timeout"):
        return code
    if code == "locked":
        return "printer_busy"
    if code == "not_ready":
        return problem(detail.get("status") or {})
    if code in ("disconnected", "snmp_unavailable", "incomplete"):
        return "transport_error"
    return "printer_error"


def bounded_dispatch(deadline, settings, image=None):
    with common.deadline_at(deadline):
        common.remaining_timeout(35)
        return dispatch(settings, image is not None, image)


@router.get("/status")
async def live_status(db: DBSession, response: Response, principal=Depends(client_principal)):
    response.headers["Cache-Control"] = "no-store"

    def result(status, reason=None):
        return dict(api_version=1, status=status, reason_code=reason)

    deadline = time.monotonic() + 10
    try:
        async with asyncio.timeout(10):
            await access.authorize(STATE, db, principal)
            settings = config()
            if not settings:
                return result("unconfigured", "printer_unconfigured")
            info = await run_in_threadpool(bounded_dispatch, deadline, settings)
            if info.get("ready"):
                return result("ready")
            if info.get("tcp_only"):
                return result("unknown")
            reason = problem(info)
    except HTTPException as exc:
        if exc.status_code not in (409, 502):
            raise
        reason = failure(exc.detail)
    except TimeoutError:
        reason = "timeout"
    return result({"printer_busy": "busy", "printer_offline": "offline"}.get(reason, "unknown"), reason)


async def prepare(job, request, db, principal, grant, settings, deadline):
    available = await access.allowed(db, grant)
    if job.template_id not in available:
        return None, "template_unavailable"
    if not settings:
        return None, "printer_unconfigured"
    # Reject an occupied printer before rendering. Dispatch takes the same
    # nonblocking lock again to handle races while the image is being built.
    try:
        with printer_lock():
            pass
    except HTTPException as exc:
        if exc.status_code == 409:
            return None, "printer_busy"
        raise
    if settings.roll == "auto":
        try:
            status = await run_in_threadpool(bounded_dispatch, deadline, settings)
        except HTTPException as exc:
            if exc.status_code in (409, 502):
                return None, failure(exc.detail)
            raise
        if not status["ready"]:
            return None, problem(status)
        settings.preview_roll = status["resolved_roll"]
    preset = 0 if job.template_id == "default" else int(job.template_id.split(":")[1])
    # FilaMan scopes saved designs and images by user_id. Pass only the
    # authorized template owner to the renderer, never their session or roles.
    renderer = SimpleNamespace(user_id=grant["owner"]) if preset else principal
    try:
        image, _ = await render(request, db, renderer, job.spool_id, settings.render_roll(), preset)
    except HTTPException as exc:
        if exc.status_code == 422 or (exc.status_code == 404 and exc.detail == "Label preset not found"):
            return None, "template_unavailable"
        if exc.status_code in (429, 503):
            return None, "printer_busy"
        raise
    return image, None


@router.post("/print-spool")
async def print_spool(job: PrintRequest, request: Request, db: DBSession,
                      principal=Depends(client_principal)):
    deadline = time.monotonic() + 35

    def result(outcome, reason):
        if outcome == "missing":
            raise HTTPException(404, "Spool not found")
        return dict(api_version=1, **job.model_dump(mode="json"), outcome=outcome, reason_code=reason)

    reserved = submitting = False
    try:
        async with asyncio.timeout(35):
            key, grant = await access.authorize(STATE, db, principal)
            previous = store.reserve(STATE, key, job)
            if previous:
                return result(*previous)
            reserved = True
            settings = config()
            attempt = PrintSettings(**settings.model_dump(mode="json")) if settings else None
            image, reason = await prepare(job, request, db, principal, grant, attempt, deadline)
            outcome = "not_sent"
            if image is not None:
                # A revocation or printer change during rendering cancels this attempt.
                if store.grant(STATE, key) != grant:
                    raise HTTPException(403, "Print access changed")
                if config() != settings:
                    reason = "printer_error"
                else:
                    submitting = True
                    reply = await run_in_threadpool(bounded_dispatch, deadline, attempt, image)
                    outcome = "confirmed" if reply.get("confirmed") else "sent_unconfirmed"
    except HTTPException as exc:
        if not reserved:
            raise
        if exc.status_code == 404:
            outcome, reason = "missing", None
        elif submitting and exc.status_code in (409, 502):
            outcome = "outcome_unknown" if exc.detail.get("uncertain") else "not_sent"
            reason = failure(exc.detail)
        else:
            store.finish(STATE, key, job, "not_sent", "printer_error")
            raise
    except TimeoutError:
        outcome, reason = ("outcome_unknown" if submitting else "not_sent"), "timeout"
    if reserved:
        store.finish(STATE, key, job, outcome, reason)
    return result(outcome, reason)
