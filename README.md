# aditum-gate

Control de acceso para condominios sobre Raspberry Pi: abre portones por GPIO,
valida códigos QR contra el backend de Aditum y opcionalmente muestra una
pantalla pedestal.

**Todas las variantes corren con este mismo código (branch `production`).** Qué hace
cada dispositivo lo decide su **configuración**, no el branch:

| Variante | `scannerType` | Hardware |
|---|---|---|
| Lectores QR pistola (1 o 2) | `hid` | Lector HID (ej. Newtologic 4010E / MJ-8200) |
| Cámaras USB + OpenCV (legacy) | `opencv` | Cámara(s) USB |
| Terminales Hikvision | `hikvision` | DS-K1T323 (el Pi registra tarjetas vía ISAPI) |
| Solo apertura de portones | `none` | Solo relays GPIO |

Cada una puede combinarse con: pantalla pedestal (`screen.hasScreen`), 1 o 2
lectores/cámaras (`scanners`), watchdog de red, NeoPixel, y API
`app.aditumcr.com` o `caseta.aditumcr.com`. Los QR con prefijo `ADTG`
(seguro, endpoints `-secure`) y `ADITUMGATE=` (legacy) se aceptan **siempre**
en todos los equipos y solo esos dos: el prefijo de cada código decide el
endpoint, no hay nada que configurar (`api.verifierStyle` es obsoleto y se
ignora).

## Arquitectura

```
┌──────────────────────────── Raspberry Pi ───────────────────────────┐
│  aditum-device (Python, PM2)            aditum-web (Node, PM2)      │
│  ├─ Flask :8080  ← Aditum llama         ├─ Express+WS :3000         │
│  │   /openGate /update-card ...         │   sirve pedestal-app      │
│  ├─ editor /admin + GET /health         ├─ supervisa kiosk chromium │
│  ├─ scanners (hid/opencv) ──────────────┼─► estados de pantalla     │
│  ├─ hikvision (ISAPI → terminales)      └─ GET /api/config          │
│  ├─ config-agent ──► config-runtime.json (cache de la config remota)│
│  └─ watchdog / neopixel                                             │
└─────────────────────────────────────────────────────────────────────┘
         ▲ GET /api/gate-devices/{deviceId}/config (poller de respaldo)
   Backend Aditum (app/caseta.aditumcr.com)
```

Si la config dice `screen.hasScreen`, `aditum-web` además supervisa el
navegador kiosk (chromium a pantalla completa como el usuario de la sesión
gráfica): lo abre, lo relanza si muere y lo cierra si la pantalla se apaga
por config — revisa cada 15 s.

## Estructura del repositorio

```
aditum-gate/
├── ecosystem.config.js          # Procesos PM2: aditum-device + aditum-web
├── config.schema.json           # JSON Schema del documento de configuración
├── config-default.json          # Config "safe" de fallback (solo portones)
├── examples/                    # Una config de ejemplo por variante
├── device/                      # Código Python del Pi (UN proceso con threads)
│   ├── main.py                  # Entrypoint: arma todo según la config
│   ├── requirements.txt
│   └── aditum_gate/
│       ├── settings.py          # Carga y acceso tipado a la config
│       ├── auth.py              # Token por dispositivo (before_request fail-secure)
│       ├── admin_auth.py        # Login de persona para el editor /admin (sesion cookie)
│       ├── health.py            # GET /health: USB, lectores, PM2, sistema
│       ├── config_agent.py      # apply_config (push/pull) + poller opcional
│       ├── static/admin.html    # Editor en linea: http://localhost:8080/admin
│       ├── log.py               # Logging a stdout (PM2 lo captura)
│       ├── httpclient.py        # Session con reintentos y timeouts
│       ├── backend.py           # Verificación QR (ADTG→-secure, ADITUMGATE=→legacy)
│       ├── api.py               # Flask :8080 (portones, Hikvision, health)
│       ├── gpio_relays.py       # Relays GPIO (pines desde config)
│       ├── hikvision.py         # ISAPI + CardStore persistente + limpieza 2AM
│       ├── screen.py            # Cliente de la pantalla (no-op sin pantalla)
│       ├── watchdog.py          # Reboot si se pierde la red
│       ├── leds.py              # NeoPixel opcional
│       └── scanners/
│           ├── base.py          # Lógica común: prefijo, debounce, verify
│           ├── hid.py           # Lectores pistola (evdev), 1 o 2
│           └── opencv.py        # Cámaras USB (cv2+pyzbar), 1 o 2
├── web/
│   ├── server.js                # Express+WS :3000, sirve Angular, GET /api/config, kiosk
│   └── pedestal-app/            # Angular 18 (pantalla pedestal)
├── docs/
│   └── API.md                   # Contrato del API del Pi (para aditum-jh)
├── scripts/
│   ├── bootstrap.sh             # Instalador one-liner (virgen o retroactivo)
│   ├── configure.py             # Wizard de configuración (con hints de la instalación vieja)
│   ├── self-update.sh           # Auto-update pull-based (lock + stamps + health)
│   ├── github-auth.sh           # Credencial de GitHub del equipo (repo privado)
│   ├── set-github-token.sh      # Pone/rota ese token en un equipo instalado
│   ├── systemd/                 # Timer del auto-update
│   ├── nginx/                   # Template del site (puerto según variante)
│   └── validate_configs.py      # Valida configs contra el schema (CI)
└── .github/workflows/ci.yml     # py_compile + node --check + validación schema
```

La config real de cada Pi vive en el backend y se cachea en
`config-runtime.json` (no versionado, junto con `device-id.txt`,
`device-token.txt`, `admin-credentials.json` y `admin-session-secret`).

## Configuración

Un único documento JSON por dispositivo (ver `config.schema.json` y los
ejemplos en `examples/`). **Se administra desde el admin de Aditum**: el
backend la guarda y la empuja al Pi con `PUT /config` (contrato completo en
[`docs/API.md`](docs/API.md)). El Pi la valida contra el schema, la escribe
atómicamente en `config-runtime.json` y se reinicia para aplicarla (PM2 lo
relanza). Sin red se opera con la última cache; sin cache, con
`config-default.json` (modo seguro: solo portones). Existe además un poller
pull de respaldo (`polling`): el editor en línea lo deja siempre activo a
40 s; `config-default.json` lo trae apagado.

Identidad del dispositivo (provisionar una vez por Pi, **no se versionan**):

```bash
echo 'GATE-CR-0034' > device-id.txt
echo '<token-del-backend>' > device-token.txt && chmod 600 device-token.txt
```

El token también puede provisionarse remotamente: un Pi sin token acepta
`PUT /token` sin credencial (TOFU — hacerlo apenas se registra el Entry
Point). Mientras no haya token el API queda **abierto** (compatibilidad con
el backend que aún no manda credencial); `GET /status` lo reporta con
`provisioned: false` y provisionar activa el enforcement estricto. También
se puede provisionar desde la sección Seguridad del editor.

**Editor en línea**: en el Pi, `http://localhost:8080/admin` (o vía el Entry
Point remoto). Pide login de administrador local (semilla `admin`/`admin0606`,
cambiarla en Seguridad; hash en `admin-credentials.json`). Secciones:

- **Salud**: dashboard con prosa de la config aplicada, servicios PM2,
  lectores configurados vs USB detectados (equivale a `evtest`), CPU/RAM y
  botón de reinicio del servicio con confirmación (`GET /health`).
- **Equipo**: todo se configura eligiendo el tipo (portones / portones +
  lectores / pedestal). El editor fija las políticas simples: GPIO siempre
  modo BOARD con pulso de 1 s, polling siempre 40 s, pantalla implícita en
  el tipo pedestal. Con lectores de cámara, cada una puede mostrar su
  cuadro en tiempo real en la pantalla local (`showCameraFeed`).
- **Identidad**: nombre del lugar y `deviceId`. Cambiar el `deviceId` desde
  una sesión admin re-identifica el equipo (reescribe `device-id.txt`); un
  push del backend con otro `deviceId` se sigue rechazando (409).
- **Respaldo**: exportar la config como JSON e importar la de otro equipo
  (se aplica de inmediato, conservando identidad y revisión locales).
- **Seguridad**: provisionar token (si falta) y cambiar credenciales.

También se puede empujar por curl (`PUT /config`, ver docs/API.md) o copiar
un ejemplo a `config-runtime.json`.

Las credenciales de los terminales Hikvision **no** van en la config: llegan
en cada `POST /update-card` desde el backend (tabla `gate`).

## Seguridad del API

Todos los endpoints del Pi exigen el token del dispositivo
(`Authorization: Bearer` o `X-Device-Token`) **o una sesión del editor en
línea** (login de persona, superusuario local). Público solo: `GET /`
(health mínimo), el HTML de `/admin` y su flujo de login. Detalles, flujo de rotación en dos fases y modelo de
amenaza: [`docs/API.md`](docs/API.md). Regla operativa clave: el Entry Point
registrado en Aditum debe ser siempre la URL HTTPS del túnel Cloudflare del
equipo (`https://<aleatorio>.<dominio>`; remoteiot en los que no migraron),
nunca un port-forward del router. Enrolar un equipo:
`python3 scripts/gate_tunnel.py create <deviceId>` en la Mac del operador y
pegar la línea que imprime en el Pi — detalle en
[`docs/API.md`](docs/API.md#túnel-cloudflare-entry-point).

## Instalación (un solo comando)

En cualquier Raspberry Pi (virgen **o con una instalación vieja** de
cualquier branch histórico), como en una terminal con `sudo`:

```bash
curl -fsSL https://raw.githubusercontent.com/Sergiocr16/aditum-gate/production/scripts/bootstrap.sh | sudo bash
```

Con el **repo privado** hace falta un token de GitHub con permiso de lectura
de contenido sobre el repo (ver [Acceso al repo privado](#acceso-al-repo-privado)):

```bash
GH=<token>
curl -fsSL -H "Authorization: Bearer $GH" -H "Accept: application/vnd.github.raw" \
  https://api.github.com/repos/Sergiocr16/aditum-gate/contents/scripts/bootstrap.sh?ref=production \
  | sudo ADITUM_GH_TOKEN="$GH" bash
```

Si se omite `ADITUM_GH_TOKEN` y el repo no se puede leer, el instalador
**pide el token por teclado** (hasta 3 intentos, lee de `/dev/tty` así que
funciona igual dentro del `curl | sudo bash`) y lo valida contra GitHub
antes de seguir.

El instalador (`scripts/bootstrap.sh`) hace todo y es **idempotente**
(re-correrlo es el primer paso de soporte ante cualquier problema):

1. **Respalda** la instalación vieja en `~/aditum-backup-<fecha>/`: crontabs,
   sites de nginx, sudoers, lista de PM2 y el diff del working tree (las
   configs editadas a mano en los `.py` viejos).
2. **Limpia lo legacy**: PM2 del usuario pi (y su arranque systemd), crons de
   reinicio cada 10 min, sudoers de nginx, sites viejos. Nunca toca
   remoteiot/VNC/red.
3. **Instala lo nuevo**: Node 20 system-wide (NodeSource), PM2 como root con
   `ecosystem.config.js`, venv Python (`.venv/`, sobrevive a Bookworm),
   dependencias **pinneadas por versión** (`device/requirements*.txt`: núcleo
   + extras por variante; cambiar un pin ahí hace que toda la flota lo
   reinstale en el siguiente self-update) y nginx :80 → pantalla (:3000) o
   API (:8080) según la config, con página de espera con auto-reintento
   cuando el proceso está reiniciando (nunca un "502 Bad Gateway" pelado;
   el site se regenera en cada self-update si la config o el template
   cambian).
4. **Configura** sin trabar la instalación: al **principio** pregunta solo
   tres cosas — nombre del dispositivo (`deviceId`), nombre del condominio y
   la API key de Cloudflare (crea el túnel del equipo desde el Pi, muestra
   el Entry Point al final y **no la guarda**; también acepta el token de un
   túnel ya creado con `gate_tunnel.py`; Enter lo omite) — y el resto corre
   desatendido. La
   config parte de `config-default.json` (portones estándar, sin lectores ni
   pantalla) con el polling de config activo cada 40 s: el tipo de equipo,
   lectores y pantalla llegan desde Aditum o se ajustan en `/admin`. Una
   config existente se conserva sin preguntar. `ADITUM_FULL_WIZARD=1` usa
   el wizard completo (`scripts/configure.py --full`, con los valores de
   la instalación vieja como defaults).
5. **Habilita el auto-update**: systemd timer cada 15 min.

Requisitos previos en una Pi virgen: Raspberry Pi OS (Bookworm o más nuevo
para Pi Connect), red y `xscreensaver` deshabilitado si hay pantalla.
Bootstrap instala y activa Raspberry Pi Connect (escritorio remoto) y el
auto-update lo mantiene al día; solo falta iniciar sesión una vez como `pi`:
`rpi-connect signin`. El acceso al API y el SSH de soporte van por el túnel
Cloudflare que crea bootstrap.

### Acceso al repo privado

El deploy es pull-based: si el repo es privado, cada Pi necesita poder leerlo
o se queda congelada en la versión que tenga. El token **nunca va en el
repo** (GitHub revoca solo los que detecta commiteados, y quedarían en el
historial para siempre): vive en `/etc/aditum-gate/github-token`, root `600`,
fuera del árbol de git para que `git clean -fd` no lo borre. De ahí
`scripts/github-auth.sh` genera `/etc/aditum-gate/git-credentials` y registra
el credential helper de git a nivel `--system` (quien clona y actualiza es
root: bootstrap y el timer).

Dos vías para ponerlo en un equipo ya instalado — las dos validan el token
contra GitHub **antes** de guardarlo, así un token vencido no deja al equipo
sin actualizaciones:

```bash
# 1. En sitio o por el túnel, un comando (lo pide por teclado):
sudo bash scripts/set-github-token.sh

# 2. Desde aditum-jh, que lo tiene como variable de entorno, sin entrar al
#    equipo (ver PUT /github-token en docs/API.md):
curl -X PUT https://<entry-point>/github-token \
  -H "Authorization: Bearer <token del dispositivo>" \
  -H 'Content-Type: application/json' -d '{"token":"<token de GitHub>"}'
```

`GET /status` reporta `githubToken: true|false`, así que el backend puede
listar qué equipos de la flota todavía no lo tienen.

`scripts/self-update.sh` re-aplica la credencial en cada pasada (self-heal) y
`scripts/doctor.sh` verifica que el token esté y que el repo remoto se pueda
leer. Usar un token de **solo lectura** (fine-grained, `Contents: Read-only`,
limitado a este repo) y con vencimiento: no necesita más permisos.

> **Orden obligatorio para pasar el repo a privado:** primero pushear con el
> repo aún público, esperar a que toda la flota tome el commit (≤15 min),
> poner el token en cada Pi (`set-github-token.sh`, verificando con
> `doctor.sh`), y recién entonces cambiar la visibilidad en GitHub. Al revés,
> todos los equipos dejan de actualizarse a la vez.

### Diagnóstico: `scripts/doctor.sh`

```bash
sudo bash scripts/doctor.sh
```

Verifica sin cambiar nada que el equipo esté completo y sano: versiones
pinneadas de Python instaladas, imports por variante (cv2/pyzbar/neopixel),
Node/PM2/nginx, procesos online, config válida contra el schema, hardware
conectado (cámaras USB, lectores HID de la config, GPIO) y endpoints HTTP.
Exit 0 = sano. Es el primer y último paso de toda instalación o soporte.

Con Claude Code en el equipo, el skill **`/instalar-aditum-gate`** orquesta el ciclo
completo (doctor → bootstrap → reparación dirigida → verificación funcional
por variante → reporte).

### Modo no interactivo (flotas)

```bash
# Con un config preparado (p.ej. exportado de otro Pi o del backend):
ADITUM_CONFIG_URL=https://.../GATE-CR-0034.json \
  curl -fsSL .../bootstrap.sh | sudo -E bash

# O por variables:
ADITUM_NONINTERACTIVE=1 ADITUM_DEVICE_ID=GATE-CR-0034 \
ADITUM_SCANNER_TYPE=hid ADITUM_API=caseta \
ADITUM_SCANNERS='[{"role":"entry","doorId":"118","deviceName":"Newtologic  4010E"}]' \
  curl -fsSL .../bootstrap.sh | sudo -E bash
```

Otras variables: `ADITUM_GH_TOKEN` (token de lectura del repo privado),
`ADITUM_BRANCH` (pin de branch por Pi), `ADITUM_RECONFIGURE=1`
(regenerar la config), `ADITUM_DEVICE_ID` / `ADITUM_PLACE_NAME` (responden
las dos preguntas), `ADITUM_TUNNEL_TOKEN` (token del túnel, sin preguntar),
`ADITUM_FULL_WIZARD=1` (wizard completo), `ADITUM_HOME`, `ADITUM_USER` (usuario de la instalación),
`ADITUM_CONFIG_FILE` (config preparada local, alternativa a
`ADITUM_CONFIG_URL`), `ADITUM_ADMIN_USER` / `ADITUM_ADMIN_PASSWORD` (siembra
de las credenciales del editor en línea), y las del wizard
(`ADITUM_PLACE_NAME`, `ADITUM_HAS_SCREEN`,
`ADITUM_DOOR_TYPE`, `ADITUM_LOGO_URL`, `ADITUM_WATCHDOG`, `ADITUM_NEOPIXEL`,
`ADITUM_TOKEN`).

### Checklist de prueba en banco (histórico: rollout de la consolidación 2026-06)

1. **Pi virgen**: one-liner → wizard → `curl localhost:8080/` OK → push dummy
   a production → la Pi se actualiza sola en ≤15 min → segundo one-liner no rompe
   nada (idempotencia).
2. **Pi "vieja" simulada**: checkout de `pistolaqr` con edits + nvm/PM2 bajo
   pi + crons de 10 min + nginx→4200 → one-liner → verificar backup completo,
   hints correctos en el wizard y teardown limpio (`crontab -l`,
   `systemctl status pm2-pi`, sites nginx).
3. **Rollout**: 1 Pi piloto por variante (hid, opencv, hikvision, solo
   portones) 48 h antes del resto.

## Operación

```bash
sudo pm2 status          # aditum-device + aditum-web
sudo pm2 logs            # logs de ambos
curl localhost:8080/     # health minimo publico: {"status": "ok"}
curl -H "Authorization: Bearer $TOKEN" localhost:8080/health   # salud completa
curl localhost:8080/openGate/1
```

Despliegue: push a `production` → cada Pi se actualiza sola en ≤15 min
(`scripts/self-update.sh` vía systemd timer: lock anti-solape, reinstala
dependencias solo si cambiaron — stamps sha256 —, health check al final).
Una Pi puede fijarse a otro branch con `ADITUM_BRANCH=...` en
`/etc/default/aditum-gate`.

**El build de Angular está commiteado** (`web/pedestal-app/dist/`): las Pis
nunca compilan. Todo cambio en `web/pedestal-app/src` debe acompañarse de
`npm ci && npm run build` (Node 20) y commitear `dist/` en el mismo commit —
el CI lo verifica.

## Configuración de lectores QR pistola

Para cada lector escanear los códigos del manual en este orden:

Modo lectura continua
![IMG_4926](https://github.com/user-attachments/assets/61b9e8fd-4ada-4b6d-94ec-8b3d92aeeed6)

Habilitar sufijos personalizados (el sufijo `@` dispara la lectura)
![IMG_4927](https://github.com/user-attachments/assets/846fb310-255d-46f1-913e-e44ef3c76cba)

Establecer sufijo personalizado
![IMG_4928](https://github.com/user-attachments/assets/e39e7731-7b37-42bd-b7aa-887dd9d907b7)

Código hex para el sufijo `@`: `99 40` (dos veces 9, luego 40)
![IMG_4929](https://github.com/user-attachments/assets/ba37595a-54c0-4031-a5c4-8e32dabd8385)
![IMG_4930](https://github.com/user-attachments/assets/6ae4057e-897f-42cb-89c7-17ede227af7d)
![IMG_4931](https://github.com/user-attachments/assets/a7b5ea92-b9bd-4fd1-8ca4-71c6dd5a45a6)

Esperar 2 segundos entre lecturas
![IMG_4932](https://github.com/user-attachments/assets/261ec1de-e5f8-4ad1-8a21-a9657055d3a9)

[MJ-8200-User-Manual.pdf](https://github.com/user-attachments/files/26721035/MJ-8200-User-Manual.pdf)

El `deviceName` del lector (para `scanners[].deviceName` en la config) se ve
en `cat /proc/bus/input/devices`.

Con **dos pistolas del mismo modelo**, la asignación entry/exit es
determinista: los lectores se ordenan por su puerto físico USB (`Phys=` en
`/proc/bus/input/devices`) y el primer scanner de la config toma el puerto
más bajo. Para fijar explícitamente qué pistola es cada lector, usar
`scanners[].devicePhys` (parte del `Phys=`, p.ej. `usb-0000:01:00.0-1.2`).

`scanners[].strictMarkerMatch` (opcional, default `false`) restaura la
semántica del `scannerExit.py` original: si el marcador `EXIT` del QR no
coincide con el rol del lector, se deniega localmente sin consultar al
backend.

## Terminales Hikvision

La guía completa de configuración del terminal (IP estática, HTTP Listening,
token, checklist) está en la nota del vault interno: *Integración Hikvision
DS-K1T323*. Resumen del rol del Pi:

- `POST :8080/update-card` — Aditum registra los tokens QR de cada persona
  como tarjetas en los terminales. Con `cardNos` sincroniza las ventanas
  vigentes (registra las que faltan y borra solo las vencidas); sin `cardNos`,
  reemplazo total (legacy). Ver `docs/API.md`.
- `POST :8080/cleanup-cards` — borra los visitantes registrados.
- Limpieza automática nocturna a las `hikvision.nightlyCleanupHour` (2 AM).
  El registro de tarjetas persiste en `hikvision-cards.json`, así que la
  limpieza sobrevive reinicios.

## Contrato del backend (config remota)

```
GET /api/gate-devices/{deviceId}/config
Authorization: Bearer <deviceToken>
If-None-Match: "<configRevision>"
→ 200 (JSON del schema) + ETag | 304 | 401 | 404
```

El backend guarda el documento completo (`config_json`), incrementa
`configRevision` en cada cambio y actualiza `last_seen_at` en cada GET
(monitoreo de Pis vivas).

Modelo sugerido (tabla `gate_device` en aditum-jh): `device_id` (unique),
`device_token_hash` (SHA-256 del token), `company_id` (FK opcional),
`config_json` (clob), `config_revision` (int), `last_seen_at` (timestamp).

## Migración desde los branches viejos (histórico: consolidación 2026-06)

Antes cada variante vivía en un branch distinto. Todo se consolidó aquí; el
branch viejo de cada Pi se reproduce con una config:

| Branch viejo | Config equivalente |
|---|---|
| `hikvision-qr` | `scannerType: "hid"` o `"hikvision"`, `hikvision.enabled` según el caso |
| `pistolaqr` | `scannerType: "hid"`, `baseUrl: caseta`, 2 scanners, `hasScreen: true` |
| `qr-readers` | Igual que pistolaqr pero `baseUrl: app` |
| `qr-small` | `scannerType: "none"`, `gpio.watchdog.enabled: true`, `hasScreen: false` |
| `pedestal-app` | `scannerType: "opencv"`, `hasScreen: true`, `gpio.neopixel.enabled: true` |
| `main` (viejo) | `scannerType: "opencv"` (sus QR `ADITUMGATE=` se aceptan siempre) |

Correspondencia de archivos eliminados → nuevos:

| Antes | Ahora |
|---|---|
| `index.js` (root, exec de scripts) | `ecosystem.config.js` (PM2) + `device/main.py` |
| `serverGPIO.py` | `device/aditum_gate/{api,gpio_relays,hikvision}.py` |
| `scannerQr.py` / `scannerQrExit.py` | `device/aditum_gate/scanners/hid.py` (2 instancias) |
| `scanner.py` / `scannerExit.py` | `device/aditum_gate/scanners/opencv.py` (2 instancias) |
| `led.py` | `device/aditum_gate/leds.py` |
| Watchdog en `index.js` de qr-small | `device/aditum_gate/watchdog.py` |
| `aditum-qr-web/` | `web/` (sirve el build en :3000, sin ng serve en :4200) |
| Cron de reinicio cada 10 min | PM2 autorestart + watchdog + `POST :8080/restart` |
| Branch `auto` (config-manager.js/py) | `device/aditum_gate/config_agent.py` + `web/server.js` |

Para migrar una Pi existente basta el instalador one-liner (sección
"Instalación"): respalda la instalación vieja, sugiere los valores detectados
(doorIds, deviceName, etc.) en el wizard, limpia los crons/PM2 legacy e
instala todo. Después: provisionar el token y registrar el Entry Point en
Aditum. Los branches viejos quedan como tags `legacy/*`.
