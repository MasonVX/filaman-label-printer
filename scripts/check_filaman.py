"""Optional smoke test against an adjacent FilaMan checkout. No network or printer."""
import asyncio
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.seeds import run_all_seeds
from app.models import Base, Filament, Manufacturer, Spool, SpoolStatus
from app.services.plugin_service import PluginInstallService, _preflight_plugin_router

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from label_printer.router import render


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
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(check(sys.argv[1]))
