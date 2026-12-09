# CLAUDE.md — aditum-gate

Control de acceso para condominios sobre Raspberry Pi. Este archivo documenta
las reglas y la arquitectura del proyecto para sesiones de Claude Code.

## Regla de oro: un solo branch, variantes por configuración

**Nunca crear branches por variante de producto ni duplicar archivos por
tipo de instalación.** Históricamente cada variante vivía en un branch
(`hikvision-qr`, `pistolaqr`, `qr-readers`, `qr-small`, `pedestal-app`) con
código duplicado y divergente; eso se consolidó en 2026-06. El branch de
despliegue es **`production`** (la flota lo trackea). Qué hace
cada dispositivo lo decide su **config JSON** (ver `config.schema.json`):

- `scannerType`: `"hid"` (pistolas QR evdev) | `"opencv"` (cámaras USB) |
  `"hikvision"` (terminales DS-K1T323, sin scanner local) | `"none"` (solo
  apertura de portones).
- `scanners[]`: 0–2 lectores, cada uno con `role` (entry/exit), `doorId`, y
  `deviceName` (HID) o `cameraIndex` (OpenCV).
- `screen.hasScreen`, `gpio.*` (pines, watchdog, neopixel) y `api.baseUrl`
  (app vs caseta.aditumcr.com). Los QR `ADTG...` y `ADITUMGATE=...` se
  aceptan **siempre** y solo esos dos (`backend.QR_FORMATS`); el prefijo
  decide el endpoint. `api.verifierStyle` es obsoleto: se acepta y se ignora.

Si una funcionalidad nueva aplica solo a algunas instalaciones, se agrega un
flag al schema + `settings.py`, no un branch ni un archivo paralelo.

## Arquitectura

Dos procesos propios supervisados por PM2 (`ecosystem.config.js`); no hay otro
supervisor ni cron de reinicio. Un tercer proceso PM2, **`anpr-tuner`**
(`scripts/anpr-tuner.sh`), lanza el afinador de imagen de las cámaras ANPR,
que vive en **su propio repo** (`anpr-tuner`, al lado de este, nunca dentro:
`git clean -fd` lo borraría). Solo trabaja con `anpr.enabled`; sin ANPR o sin
el repo instalado queda en espera. `self-update.sh` (sección 4b) lo clona la
primera vez y delega la actualización en `anpr-tuner/deploy/self-update.sh`.
La vista de Salud lo muestra con el puerto de su panel (8090) y un enlace a
`/admin/afinador/` (`device/aditum_gate/anpr_tuner_proxy.py`): reenvía al
panel local y exige la sesión del `/admin` (el token del dispositivo no
alcanza), así el 8090 nunca se publica. No va en
`PM2_PROCESS_NAMES`: reiniciarlo devuelve las cámaras a su respaldo por un
momento. Los dos procesos propios:

1. **`aditum-device`** = `device/main.py` — un único proceso Python con
   threads: Flask :8080 (portones GPIO, Hikvision ISAPI, health, editor
   /admin), 0–2 threads
   de scanner, config-agent, watchdog, limpieza nocturna Hikvision. El
   reinicio (nueva config, `POST /restart`) es `os._exit(0)` en
   `config_agent.restart_process` y PM2 lo relanza — no inventar
   supervisores internos. Los otros dos reinicios viven en
   `maintenance.py`: `POST /restart-server` (los dos procesos PM2, para la
   pantalla colgada que `/restart` no arregla) y `POST /reboot` (el equipo).
   Ambos se lanzan con `start_new_session` porque el comando mata a quien lo
   lanzó; el reboot autónomo por pérdida de red sigue siendo del watchdog.
2. **`aditum-web`** = `web/server.js` — Express+WebSocket :3000: sirve el
   build de Angular (`web/pedestal-app/dist/pedestal-app/browser`), recibe
   los estados de los scanners y los broadcastea a la pantalla, expone
   `GET /api/config` (subset seguro de la config) y supervisa el kiosko
   chromium (abre/relanza/cierra según `screen.hasScreen`, corriendo como
   el usuario de la sesión gráfica).

### Sistema de configuración (lo más importante)

- La config de cada Pi se administra **desde Aditum por push**: el backend
  hace `PUT /config` al Entry Point del Pi. También hay un editor local en
  `http://localhost:8080/admin` (misma vía: GET/PUT /config, con login de
  sesión propio — ver abajo). El poller pull (`config_agent.ConfigAgent`)
  es solo respaldo: el editor lo fija en 40 s siempre activo;
  `config-default.json` lo trae apagado.
- El editor /admin **simplifica por tipo de equipo** (portones / portones +
  lectores / pedestal) y fija políticas no configurables: GPIO siempre modo
  BOARD con pulso de 1 s, polling fijo 40 s, pantalla implícita del tipo
  pedestal. El schema sigue aceptando otros valores (configs viejas), pero
  el formulario los normaliza al guardar. No re-exponer esas opciones.
- Ambas vías convergen en `config_agent.apply_config()` (lock, idempotencia
  por `configRevision`, validación contra `config.schema.json`, escritura
  atómica). `apply_config` **no reinicia**: el caller decide (el handler HTTP
  responde primero y agenda `restart_process` con un Timer). Restart-on-change,
  no hot-reload: evdev/VideoCapture/GPIO no se reconfiguran en caliente.
- Todo lo demás lee `config-runtime.json` del disco: Python via
  `settings.load_settings()` una vez al boot; `web/server.js` en cada request;
  Angular via `GET /api/config`.
- Sin red → cache; sin cache → `config-default.json` (modo seguro). Una cache
  buena nunca se pisa con la default.

### Seguridad del API (Flask :8080)

- **Todos los endpoints exigen credencial**, enforced por un `before_request`
  global en `auth.py` — fail-secure: un endpoint nuevo nace protegido. Dos
  vías válidas: el **token del dispositivo** (`Authorization: Bearer` o
  `X-Device-Token`, para el backend) o una **sesión admin** del editor
  (`admin_auth.py`: login persona, cookie firmada, superusuario local). Lo
  público es la allowlist `PUBLIC_PATHS` en `auth.py` (`/`, el HTML de
  `/admin` y su flujo de login); **agregar un path ahí es una decisión de
  seguridad** que debe justificarse en el review.
- Pi sin provisionar (sin `device-token.txt`): el API queda **abierto**
  (compatibilidad: el backend histórico no manda credencial; los portones
  no pueden dejar de funcionar durante la migración). `GET /status` lo
  reporta (`provisioned: false`) y se loguea ERROR continuo. Provisionar
  (`PUT /token` TOFU o `device-token.txt`) activa el enforcement estricto.
- La identidad (`device-id.txt`) solo la cambia una **sesión admin** via
  `PUT /config` con otro `deviceId`; un push con token y `deviceId` ajeno se
  rechaza 409 (protección contra entry points intercambiados). Las
  credenciales del editor (`admin-credentials.json`, `admin-session-secret`)
  están gitignoreadas y NUNCA van en HTML/JS.
- El contrato del API vive en `docs/API.md` — **todo endpoint nuevo o cambio
  de shape se documenta ahí** (es lo que implementa el equipo de aditum-jh).
- No agregar bypass por IP loopback: los túneles (Cloudflare, remoteiot)
  entregan las requests remotas como 127.0.0.1, un bypass local abriría el
  API al túnel entero. Por lo mismo el filtro de IP de `/anpr-event`
  rechaza loopback.
- **Acceso remoto = túnel Cloudflare por equipo** (reemplaza a remoteiot):
  `scripts/gate_tunnel.py` (Mac del operador, API key de Cloudflare fuera
  del repo) crea túnel (nombre = deviceId, marcado con metadata `fleet: aditum-gate`; solo visible en la
  cuenta) + URL **aleatoria** `<12 chars>.<dominio>` (no derivarla del
  deviceId: sería adivinable) + reglas (destino :80 o :8080, `/anpr-event`
  sin publicar) + URL de soporte SSH (:22) **siempre detrás de Cloudflare
  Access** (la app se crea antes que la regla del túnel; nunca publicar SSH
  sin ella) e imprime la línea que se pega en el Pi. El escritorio remoto es
  **Raspberry Pi Connect**, no el túnel: no volver a publicar VNC (el
  navegador de Cloudflare solo habla VNC con contraseña clásica y wayvnc no
  la ofrece).
  En el Pi solo vive el servicio `cloudflared` con el token de su túnel;
  bootstrap puede recibir la API key para crear el túnel desde el Pi, pero
  la usa solo en memoria (`enroll_tunnel`) y nunca la guarda.

## Reglas del proyecto

- **Cero configuración hardcodeada.** doorId, doorType, hosts de API, pines,
  nombres de lectores, índices de cámara, logos: todo sale de la config. Si
  un PR agrega un literal de estos en el código, está mal.
- **Cero credenciales en el repo.** `device-id.txt`, `device-token.txt`,
  `config-runtime.json` y `hikvision-cards.json` están gitignoreados. Las
  credenciales de terminales Hikvision NO van en la config: llegan en el
  payload de `POST /update-card` desde el backend.
- **La pantalla nunca bloquea el acceso**: `screen.py` usa timeout 1s, sin
  reintentos, y es no-op si `hasScreen=false`. Mantener esa propiedad.
- **Logging, no print.** Loggers `aditum.*` definidos en `log.py`; PM2 captura
  stdout. HTTP siempre via `httpclient.py` (reintentos + timeouts) — la única
  excepción es `screen.py`, que deliberadamente no reintenta.
- **La lógica de scanning vive una sola vez** en `scanners/base.py` (prefijo,
  debounce, verify). Los subtipos solo implementan `read_code()`. No volver a
  duplicar scanners por puerta: entry/exit son dos instancias.
- Código y comentarios en **español** (sin tildes en comentarios Python por
  consistencia con el código existente); identificadores en inglés.
- Esto corre en hardware modesto mantenido por un equipo pequeño: preferir
  soluciones simples, sin frameworks nuevos ni abstracciones especulativas.

## Verificación antes de dar algo por terminado

```bash
python3 -m compileall -q device scripts/validate_configs.py scripts/configure.py
python3 -m unittest discover -s device/tests -t device   # tests unitarios (sin red)
node --check web/server.js && node --check ecosystem.config.js
for f in scripts/*.sh; do bash -n "$f"; done     # igual que el CI
python3 scripts/validate_configs.py                  # configs vs schema (pip install jsonschema)
sudo bash scripts/doctor.sh                          # diagnostico integral del equipo (25+ checks)
```

Las dependencias Python van **pinneadas** en `device/requirements*.txt`
(núcleo + extras opencv/neopixel); cambiar un pin ahí redespliega esa
versión a toda la flota vía self-update (stamp sha256 del conjunto). El
skill `/instalar-aditum-gate` es el runbook de instalación/reparación de un equipo.

**El build de Angular está commiteado** (`web/pedestal-app/dist/`) porque las
Pis no compilan: todo cambio bajo `web/pedestal-app/src` exige regenerar el
build (`npm ci && npm run build` con Node 20) y commitear `dist/` en el MISMO
commit — el job `screen-build-check` del CI falla si no.

**`admin.html` pesa ~150 KB (logos base64): nunca leerlo entero ni editarlo a
mano** — usar scripts Node de reemplazo verificado (`count === 1` por ancla,
abortar si no es única) y probar la UI con jsdom simulando `fetch`. Al probar
`create_app()` en esta Pi, sandboxear SIEMPRE los paths de archivos
(`admin_auth.CREDENTIALS_FILE`, etc.): la app siembra/reescribe credenciales
reales si no puede leerlas.

En dev (sin Raspberry) el GPIO corre en modo simulado (`RPi.GPIO` ausente) y
se puede probar el Flask con `app.test_client()`. Los cambios al schema deben
actualizar también `config-default.json`, los `examples/` y, si aplica,
`settings.py` y el subset de `GET /api/config` en `web/server.js`.

## Instalación y despliegue

- **Instalación = `scripts/bootstrap.sh`** (one-liner curl | sudo bash),
  idempotente y retroactivo: respalda y desmonta instalaciones viejas, deja
  Node 20 system-wide, venv `.venv/` (PM2 apunta a `.venv/bin/python3` — no
  cambiar a python3 de sistema), PM2 root y el timer de auto-update. Pregunta
  **solo** deviceId, condominio y API key de Cloudflare (crea el túnel desde
  el Pi en memoria y la descarta: nunca a disco ni al log; también acepta el
  token de un túnel ya creado), todo al principio; la
  config rápida sale de `config-default.json` y el resto llega desde Aditum
  o `/admin` (no volver a agregar preguntas: atrasan cada instalación).
  Al final instala y activa Raspberry Pi Connect (`scripts/rpi-connect.sh`;
  iniciar sesión queda como pendiente manual). El
  wizard completo (`configure.py --full`, `ADITUM_FULL_WIZARD=1`) usa las
  plantillas de `examples/`.
- **Pull-based**: cada Pi corre `scripts/self-update.sh` via systemd timer
  cada 15 min, trackeando el branch **`production`** (pin por Pi con
  `ADITUM_BRANCH` en `/etc/default/aditum-gate`; flock compartido con
  bootstrap, stamps sha256 para reinstalar deps solo si cambian, health
  check final; nunca `git clean -x` — borraría identidad y venv). Una vez
  al día también corre `scripts/rpi-connect.sh` (instala/activa/actualiza
  Pi Connect; best-effort, nunca aborta la pasada). No hay
  push por SSH — las Pis están detrás de NAT; no reintroducir workflows de
  deploy por SSH (el branch `auto` lo intentó y no funciona).
- **Repo privado**: el token de lectura de GitHub vive en
  `/etc/aditum-gate/github-token` (root 600, **fuera** del árbol de git);
  `scripts/github-auth.sh` lo convierte en credential helper `--system` y
  bootstrap/self-update/doctor lo usan. Nunca commitear un token: GitHub
  revoca solos los que detecta y quedan en el historial para siempre. Poner
  o rotar el de un equipo: `sudo bash scripts/set-github-token.sh`, o
  `PUT /github-token` desde el backend (una sola via: no hay GET, `/status`
  solo dice si esta o no). Ambas validan el token contra GitHub antes de
  guardarlo: un token vencido que pise al bueno deja el equipo sin updates.
- **Cuidado**: cada Pi ejecuta el `self-update.sh` que tiene EN DISCO, así
  que cambiar el branch trackeado requiere un último push al branch viejo.
  Igual con el token: primero pushear el mecanismo con el repo TODAVÍA
  público, después poner el token equipo por equipo, y solo entonces
  cambiar la visibilidad del repo — al revés, la flota entera deja de
  actualizarse a la vez.
  La flota instalada antes de 2026-07 aún trackea `main`; migrarla = push a
  `main` del commit que cambia el default (pendiente, requiere confirmación
  explícita del usuario). Esta Pi de banco ya trackea `production`: **todo
  cambio local sin push se pierde en ≤15 min** (pausar con
  `sudo systemctl stop aditum-update.timer` mientras se desarrolla).
- GitHub Actions (`.github/workflows/ci.yml`) solo valida, no despliega:
  job `validate` (sintaxis + schema) y job `screen-build-check` (el build
  de Angular commiteado debe estar al día con `src/`).
- Cambiar el comportamiento de un dispositivo en producción = editar su
  config en el backend (sube `configRevision`), no tocar código.

## Contexto externo

- Backend: **aditum-jh** (Java/JHipster en Heroku, repo aparte). Endpoints
  que este código consume: `aditum-gate-verifier-{entry,exit}[-secure]` y el
  de config (`gate-devices/{id}/config`, spec en el README).
- La guía de hardware Hikvision (DS-K1T323: IP estática, HTTP Listening,
  tokens) está en el vault de Obsidian: nota "Integración Hikvision
  DS-K1T323" en `10 - Projects/aditum-jh/Notes/`.
- Los branches viejos (`hikvision-qr`, `pistolaqr`, etc.) son solo referencia
  histórica; no portar código desde ellos sin pasarlo por esta arquitectura.


## Excepción operativa: Raspberry Pi 3 Model A+ (`raspberry-pi-3`)

Esta rama es una excepción de compatibilidad para hardware legado, no una variante funcional del producto. No mezclarla en `production` sin comprobar primero que los cambios sean portables a Bookworm.

Equipo de referencia: `Raspberry Pi 3 Model A Plus Rev 1.0`, `armv7l`, 428 MB de RAM, Raspberry Pi OS Buster y kernel `5.10.17-v7+`.

### Protección obligatoria contra actualizaciones

El auto-update de producción debe permanecer detenido y deshabilitado en este equipo:

```bash
sudo systemctl disable --now aditum-update.timer
systemctl is-enabled aditum-update.timer   # disabled
systemctl is-active aditum-update.timer    # inactive
```

`scripts/bootstrap.sh` vuelve a habilitar el timer. Después de cualquier bootstrap, ejecutar inmediatamente el bloque anterior antes de dejar el equipo sin supervisión.

### Compatibilidad instalada

- APT Buster usa `http://legacy.raspbian.org/raspbian/`; el `sources.list` original quedó respaldado como `/etc/apt/sources.list.pre-legacy-20261209`.
- Python `3.11.18` se compiló desde fuente con `./configure --prefix=/usr/local --with-ensurepip=install`, `make -j2` y `sudo make altinstall`. El binario es `/usr/local/bin/python3.11`; `/usr/local/bin/python3` y `pip3` apuntan a 3.11. No reemplazar `/usr/bin/python3` (Python 3.7 del sistema).
- Node `v20.20.2` armv7l vive en `/usr/local`. `/usr/local/bin/node` es un wrapper que define `LD_LIBRARY_PATH=/usr/local/lib/node20` y ejecuta `/usr/local/bin/node20-real`.
- La `libstdc++.so.6.0.26` de GCC 9 está aislada en `/usr/local/lib/node20`; no copiarla sobre la librería del sistema.
- PM2 debe ser `7.1.4`. Si un archivo aparece lleno de bytes `ff` o Node reporta `Invalid or unexpected token`, preservar el paquete dañado y reinstalar: `sudo npm cache verify && sudo npm install -g pm2@7.1.4 --force`.
- El venv de la aplicación se recrea con Python 3.11 en `.venv/`; PM2 debe ejecutar `.venv/bin/python3`.
- Raspberry Pi Connect no está disponible en Buster; el acceso de mantenimiento sigue siendo RemoteIoT y el servicio público de aplicación usa Cloudflare Tunnel.

### Verificación después de cambios

```bash
sudo python3 --version                         # Python 3.11.18
sudo node -v                                  # v20.20.2
sudo pm2 status
systemctl is-active nginx cloudflared          # active / active
systemctl is-enabled aditum-update.timer       # disabled
systemctl is-active aditum-update.timer        # inactive
curl -fsS http://127.0.0.1/ >/dev/null        # HTTP 200 de nginx
```

Nunca guardar tokens de Cloudflare, GitHub ni credenciales del dispositivo en esta rama o en `CLAUDE.md`.
