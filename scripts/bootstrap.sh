#!/usr/bin/env bash
# ============================================================================
# Instalador de un comando de aditum-gate para Raspberry Pi.
#
#   curl -fsSL https://raw.githubusercontent.com/Sergiocr16/aditum-gate/production/scripts/bootstrap.sh | sudo bash
#
# Funciona en una Pi virgen Y sobre una instalacion vieja (cualquier branch
# historico): respalda todo en ~/aditum-backup-<fecha>/, cosecha los valores
# hardcodeados viejos como sugerencias para el wizard, limpia lo legacy
# (pm2 del usuario pi, crons de reinicio, sudoers, nginx viejo) e instala el
# sistema nuevo (Node 20 system-wide, venv Python, PM2 root, auto-update,
# Raspberry Pi Connect para el escritorio remoto).
#
# Idempotente: re-correrlo es seguro y sirve de reparador.
#
# Variables opcionales:
#   ADITUM_HOME=/home/pi/aditum-gate   ruta de instalacion
#   ADITUM_USER=pi                     usuario de la instalacion vieja
#   ADITUM_BRANCH=production           branch a trackear
#   ADITUM_GH_TOKEN=...                token de lectura del repo (privado)
#   ADITUM_TUNNEL_TOKEN=...            token de un tunel Cloudflare ya creado
#                                      (scripts/gate_tunnel.py create); sin
#                                      el, bootstrap pide la API key y crea
#                                      el tunel desde el Pi (no la guarda)
#   ADITUM_RECONFIGURE=1               regenerar la config aunque ya exista
#   ADITUM_DEVICE_ID / ADITUM_PLACE_NAME  responden las 2 preguntas de config
#   ADITUM_FULL_WIZARD=1               wizard completo (tipo, lectores, GPIO...)
#   ADITUM_CONFIG_URL=... / ADITUM_CONFIG_FILE=...   config preparada
#   ADITUM_NONINTERACTIVE=1 + ADITUM_DEVICE_ID etc.  (ver configure.py)
# ============================================================================
set -euo pipefail

REPO_URL="https://github.com/Sergiocr16/aditum-gate"
GH_TOKEN_FILE=/etc/aditum-gate/github-token
GH_CRED_FILE=/etc/aditum-gate/git-credentials
REPO_DIR="${ADITUM_HOME:-/home/pi/aditum-gate}"
PI_USER="${ADITUM_USER:-pi}"
BRANCH="${ADITUM_BRANCH:-production}"
BACKUP_DIR="/home/$PI_USER/aditum-backup-$(date +%Y%m%d-%H%M%S)"
LOCK_FILE="${ADITUM_LOCK_FILE:-/var/lock/aditum-update.lock}"
LOG_FILE=/var/log/aditum-bootstrap.log

# Lineas de crontab de la instalacion vieja (reinicios de pm2/nginx/equipo y
# scripts de aditum-gate). "aditum" a secas se llevaba puesto cualquier otro
# proyecto del mismo usuario (ej. aditum-incidents en el Pi de banco).
LEGACY_CRON_RE='pm2|nginx|aditum-gate|/sbin/reboot'

log()  { echo -e "\n==> $*"; }
warn() { echo "AVISO: $*" >&2; }

# Sin esto git cuelga esperando usuario/clave en una terminal que no existe
export GIT_TERMINAL_PROMPT=0

# ----------------------------------------------------------------------------
# Acceso al repo cuando es privado. El token vive en /etc/aditum-gate/, root
# 600 y FUERA del arbol de git: nunca se commitea (en un repo publico GitHub
# lo detecta y lo revoca solo, y quedaria en el historial para siempre) y
# `git clean -fd` no lo borra. Esta es la version minima de
# scripts/github-auth.sh, que aca todavia no existe: bootstrap corre por
# `curl | sudo bash`, antes de clonar el repo.
setup_github_auth() {
  local token="${ADITUM_GH_TOKEN:-}"
  if [ -z "$token" ] && [ -s "$GH_TOKEN_FILE" ]; then
    token="$(tr -d ' \t\n\r' < "$GH_TOKEN_FILE")"
  fi
  [ -n "$token" ] || return 0
  install -d -m 700 "$(dirname "$GH_TOKEN_FILE")"
  ( umask 077; printf '%s\n' "$token" > "$GH_TOKEN_FILE" )
  ( umask 077; printf 'https://x-access-token:%s@github.com\n' "$token" > "$GH_CRED_FILE" )
  chmod 600 "$GH_TOKEN_FILE" "$GH_CRED_FILE"
  # A nivel --system porque quien clona y actualiza es root (timer incluido)
  git config --system --replace-all "credential.https://github.com.helper" \
    "store --file=$GH_CRED_FILE"
  git config --system --replace-all "credential.https://github.com.username" \
    x-access-token
}

ensure_repo_access() {
  setup_github_auth
  git ls-remote --exit-code "$REPO_URL" HEAD >/dev/null 2>&1 && return 0
  # Repo privado y sin token util: pedirlo. Lee de /dev/tty y no de stdin,
  # que bajo `curl | sudo bash` es el propio script.
  local intento token
  for intento in 1 2 3; do
    # Abrir /dev/tty de verdad: existe como nodo aunque no haya terminal
    # de control (systemd, ssh no interactivo) y ahi no se puede preguntar.
    { : < /dev/tty; } 2>/dev/null || break
    {
      echo
      echo "No se pudo leer $REPO_URL."
      echo "Si el repo es privado hace falta un token de GitHub con permiso"
      echo "de lectura de contenido sobre el (intento $intento de 3)."
      printf "Token (no se muestra al escribir, Enter para cancelar): "
    } > /dev/tty
    IFS= read -rs token < /dev/tty || break
    echo > /dev/tty
    [ -n "$token" ] || break
    ADITUM_GH_TOKEN="$token" setup_github_auth
    if git ls-remote --exit-code "$REPO_URL" HEAD >/dev/null 2>&1; then
      log "Token de GitHub validado y guardado en $GH_TOKEN_FILE"
      return 0
    fi
    echo "Ese token no sirvio." > /dev/tty
  done
  echo
  echo "ERROR: no hay acceso de lectura a $REPO_URL."
  echo "  - Repo publico: revisar conectividad/DNS del equipo."
  echo "  - Repo privado: correr de nuevo con ADITUM_GH_TOKEN=<token>, o en un"
  echo "    equipo ya instalado: sudo bash scripts/set-github-token.sh"
  exit 1
}

# ----------------------------------------------------------------------------
preflight() {
  [ "$(id -u)" = 0 ] || { echo "Correr con sudo: curl ... | sudo bash"; exit 1; }

  case "$(uname -m)" in
    armv6l)
      echo "Hardware no soportado (Pi Zero/1, armv6): se requiere Pi 3 o superior."
      exit 1 ;;
  esac

  exec > >(tee -a "$LOG_FILE") 2>&1
  log "Bootstrap aditum-gate $(date '+%F %T') — repo: $REPO_DIR branch: $BRANCH"

  # Lock compartido con self-update (espera hasta 120s a que termine un ciclo)
  mkdir -p "$(dirname "$LOCK_FILE")"
  exec 9>"$LOCK_FILE"
  flock -w 120 9 || { echo "Otro update en curso; reintentar luego"; exit 1; }

  git config --system --add safe.directory "$REPO_DIR" 2>/dev/null || true
}

# ----------------------------------------------------------------------------
backup_and_harvest() {
  local has_old=0
  [ -d "$REPO_DIR" ] && has_old=1
  crontab -u "$PI_USER" -l 2>/dev/null | grep -qE "$LEGACY_CRON_RE" && has_old=1
  [ -f /etc/systemd/system/pm2-$PI_USER.service ] && has_old=1
  [ "$has_old" = 1 ] || { log "Pi virgen: no hay nada que respaldar"; return 0; }

  log "Instalacion previa detectada: respaldando en $BACKUP_DIR"
  mkdir -p "$BACKUP_DIR/old-app"

  crontab -u "$PI_USER" -l > "$BACKUP_DIR/crontab-$PI_USER.txt" 2>/dev/null || true
  crontab -l > "$BACKUP_DIR/crontab-root.txt" 2>/dev/null || true
  cp -a /etc/sudoers.d/nginx-restart "$BACKUP_DIR/" 2>/dev/null || true
  cp -a /etc/nginx/sites-available "$BACKUP_DIR/nginx-sites-available" 2>/dev/null || true

  # PM2 viejo del usuario pi (nvm no se carga con su -, ir al binario directo)
  local pm2_bin
  pm2_bin="$(ls /home/$PI_USER/.nvm/versions/node/*/bin/pm2 2>/dev/null | sort -V | tail -1 || true)"
  [ -n "$pm2_bin" ] && su "$PI_USER" -c "'$pm2_bin' jlist" > "$BACKUP_DIR/pm2-jlist.json" 2>/dev/null || true

  if [ -d "$REPO_DIR/.git" ]; then
    git -C "$REPO_DIR" branch --show-current > "$BACKUP_DIR/git-branch.txt" 2>/dev/null || true
    git -C "$REPO_DIR" status > "$BACKUP_DIR/git-status.txt" 2>/dev/null || true
    git -C "$REPO_DIR" diff > "$BACKUP_DIR/working-tree.diff" 2>/dev/null || true
  fi

  # Cosecha: scripts viejos con config hardcodeada -> hints para el wizard
  for f in scannerQr.py scannerQrExit.py scanner.py scannerExit.py serverGPIO.py index.js; do
    cp -a "$REPO_DIR/$f" "$BACKUP_DIR/old-app/" 2>/dev/null || true
  done
  # Identidad/config nuevas si ya existian (ademas sobreviven al reset)
  for f in device-id.txt device-token.txt config-runtime.json hikvision-cards.json; do
    cp -a "$REPO_DIR/$f" "$BACKUP_DIR/" 2>/dev/null || true
  done
  chown -R "$PI_USER:$PI_USER" "$BACKUP_DIR" 2>/dev/null || true
}

# ----------------------------------------------------------------------------
teardown_legacy() {
  log "Limpiando instalacion vieja (respaldo en $BACKUP_DIR)"

  # PM2 del usuario pi + su arranque systemd
  local pm2_bin
  pm2_bin="$(ls /home/$PI_USER/.nvm/versions/node/*/bin/pm2 2>/dev/null | sort -V | tail -1 || true)"
  if [ -n "$pm2_bin" ]; then
    su "$PI_USER" -c "'$pm2_bin' delete all; '$pm2_bin' save --force; '$pm2_bin' kill" 2>/dev/null || true
  fi
  systemctl disable --now "pm2-$PI_USER" 2>/dev/null || true
  rm -f "/etc/systemd/system/pm2-$PI_USER.service"
  systemctl daemon-reload

  # Procesos huerfanos de la instalacion vieja
  pkill -u "$PI_USER" -f 'PM2|index\.js|ng serve' 2>/dev/null || true
  pkill -f 'scannerQr(Exit)?\.py|scanner(Exit)?\.py|serverGPIO\.py|led\.py' 2>/dev/null || true

  # Crontabs: quitar SOLO las lineas de reinicios/aditum (quirurgico)
  for u in "$PI_USER" root; do
    if crontab -u "$u" -l >/dev/null 2>&1; then
      local filtered
      filtered="$(crontab -u "$u" -l | grep -vE "$LEGACY_CRON_RE" || true)"
      if [ -n "$(echo "$filtered" | tr -d '[:space:]')" ]; then
        echo "$filtered" | crontab -u "$u" -
      else
        crontab -u "$u" -r 2>/dev/null || true
      fi
    fi
  done

  rm -f /etc/sudoers.d/nginx-restart

  # Desactivar sites nginx viejos (se regenera el nuestro en configure_nginx)
  rm -f /etc/nginx/sites-enabled/default /etc/nginx/sites-enabled/express-aditum-gate
  # NUNCA tocar remoteiot / VNC / configuracion de red.
}

# ----------------------------------------------------------------------------
sync_repo() {
  ensure_repo_access
  if [ -d "$REPO_DIR/.git" ] && git -C "$REPO_DIR" remote get-url origin 2>/dev/null | grep -q 'aditum-gate'; then
    log "Actualizando repo existente a origin/$BRANCH"
    git -C "$REPO_DIR" fetch origin "$BRANCH"
    git -C "$REPO_DIR" checkout -qf "$BRANCH" 2>/dev/null || \
      git -C "$REPO_DIR" checkout -qb "$BRANCH" "origin/$BRANCH"
    git -C "$REPO_DIR" reset --hard "origin/$BRANCH"
    # sin -x: conserva device-id/token, config-runtime, .venv, hikvision-cards
    git -C "$REPO_DIR" clean -fd
  else
    if [ -d "$REPO_DIR" ]; then
      warn "El directorio existe pero no es el repo esperado: se mueve al backup"
      mkdir -p "$BACKUP_DIR"
      mv "$REPO_DIR" "$BACKUP_DIR/repo-viejo"
    fi
    log "Clonando $REPO_URL"
    git clone -b "$BRANCH" "$REPO_URL" "$REPO_DIR"
  fi
}

# ----------------------------------------------------------------------------
install_base_packages() {
  log "Paquetes base (apt)"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq git curl ca-certificates python3 python3-pip \
    python3-venv python3-dev build-essential
}

install_node_pm2() {
  if ! command -v node >/dev/null || [ "$(node -v | sed 's/v\([0-9]*\).*/\1/')" -lt 18 ]; then
    log "Instalando Node 20 system-wide (NodeSource)"
    curl -fsSL https://deb.nodesource.com/setup_20.x | bash -
    apt-get install -y -qq nodejs
  else
    log "Node $(node -v) ya disponible para root"
  fi
  command -v pm2 >/dev/null || { log "Instalando PM2"; npm install -g pm2 --silent; }
  pm2 install pm2-logrotate --silent >/dev/null 2>&1 || true
  pm2 set pm2-logrotate:max_size 10M >/dev/null 2>&1 || true
  pm2 set pm2-logrotate:retain 7 >/dev/null 2>&1 || true
}

setup_venv() {
  cd "$REPO_DIR"
  [ -x .venv/bin/python3 ] || { log "Creando venv Python"; python3 -m venv --system-site-packages .venv; }
  local stamp
  stamp="$(sha256sum device/requirements.txt | cut -d' ' -f1)"
  if [ "$stamp" != "$(cat .venv/.requirements.sha256 2>/dev/null || true)" ]; then
    log "Instalando dependencias Python"
    .venv/bin/pip install -q -r device/requirements.txt
    echo "$stamp" > .venv/.requirements.sha256
  fi
}

setup_web_deps() {
  cd "$REPO_DIR"
  local stamp
  stamp="$(sha256sum web/package-lock.json | cut -d' ' -f1)"
  if [ "$stamp" != "$(cat web/node_modules/.aditum-stamp 2>/dev/null || true)" ]; then
    log "Instalando dependencias Node del servidor de pantalla"
    npm install --prefix web --omit=dev --silent
    echo "$stamp" > web/node_modules/.aditum-stamp
  fi
}

# ----------------------------------------------------------------------------
run_configurator() {
  cd "$REPO_DIR"

  # Una config existente se conserva sin preguntar (re-correr bootstrap no
  # debe trabarse ni pisar la config que vino de Aditum)
  if [ -f config-runtime.json ] && [ "${ADITUM_RECONFIGURE:-0}" != 1 ]; then
    local current_id
    current_id="$(.venv/bin/python3 -c 'import json;print(json.load(open("config-runtime.json")).get("deviceId",""))' 2>/dev/null || true)"
    log "Config existente de '$current_id' conservada (ADITUM_RECONFIGURE=1 para regenerar)"
    return 0
  fi

  if [ -n "${ADITUM_CONFIG_URL:-}" ]; then
    log "Descargando config de $ADITUM_CONFIG_URL"
    curl -fsSL "$ADITUM_CONFIG_URL" -o /tmp/aditum-config.json
    .venv/bin/python3 scripts/configure.py --from-file /tmp/aditum-config.json
  elif [ -n "${ADITUM_CONFIG_FILE:-}" ]; then
    .venv/bin/python3 scripts/configure.py --from-file "$ADITUM_CONFIG_FILE"
  elif [ "${ADITUM_FULL_WIZARD:-0}" != 1 ] && [ -n "${ADITUM_DEVICE_ID:-}" ] && [ -n "${ADITUM_PLACE_NAME:-}" ]; then
    log "Config rapida de '$ADITUM_DEVICE_ID' (el resto llega desde Aditum o /admin)"
    .venv/bin/python3 scripts/configure.py
  elif [ "${ADITUM_NONINTERACTIVE:-0}" = 1 ]; then
    .venv/bin/python3 scripts/configure.py --non-interactive
  else
    local hints=""
    [ -d "$BACKUP_DIR/old-app" ] && hints="--hints $BACKUP_DIR/old-app"
    # shellcheck disable=SC2086
    .venv/bin/python3 scripts/configure.py $hints
  fi
}

install_variant_extras() {
  cd "$REPO_DIR"
  local scanner_type neopixel
  scanner_type="$(.venv/bin/python3 -c 'import json;print(json.load(open("config-runtime.json")).get("scannerType","none"))' 2>/dev/null || echo none)"
  neopixel="$(.venv/bin/python3 -c 'import json;c=json.load(open("config-runtime.json"));print(1 if c.get("gpio",{}).get("neopixel",{}).get("enabled") else 0)' 2>/dev/null || echo 0)"

  if [ "$scanner_type" = opencv ]; then
    log "Extras OpenCV (apt python3-opencv + pip pinneado)"
    apt-get install -y -qq python3-opencv libzbar0 uhubctl
    .venv/bin/pip install -q -r device/requirements-opencv.txt
  fi
  if [ "$neopixel" = 1 ]; then
    log "Extras NeoPixel (pip pinneado)"
    .venv/bin/pip install -q -r device/requirements-neopixel.txt
  fi
}

# Preguntas de la instalacion, TODAS al principio para que el resto corra
# desatendido: nombre del dispositivo y del condominio (solo si hay que crear
# config) y la API key de Cloudflare (ask_tunnel). Lo demas sale de
# config-default.json y llega despues desde Aditum o /admin (configure.py,
# modo rapido). ADITUM_FULL_WIZARD=1 vuelve al wizard completo.
needs_new_config() {
  [ -f "$REPO_DIR/config-runtime.json" ] && [ "${ADITUM_RECONFIGURE:-0}" != 1 ] && return 1
  [ -n "${ADITUM_CONFIG_URL:-}${ADITUM_CONFIG_FILE:-}" ] && return 1
  [ "${ADITUM_FULL_WIZARD:-0}" = 1 ] && return 1
  return 0
}

tty_ask() {  # tty_ask "Pregunta" "default" -> respuesta en stdout
  local answer suffix=""
  [ -n "$2" ] && suffix=" [$2]"
  printf '%s%s: ' "$1" "$suffix" > /dev/tty
  IFS= read -r answer < /dev/tty || answer=""
  printf '%s' "${answer:-$2}"
}

ask_setup() {
  needs_new_config || return 0
  [ "${ADITUM_NONINTERACTIVE:-0}" = 1 ] && return 0
  { : < /dev/tty; } 2>/dev/null || return 0
  local id="${ADITUM_DEVICE_ID:-}" place="${ADITUM_PLACE_NAME:-}" prev=""
  [ -f "$REPO_DIR/device-id.txt" ] && prev="$(tr -d '[:space:]' < "$REPO_DIR/device-id.txt")"
  echo > /dev/tty
  echo "=== Aditum Gate: datos del equipo ===" > /dev/tty
  until printf '%s' "$id" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9-]{1,40}$'; do
    [ -n "$id" ] && echo "  Solo letras, numeros y guiones (ej. GATE-CR-0034)" > /dev/tty
    id="$(tty_ask "Nombre del dispositivo (deviceId)" "$prev")"
  done
  while [ -z "$place" ]; do
    place="$(tty_ask "Nombre del condominio" "")"
  done
  export ADITUM_DEVICE_ID="$id" ADITUM_PLACE_NAME="$place"
}

# Tunel Cloudflare (acceso remoto / Entry Point de Aditum). La 3a pregunta
# acepta dos cosas:
#   - La API key de Cloudflare: el tunel se crea DESDE ESTE PI con
#     scripts/gate_tunnel.py (despues de bajar el repo) y la key se descarta:
#     vive solo en una variable NO exportada de este proceso y en el entorno
#     de gate_tunnel.py; nunca va a disco, al log ni a la linea de comandos
#     (`ps`). Es la llave de toda la flota: no la guardes en ningun Pi.
#   - El token de un tunel ya creado (gate_tunnel.py create en la Mac del
#     operador, o ADITUM_TUNNEL_TOKEN): se instala de una.
# Sin respuesta y con el tunel ya activo no se toca (re-correr bootstrap en un
# equipo enrolado no debe preguntar ni cortar el acceso). El token del tunel
# tampoco se loguea (queda en la unit systemd que escribe cloudflared).
TUNNEL_TOKEN=""
CF_API_KEY=""
ENTRY_POINT=""

ask_tunnel_secret() {
  [ "${ADITUM_NONINTERACTIVE:-0}" = 1 ] && return 0
  { : < /dev/tty; } 2>/dev/null || return 0
  local secret
  {
    echo
    echo "Tunel Cloudflare (acceso remoto / Entry Point de Aditum)."
    echo "Pegar la API key de Cloudflare: se usa solo para crear el tunel de"
    echo "este equipo y se descarta (no se guarda en el Pi). Tambien acepta el"
    echo "token de un tunel ya creado con scripts/gate_tunnel.py."
    printf "API key (no se muestra al escribir, Enter para omitir): "
  } > /dev/tty
  IFS= read -rs secret < /dev/tty || secret=""
  echo > /dev/tty
  printf '%s' "$secret"
}

ask_tunnel() {
  local secret="${ADITUM_TUNNEL_TOKEN:-}"
  if [ -z "$secret" ]; then
    if systemctl is-active --quiet cloudflared 2>/dev/null; then
      log "Tunel Cloudflare ya activo (ADITUM_TUNNEL_TOKEN=<token> para reemplazarlo)"
      return 0
    fi
    secret="$(ask_tunnel_secret)"
    if [ -z "$secret" ]; then
      warn "Sin tunel Cloudflare: el equipo no sera alcanzable desde Aditum hasta enrolarlo"
      return 0
    fi
  fi
  # Si pegaron la linea entera de gate_tunnel.py, el token es la ultima palabra
  secret="${secret##* }"
  case "$secret" in
    eyJ*)  # token de tunel (JSON en base64): instalarlo ya, antes que nada
      TUNNEL_TOKEN="$secret"
      install_cloudflared
      ;;
    *)
      if printf '%s' "$secret" | grep -Eq '^[A-Za-z0-9_-]{30,}$'; then
        CF_API_KEY="$secret"
        log "API key recibida: el tunel se crea al bajar el repo (no se guarda)"
      else
        warn "Eso no parece una API key ni un token de Cloudflare: se omite el tunel"
      fi
      ;;
  esac
}

# Crea el tunel con la API key (va despues de sync_repo: usa
# scripts/gate_tunnel.py). Puerto 80: esta instalacion deja nginx en :80.
enroll_tunnel() {
  [ -n "$CF_API_KEY" ] || return 0
  local id out
  id="${ADITUM_DEVICE_ID:-}"
  [ -n "$id" ] || id="$(tr -d '[:space:]' < "$REPO_DIR/device-id.txt" 2>/dev/null || true)"
  if [ -z "$id" ]; then
    CF_API_KEY=""
    warn "Sin deviceId: no se puede crear el tunel (gate_tunnel.py create desde la Mac)"
    return 0
  fi
  log "Creando el tunel Cloudflare de $id"
  # stdin cerrado: gate_tunnel.py nunca pide ni guarda la key en el Pi
  if out="$(CLOUDFLARE_API_TOKEN="$CF_API_KEY" python3 "$REPO_DIR/scripts/gate_tunnel.py" \
              create "$id" --port 80 --json </dev/null)"; then
    TUNNEL_TOKEN="$(printf '%s' "$out" | python3 -c 'import json,sys;print(json.load(sys.stdin)["token"])')"
    ENTRY_POINT="$(printf '%s' "$out" | python3 -c 'import json,sys;print(json.load(sys.stdin)["entryPoint"])')"
  else
    warn "No se pudo crear el tunel (API key vencida o sin permisos?): sin acceso remoto por ahora"
  fi
  CF_API_KEY=""
  out=""
  [ -n "$TUNNEL_TOKEN" ] && install_cloudflared
  return 0
}

install_cloudflared() {
  local token="$TUNNEL_TOKEN"
  TUNNEL_TOKEN=""
  if ! printf '%s' "$token" | grep -Eq '^[A-Za-z0-9_=+/.-]{40,}$'; then
    warn "Eso no parece un token de tunel Cloudflare: se omite el tunel"
    return 0
  fi
  local arch deb=/tmp/cloudflared.deb i
  arch="$(dpkg --print-architecture)"
  log "Instalando tunel Cloudflare (cloudflared $arch)"
  # Un fallo del tunel no aborta la instalacion (set -e): se avisa y sigue
  if ! command -v cloudflared >/dev/null; then
    if ! { curl -fsSL -o "$deb" \
             "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$arch.deb" \
           && dpkg -i "$deb"; }; then
      rm -f "$deb"
      warn "No se pudo instalar cloudflared ($arch): sin tunel por ahora"
      return 0
    fi
    rm -f "$deb"
  fi
  cloudflared service uninstall >/dev/null 2>&1 || true
  cloudflared service install "$token" >/dev/null 2>&1 || true
  for i in 1 2 3 4 5 6 7 8 9 10; do
    systemctl is-active --quiet cloudflared && { log "Tunel Cloudflare activo"; return 0; }
    sleep 2
  done
  warn "cloudflared no quedo activo (token invalido?): journalctl -u cloudflared"
}

configure_nginx() {
  cd "$REPO_DIR"
  command -v nginx >/dev/null || { log "Instalando nginx"; apt-get install -y -qq nginx; }

  local has_screen port
  has_screen="$(.venv/bin/python3 -c 'import json;c=json.load(open("config-runtime.json"));print(1 if c.get("screen",{}).get("hasScreen") else 0)' 2>/dev/null || echo 0)"
  port=8080; [ "$has_screen" = 1 ] && port=3000
  log "nginx :80 -> localhost:$port"

  # Pagina de espera con auto-reintento (la sirve nginx cuando el upstream
  # esta caido, en vez del 502 pelado). Fuera del repo: /home/pi puede ser
  # 700 en Bookworm y www-data no podria leerla. install -d con modo
  # explicito: mkdir -p heredaria el umask de la shell del operador y un
  # umask 077 dejaria el dir ilegible para www-data (403 en vez de 503).
  install -d -m 755 /var/www/aditum-gate
  install -m 644 scripts/nginx/aditum-unavailable.html /var/www/aditum-gate/

  sed "s/__UPSTREAM_PORT__/$port/" scripts/nginx/express-aditum-gate.conf.template \
    > /etc/nginx/sites-available/express-aditum-gate
  ln -sf /etc/nginx/sites-available/express-aditum-gate /etc/nginx/sites-enabled/express-aditum-gate
  rm -f /etc/nginx/sites-enabled/default
  nginx -t && systemctl enable --now nginx && systemctl reload nginx
}

start_pm2() {
  cd "$REPO_DIR"
  log "Arrancando procesos con PM2 (root)"
  pm2 startOrRestart ecosystem.config.js --update-env
  pm2 save
  pm2 startup systemd -u root --hp /root >/dev/null 2>&1 || true
  systemctl enable pm2-root 2>/dev/null || true
}

install_update_timer() {
  cd "$REPO_DIR"
  log "Habilitando auto-update (systemd timer cada 15 min)"
  if [ "$REPO_DIR" != /home/pi/aditum-gate ]; then
    sed "s|/home/pi/aditum-gate|$REPO_DIR|g" scripts/systemd/aditum-update.service \
      > /etc/systemd/system/aditum-update.service
  else
    cp scripts/systemd/aditum-update.service /etc/systemd/system/
  fi
  cp scripts/systemd/aditum-update.timer /etc/systemd/system/
  [ "$BRANCH" != main ] && echo "ADITUM_BRANCH=$BRANCH" > /etc/default/aditum-gate
  systemctl daemon-reload
  systemctl enable --now aditum-update.timer

  cat > /etc/logrotate.d/aditum-update <<'EOF'
/var/log/aditum-update.log /var/log/aditum-bootstrap.log {
  size 5M
  rotate 4
  compress
  missingok
  notifempty
}
EOF
}

# Escritorio remoto = Raspberry Pi Connect (no va por el tunel). Lo instala
# si falta y lo activa; self-update lo mantiene actualizado. Iniciar sesion
# (rpi-connect signin) es lo unico manual: queda en los pendientes.
RPI_CONNECT_STATE=""
setup_rpi_connect() {
  log "Raspberry Pi Connect (escritorio remoto)"
  RPI_CONNECT_STATE="$(bash "$REPO_DIR/scripts/rpi-connect.sh" "$PI_USER" | tee /dev/stderr | tail -n 1)"
}

# ----------------------------------------------------------------------------
verify_and_summarize() {
  cd "$REPO_DIR"
  sleep 8
  local health=FALLO has_screen device_id
  curl -fsS -m 5 http://localhost:8080/ >/dev/null 2>&1 && health=OK
  device_id="$(cat device-id.txt 2>/dev/null || echo 'sin provisionar')"
  has_screen="$(.venv/bin/python3 -c 'import json;c=json.load(open("config-runtime.json"));print(1 if c.get("screen",{}).get("hasScreen") else 0)' 2>/dev/null || echo 0)"

  echo
  echo "============================================================"
  echo " Instalacion terminada"
  echo "   Dispositivo : $device_id"
  [ -n "$ENTRY_POINT" ] && echo "   Entry Point : $ENTRY_POINT"
  echo "   Health :8080: $health"
  [ "$has_screen" = 1 ] && echo "   Pantalla    : http://localhost:3000 (verificar por Raspberry Pi Connect)"
  [ -d "$BACKUP_DIR" ] && echo "   Respaldo    : $BACKUP_DIR"
  echo
  echo " Pendientes:"
  echo "   - Provisionar token si falta: PUT /token o device-token.txt (ver docs/API.md)"
  if [ -n "$ENTRY_POINT" ]; then
    echo "   - Registrar en Aditum el Entry Point: $ENTRY_POINT"
  elif systemctl is-active --quiet cloudflared 2>/dev/null; then
    echo "   - Registrar el Entry Point en Aditum: la URL que imprimio gate_tunnel.py create (o 'gate_tunnel.py list')"
  else
    echo "   - Tunel Cloudflare: re-correr bootstrap con la API key, o gate_tunnel.py create <deviceId> en la Mac"
  fi
  case "$RPI_CONNECT_STATE" in
    *FALTA*) echo "   - Raspberry Pi Connect: como $PI_USER, correr 'rpi-connect signin' y abrir el enlace" ;;
    *"no esta disponible"*) echo "   - Sin Raspberry Pi Connect: el sistema es anterior a Bookworm" ;;
  esac
  echo "   - Editor local de config: http://localhost:8080/admin"
  echo "============================================================"
  pm2 status || true
  if [ "$health" != OK ]; then
    warn "El health check fallo: revisar 'sudo pm2 logs aditum-device'"
  fi
}

# ----------------------------------------------------------------------------
main() {
  preflight
  ask_setup
  ask_tunnel
  backup_and_harvest
  teardown_legacy
  install_base_packages
  sync_repo
  enroll_tunnel
  install_node_pm2
  setup_venv
  setup_web_deps
  run_configurator
  install_variant_extras
  configure_nginx
  start_pm2
  install_update_timer
  setup_rpi_connect
  verify_and_summarize
}

# Todo el script esta en funciones: bash lo parsea completo antes de ejecutar
# (necesario al correr via curl | bash). La interactividad va por /dev/tty.
if [ -t 0 ]; then
  main "$@"
elif [ -r /dev/tty ]; then
  main "$@" </dev/tty
else
  ADITUM_NONINTERACTIVE=1 main "$@"
fi
