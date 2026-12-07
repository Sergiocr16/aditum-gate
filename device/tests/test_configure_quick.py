"""Instalacion rapida (scripts/configure.py, default de bootstrap): solo
deviceId y condominio; el resto de config-default.json, valido contra el
schema y con el polling de config activo como lo deja el editor /admin."""
import importlib.util
import os
import unittest
from pathlib import Path
from unittest import mock

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "configure.py"
_spec = importlib.util.spec_from_file_location("configure_script", _SCRIPT)
configure = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(configure)


try:
    import jsonschema  # noqa: F401  (CI lo instala; en una Mac de dev puede faltar)
    HAS_JSONSCHEMA = True
except ImportError:
    HAS_JSONSCHEMA = False


class QuickConfigTest(unittest.TestCase):
    @unittest.skipUnless(HAS_JSONSCHEMA, "jsonschema no instalado")
    def test_valida_contra_el_schema(self):
        config = configure.quick_config("GATE-CR-0099", "Condominio Prueba")
        self.assertEqual(configure.validate(config), [])

    def test_identidad_y_politicas(self):
        config = configure.quick_config("GATE-CR-0099", "Condominio Prueba")
        self.assertEqual(config["deviceId"], "GATE-CR-0099")
        self.assertEqual(config["placeName"], "Condominio Prueba")
        self.assertEqual(config["configRevision"], 1)
        self.assertEqual(config["polling"], {"enabled": True, "intervalSeconds": 40})
        self.assertTrue(config["gpio"]["watchdog"]["enabled"])
        # Sin lectores ni pantalla: eso llega desde Aditum o /admin
        self.assertEqual(config["scannerType"], "none")
        self.assertFalse(config["screen"]["hasScreen"])

    def test_no_pisa_config_default(self):
        configure.quick_config("GATE-CR-0099", "X")
        default = configure.quick_config("OTRO", "Y")
        self.assertEqual(default["deviceId"], "OTRO")

    def test_toma_las_respuestas_de_bootstrap_sin_preguntar(self):
        env = {"ADITUM_DEVICE_ID": "GATE-CR-0099", "ADITUM_PLACE_NAME": "Condo"}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(configure, "ask_required",
                                  side_effect=AssertionError("no debe preguntar")):
            config, device_id, token = configure.quick()
        self.assertEqual((device_id, config["placeName"], token), ("GATE-CR-0099", "Condo", ""))


if __name__ == "__main__":
    unittest.main()
