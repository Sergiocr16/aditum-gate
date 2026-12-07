"""Panel del afinador ANPR (repo hermano anpr-tuner) dentro del /admin.

El afinador escucha solo en 127.0.0.1:8090. Para abrirlo desde afuera sin
publicar otro puerto, este modulo lo sirve en /admin/afinador/ reenviando
cada pedido al panel local. nginx ya manda /admin/* a este proceso.

Seguridad, a proposito explicito para el code review:
- Exige la sesion del editor /admin, aunque el dispositivo no este
  provisionado y aunque llegue el token del dispositivo: el backend de Aditum
  no necesita el afinador y el afinador puede cambiar la imagen de la camara.
- Solo reenvia GET y POST al puerto local fijo; la ruta es siempre relativa
  a la raiz del panel (no hay forma de elegir otro host).
- Los POST del afinador exigen su cabecera X-Requested-With (anti-CSRF): se
  reenvia tal cual, junto con Content-Type y un Authorization Basic si el
  afinador tiene login propio (PANEL_USER/PANEL_PASS).
- Sin ANPR habilitado responde 404.
"""
import logging

import requests
from flask import Response, redirect, request

from . import admin_auth
from .health import ANPR_TUNER_PORT

log = logging.getLogger("aditum.anpr_tuner_proxy")

PREFIX = "/admin/afinador"
TIMEOUT = (3, 60)  # restaurar o verificar la camara puede tardar
FORWARD_REQUEST = ("Content-Type", "X-Requested-With")
FORWARD_RESPONSE = ("Content-Type", "WWW-Authenticate")


def register(app, settings):
    @app.route(PREFIX, methods=["GET"])
    def anpr_tuner_root():
        # Rutas relativas del panel: la pagina debe quedar bajo PREFIX/
        return redirect(PREFIX + "/", code=302)

    @app.route(PREFIX + "/", defaults={"sub": ""}, methods=["GET", "POST"])
    @app.route(PREFIX + "/<path:sub>", methods=["GET", "POST"])
    def anpr_tuner_panel(sub):
        if not getattr(settings, "anpr_enabled", False):
            return Response("ANPR deshabilitado en este dispositivo", 404,
                            mimetype="text/plain")
        if not admin_auth.is_admin_logged_in():
            if request.method == "GET":
                return redirect("/admin", code=302)
            return Response("Iniciar sesión en /admin", 401, mimetype="text/plain")

        url = "http://127.0.0.1:%d/%s" % (ANPR_TUNER_PORT, sub)
        headers = {k: request.headers[k] for k in FORWARD_REQUEST if k in request.headers}
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Basic "):
            headers["Authorization"] = auth
        try:
            resp = requests.request(request.method, url, params=request.args,
                                    data=request.get_data() if request.method == "POST" else None,
                                    headers=headers, timeout=TIMEOUT, allow_redirects=False)
        except requests.RequestException as e:
            log.warning("Panel del afinador ANPR sin respuesta: %s", e)
            return Response("El afinador ANPR no responde en el puerto %d. Revisar el "
                            "servicio 'Afinador ANPR' en Salud." % ANPR_TUNER_PORT,
                            502, mimetype="text/plain; charset=utf-8")
        out = Response(resp.content, resp.status_code)
        for k in FORWARD_RESPONSE:
            if k in resp.headers:
                out.headers[k] = resp.headers[k]
        out.headers["Cache-Control"] = "no-store"
        return out
