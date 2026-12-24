"""HTTP contract with an isolated FilaMan permission and renderer fixture."""
import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from typing import Annotated
from unittest.mock import AsyncMock, patch

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.testclient import TestClient
from PIL import Image


def permission(scope):
    def check(request: Request):
        if scope not in request.headers.get("scopes", "").split():
            raise HTTPException(403)
        return "user"
    return Depends(check)


class Routes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fake = {name: ModuleType(name) for name in (
            "app", "app.api", "app.core", "app.api.deps", "app.core.config",
            "app.api.v1", "app.api.v1.labels")}
        fake["app.api.deps"].RequirePermission = permission
        fake["app.api.deps"].DBSession = Annotated[object, Depends(lambda: "db")]
        fake["app.core.config"].DATA_DIR = Path(tmp.name)
        self.renderer = AsyncMock()
        fake["app.api.v1.labels"].render_spool_label = self.renderer
        modules = patch.dict(sys.modules, fake)
        modules.start()
        self.addCleanup(modules.stop)
        from label_printer import router
        self.api = router
        self.state = patch.object(router, "STATE", Path(tmp.name)/"settings.json")
        self.state.start()
        self.addCleanup(self.state.stop)
        app = FastAPI()
        app.include_router(router.router)
        self.client = TestClient(app, base_url="http://test/label-printer/")
        self.addCleanup(self.client.close)
        self.client.headers["scopes"] = "admin:plugins_manage spools:read"
        self.cfg = dict(ip="192.168.3.15", port=9100, model="550t", roll="99010", raw_only=False, snmp=False)
        self.driver = patch.object(router.dymo, "run", return_value={"job": 42})
        self.run_driver = self.driver.start()
        self.addCleanup(self.driver.stop)

    def test_permissions(self):
        self.client.headers["scopes"] = "admin:plugins_manage"
        self.assertEqual(self.client.get("spool/4/preview?roll=99010").status_code, 403)
        self.client.headers["scopes"] = "spools:read"
        self.assertEqual(self.client.get("config").status_code, 403)
        self.assertEqual(self.client.post("test/print", json=self.cfg).status_code, 403)
        self.run_driver.assert_not_called()

    def test_settings(self):
        self.assertIsNone(self.client.get("config").json())
        self.assertEqual(self.client.put("config", json=self.cfg).json(), self.cfg)
        self.assertEqual(self.client.get("config").json(), self.cfg)
        for key, value in [("port", 0), ("port", 65536), ("roll", "unknown"),
                           ("model", "other"), ("ip", "127.0.0.1"), ("ip", "::1"),
                           ("ip", "example.com"), ("ip", "8.8.8.8"), ("ip", "169.254.169.254")]:
            result = self.client.post("test/print", json={**self.cfg, key:value})
            self.assertEqual(result.status_code, 422, result.text)
        self.run_driver.assert_not_called()

    def test_sample(self):
        for roll in self.api.dymo.ROLLS:
            result = self.client.get(f"preview/{roll}")
            self.assertEqual(result.headers["content-type"], "image/png")
        self.run_driver.assert_not_called()
        for action in ("print", "status"):
            self.assertEqual(self.client.post(f"test/{action}", json=self.cfg).status_code, 200)
            self.assertEqual(self.run_driver.call_args.args[1], action == "print")

    def test_renderer_and_stale_preview(self):
        buffer = io.BytesIO()
        Image.new("RGB", (600, 400), "black").save(buffer, "PNG")
        self.renderer.return_value = Response(buffer.getvalue())
        result = self.client.get("spool/4/preview?roll=99010&preset_id=8")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.renderer.call_args.kwargs["principal"], "user")
        self.assertEqual(self.renderer.call_args.kwargs["preset_id"], 8)
        headers = {"X-Preview-Id": result.headers["X-Preview-Id"]}
        url = "spool/4/print?preset_id=8"
        self.assertEqual(self.client.post(url, json=self.cfg).status_code, 422)
        for target in ("spool/3/print?preset_id=8", "spool/4/print?preset_id=0"):
            self.assertEqual(self.client.post(target, headers=headers, json=self.cfg).status_code, 409)
        self.run_driver.assert_not_called()
        self.assertEqual(self.client.post(url, headers=headers, json=self.cfg).status_code, 200)
        self.run_driver.assert_called_once()
        data = self.run_driver.call_args.kwargs["image"]
        self.assertEqual(data.tobytes(), Image.open(io.BytesIO(result.content)).tobytes())

    def test_driver_error(self):
        self.run_driver.side_effect = self.api.dymo.PrinterError("timeout", uncertain=True)
        result = self.client.post("test/print", json=self.cfg)
        self.assertEqual(result.status_code, 502)
        detail = result.json()["detail"]
        self.assertEqual(detail["code"], "timeout")
        self.assertTrue(detail["uncertain"])
        self.assertIn("Check the printer", detail["message"])
        self.run_driver.assert_called_once()

    def test_brother_config_preview_and_dispatch(self):
        cfg = dict(self.cfg, model="ql720nw", roll="DK-11208")
        self.assertEqual(self.client.put("config", json=cfg).json(), cfg)
        preview = self.client.get("preview/DK-11208")
        self.assertEqual(Image.open(io.BytesIO(preview.content)).size, (991, 413))
        with patch.object(self.api.brother, "run", return_value={"ready": True}) as driver:
            self.assertEqual(self.client.post("test/status", json=cfg).status_code, 200)
            for invalid in [dict(cfg, model="550t"), dict(cfg, roll="99010")]:
                self.assertEqual(self.client.post("test/print", json=invalid).status_code, 422)
            driver.assert_called_once()
        self.run_driver.assert_not_called()

    def test_brother_api_failure_diagnostics(self):
        cfg = dict(self.cfg, model="ql720nw", roll="DK-11208")
        with patch("socket.create_connection", side_effect=TimeoutError()):
            response = self.client.post("test/status", json=cfg)
        self.assertEqual(response.status_code, 502)
        detail = response.json()["detail"]
        self.assertEqual(detail["code"], "timeout")
        self.assertEqual(detail["diagnostics"]["stage"], "connect")
        self.assertEqual(detail["diagnostics"]["target"], "192.168.3.15:9100")

    def test_raw_mode_requires_explicit_brother_opt_in(self):
        cfg = dict(self.cfg, model="ql720nw", roll="DK-11208")
        del cfg["raw_only"]
        self.assertFalse(self.client.put("config", json=cfg).json()["raw_only"])
        cfg["raw_only"] = True
        self.assertEqual(self.client.put("config", json=cfg).json(), cfg)
        self.assertEqual(self.client.get("config").json(), cfg)
        self.assertEqual(self.client.post("test/print", json=dict(self.cfg, raw_only=True)).status_code, 422)
        self.run_driver.assert_not_called()

    def test_snmp_settings_are_brother_only(self):
        for cfg in [dict(self.cfg, snmp=True), dict(self.cfg, model="ql720nw",
                    roll="DK-22205", snmp=True, raw_only=True)]:
            self.assertEqual(self.client.put("config", json=cfg).status_code, 422)
        cfg = dict(self.cfg, model="ql720nw", roll="DK-22205", snmp=True)
        self.assertEqual(self.client.put("config", json=cfg).json(), cfg)
        self.assertEqual(self.client.get("config").json(), cfg)

    def test_sample_rechecks_snmp_and_sends_only_when_ready(self):
        from test_snmp import response
        from label_printer import snmp
        cfg = dict(self.cfg, model="ql720nw", roll="DK-22205", snmp=True)
        rid = b"\x01\0\0\0"
        with patch.object(snmp, "socket") as udp, patch("socket.create_connection") as tcp, \
                patch.object(snmp.secrets, "randbelow", return_value=0), \
                patch.object(snmp.time, "sleep"):
            sock = udp.socket.return_value.__enter__.return_value
            sock.recv.side_effect = [
                response(rid), response(rid, state=4), response(rid, stock=b'29mm'),
                response(rid), response(rid, counter=399)]
            self.assertTrue(self.client.post("test/status", json=cfg).json()["ready"])
            for reason in ("not_ready", "roll_mismatch"):
                failure = self.client.post("test/print", json=cfg)
                self.assertEqual(failure.status_code, 502)
                self.assertEqual(failure.json()["detail"]["code"], reason)
                self.assertFalse(failure.json()["detail"]["diagnostics"]["print_started"])
                tcp.assert_not_called()
            result = self.client.post("test/print", json=cfg)
            self.assertEqual(result.status_code, 200, result.text)
            job = result.json()
            self.assertEqual((job["counter_before"], job["counter_after"]), (398, 399))
            self.assertEqual([s["stage"] for s in job["diagnostics"]["steps"]],
                             ["snmp_status", "connect", "send_label", "snmp_counter"])
            tcp.assert_called_once()
            conn = tcp.return_value.__enter__.return_value
            driver = self.api.brother
            conn.sendall.assert_called_once_with(driver.encode(driver.sample(cfg["roll"]), cfg["roll"]))
            conn.recv.assert_not_called()
