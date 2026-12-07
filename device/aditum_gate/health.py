"""Reporte de salud del dispositivo para el editor local /admin.

Junta en un solo JSON: dispositivos de entrada USB conectados (lo que antes
se veia con `sudo evtest`), el estado de los lectores configurados, el estado
de los servicios (PM2 y el server web :3000) y metricas basicas del sistema.
Cada bloque falla de forma aislada: un error en uno no tumba el reporte.
"""
import fcntl
import json
import logging
import socket
import os
import struct
import subprocess
import time

from datetime import datetime, timezone

from .httpclient import isapi_request, request
from .settings import REPO_ROOT

log = logging.getLogger("aditum.health")

GIT_TIMEOUT = 5

WEB_SERVER_URL = "http://localhost:3000/api/config"
PM2_PROCESS_NAMES = ("aditum-device", "aditum-web")
# Afinador de imagen ANPR (repo hermano anpr-tuner, proceso PM2 propio). No
# va en PM2_PROCESS_NAMES a proposito: "reiniciar servicios" no debe
# reiniciarlo (al detenerse devuelve las camaras a su respaldo).
ANPR_TUNER_NAME = "anpr-tuner"
ANPR_TUNER_PORT = int(os.environ.get("ANPR_TUNER_PORT", "8090"))

# Nombre legible de cada servicio (lo que muestra la vista de Salud)
SERVICE_LABELS = {
    "aditum-device": "Controlador",
    "aditum-web": "Pantalla / WebSocket",
    "web-server-3000": "Server web :3000",
    ANPR_TUNER_NAME: "Afinador ANPR",
    "cloudflared": "Acceso remoto (tunel Cloudflare)",
}

# Tunel Cloudflare (acceso remoto / Entry Point). Lo instala la linea de
# scripts/gate_tunnel.py o bootstrap.sh con ADITUM_TUNNEL_TOKEN; no es un
# proceso PM2 sino un servicio systemd propio. Sin la unit no se reporta
# (equipo todavia en remoteiot). cloudflared expone /ready en el primer
# puerto libre de 20241-20245: 200 = conectado a Cloudflare, 503 = sin
# conexiones aunque el servicio este activo.
CLOUDFLARED_UNIT = "/etc/systemd/system/cloudflared.service"
CLOUDFLARED_METRICS_PORTS = range(20241, 20246)


def list_input_devices():
    """Todos los input devices con handler eventX (formato de evtest)."""
    devices = []
    try:
        with open("/proc/bus/input/devices") as f:
            lines = f.readlines()
    except OSError as e:
        log.warning("No se pudo leer /proc/bus/input/devices: %s", e)
        return devices

    current_name = None
    current_phys = None
    current_handlers = None
    for line in lines + [""]:
        line = line.strip()
        if line.startswith("N: Name="):
            current_name = line.split("=", 1)[1].strip().strip('"')
        elif line.startswith("P: Phys="):
            current_phys = line.split("=", 1)[1].strip()
        elif line.startswith("H: Handlers="):
            current_handlers = line.split("=", 1)[1].strip()
        elif line == "":
            if current_name and current_handlers:
                for token in current_handlers.split():
                    if token.startswith("event"):
                        devices.append({
                            "path": f"/dev/input/{token}",
                            "name": current_name,
                            "phys": current_phys or "",
                        })
            current_name = None
            current_phys = None
            current_handlers = None
    return devices


def list_cameras():
    """Camaras USB de captura: menor /dev/videoN por dispositivo fisico.

    Se filtra por bus USB para excluir los codecs del SoC (bcm2835-*); una
    webcam expone varios nodos (captura + metadata) con el mismo padre, el
    de menor indice es el de captura.
    """
    base = "/sys/class/video4linux"
    by_parent = {}
    try:
        entries = os.listdir(base)
    except OSError:
        return []
    for entry in entries:
        if not entry.startswith("video"):
            continue
        try:
            index = int(entry[len("video"):])
        except ValueError:
            continue
        real = os.path.realpath(os.path.join(base, entry))
        if "/usb" not in real:
            continue
        try:
            with open(os.path.join(base, entry, "name")) as f:
                name = f.read().strip()
        except OSError:
            name = entry
        parent = real.rsplit("/video4linux", 1)[0]
        current = by_parent.get(parent)
        if current is None or index < current["index"]:
            by_parent[parent] = {"index": index, "name": name}
    return sorted(by_parent.values(), key=lambda c: c["index"])


def _group_by_port(devs):
    """Un aparato expone varios nodos /inputN (teclado + control): se agrupa
    por puerto fisico y se toma el eventX mas bajo, que es el del teclado
    (mismo criterio que scanners/hid.py). Devuelve [{port, path}]."""
    by_port = {}
    for d in devs:
        port = (d.get("phys") or d["path"]).split("/input")[0]
        try:
            event_n = int(d["path"].rsplit("event", 1)[1])
        except (IndexError, ValueError):
            event_n = 1 << 30
        known = by_port.get(port)
        if known is None or event_n < known[0]:
            by_port[port] = (event_n, d["path"])
    return [{"port": port, "path": item[1]}
            for port, item in sorted(by_port.items())]


def readers_status(settings, input_devices):
    """Cruza los lectores configurados con el hardware detectado."""
    readers = []
    for reader in settings.scanners:
        entry = {"role": reader.role, "doorId": reader.door_id}
        if settings.scanner_type == "hid":
            wanted = (reader.device_name or "").lower()
            phys_filter = (reader.device_phys or "").lower()
            matches = [d for d in input_devices
                       if wanted and wanted in d["name"].lower()]
            # Con devicePhys fijado, conectado = presente en ESE puerto;
            # ports lista todos los puertos con ese nombre (para el editor)
            filtered = [d for d in matches if not phys_filter
                        or phys_filter in d.get("phys", "").lower()]
            groups = _group_by_port(filtered)
            entry["deviceName"] = reader.device_name
            entry["devicePhys"] = reader.device_phys
            entry["connected"] = bool(filtered)
            entry["paths"] = [g["path"] for g in groups]
            entry["devices"] = groups
            entry["ports"] = sorted({d["phys"].split("/input")[0]
                                     for d in matches if d.get("phys")})
        elif settings.scanner_type == "opencv":
            index = reader.camera_index if reader.camera_index is not None else 0
            path = f"/dev/video{index}"
            entry["cameraIndex"] = index
            entry["connected"] = os.path.exists(path)
            entry["paths"] = [path] if entry["connected"] else []
        else:
            # hikvision/none: no hay lector local que verificar
            entry["connected"] = None
            entry["paths"] = []
        readers.append(entry)
    return readers


def _pm2_snapshot():
    """Estado de los procesos PM2 via `pm2 jlist` (read-only).

    Devuelve dict nombre -> {status, restarts, uptimeSec, pid} o None si
    PM2 no esta disponible (banco de dev sin PM2, timeout, etc.).
    """
    try:
        result = subprocess.run(
            ["pm2", "jlist"], capture_output=True, text=True, timeout=10,
        )
        if result.returncode != 0:
            log.warning("pm2 jlist fallo (rc=%s): %s",
                        result.returncode, result.stderr.strip()[:200])
            return None
        # pm2 puede anteponer lineas de log al JSON: buscar el arranque
        stdout = result.stdout
        start = stdout.find("[")
        if start < 0:
            return None
        processes = json.loads(stdout[start:])
    except Exception as e:
        log.warning("No se pudo consultar PM2: %s", e)
        return None

    snapshot = {}
    for proc in processes:
        env = proc.get("pm2_env", {})
        uptime_ms = env.get("pm_uptime")
        uptime_sec = None
        if isinstance(uptime_ms, (int, float)) and env.get("status") == "online":
            uptime_sec = max(0, int(time.time() - uptime_ms / 1000.0))
        snapshot[proc.get("name")] = {
            "status": env.get("status", "unknown"),
            "restarts": env.get("restart_time"),
            "uptimeSec": uptime_sec,
            "pid": proc.get("pid") or None,
        }
    return snapshot


def services_status(settings):
    """Estado de los procesos y del server web :3000.

    Sin pantalla, aditum-web y el server :3000 no cumplen funcion visible
    para ese equipo: se omiten del reporte (no aplican).
    """
    pm2 = _pm2_snapshot()
    services = []
    names = PM2_PROCESS_NAMES if settings.has_screen else ("aditum-device",)

    for name in names:
        info = {"name": name, "label": SERVICE_LABELS.get(name, name)}
        if name == "aditum-device":
            # Si respondemos este request, el proceso esta vivo por definicion
            info["online"] = True
            info["pid"] = os.getpid()
        if pm2 is not None:
            proc = pm2.get(name)
            if proc:
                info.update(proc)
                if "online" not in info:
                    info["online"] = proc["status"] == "online"
            elif "online" not in info:
                info["online"] = False
                info["status"] = "missing"
        services.append(info)

    if settings.has_screen:
        # El check real de aditum-web es HTTP: PM2 puede decir online con el
        # puerto muerto. Se reporta aparte para distinguir proceso vs servicio.
        web = {"name": "web-server-3000",
               "label": SERVICE_LABELS["web-server-3000"]}
        try:
            resp = request("GET", WEB_SERVER_URL, timeout=(2, 5))
            web["online"] = resp.status_code == 200
            web["httpStatus"] = resp.status_code
        except Exception as e:
            web["online"] = False
            web["error"] = str(e)[:200]
        services.append(web)

        # aditum-web sin dato de PM2: usar el check HTTP como veredicto
        for svc in services:
            if svc["name"] == "aditum-web" and "online" not in svc:
                svc["online"] = web["online"]

    if getattr(settings, "anpr_enabled", False):
        services.append(_anpr_tuner_status(pm2))

    tunnel = _tunnel_status()
    if tunnel is not None:
        services.append(tunnel)

    return {"services": services, "pm2Available": pm2 is not None}


def _anpr_tuner_status(pm2):
    """Afinador ANPR: en linea si su panel responde. "port" es donde se abre
    ese panel (lo muestra la vista de Salud). 401 = responde y pide login."""
    info = {"name": ANPR_TUNER_NAME, "label": SERVICE_LABELS[ANPR_TUNER_NAME],
            "port": ANPR_TUNER_PORT}
    if pm2 is not None and pm2.get(ANPR_TUNER_NAME):
        info.update(pm2[ANPR_TUNER_NAME])
    try:
        resp = request("GET", "http://127.0.0.1:%d/" % ANPR_TUNER_PORT,
                       timeout=(2, 5))
        info["online"] = resp.status_code in (200, 401)
        info["httpStatus"] = resp.status_code
    except Exception as e:
        info["online"] = False
        info["error"] = "el panel no responde en el puerto %d" % ANPR_TUNER_PORT
        log.debug("Afinador ANPR sin responder: %s", e)
    return info


def _cloudflared_ready():
    """Conexiones activas del tunel segun /ready, o None si no hay metricas.
    Sin reintentos (sesion ISAPI): un 503 aca es la respuesta, no un error
    transitorio."""
    for port in CLOUDFLARED_METRICS_PORTS:
        try:
            resp = isapi_request("GET", "http://127.0.0.1:%d/ready" % port,
                                 timeout=(1, 2))
            data = resp.json()
        except Exception:
            continue
        if isinstance(data, dict) and "readyConnections" in data:
            return int(data.get("readyConnections") or 0)
    return None


def _tunnel_status():
    if not os.path.exists(CLOUDFLARED_UNIT):
        return None
    info = {"name": "cloudflared", "label": SERVICE_LABELS["cloudflared"]}
    try:
        result = subprocess.run(["systemctl", "is-active", "cloudflared"],
                                capture_output=True, text=True, timeout=5)
        state = result.stdout.strip() or "unknown"
    except Exception as e:
        log.warning("No se pudo consultar cloudflared: %s", e)
        state = "unknown"
    info["status"] = state
    if state != "active":
        info["online"] = False
        info["error"] = "servicio cloudflared %s" % state
        return info
    ready = _cloudflared_ready()
    info["connections"] = ready
    # Sin metricas (version vieja) el servicio activo es el mejor dato
    info["online"] = ready is None or ready > 0
    if ready == 0:
        info["error"] = "sin conexion con Cloudflare"
    return info


def _is_private_ipv4(ip):
    """True si la IP esta en un rango privado (RFC 1918) — la LAN del condo."""
    if ip.startswith("192.168.") or ip.startswith("10."):
        return True
    return any(ip.startswith("172.%d." % octet) for octet in range(16, 32))


def _iface_ipv4(ifname):
    """IPv4 asignada a una interfaz por nombre, via ioctl SIOCGIFADDR (Linux)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        packed = struct.pack("256s", ifname[:15].encode("utf-8"))
        res = fcntl.ioctl(sock.fileno(), 0x8915, packed)  # SIOCGIFADDR
        return socket.inet_ntoa(res[20:24])
    except OSError:
        return None
    finally:
        sock.close()


def _lan_ipv4_scan():
    """Recorre las interfaces y devuelve la mejor IPv4 privada de la LAN.

    Es el respaldo para cuando no hay ruta de salida (instalacion en un switch
    aislado, sin router/Internet todavia): el truco del socket a 8.8.8.8 falla
    ahi, pero el equipo si tiene IP en la red de la camara. Prefiere rangos
    privados; ignora loopback (127.x) y link-local (169.254.x). Linux-only
    (ioctl); en dev sin `if_nameindex` simplemente no encuentra nada.
    """
    if not hasattr(socket, "if_nameindex"):
        return None
    fallback = None
    try:
        ifaces = socket.if_nameindex()
    except OSError:
        return None
    for _idx, name in ifaces:
        ip = _iface_ipv4(name)
        if not ip or ip.startswith("127.") or ip.startswith("169.254."):
            continue
        if _is_private_ipv4(ip):
            return ip
        fallback = fallback or ip
    return fallback


def lan_ipv4():
    """IP del equipo en la LAN del condominio.

    Es el dato que hay que escribirle a la camara en su Alarm Server, asi que
    el editor lo muestra ya armado. Primero abre un socket UDP a una IP externa
    (no manda un solo paquete: solo fuerza al kernel a elegir la interfaz de
    salida y su direccion) — sobrevive a que el equipo tenga varias interfaces
    (eth0/wlan0) y no depende de parsear `ip addr`. Si eso falla (equipo sin
    ruta a Internet, tipico durante la instalacion en un switch aislado), cae a
    enumerar las interfaces locales y elegir la IPv4 privada de la LAN.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        if not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        sock.close()
    return _lan_ipv4_scan()


def system_status():
    """Metricas basicas del Pi; cada lectura falla por separado."""
    system = {"cpuTempC": None, "uptimeSec": None,
              "memAvailableMb": None, "memTotalMb": None}
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            system["cpuTempC"] = round(int(f.read().strip()) / 1000.0, 1)
    except (OSError, ValueError) as e:
        log.debug("Sin temperatura de CPU: %s", e)
    try:
        with open("/proc/uptime") as f:
            system["uptimeSec"] = int(float(f.read().split()[0]))
    except (OSError, ValueError, IndexError) as e:
        log.debug("Sin uptime: %s", e)
    try:
        with open("/proc/meminfo") as f:
            mem = {}
            for line in f:
                parts = line.split()
                if parts and parts[0].rstrip(":") in ("MemTotal", "MemAvailable"):
                    mem[parts[0].rstrip(":")] = int(parts[1])
        if "MemTotal" in mem:
            system["memTotalMb"] = mem["MemTotal"] // 1024
        if "MemAvailable" in mem:
            system["memAvailableMb"] = mem["MemAvailable"] // 1024
    except (OSError, ValueError) as e:
        log.debug("Sin memoria: %s", e)
    return system


def _git(*args):
    try:
        result = subprocess.run(
            ["git", "-C", str(REPO_ROOT)] + list(args),
            capture_output=True, text=True, timeout=GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as e:
        log.debug("git %s fallo: %s", args[0] if args else "", e)
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def code_status():
    """Que version del codigo tiene el equipo y cuanto le falta para estar
    al dia. NO toca la red: compara contra origin/<branch> tal como quedo en
    el ultimo fetch del self-update, asi GET /status sigue siendo barato.

    behind = commits de atraso (0 = al dia, None = no se pudo determinar).
    lastFetchAgoSec dice si el timer de auto-update esta corriendo de verdad
    (deberia ser < 900 s); se mide en segundos y no contra el reloj del Pi,
    que puede estar corrido.
    """
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    status = {
        "branch": branch,
        "commit": _git("rev-parse", "--short", "HEAD"),
        "behind": None,
        "lastFetchAt": None,
        "lastFetchAgoSec": None,
    }
    if branch and branch != "HEAD":
        count = _git("rev-list", "--count", "HEAD..origin/%s" % branch)
        if count and count.isdigit():
            status["behind"] = int(count)
    try:
        mtime = os.path.getmtime(os.path.join(str(REPO_ROOT), ".git", "FETCH_HEAD"))
        status["lastFetchAt"] = datetime.fromtimestamp(
            mtime, timezone.utc).isoformat(timespec="seconds")
        status["lastFetchAgoSec"] = max(0, int(time.time() - mtime))
    except OSError as e:
        log.debug("Sin FETCH_HEAD: %s", e)
    return status


def report(settings):
    """Arma el reporte completo para GET /health."""
    input_devices = list_input_devices()
    services = services_status(settings)
    return {
        "services": services["services"],
        "pm2Available": services["pm2Available"],
        "inputDevices": input_devices,
        "cameras": list_cameras(),
        "readers": readers_status(settings, input_devices),
        "system": system_status(),
        "code": code_status(),
        "kioskExpected": bool(settings.has_screen),
    }
