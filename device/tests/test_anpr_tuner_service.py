"""Afinador ANPR (repo hermano anpr-tuner): en la vista de Salud aparece como
servicio, con el puerto de su panel, solo cuando ANPR esta habilitado; y su
panel se abre en /admin/afinador/ solo con la sesion del /admin."""
import http.server
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from aditum_gate import admin_auth, anpr_tuner_proxy, health
from aditum_gate import api as api_module
from aditum_gate import settings as settings_module
from aditum_gate.settings import Settings


def _settings(anpr):
    return SimpleNamespace(has_screen=False, anpr_enabled=anpr)


class AnprTunerServiceTest(unittest.TestCase):
    def _status(self, anpr, response=None, error=None, pm2=None):
        req = mock.Mock(side_effect=error) if error else mock.Mock(return_value=response)
        with mock.patch.object(health, "_pm2_snapshot", return_value=pm2), \
                mock.patch.object(health, "request", req):
            services = health.services_status(_settings(anpr))["services"]
        return {s["name"]: s for s in services}, req

    def test_sin_anpr_no_aparece_ni_se_consulta(self):
        services, req = self._status(False)
        self.assertNotIn("anpr-tuner", services)
        req.assert_not_called()

    def test_en_linea_muestra_el_puerto(self):
        pm2 = {"anpr-tuner": {"status": "online", "restarts": 0, "uptimeSec": 5, "pid": 9}}
        services, req = self._status(True, response=SimpleNamespace(status_code=200), pm2=pm2)
        tuner = services["anpr-tuner"]
        self.assertTrue(tuner["online"])
        self.assertEqual(tuner["port"], health.ANPR_TUNER_PORT)
        self.assertEqual(tuner["restarts"], 0)
        self.assertEqual(req.call_args[0][1], "http://127.0.0.1:%d/" % health.ANPR_TUNER_PORT)

    def test_panel_con_login_cuenta_como_en_linea(self):
        services, _ = self._status(True, response=SimpleNamespace(status_code=401))
        self.assertTrue(services["anpr-tuner"]["online"])

    def test_sin_respuesta_queda_caido_aunque_pm2_diga_online(self):
        pm2 = {"anpr-tuner": {"status": "online", "restarts": 0, "uptimeSec": 5, "pid": 9}}
        services, _ = self._status(True, error=OSError("rechazada"), pm2=pm2)
        self.assertFalse(services["anpr-tuner"]["online"])
        self.assertIn("puerto", services["anpr-tuner"]["error"])

    def test_reiniciar_servicios_no_toca_el_afinador(self):
        self.assertNotIn("anpr-tuner", health.PM2_PROCESS_NAMES)



class _FakeTuner(http.server.BaseHTTPRequestHandler):
    """Panel del afinador: anota lo que recibe y contesta algo reconocible."""
    seen = []

    def log_message(self, *a):
        pass

    def _reply(self, code, body, ctype="text/html; charset=utf-8"):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        _FakeTuner.seen.append(("GET", self.path, dict(self.headers)))
        self._reply(200, "<html>panel afinador</html>")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode()
        _FakeTuner.seen.append(("POST", self.path, dict(self.headers), body))
        if self.headers.get("X-Requested-With") != "anpr-tuner":
            return self._reply(403, "falta cabecera", "text/plain")
        self._reply(200, '{"ok": true}', "application/json")


class AnprTunerPanelProxyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        for module, name in ((admin_auth, "CREDENTIALS_FILE"), (admin_auth, "SESSION_SECRET_FILE"),
                             (api_module, "DEVICE_ID_FILE"), (api_module, "DEVICE_TOKEN_FILE"),
                             (settings_module, "DEVICE_ID_FILE"), (settings_module, "DEVICE_TOKEN_FILE")):
            patcher = mock.patch.object(module, name, base / f"{module.__name__}.{name}")
            patcher.start()
            self.addCleanup(patcher.stop)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeTuner)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        port = mock.patch.object(anpr_tuner_proxy, "ANPR_TUNER_PORT", self.srv.server_address[1])
        port.start()
        self.addCleanup(port.stop)
        _FakeTuner.seen = []

    def _client(self, anpr=True, login=True, token=None):
        settings = Settings({"anpr": {"enabled": anpr}}, "test")
        if token:
            settings.device_token = token
        app = api_module.create_app(settings, gates=mock.Mock(), hikvision_service=None,
                                    screen=mock.Mock())
        app.testing = True
        client = app.test_client()
        if login:
            with client.session_transaction() as sess:
                sess["admin_user"] = "admin"
                sess["admin_login_at"] = int(time.time())
        return client

    def test_sin_sesion_lleva_al_login_y_no_toca_el_afinador(self):
        client = self._client(login=False)
        resp = client.get("/admin/afinador/")
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers["Location"].endswith("/admin"))
        post = client.post("/admin/afinador/api/auto/encender?camara=x",
                           headers={"X-Requested-With": "anpr-tuner"})
        self.assertIn(post.status_code, (401,))
        self.assertEqual(_FakeTuner.seen, [])

    def test_el_token_del_dispositivo_no_alcanza(self):
        client = self._client(login=False, token="tok-123")
        resp = client.post("/admin/afinador/api/auto/encender?camara=x",
                           headers={"X-Requested-With": "anpr-tuner", "Authorization": "Bearer tok-123"})
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(_FakeTuner.seen, [])

    def test_equipo_provisionado_sin_sesion_lleva_al_login(self):
        client = self._client(login=False, token="tok-123")
        resp = client.get("/admin/afinador/")
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers["Location"].endswith("/admin"))
        self.assertEqual(_FakeTuner.seen, [])
        # el resto del API sigue exigiendo el token
        self.assertEqual(client.get("/status").status_code, 401)

    def test_con_sesion_sirve_el_panel(self):
        client = self._client()
        self.assertEqual(client.get("/admin/afinador").status_code, 302)
        resp = client.get("/admin/afinador/?camara=entrada")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"panel afinador", resp.data)
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        self.assertEqual(_FakeTuner.seen[-1][1], "/?camara=entrada")

    def test_post_reenvia_cuerpo_y_cabecera_anti_csrf(self):
        client = self._client()
        resp = client.post("/admin/afinador/api/camara/conectar?camara=entrada",
                           data='{"host": "10.0.0.9"}', content_type="application/json",
                           headers={"X-Requested-With": "anpr-tuner"})
        self.assertEqual(resp.status_code, 200)
        method, path, headers, body = _FakeTuner.seen[-1]
        self.assertEqual((method, path), ("POST", "/api/camara/conectar?camara=entrada"))
        self.assertEqual(headers.get("X-Requested-With"), "anpr-tuner")
        self.assertEqual(body, '{"host": "10.0.0.9"}')
        # sin la cabecera, el afinador lo rechaza (y el proxy no la inventa)
        resp = client.post("/admin/afinador/api/auto/encender?camara=entrada")
        self.assertEqual(resp.status_code, 403)

    def test_no_reenvia_la_cookie_de_sesion(self):
        client = self._client()
        client.get("/admin/afinador/")
        headers = {k.lower(): v for k, v in _FakeTuner.seen[-1][2].items()}
        self.assertNotIn("cookie", headers)

    def test_sin_anpr_404(self):
        resp = self._client(anpr=False).get("/admin/afinador/")
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(_FakeTuner.seen, [])

    def test_afinador_caido_502(self):
        self.srv.shutdown()
        self.srv.server_close()
        with mock.patch.object(anpr_tuner_proxy, "ANPR_TUNER_PORT", 9):
            resp = self._client().get("/admin/afinador/")
        self.assertEqual(resp.status_code, 502)
        self.assertIn("no responde".encode(), resp.data)


if __name__ == "__main__":
    unittest.main()
