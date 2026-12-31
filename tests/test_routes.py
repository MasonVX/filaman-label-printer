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
    async def check(request: Request, db=None):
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

    def test_450_requires_snmp_and_uses_dedicated_driver(self):
        cfg = dict(self.cfg, model="450t", snmp=True)
        for invalid in [dict(cfg, snmp=False), dict(cfg, raw_only=True), dict(cfg, roll="DK-22205")]:
            self.assertEqual(self.client.put("config", json=invalid).status_code, 422)
        self.assertEqual(self.client.put("config", json=cfg).json(), cfg)
        self.assertEqual(self.client.get("config").json(), cfg)
        with patch.object(self.api.dymo450, "run", return_value={"confirmed": False}) as driver:
            self.assertFalse(self.client.post("test/print", json=cfg).json()["confirmed"])
            driver.assert_called_once()
            self.run_driver.assert_not_called()

    def test_snmp_settings_for_brother_and_550(self):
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

    def setup_client(self, configured=True):
        from uuid import uuid4
        self.client.headers["scopes"] = "spools:read"
        self.job = dict(spool_id=4, template_id="default", request_id=str(uuid4()))
        self.key = "device:1"
        grant = dict(owner=8, default="default", allowed={"default": "default"})
        self.api.store.update(self.api.STATE, self.key, grant)
        for name, result in [("authorize", (self.key, grant)),
                             ("allowed", {"default": ("Default", "default")})]:
            mock = patch.object(self.api.access, name, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)
        buf = io.BytesIO()
        Image.new("RGB", (100, 100), "black").save(buf, "PNG")
        self.renderer.return_value = Response(buf.getvalue())
        if configured:
            self.api.save(self.api.Settings(**self.cfg))

    def submit(self, **changes):
        return self.client.post("print-spool", json=dict(self.job, **changes))

    def test_client_discovery_and_status(self):
        self.setup_client(False)
        self.assertEqual(self.client.get("capabilities").json(), dict(api_version=1,
            configured=False, printer_name=None, default_template_id="default",
            templates=[dict(id="default", name="Default")]))
        self.assertEqual(self.client.get("status").json()["status"], "unconfigured")
        self.assertEqual(self.submit().json()["reason_code"], "printer_unconfigured")
        self.api.save(self.api.Settings(**self.cfg))
        self.assertEqual(self.client.get("capabilities").json()["printer_name"], "DYMO LabelWriter 550 Turbo")
        self.run_driver.assert_not_called()
        for data, status, reason in [
                ({"ready": True}, "ready", None),
                ({"ready": False, "mismatch": True}, "unknown", "roll_mismatch"),
                ({"ready": False, "head": 0, "job": 5}, "busy", "printer_busy"),
                ({"tcp_only": True}, "unknown", None)]:
            self.run_driver.return_value = data
            self.assertEqual(self.client.get("status").json(),
                             dict(api_version=1, status=status, reason_code=reason))
        self.run_driver.side_effect = self.api.PrinterError("disconnected", diagnostics={"stage":"connect"})
        self.assertEqual(self.client.get("status").json()["status"], "offline")

    def test_client_validation_and_unauthorized_template(self):
        self.setup_client()
        for change in (dict(spool_id=0), dict(spool_id=True), dict(request_id="bad"),
                       dict(template_id=""), dict(ip="192.168.10.8"), dict(copies=2)):
            self.assertEqual(self.submit(**change).status_code, 422)
        self.assertEqual(self.client.get("access").status_code, 403)
        self.assertEqual(self.client.delete("access/device:1").status_code, 403)
        self.assertEqual(self.client.put("access", json={}).status_code, 403)
        self.assertEqual(self.submit(template_id="preset:4").json()["reason_code"], "template_unavailable")
        self.run_driver.assert_not_called()

    def test_client_confirmed_and_conflict(self):
        self.setup_client()
        self.api.save(self.api.Settings(**dict(self.cfg, model="ql720nw", roll="DK-11208")))
        with patch.object(self.api.brother, "run", return_value={"confirmed": True}) as driver:
            for _ in range(2):
                self.assertEqual(self.submit().json(), dict(self.job, api_version=1, outcome="confirmed", reason_code=None))
            driver.assert_called_once()
            self.renderer.assert_called_once()
            self.assertEqual(self.renderer.call_args.kwargs["preset_id"], 0)
            for change in (dict(spool_id=8), dict(template_id="other")):
                self.assertEqual(self.submit(**change).status_code, 409)

    def test_client_failure_replay(self):
        from uuid import uuid4
        self.setup_client()
        for code, uncertain, reason in [("timeout", True, "timeout"), ("roll_mismatch", False, "roll_mismatch"),
                                       ("printer_busy", False, "printer_busy"), ("disconnected", True, "transport_error")]:
            self.run_driver.reset_mock()
            self.run_driver.side_effect = self.api.PrinterError(code, uncertain=uncertain)
            self.job["request_id"] = str(uuid4())
            for _ in range(2):
                result = self.submit().json()
                self.assertEqual(result["outcome"], "outcome_unknown" if uncertain else "not_sent")
                self.assertEqual(result["reason_code"], reason)
            self.run_driver.assert_called_once()

    def test_receipt_atomicity_and_expiration(self):
        from concurrent.futures import ThreadPoolExecutor
        self.setup_client()
        reserve = self.api.store.reserve
        job = self.api.PrintRequest(**self.job)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: reserve(self.api.STATE, self.key, job), range(12)))
        self.assertEqual(results.count(None), 1)
        self.assertEqual(results.count(("outcome_unknown", "request_in_progress")), 11)
        with patch.object(self.api.store.time, "time", return_value=self.api.time.time()+100):
            self.assertEqual(reserve(self.api.STATE, self.key, job), ("outcome_unknown", "timeout"))
        with patch.object(self.api.store.time, "time", return_value=self.api.time.time()+86401):
            self.assertIsNone(reserve(self.api.STATE, self.key, job))
        self.run_driver.assert_not_called()

    def test_revoke_during_render(self):
        self.setup_client()
        def revoke(**kwargs):
            self.api.store.update(self.api.STATE, self.key, None)
            return self.renderer.return_value
        self.renderer.side_effect = revoke
        self.assertEqual(self.submit().status_code, 403)
        self.run_driver.assert_not_called()

    def test_missing_spool(self):
        self.setup_client()
        self.renderer.side_effect = HTTPException(404, "Spool not found")
        for _ in range(2):
            self.assertEqual(self.submit().status_code, 404)
        self.run_driver.assert_not_called()

    def test_concurrent_requests_never_queue(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from uuid import uuid4
        self.setup_client()
        started, release = Event(), Event()

        def printing(*args, **kwargs):
            started.set()
            self.assertTrue(release.wait(5))
            return {"confirmed": False}

        self.run_driver.side_effect = printing
        other = str(uuid4())
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.submit)
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(self.submit().json()["reason_code"], "request_in_progress")
                self.assertEqual(self.client.get("status").json()["status"], "busy")
                blocked = self.submit(request_id=other).json()
                self.assertEqual((blocked["outcome"], blocked["reason_code"]), ("not_sent", "printer_busy"))
            finally:
                release.set()
            self.assertEqual(first.result().json()["outcome"], "sent_unconfirmed")
        self.assertEqual(self.submit(request_id=other).json(), blocked)
        self.run_driver.assert_called_once()

    def test_only_devices_without_a_scope_list_use_plugin_grant_alone(self):
        import asyncio
        from types import SimpleNamespace
        request = Request({"type": "http", "headers": []})
        for kind, scopes in [("device", []), ("device", ["other"]), ("session", None), ("api_key", None)]:
            request.state.principal = SimpleNamespace(auth_type=kind, scopes=scopes)
            with self.assertRaises(HTTPException) as denied:
                asyncio.run(self.api.client_principal(request, None))
            self.assertEqual(denied.exception.status_code, 403)
        request.state.principal = SimpleNamespace(auth_type="device", scopes=None, device_id=42, api_key_id=None, user_id=None)
        principal = asyncio.run(self.api.client_principal(request, None))
        self.assertIs(principal, request.state.principal)
        with self.assertRaises(HTTPException) as denied:
            asyncio.run(self.api.access.authorize(self.api.STATE, None, principal))
        self.assertEqual(denied.exception.status_code, 403)

    def test_ipp_admin_only(self):
        with patch.object(self.api.ipp, "discover", return_value=[]) as discover:
            self.assertEqual(self.client.post("ipp/discover").json(), [])
            self.assertEqual(self.client.post("ipp/inspect", json={"address":"http://example"}).status_code, 502)
            self.client.headers["scopes"] = "spools:read"
            self.assertEqual(self.client.post("ipp/discover").status_code, 403)
            self.assertEqual(self.client.post("ipp/inspect", json={"address":"10.1.1.1"}).status_code, 403)
            discover.assert_awaited_once()

    def test_ipp_range_limits_permissions_and_batches(self):
        def search(start="10.0.0.0", end="10.0.0.255", offset=0):
            return self.client.post("ipp/range", json=dict(start=start, end=end, offset=offset))

        with patch.object(self.api.ipp, "find_printers", return_value=[]) as find:
            self.assertEqual(search().json(), dict(printers=[], total=256, done=16))
            find.assert_awaited_once_with(0x0a000000, 0x0a000010)
            self.assertEqual(search(end="10.0.0.16", offset=16).json()["done"], 17)
            find.assert_awaited_with(0x0a000010, 0x0a000011)
            for args in [("10.0.0.0", "10.0.1.0"), ("10.0.0.3", "10.0.0.1"),
                         ("127.0.0.1", "127.0.0.1"), ("192.168.255.255", "192.169.0.0"),
                         ("10.0.0.1", "10.0.0.2", 2)]:
                self.assertEqual(search(*args).status_code, 422)
            self.client.headers["scopes"] = "spools:read"
            self.assertEqual(search().status_code, 403)
            self.assertEqual(find.await_count, 2)

    def test_auto_config_and_preview_boundaries(self):
        cfg = dict(self.cfg, model="ipp", port=631, roll="auto", auto_length=80.25)
        self.assertEqual(self.client.put("config", json=cfg).status_code, 200)
        self.assertEqual(self.client.get("config").json(), cfg)
        for override in (dict(model="550t"), dict(roll="29x90"), dict(auto_length=12.001),
                         dict(auto_length=1001), dict(preview_roll="29x90")):
            self.assertEqual(self.client.put("config", json=cfg | override).status_code, 422)
        self.assertEqual(self.client.get("preview/auto").status_code, 422)
        self.assertEqual(self.client.post("test/print", json=cfg).status_code, 409)
        with patch.object(self.api.generic, "run", return_value={"confirmed": True}) as run:
            self.assertEqual(self.client.post("test/print", json=cfg | dict(preview_roll="29x90")).status_code, 200)
            self.assertEqual(run.call_args.args[0].preview_roll, "29x90")

    def test_auto_device_resolves_before_render_and_rechecks(self):
        self.setup_client(False)
        self.api.save(self.api.Settings(**dict(self.cfg, model="ipp", port=631, roll="auto")))
        with patch.object(self.api.generic, "run", side_effect=[
                dict(ready=True, resolved_roll="29x90"), dict(confirmed=True)]) as run:
            self.assertEqual(self.submit().json()["outcome"], "confirmed")
            self.assertEqual(run.call_count, 2)
            cfg, printing = run.call_args.args
            self.assertTrue(printing)
            self.assertEqual((cfg.roll, cfg.preview_roll), ("auto", "29x90"))
            self.assertEqual(run.call_args.kwargs["image"].size, self.api.generic.image_size("29x90"))
            self.assertEqual(self.api.config().roll, "auto")

    def test_auto_device_no_media_stops_before_render(self):
        self.setup_client(False)
        self.api.save(self.api.Settings(**dict(self.cfg, model="ipp", port=631, roll="auto")))
        with patch.object(self.api.generic, "run", side_effect=self.api.PrinterError("ippAutoMissing")) as run:
            result = self.submit().json()
            self.assertEqual((result["outcome"], result["reason_code"]), ("not_sent", "roll_mismatch"))
            self.renderer.assert_not_called()
            run.assert_called_once()

    def test_dynamic_media_and_preview(self):
        cfg = dict(self.cfg, model="ipp", port=631)
        for roll in ("38x90", "12x12", "roll-62x80.25"):
            with self.subTest(roll=roll):
                self.assertEqual(self.client.put("config", json=cfg | dict(roll=roll)).status_code, 200)
                self.assertEqual(self.client.get("config").json()["roll"], roll)
                self.assertEqual(self.client.get("preview/" + roll).status_code, 200)
                self.assertEqual(self.client.put("config", json=self.cfg | dict(roll=roll)).status_code, 422)
        for roll in ("0x0", "roll-62x1001", "216x999", "11354", "38x-5"):
            self.assertEqual(self.client.put("config", json=cfg | dict(roll=roll)).status_code, 422)
        self.assertEqual(self.client.get("preview/216x999").status_code, 422)

    def test_ql810w_profiles(self):
        from test_ipp import response
        from label_printer import ipp
        sizes = "29x90 38x90 29x62 62x100 17x54 17x87 58x58 29x42 29x52 23x23 39x48 12x12 24x24 29x54 60x86".split()
        names = [f"om_brother-label-{s}mm_{s}mm" for s in sizes]
        names += ["roll_min_12x12.7mm", "roll_max_62x1000mm", "custom_min_12x12.7mm", "custom_max_62x1000mm"]
        packet = response(b"Brother QL-810W").split(ipp.field(0x44, b"media-ready", b"roll_62x100mm"))[0]
        packet += b"".join(ipp.field(0x44, b"media-supported" if i == 0 else b"", name.encode())
                           for i, name in enumerate(names))
        packet += ipp.field(0x49, b"document-format-supported", b"application/octet-stream")
        packet += ipp.field(0x49, b"", b"image/urf") + b"\x03"
        with patch.object(ipp, "exchange", return_value=packet):
            result = self.client.post("ipp/inspect", json={"address": "ipp://192.168.10.17:631/ipp/print"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["driver"], "ipp")
        self.assertEqual(result.json()["profiles"], sizes)
        self.assertEqual(result.json()["roll_range"]["max_length"], 1000)

    def test_loaded_stock_preselection_and_fallback_configuration(self):
        attrs = {"media-ready": [], "media-supported": ["label_29x90mm", "label_38x90mm"],
                 "media-col-ready": [{"media-size": {"x-dimension": 3800, "y-dimension": 9000}}]}
        result = dict(driver="ipp", attributes=attrs, ip=self.cfg["ip"])
        with patch.object(self.api.ipp, "inspect", return_value=result):
            data = self.client.post("ipp/inspect", json={"address":self.cfg["ip"]}).json()
        self.assertEqual(data["loaded_profile"], "38x90")
        self.assertEqual(data["profiles"], ["38x90", "29x90"])
        cfg = self.cfg | dict(model="ipp", port=631, roll="38x90", ipp_snmp=True)
        self.assertEqual(self.client.put("config", json=cfg).json(), cfg)
        self.assertEqual(self.client.get("config").json(), cfg)
        self.assertEqual(self.client.put("config", json=self.cfg | dict(ipp_snmp=True)).status_code, 422)

    def test_ipp_settings(self):
        cfg = dict(self.cfg, model="ipp", roll="A4", port=631, ipp_uri="ipp://label.local:631/ipp/print")
        self.assertEqual(self.client.put("config", json=cfg).json(), cfg)
        self.assertEqual(self.client.get("config").json(), cfg)
        self.assertEqual(self.client.get("preview/A4").status_code, 200)
        for override in [dict(roll="99010"), dict(ipp_uri="http://label.local"),
                         dict(port=9100), dict(snmp=True), dict(ipp_uri="ipp://127.0.0.1")]:
            self.assertEqual(self.client.put("config", json=cfg | override).status_code, 422)

    def test_custom_printer_name(self):
        self.setup_client()
        self.client.headers["scopes"] = "admin:plugins_manage spools:read"
        named = self.cfg | dict(printer_name="  Büro  Laser  ")
        self.assertEqual(self.client.put("config", json=named).json()["printer_name"], "Büro Laser")
        self.assertEqual(self.client.get("capabilities").json()["printer_name"], "Büro Laser")
        self.assertEqual(self.client.put("config", json=named | dict(printer_name=" ")).json(), self.cfg)
        self.assertEqual(self.client.get("capabilities").json()["printer_name"], "DYMO LabelWriter 550 Turbo")
        self.assertEqual(self.client.put("config", json=named | dict(printer_name="x"*81)).status_code, 422)

    def test_saved_ipp_name_for_devices(self):
        self.setup_client()
        self.client.headers["scopes"] = "admin:plugins_manage spools:read"
        cfg = dict(self.cfg, model="ipp", roll="auto", port=631, ipp_name="Etiketten Nord")
        for custom, expected in [("Werkstatt", "Werkstatt"), ("", "Etiketten Nord")]:
            saved = self.client.put("config", json=dict(cfg, printer_name=custom))
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(self.client.get("capabilities").json()["printer_name"], expected)
        self.assertEqual(self.client.put("config", json=dict(self.cfg, ipp_name="Test")).status_code, 422)

    def test_ipp_inspection_diagnostics(self):
        import httpx
        import ssl
        url = "ipp://192.168.10.22:631/ipp/print"
        request = httpx.Request("POST", "http://192.168.10.22:631/ipp/print")
        status = httpx.HTTPStatusError("hidden", request=request, response=httpx.Response(404))
        tls = httpx.ConnectError("hidden")
        tls.__cause__ = ssl.SSLCertVerificationError("hidden")
        for exc, code, reason in [
            (status, "ippHttp", "HTTP 404"), (tls, "ippTls", ""),
            (httpx.ConnectTimeout("hidden"), "ippConnectTimeout", ""),
            (httpx.ReadTimeout("hidden"), "ippReadTimeout", ""),
            (ConnectionRefusedError("hidden"), "ippRefused", ""),
            (self.api.ipp.InvalidReply("IPP 0x0400"), "ippReply", "IPP 0x0400")]:
            with patch.object(self.api.ipp, "inspect", side_effect=exc):
                result = self.client.post("ipp/inspect", json={"address":"192.168.10.22"})
                self.assertEqual(result.status_code, 502)
                detail = result.json()["detail"]
                self.assertEqual((detail["uri"], detail["code"], detail["reason"]), (url, code, reason))
                self.assertGreaterEqual(detail["elapsed_ms"], 0)
                self.assertNotIn("hidden", result.text)

    def test_ipps_pin_only_on_secure_driver(self):
        pin = "de" * 32
        cfg = self.cfg | dict(model="ipp", roll="A4", port=631, ipp_uri="ipps://printer.local:631/ipp/print",
                              certificate_sha256=pin)
        self.assertEqual(self.client.put("config", json=cfg).json(), cfg)
        self.assertEqual(self.client.get("config").json(), cfg)
        for override in [dict(ipp_uri=None), dict(ipp_uri="ipp://printer.local:631/ipp/print"),
                         dict(model="550t", roll="99010"), dict(certificate_sha256="ab")]:
            self.assertEqual(self.client.put("config", json=cfg | override).status_code, 422)
        self.assertEqual(self.client.get("config").json(), cfg)
