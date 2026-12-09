#!/usr/bin/env bash
# Auto-update pull-based de aditum-gate. Las Pis estan detras de NAT, asi que
# el deploy es "la Pi se actualiza sola": lo dispara aditum-update.timer cada
# 15 min como root. Tambien es una pasada de reparacion: regenera venv y deps
# si faltan o cambiaron (stamps sha256), aunque no haya commit nuevo.
#
# Sin rollback automatico a proposito: oscila y enmascara; el fix es pushear
# una correccion (llega a toda la flota en <=15 min). Redes de seguridad:
# config-default (modo seguro), autorestart de PM2, log ruidoso aqui.
set -euo pipefail

# PATH explicito (bajo systemd el env es minimo); overrideable para tests
export PATH="${ADITUM_PATH_OVERRIDE:-/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin}"

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BRANCH="${ADITUM_BRANCH:-production}"
LOCK_FILE="${ADITUM_LOCK_FILE:-/var/lock/aditum-update.lock}"
cd "$REPO_DIR"

# Anti-solape (comparte lock con bootstrap.sh); si esta ocupado, este ciclo
# del timer simplemente se salta.
mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>"$LOCK_FILE"
flock -n 9 || exit 0

log() { echo "$(date '+%F %T') $*"; }

# ------------------------------------------------------------------
# 1. Codigo
# ------------------------------------------------------------------
# Self-heal: git como root exige safe.directory (bootstrap lo deja seteado,
# pero una instalacion manual no); sin esto el update falla para siempre.
git config --system --get-all safe.directory 2>/dev/null | grep -qxF "$REPO_DIR" || \
  git config --system --add safe.directory "$REPO_DIR" 2>/dev/null || true

# Credenciales de GitHub (repo privado): self-heal en cada pasada, por si la
# config --system se perdio. Si no hay token guardado no hace nada. El
# guard cubre el arranque desde un checkout viejo, sin la libreria todavia.
if [ -f "$REPO_DIR/scripts/github-auth.sh" ]; then
  # shellcheck source=scripts/github-auth.sh
  . "$REPO_DIR/scripts/github-auth.sh"
  github_credentials_apply || log "AVISO: no se pudo aplicar la credencial de GitHub"
fi

# Sin esto git cuelga esperando usuario/clave bajo systemd (sin terminal)
export GIT_TERMINAL_PROMPT=0
# Un fetch fallido (sin token, token vencido, sin internet) NO aborta la
# pasada: las secciones 2-5 reparan con lo que hay en disco, y la 5 (relanzar
# procesos caidos) es justo la que un equipo pegado necesita. Antes se salia
# aca y un equipo sin token quedaba con el proceso colgado hasta un reboot
# manual. El fallo se reporta igual al final (exit 1) para que quede en el
# journal del timer.
FETCH_OK=1
if ! git fetch origin "$BRANCH" --quiet; then
  FETCH_OK=0
  if command -v github_token_present >/dev/null && github_token_present; then
    log "ERROR: fetch fallido con token presente (revisar vigencia y permisos: sudo bash scripts/set-github-token.sh)"
  else
    log "ERROR: fetch fallido y este equipo no tiene token de GitHub (repo privado: sudo bash scripts/set-github-token.sh)"
  fi
  log "Se sigue con el codigo en disco: reparacion de deps, nginx y procesos"
fi

LOCAL="$(git rev-parse HEAD)"
REMOTE="$(git rev-parse "origin/$BRANCH" 2>/dev/null || echo "$LOCAL")"
UPDATED=0

if [ "$FETCH_OK" = 1 ] && [ "$LOCAL" != "$REMOTE" ]; then
  log "Actualizando $LOCAL -> $REMOTE"
  # checkout -qf cura HEADs en un branch equivocado; nunca clean -x
  # (preserva .venv/, device-id.txt, device-token.txt, config-runtime.json)
  git checkout -qf "$BRANCH" 2>/dev/null || git checkout -qb "$BRANCH" "origin/$BRANCH"
  git reset --hard "origin/$BRANCH" --quiet
  git clean -fd --quiet
  UPDATED=1
fi

# ------------------------------------------------------------------
# 2. Dependencias por stamps (auto-reparacion: corren en cada pasada)
# ------------------------------------------------------------------
stamp() { sha256sum "$1" | cut -d' ' -f1; }

if [ ! -x .venv/bin/python3 ]; then
  log "Venv ausente: recreando"
  python3 -m venv --system-site-packages .venv
fi
# El venv debe ver los paquetes de apt (python3-opencv, RPi.GPIO): un venv
# creado a mano sin --system-site-packages deja imports rotos para siempre.
if grep -q '^include-system-site-packages = false' .venv/pyvenv.cfg 2>/dev/null; then
  log "Venv sin system-site-packages: habilitando"
  sed -i 's/^include-system-site-packages = false/include-system-site-packages = true/' .venv/pyvenv.cfg
fi
# El stamp cubre TODOS los requirements (nucleo + extras por variante):
# cambiar cualquier version pinneada hace que la flota la reinstale sola.
SCANNER_TYPE="$(.venv/bin/python3 -c 'import json;print(json.load(open("config-runtime.json")).get("scannerType",""))' 2>/dev/null || echo '')"
NEOPIXEL="$(.venv/bin/python3 -c 'import json;c=json.load(open("config-runtime.json"));print(1 if c.get("gpio",{}).get("neopixel",{}).get("enabled") else 0)' 2>/dev/null || echo 0)"

REQ_STAMP="$(cat device/requirements*.txt | sha256sum | cut -d' ' -f1)"
if [ "$REQ_STAMP" != "$(cat .venv/.requirements.sha256 2>/dev/null || true)" ]; then
  log "requirements cambiaron: pip install pinneado"
  .venv/bin/pip install -q -r device/requirements.txt
  if [ "$SCANNER_TYPE" = opencv ]; then
    .venv/bin/pip install -q -r device/requirements-opencv.txt
  fi
  if [ "$NEOPIXEL" = 1 ]; then
    .venv/bin/pip install -q -r device/requirements-neopixel.txt
  fi
  echo "$REQ_STAMP" > .venv/.requirements.sha256
fi

WEB_STAMP="$(stamp web/package-lock.json)"
if [ "$WEB_STAMP" != "$(cat web/node_modules/.aditum-stamp 2>/dev/null || true)" ]; then
  log "package-lock.json cambio: npm install"
  npm install --prefix web --omit=dev --silent
  echo "$WEB_STAMP" > web/node_modules/.aditum-stamp
fi

# Extras por variante (espejo de bootstrap install_variant_extras): la config
# puede cambiar a opencv/neopixel DESPUES de instalar; sin esto el proceso
# queda en crash-loop por import faltante hasta que alguien corra bootstrap.
if [ "$SCANNER_TYPE" = opencv ] && ! .venv/bin/python3 -c 'import cv2, pyzbar' >/dev/null 2>&1; then
  log "Variante opencv sin dependencias: instalando extras (apt + pip pinneado)"
  apt-get install -y -qq python3-opencv libzbar0 uhubctl
  .venv/bin/pip install -q -r device/requirements-opencv.txt
fi
if [ "$NEOPIXEL" = 1 ] && ! .venv/bin/python3 -c 'import neopixel' >/dev/null 2>&1; then
  log "NeoPixel habilitado sin dependencias: instalando extras (pip pinneado)"
  .venv/bin/pip install -q -r device/requirements-neopixel.txt
fi

# ------------------------------------------------------------------
# 3. Units systemd (si el repo trae una version nueva)
# ------------------------------------------------------------------
UNITS_CHANGED=0
for unit in aditum-update.service aditum-update.timer; do
  if ! cmp -s "scripts/systemd/$unit" "/etc/systemd/system/$unit"; then
    cp "scripts/systemd/$unit" "/etc/systemd/system/$unit"
    UNITS_CHANGED=1
  fi
done
if [ "$UNITS_CHANGED" = 1 ]; then
  log "Units systemd actualizadas"
  systemctl daemon-reload
  systemctl reenable aditum-update.timer >/dev/null 2>&1 || true
fi

# ------------------------------------------------------------------
# 4. nginx: site + pagina de espera (en CADA pasada)
# ------------------------------------------------------------------
# El puerto del proxy depende de screen.hasScreen, que puede cambiar por
# push de config: se recalcula siempre, no solo en bootstrap. Tambien
# repara un nginx caido o un symlink ausente y propaga cambios del
# template/pagina sin re-bootstrap. Best-effort A PROPOSITO: se invoca
# con || para que ningun fallo aqui aborte el update antes de la
# reparacion de procesos de la seccion 5, que es la critica.
nginx_refresh() {
  command -v nginx >/dev/null || return 0
  local has_screen port site enabled rendered previous changed=0
  has_screen="$(.venv/bin/python3 -c 'import json;print(1 if json.load(open("config-runtime.json")).get("screen",{}).get("hasScreen") else 0)' 2>/dev/null || echo 0)"
  port=8080; [ "$has_screen" = 1 ] && port=3000
  site=/etc/nginx/sites-available/express-aditum-gate
  enabled=/etc/nginx/sites-enabled/express-aditum-gate

  # install -d con modo explicito: mkdir -p heredaria el umask y un 077
  # dejaria el dir ilegible para www-data (403 en vez de la pagina).
  install -d -m 755 /var/www/aditum-gate
  # La pagina es un archivo estatico: nginx la lee por request, no
  # requiere reload (por eso no marca changed).
  if ! cmp -s scripts/nginx/aditum-unavailable.html /var/www/aditum-gate/aditum-unavailable.html; then
    install -m 644 scripts/nginx/aditum-unavailable.html /var/www/aditum-gate/ || \
      log "AVISO: no se pudo instalar la pagina de espera"
  fi

  rendered="$(sed "s/__UPSTREAM_PORT__/$port/" scripts/nginx/express-aditum-gate.conf.template)" || return 0
  previous="$(cat "$site" 2>/dev/null || true)"
  if [ "$rendered" != "$previous" ]; then
    log "Site nginx desactualizado: regenerando (:80 -> localhost:$port)"
    printf '%s\n' "$rendered" > "$site"
    changed=1
  fi
  # El symlink se verifica aparte del contenido: un enlace ausente con el
  # site al dia dejaria :80 muerto y ninguna pasada lo repondria.
  if [ "$(readlink "$enabled" 2>/dev/null || true)" != "$site" ]; then
    log "Symlink de sites-enabled ausente o incorrecto: reponiendo"
    ln -sf "$site" "$enabled"
    changed=1
  fi

  if [ "$changed" = 1 ]; then
    if nginx -t >/dev/null 2>&1; then
      systemctl reload nginx || log "AVISO: reload de nginx fallo"
    else
      # Nunca dejar instalado un site que no valida: nginx corriendo lo
      # sobrevive (config vieja en memoria) pero al proximo reboot no
      # arrancaria y el equipo quedaria sin acceso remoto. Restaurar el
      # anterior ademas hace que cada pasada reintente y re-avise.
      log "AVISO: nginx -t fallo con el site regenerado; restaurando el anterior"
      if [ -n "$previous" ]; then
        printf '%s\n' "$previous" > "$site"
      else
        rm -f "$site" "$enabled"
      fi
    fi
  fi
  systemctl is-active --quiet nginx || {
    log "nginx caido: arrancando"
    systemctl restart nginx || log "AVISO: nginx no arranca (revisar journalctl -u nginx)"
  }
  return 0
}
nginx_refresh || log "AVISO: seccion nginx fallo (no fatal)"

# ------------------------------------------------------------------
# 4b. Afinador ANPR (repo hermano anpr-tuner; nunca aborta la pasada)
# ------------------------------------------------------------------
# Repo aparte, al lado de este: se clona la primera vez que el equipo tiene
# anpr.enabled y desde ahi se actualiza solo con su propio script (sigue su
# rama main, solo fast-forward, corre sus tests y reinicia el afinador si
# cambio). El token de GitHub del equipo debe poder leer tambien ese repo.
# Lo mantiene corriendo el proceso PM2 "anpr-tuner" (scripts/anpr-tuner.sh).
TUNER_DIR="${ANPR_TUNER_DIR:-$(dirname "$REPO_DIR")/anpr-tuner}"
ANPR_ON="$(.venv/bin/python3 -c 'import json;c=json.load(open("config-runtime.json"));print(1 if c.get("anpr",{}).get("enabled") is True else 0)' 2>/dev/null || echo 0)"
if [ "$ANPR_ON" = 1 ] && [ ! -e "$TUNER_DIR" ]; then
  TUNER_URL="${ANPR_TUNER_URL:-$(git remote get-url origin | sed -E 's#/[^/]+$#/anpr-tuner.git#')}"
  log "ANPR activo y sin afinador: clonando anpr-tuner"
  if git clone --quiet --branch "${ANPR_TUNER_BRANCH:-main}" "$TUNER_URL" "$TUNER_DIR"; then
    chown -R --reference="$REPO_DIR" "$TUNER_DIR"
  else
    log "AVISO: no se pudo clonar anpr-tuner (revisar que el token de GitHub tenga acceso a ese repo)"
  fi
fi
if [ -f "$TUNER_DIR/deploy/self-update.sh" ]; then
  bash "$TUNER_DIR/deploy/self-update.sh" || log "AVISO: la actualizacion de anpr-tuner fallo (el afinador sigue con su version en disco)"
fi

# ------------------------------------------------------------------
# 4c. Raspberry Pi Connect: instalado, activo y al dia (una vez al dia)
# ------------------------------------------------------------------
# Es el escritorio remoto de la flota. Una vez al dia y no en cada pasada:
# apt-get update baja todas las listas. Best-effort (el script sale 0
# siempre); el stamp se toca igual para no reintentar cada 15 min.
RPI_CONNECT_STAMP=/var/lib/aditum-gate/rpi-connect.checked
if [ -f scripts/rpi-connect.sh ] && \
   [ -z "$(find "$RPI_CONNECT_STAMP" -mmin -1440 2>/dev/null)" ]; then
  { mkdir -p "$(dirname "$RPI_CONNECT_STAMP")" && touch "$RPI_CONNECT_STAMP"; } || true
  DEBIAN_FRONTEND=noninteractive timeout 600 apt-get update -qq -o DPkg::Lock::Timeout=120 >/dev/null 2>&1 \
    || log "AVISO: apt-get update fallo (Pi Connect se revisa igual con las listas que hay)"
  { timeout 900 bash scripts/rpi-connect.sh | while read -r line; do log "$line"; done; } \
    || log "AVISO: revision de Pi Connect cortada (no fatal)"
fi

# ------------------------------------------------------------------
# 5. Reinicio (solo con update) + health de procesos (en CADA pasada)
# ------------------------------------------------------------------
# health = ambos servicios responden: API Flask :8080 y server web :3000
# (los dos procesos PM2 existen en todas las variantes).
health() {
  curl -fsS -m 5 http://localhost:8080/ >/dev/null 2>&1 && \
  curl -fsS -m 5 http://localhost:3000/api/config >/dev/null 2>&1
}

if [ "$UPDATED" = 1 ]; then
  pm2 startOrRestart ecosystem.config.js --update-env >/dev/null
  pm2 save >/dev/null
  sleep 8
fi

# Reparacion de procesos: corre haya o no commit nuevo. Sin esto, un
# proceso que no levanto tras un update (crash-loop que agoto el
# autorestart de PM2 y quedo "errored", carrera de puerto, etc.) queda
# caido hasta un reboot manual: el proximo ciclo ve LOCAL==REMOTE y no
# tocaria nada. El sleep filtra la ventana normal de un restart en curso
# (config nueva aplicandose, PM2 relanzando).
if ! health; then
  sleep 5
  if ! health; then
    log "Servicios sin responder: relanzando procesos via PM2"
    pm2 startOrRestart ecosystem.config.js --update-env >/dev/null
    pm2 save >/dev/null
    sleep 10
  fi
fi

if health; then
  if [ "$UPDATED" = 1 ]; then
    log "Actualizacion aplicada y health OK ($REMOTE)"
  fi
else
  log "HEALTHCHECK FAILED — revisar 'pm2 logs aditum-device' y 'pm2 logs aditum-web'"
  exit 1
fi

# El fetch fallido se reporta al final, despues de reparar: la pasada
# hizo lo que pudo pero el equipo sigue sin poder actualizarse.
[ "$FETCH_OK" = 1 ] || exit 1
