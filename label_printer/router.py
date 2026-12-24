from pathlib import Path
import fcntl
import hashlib
import io
from ipaddress import IPv4Address, IPv4Network
from tempfile import NamedTemporaryFile
from typing import Literal

from fastapi import APIRouter, HTTPException, Response, Header, Request, Query
from starlette.concurrency import run_in_threadpool
from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.api.deps import RequirePermission, DBSession
from app.core.config import DATA_DIR
from . import brother, dymo
from .common import PrinterError, dots

router = APIRouter(prefix="/label-printer", dependencies=[RequirePermission("admin:plugins_manage")])
STATE = DATA_DIR / "plugin_state" / "label_printer.json"


DRIVERS = {"550t": dymo, "ql720nw": brother}
BY_ROLL = {roll: driver for driver in DRIVERS.values() for roll in driver.ROLLS}
Roll = Literal[*BY_ROLL]


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Literal[*DRIVERS]
    ip: IPv4Address
    port: int = Field(strict=True, ge=1, le=65535)
    roll: Roll
    snmp: bool = Field(False, strict=True)
    raw_only: bool = Field(False, strict=True)

    @model_validator(mode="after")
    def check_roll(self):
        if self.snmp and (self.model != "ql720nw" or self.raw_only):
            raise ValueError("SNMP requires Brother with send-only mode disabled.")
        if self.raw_only and self.model != "ql720nw":
            raise ValueError("Send-only mode requires the Brother QL-720NW.")
        if self.roll not in DRIVERS[self.model].ROLLS:
            raise ValueError("Select a roll supported by this printer.")
        return self

    @field_validator("ip", mode="before")
    @classmethod
    def lan_only(cls, value):
        if isinstance(value, str) and any(IPv4Address(value) in IPv4Network(net)
                for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            return value
        raise ValueError("Enter a private IPv4 address.")


@router.get("/config")
def config():
    try:
        return Settings.model_validate_json(STATE.read_bytes())
    except FileNotFoundError:
        return None


@router.put("/config")
def save(settings: Settings):
    STATE.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with NamedTemporaryFile(dir=STATE.parent, delete=False) as tmp:
        tmp.write(settings.model_dump_json().encode())
    Path(tmp.name).replace(STATE)
    return settings


@router.get("/preview/{roll}")
def preview(roll: Roll):
    return png(BY_ROLL[roll].sample(roll))


def png(image):
    out = io.BytesIO()
    image.save(out, "PNG")
    return Response(out.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/test/{action}")
def test(action: Literal["status", "print"], settings: Settings):
    return dispatch(settings, action == "print")


def dispatch(settings, printing, image=None):
    STATE.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with STATE.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise HTTPException(409, {"code": "locked", "message": "Another printer operation is in progress."})
        try:
            return DRIVERS[settings.model].run(settings, printing, image=image)
        except PrinterError as exc:
            raise HTTPException(502, {
                "code": exc.code, "message": str(exc),
                "status": exc.status, "uncertain": exc.uncertain,
                "diagnostics": exc.diagnostics,
            }) from exc


def fit(source, roll):
    canvas = Image.new("1", BY_ROLL[roll].image_size(roll), 1)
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


@router.get("/spool/{spool_id}/preview")
async def spool_preview(spool_id: int, roll: Roll, request: Request, db: DBSession,
                        preset_id: int | None = Query(None, ge=0),
                        principal=RequirePermission("spools:read")):
    image, preview_id = await render(request, db, principal, spool_id, roll, preset_id)
    response = png(image)
    response.headers["X-Preview-Id"] = preview_id
    return response


@router.post("/spool/{spool_id}/print")
async def spool_print(spool_id: int, settings: Settings, request: Request, db: DBSession,
                      preview_id: str = Header(alias="X-Preview-Id"),
                      preset_id: int | None = Query(None, ge=0),
                      principal=RequirePermission("spools:read")):
    image, current_id = await render(request, db, principal, spool_id, settings.roll, preset_id)
    if current_id != preview_id:
        raise HTTPException(409, {"code": "stale", "message": "The label changed. Reload the preview."})
    return await run_in_threadpool(dispatch, settings, True, image)
