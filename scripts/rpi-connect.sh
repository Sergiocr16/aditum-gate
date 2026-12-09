#!/usr/bin/env bash
# Raspberry Pi Connect: el escritorio remoto de la flota (compartir pantalla
# y shell desde connect.raspberrypi.com). Lo deja instalado, activado para el
# usuario del escritorio y en su ultima version. Idempotente; corre como root.
#
#   sudo bash scripts/rpi-connect.sh [usuario]     # default: dueno del repo
#
# Lo llaman bootstrap.sh (siempre) y self-update.sh (una vez al dia, que es
# lo que lo mantiene actualizado). Best-effort: nunca debe tumbar a quien lo
# llama, por eso siempre sale 0 y solo avisa.
#
# Lo unico manual es iniciar sesion una vez por equipo (como ese usuario):
#   rpi-connect signin    -> abre el enlace que imprime y asignar el equipo
#
# Con escritorio se instala `rpi-connect` (pantalla + shell); sin escritorio
# `rpi-connect-lite` (solo shell). Compartir pantalla exige Wayland (labwc o
# wayfire): en un escritorio X11 solo queda la shell.
set -uo pipefail

APT_OPTS=(-y -qq -o DPkg::Lock::Timeout=120)
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TARGET_USER="${1:-$(stat -c %U "$REPO_DIR" 2>/dev/null || echo pi)}"

say() { echo "[rpi-connect] $*"; }

installed() { dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q "ok installed"; }

has_desktop() {
  command -v labwc >/dev/null || command -v wayfire >/dev/null \
    || command -v lxsession >/dev/null || command -v startlxde-pi >/dev/null
}

main() {
  if [ "$(id -u)" != 0 ]; then say "correr como root"; return 0; fi
  if ! id "$TARGET_USER" >/dev/null 2>&1; then
    say "usuario $TARGET_USER no existe: no se instala"; return 0
  fi
  export DEBIAN_FRONTEND=noninteractive

  local pkg=rpi-connect
  has_desktop || pkg=rpi-connect-lite
  # Si ya tiene alguno de los dos, se respeta (la lite en un equipo con
  # escritorio la eligio alguien a proposito)
  if installed rpi-connect; then pkg=rpi-connect
  elif installed rpi-connect-lite; then pkg=rpi-connect-lite
  fi

  if ! apt-cache show "$pkg" >/dev/null 2>&1; then
    # Pi Connect existe desde Bookworm (archive.raspberrypi.com); en un OS
    # mas viejo no hay paquete: queda el acceso de siempre
    say "$pkg no esta disponible en este sistema (requiere Raspberry Pi OS Bookworm o mas nuevo)"
    return 0
  fi

  if installed "$pkg"; then
    local before after
    before="$(dpkg-query -W -f='${Version}' "$pkg")"
    apt-get install --only-upgrade "${APT_OPTS[@]}" "$pkg" >/dev/null \
      || { say "no se pudo actualizar $pkg (apt ocupado o sin red)"; }
    after="$(dpkg-query -W -f='${Version}' "$pkg")"
    [ "$before" != "$after" ] && say "$pkg actualizado: $before -> $after"
  else
    say "instalando $pkg"
    apt-get install "${APT_OPTS[@]}" "$pkg" >/dev/null \
      || { say "no se pudo instalar $pkg (apt ocupado o sin red)"; return 0; }
  fi

  # Activarlo para el usuario: el paquete no lo activa solo. Linger hace que
  # su systemd de usuario corra sin sesion abierta (equipos sin pantalla o
  # antes del autologin), y `rpi-connect on` deja los servicios habilitados.
  local uid
  uid="$(id -u "$TARGET_USER")"
  loginctl enable-linger "$TARGET_USER" 2>/dev/null || true
  for _ in $(seq 1 10); do
    [ -S "/run/user/$uid/bus" ] && break
    sleep 1
  done
  if ! runuser -u "$TARGET_USER" -- env XDG_RUNTIME_DIR="/run/user/$uid" \
      DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" \
      rpi-connect on >/dev/null 2>&1; then
    say "no se pudo activar (como $TARGET_USER: rpi-connect on)"
    return 0
  fi

  local status
  status="$(runuser -u "$TARGET_USER" -- env XDG_RUNTIME_DIR="/run/user/$uid" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" \
    rpi-connect status 2>/dev/null || true)"
  if echo "$status" | grep -q "Signed in: yes"; then
    say "activo y con sesion iniciada"
  else
    say "activo, FALTA iniciar sesion: como $TARGET_USER, rpi-connect signin"
  fi
}

main
exit 0
