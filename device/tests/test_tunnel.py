"""Tunel Cloudflare: piezas puras de scripts/gate_tunnel.py (lo que se publica
y la linea que se pega en el Pi) y su estado en la vista de Salud."""
import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from aditum_gate import health

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "gate_tunnel.py"
_spec = importlib.util.spec_from_file_location("gate_tunnel", _SCRIPT)
gate_tunnel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate_tunnel)


HOSTS = {"api": "k7q2m9x4ta1c.ejemplo.com", "ssh": "b3n8x1q0za7d.ejemplo.com"}
VNC_VIEJO = "r5t2p9w4me6k.ejemplo.com"


class GateTunnelTest(unittest.TestCase):
    def test_url_aleatoria_sin_device_id(self):
        hosts = {gate_tunnel.random_hostname("Ejemplo.com.") for _ in range(50)}
        self.assertEqual(len(hosts), 50)
        for host in hosts:
            label, domain = host.split(".", 1)
            self.assertEqual(domain, "ejemplo.com")  # un solo nivel
            self.assertRegex(label, r"^[a-z][a-z0-9]{11}$")
            self.assertNotIn("gate", label)

    def test_device_id_solo_en_lo_privado(self):
        # Nombre del tunel, comentario DNS y app de Access: solo en la cuenta
        self.assertEqual(gate_tunnel.tunnel_name("gate-cr-0034"), "GATE-CR-0034")
        self.assertEqual(gate_tunnel.dns_comment("gate-cr-0034", "api"),
                         "GATE-CR-0034 · API")
        self.assertEqual(gate_tunnel.access_app_name("gate-cr-0034", "ssh"),
                         "GATE-CR-0034 · SSH")

    def test_device_id_invalido(self):
        for bad in ("", "a", "gate cr", "gate.cr", "../x", "-gate"):
            with self.assertRaises(ValueError, msg=bad):
                gate_tunnel.normalize_device_id(bad)

    def test_ingress_api_y_ssh_sin_vnc(self):
        rules = gate_tunnel.build_ingress(HOSTS, 80)
        self.assertEqual(rules[0], {"hostname": HOSTS["api"],
                                    "path": "^/anpr-event",
                                    "service": "http_status:404"})
        self.assertEqual(rules[1]["service"], "http://127.0.0.1:80")
        self.assertIn({"hostname": HOSTS["ssh"], "service": "ssh://127.0.0.1:22"}, rules)
        # El escritorio es Pi Connect: nada de tcp:// (VNC) por el tunel
        self.assertFalse([r for r in rules if r["service"].startswith("tcp://")])
        self.assertEqual(len(rules), 4)
        # La ultima regla es el catch-all obligatorio de cloudflared
        self.assertEqual(rules[-1], {"service": "http_status:404"})
        self.assertEqual(gate_tunnel.ingress_port(rules), 80)

    def test_urls_se_leen_del_ingress(self):
        # Son aleatorias: el ingress es la fuente de verdad (la regla de
        # /anpr-event no confunde al api)
        rules = gate_tunnel.build_ingress(HOSTS, 8080)
        self.assertEqual(gate_tunnel.hosts_from_ingress(rules), HOSTS)
        self.assertEqual(gate_tunnel.hosts_from_ingress([]), {})

    def test_solo_puertos_conocidos(self):
        self.assertEqual(gate_tunnel.ingress_port(
            gate_tunnel.build_ingress(HOSTS, 8080)), 8080)
        with self.assertRaises(ValueError):
            gate_tunnel.build_ingress(HOSTS, 22)

    def test_texto_de_soporte(self):
        text = gate_tunnel.support_text("gate-cr-0034", HOSTS)
        self.assertIn("https://" + HOSTS["ssh"], text)
        self.assertIn("cloudflared access ssh --hostname %h' pi@" + HOSTS["ssh"], text)
        self.assertIn("Raspberry Pi Connect", text)

    def test_linea_de_instalacion(self):
        cmd = gate_tunnel.install_command("eyJhIjoiYiJ9")
        self.assertIn("$(dpkg --print-architecture).deb", cmd)
        self.assertIn("cloudflared service uninstall", cmd)
        self.assertTrue(cmd.endswith("sudo cloudflared service install eyJhIjoiYiJ9"))
        with self.assertRaises(ValueError):
            gate_tunnel.install_command("abc; rm -rf /")

    def test_solo_la_api_key_cuenta_y_zona_salen_del_dominio(self):
        cf = gate_tunnel.Cloudflare("token", None, "Ejemplo.com.")
        zones = [{"id": "zona-1", "account": {"id": "cuenta-1"}}]
        with mock.patch.object(cf, "call", return_value=zones) as call:
            self.assertEqual(cf.account_id, "cuenta-1")
            self.assertEqual(cf.zone_id(), "zona-1")
        call.assert_called_once_with("GET", "/zones",
                                     query={"name": "ejemplo.com"})

    def test_lista_bulk(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
            fh.write("# equipos\nGATE-CR-0001\nGATE-CR-0002, 80  # nuevo\n\n")
        try:
            self.assertEqual(gate_tunnel.read_bulk(fh.name, 8080),
                             [("GATE-CR-0001", 8080), ("GATE-CR-0002", 80)])
        finally:
            Path(fh.name).unlink()


class _FakeCloudflare(gate_tunnel.Cloudflare):
    """Cuenta en memoria: tuneles por nombre, ingress por id y DNS por nombre."""

    def __init__(self):
        super().__init__("token", "cuenta", "ejemplo.com", zone_id="zona")
        self.tunnels, self.ingress, self.dns, self.apps = {}, {}, {}, {}

    def find_tunnel(self, name):
        return self.tunnels.get(name)

    def create_tunnel(self, name):
        self.tunnels[name] = {"id": "id-%d" % len(self.tunnels), "name": name}
        return self.tunnels[name]

    def get_ingress(self, tunnel_id):
        return self.ingress.get(tunnel_id, [])

    def put_ingress(self, tunnel_id, ingress):
        self.ingress[tunnel_id] = ingress

    def find_record(self, hostname):
        return self.dns.get(hostname)

    def upsert_cname(self, hostname, tunnel_id, comment):
        self.dns[hostname] = {"type": "CNAME", "comment": comment,
                              "content": "%s.cfargotunnel.com" % tunnel_id}
        return "creado"

    def delete_cname_if_ours(self, hostname, tunnel_id):
        return self.dns.pop(hostname, None) is not None

    def tunnel_token(self, tunnel_id):
        return "tok-" + tunnel_id

    def upsert_access_app(self, name, hostname, role):
        # Access tiene que existir ANTES de que el tunel publique SSH:
        # ningun hostname publicado puede quedar sin su app
        published = [h for rules in self.ingress.values()
                     for h in gate_tunnel.hosts_from_ingress(rules).values()]
        protected = {app["domain"] for app in self.apps.values()}
        assert hostname in protected or hostname not in published, \
            "SSH publicado sin Access"
        self.apps[name] = {"domain": hostname, "type": role}
        return "creada"

    def delete_access_app(self, name):
        return self.apps.pop(name, None) is not None


class EnsureTunnelTest(unittest.TestCase):
    def setUp(self):
        self.cf = _FakeCloudflare()
        self.quiet = mock.patch("sys.stderr")
        self.quiet.start()
        self.addCleanup(self.quiet.stop)

    def test_crear_dos_veces_conserva_las_urls(self):
        hosts, token = gate_tunnel.ensure_tunnel(self.cf, "GATE-CR-0034", 8080)
        self.assertEqual(token, "tok-id-0")
        self.assertEqual(set(hosts), {"api", "ssh"})
        self.assertEqual(len(set(hosts.values())), 2)
        again, _ = gate_tunnel.ensure_tunnel(self.cf, "GATE-CR-0034", 80)
        self.assertEqual(again, hosts)
        self.assertEqual(len(self.cf.tunnels), 1)
        self.assertEqual(gate_tunnel.ingress_port(self.cf.ingress["id-0"]), 80)
        self.assertEqual(self.cf.dns[hosts["api"]]["comment"], "GATE-CR-0034 · API")
        self.assertEqual(set(self.cf.tunnels), {"GATE-CR-0034"})
        self.assertEqual(self.cf.apps["GATE-CR-0034 · SSH"],
                         {"domain": hosts["ssh"], "type": "ssh"})
        self.assertEqual(set(self.cf.apps), {"GATE-CR-0034 · SSH"})

    def test_new_hostname_cambia_las_urls_y_borra_las_viejas(self):
        old, _ = gate_tunnel.ensure_tunnel(self.cf, "GATE-CR-0034", 80)
        new, _ = gate_tunnel.ensure_tunnel(self.cf, "GATE-CR-0034", 80,
                                           new_hostname=True)
        self.assertTrue(set(new.values()).isdisjoint(old.values()))
        self.assertEqual(sorted(self.cf.dns), sorted(new.values()))

    def test_tunel_viejo_sin_soporte_lo_agrega(self):
        # Tunel creado antes de SSH/VNC: conserva su Entry Point
        tunnel = self.cf.create_tunnel("GATE-CR-0034")
        self.cf.ingress[tunnel["id"]] = [
            {"hostname": HOSTS["api"], "service": "http://127.0.0.1:8080"},
            {"service": "http_status:404"}]
        hosts, _ = gate_tunnel.ensure_tunnel(self.cf, "GATE-CR-0034", 8080)
        self.assertEqual(hosts["api"], HOSTS["api"])
        self.assertIn("ssh", hosts)

    def _tunel_con_vnc(self):
        # Tunel de antes de Pi Connect: regla, DNS y app de Access de VNC
        tunnel = self.cf.create_tunnel("GATE-CR-0034")
        self.cf.ingress[tunnel["id"]] = [
            {"hostname": HOSTS["api"], "service": "http://127.0.0.1:8080"},
            {"hostname": HOSTS["ssh"], "service": "ssh://127.0.0.1:22"},
            {"hostname": VNC_VIEJO, "service": "tcp://127.0.0.1:5900"},
            {"service": "http_status:404"}]
        for role, host in dict(HOSTS, vnc=VNC_VIEJO).items():
            self.cf.upsert_cname(host, tunnel["id"], "x")
        self.cf.apps["GATE-CR-0034 · SSH"] = {"domain": HOSTS["ssh"], "type": "ssh"}
        self.cf.apps["GATE-CR-0034 · VNC"] = {"domain": VNC_VIEJO, "type": "vnc"}
        return tunnel

    def test_create_quita_el_vnc_de_tuneles_viejos(self):
        tunnel = self._tunel_con_vnc()
        hosts, _ = gate_tunnel.ensure_tunnel(self.cf, "GATE-CR-0034", 8080)
        self.assertEqual(hosts, HOSTS)  # el Entry Point no cambia
        self.assertNotIn("vnc", gate_tunnel.hosts_from_ingress(
            self.cf.ingress[tunnel["id"]]))
        self.assertNotIn(VNC_VIEJO, self.cf.dns)
        self.assertEqual(set(self.cf.apps), {"GATE-CR-0034 · SSH"})

    def test_set_port_quita_el_vnc_de_tuneles_viejos(self):
        tunnel = self._tunel_con_vnc()
        with mock.patch.object(self.cf, "upsert_access_app"), \
                mock.patch("builtins.print"):
            gate_tunnel.cmd_set_port(self.cf, SimpleNamespace(
                device_id="GATE-CR-0034", port=80))
        rules = self.cf.ingress[tunnel["id"]]
        self.assertEqual(gate_tunnel.hosts_from_ingress(rules), HOSTS)
        self.assertEqual(gate_tunnel.ingress_port(rules), 80)
        self.assertEqual(sorted(self.cf.dns), sorted(HOSTS.values()))
        self.assertNotIn("GATE-CR-0034 · VNC", self.cf.apps)


class CreateJsonTest(unittest.TestCase):
    def test_json_para_bootstrap(self):
        # bootstrap.sh crea el tunel desde el Pi y captura solo stdout
        import io
        import json
        cf = _FakeCloudflare()
        args = SimpleNamespace(device_id="gate-cr-0034", port=80,
                               new_hostname=False, json=True)
        out = io.StringIO()
        with mock.patch("sys.stderr"), mock.patch("sys.stdout", out):
            gate_tunnel.cmd_create(cf, args)
        data = json.loads(out.getvalue())
        self.assertEqual(data["deviceId"], "GATE-CR-0034")
        self.assertEqual(data["token"], "tok-id-0")
        self.assertRegex(data["entryPoint"], r"^https://[a-z][a-z0-9]{11}\.ejemplo\.com$")
        self.assertEqual(set(data), {"deviceId", "entryPoint", "ssh", "token"})


class TunnelHealthTest(unittest.TestCase):
    def _status(self, unit=True, state="active", ready=None):
        run = mock.Mock(return_value=SimpleNamespace(stdout=state + "\n"))
        with mock.patch.object(health.os.path, "exists", return_value=unit), \
                mock.patch.object(health.subprocess, "run", run), \
                mock.patch.object(health, "_cloudflared_ready", return_value=ready):
            return health._tunnel_status()

    def test_sin_cloudflared_no_aparece(self):
        self.assertIsNone(self._status(unit=False))

    def test_activo_y_conectado(self):
        info = self._status(ready=4)
        self.assertTrue(info["online"])
        self.assertEqual(info["connections"], 4)

    def test_activo_sin_conexiones_es_caido(self):
        info = self._status(ready=0)
        self.assertFalse(info["online"])
        self.assertIn("Cloudflare", info["error"])

    def test_servicio_detenido(self):
        info = self._status(state="failed")
        self.assertFalse(info["online"])
        self.assertEqual(info["status"], "failed")

    def test_ready_lee_metricas(self):
        resp = SimpleNamespace(json=lambda: {"status": 200, "readyConnections": 4})
        calls = [OSError("rechazada"), resp]
        with mock.patch.object(health, "isapi_request", side_effect=calls) as req:
            self.assertEqual(health._cloudflared_ready(), 4)
        self.assertEqual(req.call_args[0][1], "http://127.0.0.1:20242/ready")

    def test_ready_sin_metricas(self):
        with mock.patch.object(health, "isapi_request", side_effect=OSError("x")):
            self.assertIsNone(health._cloudflared_ready())


if __name__ == "__main__":
    unittest.main()
