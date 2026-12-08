#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Administra los tuneles Cloudflare de la flota (corre en la Mac del operador).

Cada equipo tiene su propio tunel remotamente administrado: Cloudflare guarda
a donde va cada URL (ingress), y en el Pi solo corre `cloudflared` con el
token de ESE tunel. La API key de Cloudflare vive aca (o en el backend),
NUNCA en el Pi ni en el repo.

  python3 scripts/gate_tunnel.py create GATE-CR-0034 --port 8080
  python3 scripts/gate_tunnel.py command GATE-CR-0034      # reimprime la linea
  python3 scripts/gate_tunnel.py support GATE-CR-0034      # SSH
  python3 scripts/gate_tunnel.py set-port GATE-CR-0034 80  # sin tocar el Pi
  python3 scripts/gate_tunnel.py list                      # equipo -> URL
  python3 scripts/gate_tunnel.py create GATE-CR-0034 --new-hostname  # URL filtrada
  python3 scripts/gate_tunnel.py delete GATE-CR-0034 --yes
  python3 scripts/gate_tunnel.py create-bulk equipos.txt --out comandos.csv

Dos URLs por equipo, ambas ALEATORIAS (`<12 caracteres>.<dominio>`):
  api  Entry Point de Aditum -> 127.0.0.1:80 (codigo nuevo: nginx con API,
       /admin y pantalla) o :8080 (instalaciones viejas, como remoteiot).
       /anpr-event no se publica.
  ssh  terminal -> 127.0.0.1:22, detras de Cloudflare Access (login por
       correo con la politica de soporte).
El escritorio NO va por el tunel: es Raspberry Pi Connect (compartir
pantalla). Los tuneles viejos con URL de VNC la pierden al correr `create`
o `set-port` (regla, DNS y app de Access).
No se derivan del deviceId: no se puede adivinar la de un equipo a partir de
otro. El deviceId solo aparece donde no es publico (nombre del tunel
`GATE-CR-0034`, comentarios DNS y apps de Access `GATE-CR-0034 · API|SSH`). El
certificado comodin de Cloudflare evita ademas que cada subdominio aparezca
en los logs publicos de Certificate Transparency. La URL es una capa extra;
las credenciales siguen siendo el token del dispositivo (api) y Access
(ssh). SSH NUNCA se publica sin su app de Access: se crea antes que las
reglas del tunel.

Lo unico secreto es la API key: env var o ~/.config/aditum-gate/cloudflare.env
(KEY=valor por linea, chmod 600). Si falta, el script la pide una vez y la
guarda ahi. Todo lo demas tiene default y no es secreto:
  CLOUDFLARE_API_TOKEN   permisos: Account > Cloudflare Tunnel: Edit,
                         Account > Access: Apps and Policies: Edit,
                         Zone > DNS: Edit y Zone > Zone: Read sobre el dominio
  GATE_TUNNEL_DOMAIN     dominio de las URLs (default adtgt.com)
  GATE_ACCESS_POLICY     politica reutilizable de Access que define quien
                         entra por SSH (default "aditum-gate-soporte";
                         se crea una vez en el panel: Allow + correos)
  CLOUDFLARE_ACCOUNT_ID  opcionales: si faltan salen de la zona del dominio
  CLOUDFLARE_ZONE_ID

La salida de `create`/`command` incluye el token del tunel: es una credencial
(quien la tenga puede suplantar al equipo). No pegarla en tickets ni chats.
"""
import argparse
import csv
import json
import os
import re
import secrets
import string
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.cloudflare.com/client/v4"
ENV_FILE = Path.home() / ".config" / "aditum-gate" / "cloudflare.env"
# Marca interna de los tuneles de la flota (metadata del tunel, no visible
# fuera de la cuenta): asi el nombre queda limpio, solo el deviceId
FLEET_METADATA = {"fleet": "aditum-gate"}
ALLOWED_PORTS = (80, 8080)
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{1,40}$")
DEFAULT_POLICY = "aditum-gate-soporte"
DEFAULT_DOMAIN = "adtgt.com"   # dominio de la flota (publico, no es secreto)
ROLES = ("api", "ssh")
# Rol que tuvieron los primeros tuneles (escritorio -> :5900); hoy el
# escritorio es Raspberry Pi Connect. Se reconoce solo para borrarlo.
LEGACY_ROLES = ("vnc",)
SSH_SERVICE = "ssh://127.0.0.1:22"
ACCESS_SESSION = "8h"

# Un solo nivel de subdominio: el certificado universal gratis de Cloudflare
# cubre *.dominio, no *.algo.dominio.
LABEL_LENGTH = 12

RELEASE_URL = ("https://github.com/cloudflare/cloudflared/releases/latest/"
               "download/cloudflared-linux-$(dpkg --print-architecture).deb")


class CloudflareError(Exception):
    pass


# ----------------------------------------------------------------------------
# Piezas puras (testeadas en device/tests/test_tunnel.py)
# ----------------------------------------------------------------------------

def normalize_device_id(device_id):
    if not DEVICE_ID_RE.match(device_id or ""):
        raise ValueError("deviceId invalido: %r (letras, numeros y guiones)"
                         % device_id)
    return device_id.lower()


def tunnel_name(device_id):
    # En Cloudflare el tunel se llama igual que el equipo: GATE-CR-0034
    return normalize_device_id(device_id).upper()


def random_hostname(domain):
    """`<letra><11 alfanumericos>.<dominio>` (~62 bits): imposible de adivinar
    o recorrer, y empieza con letra para ser un label DNS comodo."""
    alphabet = string.ascii_lowercase + string.digits
    label = secrets.choice(string.ascii_lowercase) + "".join(
        secrets.choice(alphabet) for _ in range(LABEL_LENGTH - 1))
    return "%s.%s" % (label, domain.strip(".").lower())


def build_ingress(hosts, port):
    """Reglas del tunel. /anpr-event NO se publica: es el unico endpoint sin
    token (lo postea la camara en la LAN) y por el tunel llegaria como
    127.0.0.1. hosts = {"api": ..., "ssh": ...}; nada mas se publica."""
    if port not in ALLOWED_PORTS:
        raise ValueError("puerto %r no permitido (%s)" % (port, ALLOWED_PORTS))
    api = hosts["api"]
    return [
        {"hostname": api, "path": "^/anpr-event", "service": "http_status:404"},
        {"hostname": api, "service": "http://127.0.0.1:%d" % port},
        {"hostname": hosts["ssh"], "service": SSH_SERVICE},
        {"service": "http_status:404"},
    ]


def hosts_from_ingress(ingress):
    """Lee {"api", "ssh"} de las reglas (fuente de verdad: las URLs son
    aleatorias, no se pueden recalcular). "vnc" solo en tuneles viejos."""
    hosts = {}
    for rule in ingress or []:
        host, service = rule.get("hostname"), rule.get("service", "")
        if not host or rule.get("path"):
            continue
        if service.startswith("http://"):
            hosts.setdefault("api", host)
        elif service.startswith("ssh://"):
            hosts.setdefault("ssh", host)
        elif service.startswith("tcp://"):
            hosts.setdefault("vnc", host)
    return hosts


def ingress_port(ingress):
    for rule in ingress or []:
        m = re.match(r"^http://(?:127\.0\.0\.1|localhost):(\d+)$",
                     rule.get("service", ""))
        if m and not rule.get("path"):
            return int(m.group(1))
    return None


def resource_label(device_id, role):
    """Nombre de cada pieza en Cloudflare: `GATE-CR-0034 · API|SSH`
    (comentario del DNS y app de Access; solo visible dentro de la cuenta)."""
    return "%s · %s" % (device_id.upper(), role.upper())


dns_comment = resource_label
access_app_name = resource_label   # lo que ve el tecnico en el App Launcher


def install_command(token):
    """Linea a pegar en el Pi (terminal de Pi Connect). Sirve con
    codigo viejo o nuevo: no baja nada del repo. Reinstala el servicio si ya
    existia (cambio de token / re-enrolar)."""
    if not re.match(r"^[A-Za-z0-9_=+/.-]+$", token or ""):
        raise ValueError("token de tunel con formato inesperado")
    return ("curl -fsSL -o /tmp/cloudflared.deb " + RELEASE_URL +
            " && sudo dpkg -i /tmp/cloudflared.deb"
            " && (sudo cloudflared service uninstall >/dev/null 2>&1 || true)"
            " && sudo cloudflared service install " + token)


def support_text(device_id, hosts):
    ssh = hosts.get("ssh")
    if not ssh:
        return "%s no tiene SSH por el tunel (correr create)" % device_id
    return "\n".join([
        "Soporte de %s (login de Cloudflare Access con su correo)" % device_id.upper(),
        "",
        "  SSH en el navegador  https://%s" % ssh,
        "  SSH desde la Mac     ssh -o ProxyCommand='cloudflared access ssh "
        "--hostname %%h' pi@%s   (brew install cloudflared)" % ssh,
        "  Escritorio           Raspberry Pi Connect (connect.raspberrypi.com)",
    ])


# ----------------------------------------------------------------------------
# Cliente minimo de la API de Cloudflare (stdlib, sin dependencias)
# ----------------------------------------------------------------------------

def load_env():
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export "):].strip()
            os.environ.setdefault(key, value.strip().strip('"').strip("'"))
    if not os.environ.get("CLOUDFLARE_API_TOKEN"):
        os.environ["CLOUDFLARE_API_TOKEN"] = ask_api_token()


def ask_api_token():
    """Pide la API key una vez y la guarda en ENV_FILE (600), sin eco."""
    if not sys.stdin.isatty():
        sys.exit("Falta CLOUDFLARE_API_TOKEN (env var o %s)" % ENV_FILE)
    import getpass
    token = getpass.getpass("API key de Cloudflare (no se muestra): ").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,}", token):
        sys.exit("API key invalida")
    ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(ENV_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a") as fh:
        fh.write("CLOUDFLARE_API_TOKEN=%s\n" % token)
    os.chmod(ENV_FILE, 0o600)
    print("Guardada en %s" % ENV_FILE, file=sys.stderr)
    return token


class Cloudflare:
    def __init__(self, token, account_id, domain, zone_id=None,
                 policy_name=DEFAULT_POLICY):
        self.token = token
        self._account_id = account_id
        self.domain = domain.strip(".").lower()
        self.policy_name = policy_name
        self._zone_id = zone_id
        self._policy_id = None

    def call(self, method, path, body=None, query=None):
        url = API + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": "Bearer " + self.token,
            "Content-Type": "application/json",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read() or b"{}")
            except ValueError:
                raise CloudflareError("%s %s -> HTTP %s" % (method, path, e.code))
        except (urllib.error.URLError, OSError) as e:
            raise CloudflareError("sin conexion con la API de Cloudflare: %s" % e)
        if not payload.get("success", False):
            errors = "; ".join("%s %s" % (x.get("code"), x.get("message"))
                               for x in payload.get("errors", []))
            raise CloudflareError("%s %s: %s" % (method, path, errors or payload))
        return payload.get("result")

    def paginate(self, path, query=None):
        out, page = [], 1
        while True:
            q = dict(query or {}, per_page=100, page=page)
            rows = self.call("GET", path, query=q) or []
            out.extend(rows)
            if len(rows) < 100:
                return out
            page += 1

    # -- zona / DNS --
    def _lookup_zone(self):
        zones = self.call("GET", "/zones", query={"name": self.domain})
        if not zones:
            raise CloudflareError("la API key no ve la zona %s" % self.domain)
        self._zone_id = self._zone_id or zones[0]["id"]
        self._account_id = self._account_id or zones[0]["account"]["id"]

    def zone_id(self):
        if not self._zone_id:
            self._lookup_zone()
        return self._zone_id

    @property
    def account_id(self):
        # La cuenta es la duena de la zona: no hace falta configurarla
        if not self._account_id:
            self._lookup_zone()
        return self._account_id

    def find_record(self, hostname):
        rows = self.call("GET", "/zones/%s/dns_records" % self.zone_id(),
                         query={"name": hostname})
        return rows[0] if rows else None

    def upsert_cname(self, hostname, tunnel_id, comment):
        target = "%s.cfargotunnel.com" % tunnel_id
        body = {"type": "CNAME", "name": hostname, "content": target,
                "proxied": True, "comment": comment}
        existing = self.find_record(hostname)
        if existing is None:
            self.call("POST", "/zones/%s/dns_records" % self.zone_id(), body)
            return "creado"
        if existing["type"] != "CNAME" or \
                not existing["content"].endswith(".cfargotunnel.com"):
            # Nunca pisar un registro que no es de un tunel (otro servicio)
            raise CloudflareError("%s ya existe (%s -> %s) y no es un tunel: "
                                  "no se toca" % (hostname, existing["type"],
                                                  existing["content"]))
        if existing["content"] == target and existing.get("comment") == comment:
            return "sin cambios"
        self.call("PUT", "/zones/%s/dns_records/%s"
                  % (self.zone_id(), existing["id"]), body)
        return "actualizado"

    def delete_cname_if_ours(self, hostname, tunnel_id):
        record = self.find_record(hostname)
        if record and record["content"] == "%s.cfargotunnel.com" % tunnel_id:
            self.call("DELETE", "/zones/%s/dns_records/%s"
                      % (self.zone_id(), record["id"]))
            return True
        return False

    def free_random_hostname(self):
        for _ in range(5):
            host = random_hostname(self.domain)
            if self.find_record(host) is None:
                return host
        raise CloudflareError("no se encontro un nombre libre (5 intentos)")

    # -- Access (SSH) --
    def access(self, suffix=""):
        return "/accounts/%s/access%s" % (self.account_id, suffix)

    def policy_id(self):
        if self._policy_id is None:
            for policy in self.paginate(self.access("/policies")):
                if policy.get("name") == self.policy_name:
                    self._policy_id = policy["id"]
                    break
            else:
                raise CloudflareError(
                    "no existe la politica de Access %r. Crearla una vez en "
                    "Zero Trust > Access controls > Policies (Allow, con los "
                    "correos del equipo de soporte) o definir GATE_ACCESS_POLICY"
                    % self.policy_name)
        return self._policy_id

    def find_access_app(self, name):
        for app in self.paginate(self.access("/apps"), {"name": name}):
            if app.get("name") == name:
                return app
        return None

    def upsert_access_app(self, name, hostname, role):
        """App self-hosted con vista en el navegador (SSH). Va ANTES de
        publicar la regla del tunel: sin app, el puerto quedaria abierto a
        cualquiera con `cloudflared access`."""
        body = {
            "name": name,
            "domain": hostname,
            "type": role,              # "ssh": terminal en el navegador
            "session_duration": ACCESS_SESSION,
            "app_launcher_visible": True,
            "policies": [{"id": self.policy_id(), "precedence": 1}],
        }
        existing = self.find_access_app(name)
        if existing is None:
            self.call("POST", self.access("/apps"), body)
            return "creada"
        if existing.get("domain") == hostname:
            return "sin cambios"
        self.call("PUT", self.access("/apps/%s" % existing["id"]), body)
        return "actualizada"

    def delete_access_app(self, name):
        app = self.find_access_app(name)
        if app:
            self.call("DELETE", self.access("/apps/%s" % app["id"]))
            return True
        return False

    # -- tuneles --
    def acct(self, suffix=""):
        return "/accounts/%s/cfd_tunnel%s" % (self.account_id, suffix)

    def find_tunnel(self, name):
        rows = self.call("GET", self.acct(),
                         query={"name": name, "is_deleted": "false"})
        return rows[0] if rows else None

    def list_tunnels(self):
        rows = self.paginate(self.acct(), {"is_deleted": "false"})
        return [t for t in rows
                if (t.get("metadata") or {}).get("fleet") == FLEET_METADATA["fleet"]]

    def create_tunnel(self, name):
        return self.call("POST", self.acct(),
                         {"name": name, "config_src": "cloudflare",
                          "metadata": FLEET_METADATA})

    def tunnel_token(self, tunnel_id):
        return self.call("GET", self.acct("/%s/token" % tunnel_id))

    def get_ingress(self, tunnel_id):
        result = self.call("GET", self.acct("/%s/configurations" % tunnel_id))
        return ((result or {}).get("config") or {}).get("ingress") or []

    def put_ingress(self, tunnel_id, ingress):
        self.call("PUT", self.acct("/%s/configurations" % tunnel_id),
                  {"config": {"ingress": ingress}})

    def delete_tunnel(self, tunnel_id):
        # Con conectores activos Cloudflare rechaza el borrado: limpiarlos antes
        self.call("DELETE", self.acct("/%s/connections" % tunnel_id))
        self.call("DELETE", self.acct("/%s" % tunnel_id))


# ----------------------------------------------------------------------------
# Comandos
# ----------------------------------------------------------------------------

def say(msg):
    print(msg, file=sys.stderr)


def ensure_tunnel(cf, device_id, port, new_hostname=False):
    """Idempotente: crea lo que falte y devuelve (hosts, token). Un tunel
    existente conserva sus URLs salvo new_hostname (URL filtrada): entonces se
    generan otras y se borran los DNS viejos — hay que actualizar el Entry
    Point en Aditum."""
    name = tunnel_name(device_id)
    tunnel = cf.find_tunnel(name)
    old = {}
    if tunnel is None:
        tunnel = cf.create_tunnel(name)
        say("  tunel %s creado (%s)" % (name, tunnel["id"]))
    else:
        old = hosts_from_ingress(cf.get_ingress(tunnel["id"]))
        say("  tunel %s ya existia (%s)" % (name, tunnel["id"]))
    hosts = {}
    for role in ROLES:
        hosts[role] = old.get(role)
        if hosts[role] is None or new_hostname:
            hosts[role] = cf.free_random_hostname()
    # 1) Access primero: SSH nunca queda publicado sin login
    for role in ("ssh",):
        state = cf.upsert_access_app(access_app_name(device_id, role),
                                     hosts[role], role)
        say("  Access %s: %s" % (role.upper(), state))
    # 2) Reglas del tunel y 3) DNS
    cf.put_ingress(tunnel["id"], build_ingress(hosts, port))
    for role in ROLES:
        state = cf.upsert_cname(hosts[role], tunnel["id"],
                                dns_comment(device_id, role))
        say("  DNS %s %s: %s" % (role, hosts[role], state))
    say("  api -> 127.0.0.1:%d" % port)
    drop_old_hosts(cf, device_id, tunnel["id"], old, hosts)
    return hosts, cf.tunnel_token(tunnel["id"])


def drop_old_hosts(cf, device_id, tunnel_id, old, hosts):
    """Con las reglas nuevas ya publicadas: borra los DNS que quedaron sin
    regla (URL cambiada o VNC de tuneles viejos) y las apps de Access de los
    roles que ya no existen."""
    for role, host in old.items():
        if host != hosts.get(role) and cf.delete_cname_if_ours(host, tunnel_id):
            say("  DNS viejo %s borrado" % host)
            if role == "api":
                say("  ACTUALIZAR EL ENTRY POINT EN ADITUM")
    for role in LEGACY_ROLES:
        if role in old and cf.delete_access_app(access_app_name(device_id, role)):
            say("  Access %s borrada (el escritorio es Pi Connect)" % role.upper())


def require_tunnel(cf, device_id):
    tunnel = cf.find_tunnel(tunnel_name(device_id))
    if tunnel is None:
        sys.exit("No hay tunel para %s (usar create)" % device_id)
    return tunnel


def cmd_create(cf, args):
    hosts, token = ensure_tunnel(cf, args.device_id, args.port, args.new_hostname)
    say("\nEntry Point: https://%s\n" % hosts["api"])
    say(support_text(args.device_id, hosts))
    if args.json:
        # Para bootstrap.sh (creacion desde el propio Pi): el token va solo
        # a stdout, que bootstrap captura sin pasarlo por su log
        print(json.dumps({"deviceId": args.device_id.upper(),
                          "entryPoint": "https://" + hosts["api"],
                          "ssh": "https://" + hosts["ssh"],
                          "token": token}))
        return
    say("\nPegar en el Pi (terminal de Pi Connect):\n")
    print(install_command(token))


def cmd_command(cf, args):
    tunnel = require_tunnel(cf, args.device_id)
    print(install_command(cf.tunnel_token(tunnel["id"])))


def cmd_support(cf, args):
    tunnel = require_tunnel(cf, args.device_id)
    print(support_text(args.device_id,
                       hosts_from_ingress(cf.get_ingress(tunnel["id"]))))


def cmd_set_port(cf, args):
    tunnel = require_tunnel(cf, args.device_id)
    old = hosts_from_ingress(cf.get_ingress(tunnel["id"]))
    hosts = {role: old[role] for role in ROLES if role in old}
    if set(hosts) != set(ROLES):
        sys.exit("El tunel de %s esta incompleto (usar create)" % args.device_id)
    cf.put_ingress(tunnel["id"], build_ingress(hosts, args.port))
    drop_old_hosts(cf, args.device_id, tunnel["id"], old, hosts)
    print("%s -> 127.0.0.1:%d (cloudflared lo toma solo, sin tocar el Pi)"
          % (hosts["api"], args.port))


def cmd_list(cf, args):
    rows = cf.list_tunnels()
    print("%-20s %-10s %-5s %-6s %s" % ("EQUIPO", "ESTADO", "CONEX",
                                       "PUERTO", "ENTRY POINT"))
    for t in sorted(rows, key=lambda t: t["name"]):
        ingress = cf.get_ingress(t["id"])
        host = hosts_from_ingress(ingress).get("api")
        print("%-20s %-10s %-5d %-6s %s" % (
            t["name"], t.get("status", "?"),
            len(t.get("connections") or []), ingress_port(ingress) or "",
            "https://" + host if host else "(sin URL)"))
    print("\n%d tuneles" % len(rows))


def cmd_delete(cf, args):
    tunnel = require_tunnel(cf, args.device_id)
    hosts = hosts_from_ingress(cf.get_ingress(tunnel["id"]))
    if not args.yes:
        sys.exit("Borraria el tunel %s, sus DNS y sus apps de Access: el equipo "
                 "queda sin acceso remoto por Cloudflare. Repetir con --yes."
                 % tunnel["name"])
    # Primero cortar el trafico (reglas vacias), despues Access y DNS
    cf.put_ingress(tunnel["id"], [{"service": "http_status:404"}])
    for role, host in hosts.items():
        if cf.delete_cname_if_ours(host, tunnel["id"]):
            print("DNS %s borrado" % host)
    for role in ("ssh",) + LEGACY_ROLES:
        if cf.delete_access_app(access_app_name(args.device_id, role)):
            print("Access %s borrada" % role.upper())
    cf.delete_tunnel(tunnel["id"])
    print("Tunel %s borrado" % tunnel["name"])


def read_bulk(path, default_port):
    """Una linea por equipo: `GATE-CR-0034` o `GATE-CR-0034,8080`."""
    items = []
    for raw in Path(path).read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        port = int(parts[1]) if len(parts) > 1 and parts[1] else default_port
        normalize_device_id(parts[0])
        if port not in ALLOWED_PORTS:
            raise ValueError("puerto %r no permitido en %r" % (port, raw))
        items.append((parts[0], port))
    return items


def cmd_create_bulk(cf, args):
    items = read_bulk(args.file, args.port)
    out_path = Path(args.out)
    # Contiene tokens: solo legible por el dueno
    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    failures = 0
    with os.fdopen(fd, "w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["deviceId", "entryPoint", "port", "ssh", "command"])
        for device_id, port in items:
            say("%s:" % device_id)
            try:
                hosts, token = ensure_tunnel(cf, device_id, port)
            except (CloudflareError, ValueError) as e:
                failures += 1
                say("  ERROR %s" % e)
                continue
            writer.writerow([device_id, "https://" + hosts["api"], port,
                             "https://" + hosts["ssh"], install_command(token)])
    say("\n%d equipos, %d errores -> %s (contiene tokens: no compartir)"
        % (len(items), failures, out_path))
    if failures:
        sys.exit(1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("create", help="crear/actualizar el tunel de un equipo")
    p.add_argument("device_id")
    p.add_argument("--port", type=int, choices=ALLOWED_PORTS, default=80)
    p.add_argument("--new-hostname", action="store_true",
                   help="generar otras URLs (se filtraron); borra las viejas")
    p.add_argument("--json", action="store_true",
                   help="salida JSON con el token (la usa bootstrap.sh)")
    p.set_defaults(func=cmd_create)

    p = sub.add_parser("command", help="reimprimir la linea de instalacion")
    p.add_argument("device_id")
    p.set_defaults(func=cmd_command)

    p = sub.add_parser("support", help="como entrar por SSH")
    p.add_argument("device_id")
    p.set_defaults(func=cmd_support)

    p = sub.add_parser("set-port", help="cambiar el puerto local del Entry Point")
    p.add_argument("device_id")
    p.add_argument("port", type=int, choices=ALLOWED_PORTS)
    p.set_defaults(func=cmd_set_port)

    p = sub.add_parser("list", help="equipo -> URL, estado y puerto")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("delete", help="borrar tunel, DNS y Access de un equipo")
    p.add_argument("device_id")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("create-bulk", help="crear tuneles desde una lista")
    p.add_argument("file")
    p.add_argument("--port", type=int, choices=ALLOWED_PORTS, default=8080,
                   help="puerto por defecto si la linea no lo dice")
    p.add_argument("--out", default="tuneles.csv")
    p.set_defaults(func=cmd_create_bulk)

    args = parser.parse_args(argv)
    load_env()
    cf = Cloudflare(os.environ["CLOUDFLARE_API_TOKEN"],
                    os.environ.get("CLOUDFLARE_ACCOUNT_ID"),
                    os.environ.get("GATE_TUNNEL_DOMAIN") or DEFAULT_DOMAIN,
                    os.environ.get("CLOUDFLARE_ZONE_ID"),
                    os.environ.get("GATE_ACCESS_POLICY") or DEFAULT_POLICY)
    try:
        args.func(cf, args)
    except (CloudflareError, ValueError) as e:
        sys.exit("ERROR: %s" % e)


if __name__ == "__main__":
    main()
