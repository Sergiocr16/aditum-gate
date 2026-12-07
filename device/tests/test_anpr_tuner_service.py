"""Vista de Salud: el afinador ANPR (repo hermano anpr-tuner) aparece como
servicio, con el puerto de su panel, solo cuando ANPR esta habilitado."""
import unittest
from types import SimpleNamespace
from unittest import mock

from aditum_gate import health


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


if __name__ == "__main__":
    unittest.main()
