#!/usr/bin/env bash
# Proceso PM2 "anpr-tuner": lanza el supervisor del afinador de imagen ANPR
# (repo hermano anpr-tuner, al lado de este). El supervisor lee anpr.enabled
# de la config de este equipo y solo mantiene corriendo el afinador mientras
# ANPR este activo; con ANPR apagado queda en espera sin hacer nada.
#
# El afinador es un repo aparte: lo clona y lo actualiza self-update.sh
# (seccion "Afinador ANPR"). Mientras no este instalado, este proceso espera.
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
TUNER_DIR="${ANPR_TUNER_DIR:-$(dirname "$REPO_DIR")/anpr-tuner}"
SUPERVISOR="$TUNER_DIR/deploy/anpr-supervisor.sh"

trap 'exit 0' TERM INT
told=0
while [ ! -f "$SUPERVISOR" ]; do
  if [ "$told" = 0 ]; then
    echo "$(date '+%F %T') anpr-tuner no instalado en $TUNER_DIR: en espera"
    told=1
  fi
  sleep 60 &
  wait $!
done

export ADITUM_GATE_DIR="$REPO_DIR"
exec bash "$SUPERVISOR"
