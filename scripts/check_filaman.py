"""Optional smoke test against an adjacent FilaMan checkout. No network or printer."""
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from uuid import uuid4
from unittest.mock import patch
from fastapi import Request, FastAPI
from httpx import ASGITransport, AsyncClient
from app.api.deps import get_db
from app.api.v1.admin import create_device, DeviceCreate
from app.api.v1.devices import register_device
from app.core import middleware
from app.core.security import Principal
from app.models.user import User, UserApiKey
from app.models.plugin import InstalledPlugin
from app.services.plugin_ui_launchers import discover_ui_launchers
from app.models.label_preset import LabelPreset, label_preset_name_key
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.seeds import run_all_seeds
from app.models import Base, Filament, Manufacturer, Spool, SpoolStatus
from app.services.plugin_service import PluginInstallService, _preflight_plugin_router

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from label_printer.router import render
from label_printer import router as plugin


async def check_clients(db, spool_id):
    owner = User(email="owner@example.test", is_superadmin=True)
    db.add(owner)
    await db.commit()
    user = Principal("session", user_id=owner.id, is_superadmin=True)
    scanner = await create_device(DeviceCreate(name="Scanner", device_type="scanner"), db, user)
    registration = await register_device(db, scanner["device_code"])
    token = "Device " + registration["token"]
    key = UserApiKey(user_id=owner.id, name="Lab", key_hash="fixture", scopes=["spools:read"])
    preset = LabelPreset(user_id=owner.id, preset_type="spool", name="Lab",
        name_key=label_preset_name_key("Lab"), data={"version": 2, "design": {"version": 2,
        "label": {"widthMm": 60, "heightMm": 40, "marginMm": 1, "border": False},
        "elements": [{"id": "text", "type": "text", "x": 1, "y": 1, "w": 40, "h": 10,
                      "template": "{filament.raw_material_weight_g}"}]}})
    db.add_all([key, preset])
    await db.commit()
    device = Principal("device", device_id=scanner["id"], scopes=None)
    api_key = Principal("api_key", api_key_id=key.id, user_id=owner.id, scopes=key.scopes, is_superadmin=True)
    app = FastAPI()
    app.include_router(plugin.router)
    app.dependency_overrides[get_db] = lambda: db

    @app.middleware("http")
    async def principal_fixture(request, call_next):
        if not request.headers.get("authorization"):
            request.state.principal = current
        return await call_next(request)

    app.add_middleware(middleware.AuthMiddleware)
    current = None
    with patch.object(middleware, "async_session_maker", async_sessionmaker(db.bind, expire_on_commit=False)), \
            tempfile.TemporaryDirectory() as work, patch.object(plugin, "STATE", Path(work)/"test.json"), \
            patch.object(plugin.dymo, "run", return_value={"ready": True}) as driver:
        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://example.test/label-printer/") as client:
            assert (await client.get("capabilities")).status_code == 401
            client.headers["authorization"] = token
            assert (await client.get("capabilities")).status_code == 403
            assert (await client.get("access")).status_code == 403
            client.headers.pop("authorization")
            current = user
            listing = (await client.get("access")).json()
            subject = f"device:{device.device_id}"
            template = f"preset:{preset.id}"
            assert subject in {row["id"] for row in listing["identities"]}
            grant = dict(identity=subject, template_ids=["default", template], default_template_id=template)
            assert (await client.put("access", json=grant)).status_code == 200
            assert (await client.put("access", json=dict(grant, identity=f"api_key:{key.id}"))).status_code == 200
            assert (await client.put("config", json=dict(ip="192.168.10.8", port=9100,
                    model="550t", roll="99012"))).status_code == 200
            current = None
            client.headers["authorization"] = token
            caps = await client.get("capabilities")
            assert caps.status_code == 200, (caps.status_code, caps.text)
            assert caps.json()["default_template_id"] == template
            assert (await client.get("config")).status_code == 403
            assert (await client.get("access")).status_code == 403
            driver.assert_not_called()
            job = dict(spool_id=spool_id, template_id=template, request_id=str(uuid4()))
            response = await client.post("print-spool", json=job)
            assert response.json().get("outcome") == "sent_unconfirmed", response.text
            assert driver.call_args.kwargs["image"].getextrema() == (0, 255)
            assert (await client.post("print-spool", json=job)).json() == response.json()
            driver.assert_called_once()
            assert (await client.get("status")).json()["status"] == "ready"
            driver.reset_mock()
            client.headers.pop("authorization")
            current = api_key
            assert (await client.post("print-spool", json=dict(job, template_id="default"))).status_code == 200
            assert driver.call_count == 1
            current = device
            device.scopes = []
            assert (await client.get("status")).status_code == 403
            device.scopes = ["spools:read"]
            await db.delete(preset)
            await db.commit()
            assert (await client.get("capabilities")).json()["default_template_id"] is None
            unavailable = await client.post("print-spool", json=dict(job, request_id=str(uuid4())))
            assert unavailable.json()["reason_code"] == "template_unavailable"
            owner.is_superadmin = False
            await db.commit()
            assert (await client.get("status")).status_code == 403
            owner.is_superadmin = True
            await db.commit()
            current = user
            assert (await client.delete("access/" + subject)).status_code == 200
            current = None
            client.headers["authorization"] = token
            assert (await client.get("capabilities")).status_code == 403
            assert (await client.post("print-spool", json=job)).status_code == 403
            assert driver.call_count == 1
    print("Client grants, renderer, permissions and deduplication OK")


async def check(archive):
    data = Path(archive).read_bytes()
    with tempfile.TemporaryDirectory() as work:
        PluginInstallService._validate_zip(data)
        root = PluginInstallService._extract_zip(data, work)
        PluginInstallService._validate_manifest(root)
        await _preflight_plugin_router(root)
        print("FilaMan plugin preflight OK")

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        await run_all_seeds(db)
        with tempfile.TemporaryDirectory() as work:
            root = PluginInstallService._extract_zip(data, work)
            manifest = json.loads((root / "plugin.json").read_text())
            db.add(InstalledPlugin(**{key: manifest[key] for key in
                ("name", "plugin_key", "page_url", "plugin_type", "version", "capabilities")}))
            await db.flush()
            with patch("app.services.plugin_service.PLUGINS_DIR", root.parent):
                for surface, mode, expected in [
                    ("filaments.editor", "edit", ["quick-editor"]),
                    ("filaments.editor", "create", []),
                    ("filaments.selection", None, ["quick-selection"]),
                ]:
                    items = await discover_ui_launchers(db, surface, mode)
                    assert [item.launcher_id for item in items] == expected
            print("Native FilaMan launcher discovery OK")
        manufacturer = Manufacturer(name="Label Lab")
        db.add(manufacturer)
        await db.flush()
        filament = Filament(manufacturer_id=manufacturer.id, designation="Test PLA",
                            material_type="PLA", diameter_mm=1.75, raw_material_weight_g=1000)
        status = await db.scalar(select(SpoolStatus).where(SpoolStatus.key == "active"))
        spool = Spool(filament=filament, status=status, initial_total_weight_g=1200,
                      remaining_weight_g=850)
        db.add(spool)
        await db.commit()
        request = Request(dict(type="http", scheme="http", server=("example.test", 80),
                               headers=[], path="/", query_string=b""))
        args = (request, db, SimpleNamespace(user_id=1), spool.id, "99012", 0)
        image, token = await render(*args)
        assert image.getextrema() == (0, 255)
        assert (await render(*args))[1] == token
        for stock in ("DK-11201", "DK-11208", "DK-11202", "DK-22205"):
            preview, _ = await render(*args[:4], stock, 0)
            assert preview.getextrema() == (0, 255)
        if len(sys.argv) > 2:
            image.save(sys.argv[2])
        print("Spool preview OK", image.size)
        await check_clients(db, spool.id)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(check(sys.argv[1]))
