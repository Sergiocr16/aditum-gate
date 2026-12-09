# API del dispositivo Aditum Gate

Contrato del API HTTP que expone cada Raspberry Pi (Flask, puerto **8080**)
para que el backend de Aditum (aditum-jh) lo administre. La URL base de cada
dispositivo es su **Entry Point** registrado en Aditum: la URL de su túnel
Cloudflare, `https://<12 caracteres aleatorios>.<dominio>` (ver
[Túnel Cloudflare](#túnel-cloudflare-entry-point) y
[Modelo de amenaza](#modelo-de-amenaza)). Durante la transición, los equipos
sin migrar siguen con la URL del túnel remoteiot.

El nginx `:80` de cada Pi enruta las rutas de este API a Flask `:8080` en
**todas las variantes** — en los pedestales el resto de la URL (`/`) sirve
la pantalla. O sea: una sola URL de túnel por equipo alcanza para el Entry
Point, el editor `/admin` y ver la pantalla; no hace falta un mapeo aparte
al `:8080`. (Excepción: `GET /` en pedestales responde la pantalla, no el
health del API — para health por túnel usar `GET /status` o `GET /health`.)

> **⚠️ Breaking change / checklist de migración para aditum-jh**
>
> Todos los endpoints (salvo `GET /`) ahora exigen el **token del
> dispositivo**. El backend debe agregar el header de autenticación a TODAS
> sus llamadas existentes al Pi, no solo a las nuevas:
>
> - [ ] `GET /openGate/<id>` y `GET /closeGate/<id>`
> - [ ] `GET /gateStatus` y `GET /gateStatus/<id>`
> - [ ] `POST /update-card` y `POST /cleanup-cards`
> - [ ] `GET /code-accepted/<name>`, `/code-denied/<name>`, `/wait-for-response/<name>`
> - [ ] `POST /restart`, `POST /restart-server`, `POST /reboot`
> - [ ] Generar y provisionar un token por dispositivo (ver
>       [Provisión](#provisión-y-rotación-del-token))
>
> Un Pi **sin token provisionado** deja el API **abierto** (compatibilidad:
> los portones de la flota siguen funcionando aunque el backend aún no mande
> el header). Se delata en `GET /status` con `"provisioned": false` y loguea
> ERROR de forma continua. **Apenas se provisiona el token** (`PUT /token`
> TOFU o `device-token.txt`) el enforcement pasa a ser estricto: 401 sin
> credencial. La meta es que ningún Pi quede sin provisionar.

## Autenticación

Hay **dos credenciales válidas**; cualquiera de las dos pasa el
`before_request` global:

1. **Token del dispositivo** (para el backend, máquina a máquina). Opaco,
   32 bytes hex recomendado, generado por Aditum. Se envía en cualquiera de
   los dos headers:

   ```
   Authorization: Bearer <token>
   X-Device-Token: <token>
   ```

2. **Sesión de administrador** (para una persona en el editor en línea
   `/admin`): login usuario/contraseña → cookie firmada HttpOnly (8 h). Una
   sesión admin es superusuario del API local. Ver
   [Login del editor](#login-del-editor-en-línea).

Reglas:

- Público (sin credencial) solo: `GET /`, el HTML de `GET /admin` y su flujo
  de login (`/admin/login`, `/admin/logout`, `/admin/session`).
- Respuesta sin/mal credencial: `401 {"error": "unauthorized"}` (también para
  rutas inexistentes — no hay enumeración de endpoints).
- El backend guarda **solo el SHA-256** del token, nunca el token en claro.
- El token **jamás debe llegar al browser** del admin: todas las llamadas al
  Pi se hacen desde el servidor de aditum-jh (proxy), nunca desde Angular.

## Endpoints

Índice rápido (P = público, T/S = exige token del dispositivo o sesión admin):

| Endpoint | Método | Auth | Para qué |
|---|---|---|---|
| `/` | GET | P | Health mínimo |
| `/admin` | GET | P | HTML del editor en línea |
| `/admin/session`, `/admin/login`, `/admin/logout` | GET/POST | P | Flujo de login del editor |
| `/admin/password` | POST | S | Cambiar credenciales del editor |
| `/status` | GET | T/S | Identidad, revisión, provisioned |
| `/health` | GET | T/S | Salud: servicios, USB, lectores, sistema |
| `/config` | GET / PUT | T/S | Leer / aplicar la configuración |
| `/backup` | GET | T/S | Config en formato exportable (respaldo) |
| `/token` | PUT | especial | Provisión TOFU / rotación |
| `/token` | DELETE | T/S | Desprovisionar el equipo |
| `/github-token` | PUT | T/S | Token con el que el equipo lee el repo |
| `/gateStatus[/<id>]` | GET | T/S | Estado de portones |
| `/openGate/<id>`, `/closeGate/<id>` | GET | T/S | Pulso de apertura/cierre |
| `/update-card`, `/cleanup-cards` | POST | T/S | Tarjetas Hikvision |
| `/code-*`, `/wait-for-response/<name>` | GET | T/S | Estados de pantalla (compat) |
| `/anpr-event` | POST | especial | Lecturas de placa que postea la cámara (IP de la LAN) |
| `/anpr-status` | GET | T/S | Estado del ANPR: cámara, cola y últimas lecturas |
| `/anpr-status/pending` | DELETE | T/S | Vaciar la cola de lecturas sin enviar |
| `/anpr-captures` | GET / DELETE | T/S | Bitácora local de placas no reconocidas (con foto) / vaciarla |
| `/anpr-captures/<archivo>` | GET | T/S | Una foto (o el JSON) de esa bitácora |
| `/anpr-test` | POST | T/S | Probar la conexión con la cámara y consultar su lista de placas |
| `/anpr-plate-history` | POST | T/S | Historial de una placa: entradas/salidas de la lista, lecturas, apertura y diagnóstico |
| `/anpr-plate-history/probe` | POST | T/S | Qué expone una cámara para confirmar aperturas (solo lectura) |
| `/sync-plates` | POST | T/S | Cargar la lista de placas autorizadas del condominio |
| `/update-plate` | POST | T/S | Alta/baja de una placa suelta |
| `/restart` | POST | T/S | Reiniciar el proceso de este API |
| `/restart-server` | POST | T/S | Reiniciar los dos servicios (device + web) |
| `/reboot` | POST | T/S | Reiniciar el equipo entero |

### Salud y estado

#### `GET /` — público
Health mínimo, sin información del dispositivo.
```json
{"status": "ok"}
```

#### `GET /admin` — público (solo HTML)
Editor local de configuración: en el Pi se accede como
`http://localhost:8080/admin`. La página es estática y no revela nada; los
datos que muestra y guarda salen de `GET /config`, `PUT /config` y
`GET /health`, que exigen sesión de administrador (login de la propia página,
cookie firmada HttpOnly) o el token del dispositivo. Útil para técnicos en
sitio sin pasar por el admin de Aditum.

### Login del editor en línea

Autentica a una **persona** (no al backend). Credenciales en
`admin-credentials.json` del Pi (hash PBKDF2; semilla inicial
`admin`/`admin0606`, cambiable). La cookie de sesión dura 8 horas.

| Endpoint | Método | Notas |
|---|---|---|
| `/admin/session` | GET | Público. `{"authenticated": true\|false, "username": ...}` |
| `/admin/login` | POST | Público. Body `{"username", "password"}` → `200 {"ok": true}` con cookie, o `401 {"error": "credenciales invalidas"}` (con freno anti fuerza bruta) |
| `/admin/logout` | POST | Público. Cierra la sesión → `{"ok": true}` |
| `/admin/password` | POST | **Exige sesión**. Body `{"username", "currentPassword", "newPassword"}`. `401` sin sesión, `403` contraseña actual incorrecta, `400` nueva inválida (6–256 caracteres) |

Estos endpoints son para la página `/admin`; el backend de aditum-jh no los
usa (usa el token).

#### `GET /status` — protegido
```json
{
  "deviceId": "GATE-CR-0034",
  "placeName": "Condominio X",
  "scannerType": "hid",
  "configRevision": 42,
  "schemaVersion": 1,
  "provisioned": true,
  "configSource": "config-runtime.json",
  "hasScreen": true,
  "gates": [1, 2],
  "hikvisionEnabled": false,
  "pollingEnabled": false,
  "anprEnabled": true,
  "lanIp": "10.0.0.200",
  "githubToken": true,
  "code": {
    "branch": "production",
    "commit": "3a07e9b",
    "behind": 0,
    "lastFetchAt": "2026-08-20T18:05:00+00:00",
    "lastFetchAgoSec": 412
  }
}
```
- `provisioned: false` → mostrar badge **"SIN TOKEN"** en el admin.
- `anprEnabled` / `lanIp`: si el ANPR está activo, `lanIp` es la IP de este
  equipo en la red local, que es la que hay que configurarle a la cámara
  como destino de las lecturas (`http://<lanIp>/anpr-event`). Puede venir
  `null` si no se pudo determinar.
- Este mismo bloque completo viene dentro de `GET /health` como `device`:
  el editor local lo muestra en la sección "Salud" sin pedir `/status`
  aparte.
- `githubToken: false` → el equipo no puede leer el repo si es privado: no
  se va a actualizar más. Mandarle el token con `PUT /github-token`.
- `code` es la versión del código que el equipo tiene **en disco**:
  - `behind`: commits de atraso contra `origin/<branch>` tal como quedó en
    el último fetch. `0` = al día; `null` = no se pudo determinar.
  - `lastFetchAgoSec`: segundos desde el último fetch del auto-update. El
    timer corre cada 15 min, así que un valor **> ~1000 s sostenido
    significa que el equipo dejó de actualizarse** (típicamente: token
    vencido o sin token con el repo privado). Va en segundos y no como
    fecha a propósito: el reloj del Pi puede estar corrido.
  - No hace llamadas de red: `GET /status` sigue costando milisegundos.

  Con esto Aditum puede listar la flota y ver de un vistazo qué equipos
  quedaron atrasados, sin token o sin actualizarse. El mismo bloque `code`
  viene dentro de `GET /health`.
- `configSource: "config-default.json"` → el Pi está operando en modo
  fallback (nunca recibió config); mostrarlo como alerta.
- `schemaVersion` es la versión de schema que **soporta el código** del Pi;
  el editor del admin debe usar el schema correspondiente.

#### `GET /health` — protegido
Reporte de salud para diagnóstico en sitio (lo consume la sección "Salud" de
`/admin`; también puede consultarlo el backend con el token). Incluye los
dispositivos de entrada USB conectados (equivalente a `evtest`), el cruce con
los lectores configurados, el estado de los procesos PM2 y del server web
`:3000`, y métricas básicas del sistema.
```json
{
  "services": [
    {"name": "aditum-device", "label": "Controlador", "online": true,
     "pid": 2305, "status": "online", "restarts": 0, "uptimeSec": 5400},
    {"name": "aditum-web", "label": "Pantalla / WebSocket", "online": true,
     "pid": 2307, "status": "online", "restarts": 0, "uptimeSec": 5400},
    {"name": "web-server-3000", "label": "Server web :3000", "online": true,
     "httpStatus": 200}
  ],
  "pm2Available": true,
  "inputDevices": [
    {"path": "/dev/input/event4", "name": "Newtologic  4010E",
     "phys": "usb-3f980000.usb-1.2/input0"}
  ],
  "cameras": [
    {"index": 0, "name": "NexiGo N60 FHD Webcam"}
  ],
  "readers": [
    {"role": "entry", "doorId": "34", "deviceName": "Newtologic  4010E",
     "devicePhys": null, "connected": true,
     "paths": ["/dev/input/event4"],
     "devices": [{"port": "usb-3f980000.usb-1.2", "path": "/dev/input/event4"}],
     "ports": ["usb-3f980000.usb-1.2"]}
  ],
  "system": {"cpuTempC": 52.1, "uptimeSec": 86400,
             "memAvailableMb": 512, "memTotalMb": 944},
  "code": {"branch": "production", "commit": "3a07e9b", "behind": 0,
           "lastFetchAt": "2026-08-20T18:05:00+00:00", "lastFetchAgoSec": 412},
  "kioskExpected": false,
  "device": {"deviceId": "GATE-CR-0034", "placeName": "Condominio X",
             "scannerType": "hid", "configRevision": 42, "schemaVersion": 1,
             "provisioned": true, "configSource": "config-runtime.json",
             "hasScreen": true, "gates": [1, 2], "hikvisionEnabled": false,
             "pollingEnabled": false, "anprEnabled": true,
             "lanIp": "10.0.0.200", "githubToken": true}
}
```
- `device` es **exactamente lo que devuelve `GET /status`** (sin `code`, que
  en `/health` va en la raíz): identidad, revisión de config, provisión,
  flags de funciones, IP en la LAN y presencia del token de GitHub. Está acá
  para que el diagnóstico sea una sola llamada: el editor local pinta la
  sección "Salud" con esto sin consultar `/status` aparte. Los dos endpoints
  salen de la misma función en `api.py`, así que no pueden divergir.
- `web-server-3000` es un check HTTP real contra `:3000`: PM2 puede reportar
  el proceso `online` con el puerto muerto; este campo distingue ambos casos.
- Si el equipo **no tiene pantalla**, `services` trae solo `aditum-device`:
  `aditum-web` y `web-server-3000` no aplican y se omiten
  (`kioskExpected: false`).
- `pm2Available: false` → no se pudo consultar PM2 (p.ej. banco de dev);
  los servicios traen solo lo verificable (`online` por check directo).
- `cameras` son las webcams USB de captura detectadas (`index` es el
  `cameraIndex` a usar en la config); el editor las sugiere en el
  formulario. Excluye los códecs del SoC.
- `readers[].ports` son los puertos USB físicos detectados para el nombre
  del lector (el `Phys=` sin el sufijo `/inputN`, estable entre reinicios).
  Con dos pistolas idénticas, fijar `scanners[].devicePhys` en la config
  con uno de esos valores ancla el lector a ese puerto (el editor lo ofrece
  como "Puerto USB"); sin fijarlo, la asignación es automática por orden de
  puerto según la posición del lector en `scanners[]`. Con `devicePhys`
  fijado, `connected`/`paths`/`devices` reflejan solo ese puerto.
- `readers[].devices` agrupa lo detectado por **pistola física**: una entrada
  por puerto con su nodo de teclado (el `eventX` más bajo; un aparato expone
  varios nodos `/inputN`). `paths` sigue esa agrupación — dos rutas ahí
  significan dos pistolas, no dos nodos de la misma.
- `readers[].connected: null` → el equipo no usa lector local
  (`scannerType` hikvision/none).
- Los campos de `system` pueden venir `null` si esa lectura falló.

### Configuración

El documento de configuración está definido por
[`config.schema.json`](../config.schema.json) (ese archivo ES el contrato:
el editor del admin valida client-side contra él antes de enviar). Ejemplos
por variante en [`examples/`](../examples/).

#### `GET /config` — protegido
```json
{ "config": { ...documento completo... }, "source": "config-runtime.json" }
```

#### `GET /backup` — protegido

Devuelve el **documento de configuración completo, EXACTAMENTE en el formato
de exportación/importación** del editor (sección Respaldo de `/admin`) — sin
wrapper. Pensado para que Aditum lo guarde tal cual en su BD (columna
sugerida en `gate_access`: `config_backup` clob + `backed_up_at`) y lo
ofrezca para descarga: si la SD de una Raspberry muere, ese archivo se
importa directo en el equipo nuevo.

```json
{ "schemaVersion": 1, "configRevision": 42, "deviceId": "GATE-CR-0034",
  "placeName": "Condominio X", "api": { ... }, "scannerType": "hid",
  "scanners": [ ... ], "screen": { ... }, "gpio": { ... },
  "hikvision": { ... }, "polling": { ... } }
```

- A diferencia de `GET /config`, trae **siempre** el `deviceId` efectivo del
  equipo (`device-id.txt` manda: una config pushada genérica puede venir sin
  él), y la respuesta es el documento pelado, restaurable sin transformación.
- **Cuándo respaldar**: tras cada `PUT /config` exitoso y/o un pull diario.
- **Cómo restaurar en un equipo nuevo**: instalarlo (bootstrap + provisión de
  token) y luego (a) descargar el JSON de Aditum e importarlo en
  **Respaldo → Importar** del editor `/admin` (aplica y reinicia solo, y
  conserva la identidad del equipo nuevo), o (b) `PUT /config` con el JSON
  tal cual (si el `deviceId` difiere del equipo destino, quitarlo del JSON o
  re-identificar primero).
- Lo que NO incluye (a propósito): `device-token.txt` (secreto — el token del
  equipo nuevo se provisiona aparte), credenciales del editor y
  `hikvision-cards.json` (se regenera solo: las tarjetas se re-registran
  cada ~22 s).

#### `PUT /config` — protegido
Body: el documento completo. Reglas:

- `configRevision` la administra el **backend**: incrementarla en cada
  guardado. El Pi la usa para orden e idempotencia.
- `deviceId` del body debe coincidir con el del Pi o ir vacío (es
  informativo; la identidad no se cambia por config, vive en `device-id.txt`).

Respuestas:

| Caso | Status | Body |
|---|---|---|
| Aplicada con reinicio | 200 | `{"applied": true, "willRestart": true, "revision": 43}` |
| Aplicada sin reinicio (solo `polling`) | 200 | `{"applied": true, "willRestart": false, "revision": 43}` |
| Idéntica a la vigente (retry) | 200 | `{"applied": false, "willRestart": false, "revision": 42}` |
| Revisión vieja | 409 | `{"error": "stale revision", "currentRevision": 42}` |
| `deviceId` de otro Pi | 409 | `{"error": "deviceId mismatch", "expected": "GATE-CR-0034"}` |
| `deviceId` inválido (solo sesión admin) | 400 | `{"error": "invalid config", "details": ["deviceId: maximo 128 caracteres, sin espacios"]}` |
| `schemaVersion` no soportada | 409 | `{"error": "unsupported schemaVersion", "supportedSchemaVersion": 1}` |
| No valida contra el schema | 400 | `{"error": "invalid config", "details": ["...mensajes jsonschema..."]}` |
| Body que no es objeto JSON | 400 | `{"error": "body must be a JSON object"}` |

**Re-identificación local**: el 409 `deviceId mismatch` aplica a los push
autenticados con token (protege contra aplicar la config de otra Pi). Una
**sesión admin** del editor local sí puede mandar un `deviceId` distinto:
se acepta, se reescribe `device-id.txt` y el equipo queda re-identificado
(máx. 128 caracteres, sin espacios).

**Contrato post-restart**: con `willRestart: true` el Pi se reinicia ~1 s
después de responder y queda inaccesible **5–15 s**. El backend debe:
pollear `GET /status` hasta obtener 200 (no `GET /`: en pedestales esa
ruta la responde la pantalla, no el API) y confirmar que
`configRevision` es la nueva (si no lo es, la config cacheada falló al
cargar y el Pi cayó al default — alertar). Serializar los pushes: **un
`PUT /config` en vuelo por dispositivo a la vez**.

Durante esa ventana (y cualquier otro reinicio del proceso), si el Entry
Point pasa por el nginx `:80` del Pi la respuesta es **`503` con header
`Retry-After: 5`** (una página HTML de espera, no JSON): tratar 502/503/504
del Pi como transitorio y reintentar con backoff, nunca como fallo
definitivo del dispositivo.

```bash
curl -X PUT http://<entry-point>/config \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d @config.json
```

### Token

#### `PUT /token` — protegido (abierto solo si el Pi no está provisionado)
Body: `{"token": "<nuevo token>"}` (16–256 caracteres, sin espacios).

- Primera provisión (TOFU): `200 {"provisioned": true}`.
- Rotación: autenticada con el token vigente → `200 {"rotated": true}`.
  Efecto inmediato.
- Token inválido: `400 {"error": "invalid token", "details": [...]}`.

#### `DELETE /token` — protegido

Desprovisiona el equipo: borra `device-token.txt` con efecto inmediato →
`200 {"deprovisioned": true}` (idempotente). El equipo vuelve al estado
TOFU: `GET /status` reporta `provisioned: false`, el API queda **abierto**
(modo compatibilidad) y `PUT /token` acepta un token nuevo sin credencial —
**re-provisionar de inmediato**, igual que en la instalación. El backend la
usa al desvincular o resetear un equipo.
Firmware viejo sin este endpoint responde `405` (con credencial válida) o
`401` (sin ella).

#### `PUT /github-token` — protegido

Instala en el equipo el token con el que **lee el repo de código** (el
auto-update es pull-based: sin token y con el repo privado, el equipo se
queda congelado en la versión que tenga). Pensado para que aditum-jh lo
mande a la flota desde su variable de entorno, en vez de entrar equipo por
equipo.

Body: `{"token": "<token de GitHub>"}` (20–512 caracteres, sin espacios).

- OK: `200 {"saved": true, "replaced": <bool>, "repoReadable": true}`.
  `replaced` indica si el equipo ya tenía uno.
- Token que no puede leer el repo: `400 {"error": "token rejected", ...}` y
  **no se cambia nada** — se valida contra GitHub *antes* de guardar, para
  que un token vencido no deje al equipo sin actualizaciones.
- Formato inválido: `400 {"error": "invalid token", "details": [...]}`.
- Firmware viejo sin este endpoint: `405` / `404`.

Es de una sola vía: **no existe `GET /github-token`**, el token no se
devuelve en ninguna respuesta ni se escribe en los logs. Se guarda en
`/etc/aditum-gate/github-token` (root `600`, fuera del árbol de git).
`GET /status` solo reporta su presencia (`githubToken: true|false`).

Debe usarse un token de **solo lectura** del repo (fine-grained,
`Contents: Read-only`, con vencimiento): es lo único que el equipo necesita.
Al rotarlo en GitHub hay que reenviarlo a la flota; los equipos que queden
con el viejo lo delatan en `GET /status` y en `scripts/doctor.sh`.

### Portones

| Endpoint | Método | Respuesta |
|---|---|---|
| `/openGate/<id>` | GET | `{"id": 1, "status": 0}` — pulso de apertura (1 s) |
| `/closeGate/<id>` | GET | `{"id": 1, "status": 0}` |
| `/gateStatus` | GET | `[{"id":1,"pin":7,"normallyOpen":true,"linkedGates":[],"status":0}, ...]` |
| `/gateStatus/<id>` | GET | `{"value": 1}` |

Portón inexistente → `404 {"error": "..."}`.

Cada portón puede configurarse como **normalmente abierto** (default) o
**normalmente cerrado** vía `gpio.gates[].normallyOpen` en la config (el
contrato del shape sigue siendo `config.schema.json`). `openGate` pulsa el
**nivel activo** del relé: LOW si es normalmente abierto, HIGH si
`normallyOpen: false`; `closeGate` vuelve el relé a reposo en ambos casos.
`/gateStatus/<id>.value` es el nivel **físico** crudo del pin: en un portón
normalmente cerrado el reposo lee `0`.

**Portones relacionados** (`gpio.gates[].linkedGates`, editable en el /admin
como "pines relacionados"): para instalaciones donde una apertura dispara
más de un relé (aguja + portón, dos hojas, etc.). Cada entrada es
`{"gateId": <otro portón de la lista>, "delaySeconds": 0–300}`:

```json
"gates": [
  { "id": 1, "pin": 7, "linkedGates": [ { "gateId": 2, "delaySeconds": 3 } ] },
  { "id": 2, "pin": 11 }
]
```

- `GET /openGate/1` pulsa el portón 1 y **responde de inmediato**; el
  portón 2 se pulsa solo 3 s después (contados desde el disparo del 1), en
  un timer del equipo. La respuesta no refleja a los relacionados.
- **No encadena**: los relacionados del portón relacionado no se siguen
  (evita ciclos). Para 1 → 2 → 3, declarar 2 y 3 como relacionados de 1
  con `delaySeconds` crecientes.
- `GET /openGate/2` directo abre solo el 2: la relación es en un sentido.
- Un `gateId` inexistente o igual al propio se ignora con ERROR en el log
  (el portón principal sigue abriendo); el /admin lo rechaza al guardar.
- Un reinicio del proceso (`/restart`, nueva config) cancela los timers
  pendientes.

> **Reintentos**: `GET /openGate/<id>` NO es idempotente (cada llamada
> re-pulsa el relay). Usar timeout de 5 s y **no** reintentar a ciegas.
> `PUT /config` sí es seguro de reintentar (idempotente por revisión).
> `POST /update-card` es idempotente.

### Hikvision

| Endpoint | Método | Notas |
|---|---|---|
| `/update-card` | POST | Registra en los terminales las tarjetas (tokens QR) de una persona; dos payloads, ver abajo. Las credenciales de los terminales viajan en el payload (vienen de la tabla `gate`), **no** en la config |
| `/cleanup-cards` | POST | Borra todos los visitantes registrados |

Si el Pi no tiene Hikvision habilitado → `400`.

#### `POST /update-card` — payload nuevo (ventanas de tarjetas)

```json
{
  "employeeNo": "12345",
  "cardNo": "<vigente>",
  "cardNos": ["<vigente>", "<+1>", "<+2>"],
  "terminals": [{"ip": "192.168.1.50", "user": "admin", "password": "..."}]
}
```

- `cardNos` es el conjunto **completo** de tarjetas que deben quedar vivas para
  esa persona, la vigente primero. `cardNo` se sigue mandando (= `cardNos[0]`)
  por compatibilidad: un Pi viejo lo usa e ignora `cardNos`.
- Por terminal el Pi: asegura el usuario (`UserInfo/Search` y `UserInfo/Record`
  si falta) → consulta sus tarjetas actuales (`CardInfo/Search` por
  `EmployeeNoList`) → registra las de `cardNos` que falten (`CardInfo/Record`)
  → borra en **una sola** llamada solo las de esa persona que no estén en
  `cardNos` (`CardInfo/Delete` con `CardNoList`). **Nunca borra una tarjeta que
  siga en `cardNos`**: el visitante nunca queda sin tarjeta válida durante el
  refresco.
- Tope de 5 tarjetas vivas por persona: se conservan las primeras de `cardNos`.
  Es también el límite del firmware (DS-K1T323 V4.23.41 responde `400`
  `deviceCardFull` en la tarjeta 6 de una persona), así que cuando las que
  faltan no caben, las vencidas se podan **antes** de registrar. Solo en ese
  caso el borrado va primero, y solo sobre tarjetas que ya no están en
  `cardNos`.
- Un `401`/`403` del terminal corta el proceso **sin reintentar** (cada intento
  fallido cuenta para el bloqueo por login ilegal del Hikvision: ~7 → 30 min)
  y queda en `errors`. Un terminal que no responde también corta (`status`
  `null`). Si falla `CardInfo/Search` por otro motivo, registra todo lo pedido
  y no borra nada (estado desconocido).
- **Cooldown de autenticación por IP + credencial**: tras un `401`/`403` el
  Pi no vuelve a tocar ese terminal **con esas credenciales** durante 300 s.
  Mientras dure, cada `/update-card` que lo incluya responde para ese terminal
  `status: 401` con un único error
  `{"step": "auth_cooldown", "status": 401, "retryAfterSeconds": <s>}` sin
  hacer ninguna llamada ISAPI (el backend reintenta cada ventana de 22 s; sin
  cooldown esos reintentos solo aceleran el bloqueo del terminal). Vencido el
  plazo se intenta normalmente. Si el payload trae otro usuario o contraseña
  para esa IP (el backend la corrigió) se prueba de inmediato.
- **Un sync a la vez por `(ip, employeeNo)`**: dos `/update-card` solapados
  del mismo employee (el backend reintenta tras su timeout) se serializan en
  el Pi; el segundo ve las tarjetas ya registradas y no las duplica.
- **Terminales en paralelo**: los `terminals` de un mismo payload se
  sincronizan a la vez (hasta 4 hilos); el tiempo de la respuesta es el del
  terminal más lento, no la suma. `results` conserva el orden del payload
  (omitiendo los que no traen `ip`).
- Las llamadas ISAPI **no reintentan** a nivel HTTP (sesión sin `Retry`): un
  terminal apagado cuesta un solo `connect timeout` (3 s), no ~15 s. Única
  excepción: si el terminal cerró la conexión keep-alive del pool mientras
  estaba ociosa, la llamada se repite una vez con conexión nueva. El digest
  se negocia una vez por terminal y se reutiliza en todo el sync (una ida y
  vuelta por llamada en vez de `401` + reenvío). Peor caso: un terminal lento
  (`CardInfo/Search` puede recorrer hasta 5 páginas con 5 s de lectura cada
  una) puede superar los ~20 s que espera el backend; el teléfono entonces
  sigue consultando (`PENDING`) hasta que el registro quede confirmado.
- El Pi recuerda el `employeeNo` para la limpieza nocturna salvo cuando el
  terminal rechazó el login (`401`/`403`): ahí el usuario seguro no quedó
  creado y la limpieza solo sumaría intentos fallidos. Con un timeout o 5xx a
  mitad del sync se guarda igual, porque el usuario pudo haber quedado creado.
- Si un terminal falla por un error interno del Pi (p. ej. no se pudo escribir
  el store en disco), ese `results[]` sale con `status: null` y un error
  `{"step": "internal", "status": null}`; los demás terminales no se pierden.
- Idempotente: repetir el mismo payload no registra ni borra nada.

Respuesta:

```json
{
  "cardNo": "<vigente>",
  "cardNos": ["<vigente>", "<+1>", "<+2>"],
  "elapsedMs": 412,
  "results": [
    {"ip": "192.168.1.50", "status": 200, "employeeNo": "12345",
     "registered": ["<+2>"], "deleted": ["<vencida>"], "errors": [],
     "elapsedMs": 405}
  ]
}
```

`status` es `200` sin errores; si no, el HTTP del primer paso que falló. Cada
error es `{"step": "ensure_user" | "search_cards" | "register_card" |
"delete_cards" | "auth_cooldown" | "internal", "status": <http|null>, ...}`
(con `cardNo` o `cardNos` según el paso; `retryAfterSeconds` en
`auth_cooldown`). Cuando el terminal rechazó con un cuerpo ISAPI, el error trae
además `detail` (hasta 300 chars: `statusString` / `subStatusCode`), que es lo
único que dice el motivo (`deviceUserFull`, `employeeNoAlreadyExist`, …); el
mismo texto queda en el log del Pi. Nunca incluye credenciales.

**Terminal lleno.** Si el alta del usuario responde `400` con un `detail` que
contiene `full` (cuota de usuarios o tarjetas agotada), el Pi barre en el acto
los usuarios de Aditum de ese terminal (ver limpieza nocturna) y reintenta el
sync una vez; el `results[]` sale con `"purged": true`. No más de una purga por
terminal cada 10 min: cada barrido deja sin tarjeta a los pases vigentes hasta
su siguiente rotación (≤ 22 s).

**Limpieza nocturna (`hikvision.nightlyCleanupHour`, hora local del Pi).** Vacía
cada terminal conocido con `UserInfoDetail/Delete` `mode=all` (todos los usuarios
con sus tarjetas, huellas y caras, **también los cargados a mano en el equipo**),
espera `DeleteProcess` y reporta el conteo antes/después (`UserInfo/Count`). Si
el firmware responde 400 a ese modo, cae al barrido selectivo: lista todos los
usuarios y borra en lotes de 20 (lectura de hasta 30 s por lote) los que son de
Aditum (nombre `Bienvenido` y `employeeNo` numérico). Usa las credenciales
vigentes del terminal (las del último sync que autenticó, guardadas en
`hikvision-cards.json` bajo `__terminals__`), no las que cada entrada traía el
día que se creó. Un `401`/`403` o un terminal sin respuesta cortan ese terminal
en el acto (antes se intentaba un borrado por entrada: miles de logins fallidos
por noche contra un lector con la contraseña cambiada) y sus entradas quedan
para la próxima.

`elapsedMs` (entero, milisegundos) viene en dos niveles: el de la raíz es el
tiempo total que tardó el Pi en atender el `POST` (terminales en paralelo); el
de cada `results[]` es el tiempo contra ese terminal en particular (`0` cuando
respondió desde el cooldown sin llamar). Sirve para ubicar qué terminal
atrasa la confirmación al teléfono.

#### `POST /update-card` — payload legacy (sin `cardNos`)

`{"cardNo", "employeeNo", "terminals"}` → reemplazo total: borra todas las
tarjetas del `employeeNo` en el terminal y registra `cardNo`. Un `401`/`403`
o un terminal sin respuesta en `UserInfo/Search` o en el borrado corta el
flujo (antes seguía con los tres pasos; con el digest reutilizado eso costaría
dos logins fallidos por paso). Respuesta: `{"cardNo", "elapsedMs", "results":
[{"ip", "status", "employeeNo", "elapsedMs"}]}`. Aplica el mismo cooldown por
IP + credencial (el terminal en cooldown responde `status: 401` sin llamar,
`elapsedMs: 0`).

### ANPR local-first (cámaras de placas)

La lista de placas autorizadas vive **dentro de la cámara ANPR**: la cámara
autoriza y abre sola, sin internet. Aditum mantiene esa lista empujando
cambios al Pi, y las lecturas viajan de vuelta por una cola local que
sobrevive cortes de conexión. Análogo a `/update-card` con terminales QR,
pero contra la lista de placas (ISAPI `licensePlateAuditData`).

El ANPR viene **apagado de fábrica** (`anpr.enabled` default `false`): se
enciende equipo por equipo, en la config o desde el editor local, cuando hay
una cámara ANPR en la LAN posteando a `/anpr-event`. Con el ANPR apagado,
`GET /status` reporta `anprEnabled: false` y los endpoints de esta sección
responden `{"error": "ANPR deshabilitado en este dispositivo"}`: `400` los
que hablan con la cámara (`/update-plate`, `/sync-plates`, `/anpr-test`) y
`404` los de la cola local (`/anpr-event`, `/anpr-status`,
`/anpr-status/pending`) y los del historial (`/anpr-plate-history`,
`/anpr-plate-history/probe`).

| Endpoint | Método | Auth | Notas |
|---|---|---|---|
| `/update-plate` | POST | token | Alta o baja de UNA placa. Contrato de `AnprPlateSyncDispatchService` (TAR-1033) |
| `/sync-plates` | POST | token | Reemplazo COMPLETO de la lista de la cámara (TAR-1037) |
| `/anpr-event` | POST | **público** + filtro por IP | Lo postea la cámara (no sabe mandar bearer). Solo encola (solo del allow list si `anpr.onlyAuthorized`, y una sola vez por placa dentro de `anpr.duplicateWindowSeconds`): no abre portones ni toca configuración |
| `/anpr-status` | GET | token | Pendientes/enviados de la cola y los últimos 5 eventos. Lo consume el editor local y sirve para verificar un cutover |
| `/anpr-status/pending` | DELETE | token | Borra las lecturas **pendientes** de enviar (no toca las confirmadas/descartadas). Botón "Borrar pendientes" del editor, para limpiar tras pruebas o un cutover |
| `/anpr-captures` | GET / DELETE | token | **Bitácora local de placas no reconocidas**: lecturas ilegibles o fuera del allow list, con las fotos que mandó la cámara. `DELETE` la vacía. Ver sección abajo |
| `/anpr-captures/<archivo>` | GET | token | Una foto (`image/jpeg`) o el JSON de un registro de esa bitácora |
| `/anpr-test` | POST | token | **Diagnóstico y consulta**: habla directo con una cámara sin pasar por Aditum. `CHECK`/`LIST`/`FIND` solo leen; `ADD`/`DELETE` escriben (y quedan en el historial como `TEST`) |
| `/anpr-plate-history` | POST | token | **Historial de una placa**: cuándo entró/salió de la lista, cada lectura y si estaba en el allow list, evidencia de apertura, hallazgos. Ver sección abajo |
| `/anpr-plate-history/probe` | POST | token | Qué expone una cámara para confirmar aperturas (log de ALARM OUT, IO, linkage). Solo lectura |

Si el Pi no tiene ANPR habilitado (`anpr.enabled = false`) → `400` en
`/update-plate` y `/sync-plates`; `404` en `/anpr-event`, `/anpr-status`,
`/anpr-status/pending`, `/anpr-captures`, `/anpr-test` y `/anpr-plate-history`. `/anpr-captures`
responde `404` también con `anpr.captureUnrecognized = false`.

**`POST /update-plate`** — cuerpo:

```json
{
  "requestId": "48211", "action": "ADD",
  "cameraId": 12, "plate": "ABC-123", "plateNormalized": "ABC123",
  "cameras": [{ "ip": "10.8.0.31", "user": "admin", "password": "..." }]
}
```

`plateNormalized` (`[A-Z0-9]+`) es la **identidad** de la placa y es lo que se
guarda en la cámara; `plate` es informativa. Las credenciales de la cámara
viajan en el payload (el Pi es *stateless*: las usa y las descarta, igual que
`terminals` en `/update-card`).

**`POST /sync-plates`** — igual, con `"plates": [{plate, plateNormalized}, …]`
en vez de una placa; deja la cámara exactamente con esa lista.

Cada elemento de `results` (en los dos endpoints) trae, cuando la escritura
salió bien, `added`/`removed`/`external`: cuántas placas entraron y salieron
de la lista de esa cámara con este envío, y cuántas eran distintas a lo último
que el Pi había escrito (cambio hecho por fuera de Aditum). Es aditivo e
informativo; el detalle por placa queda en el historial (`/anpr-plate-history`).

**Vigencia que se escribe en la cámara.** Cada placa se carga en la lista
blanca (grupo `1`) con vigencia **fija desde `2000-01-01`** y hasta hoy + 20
años. El inicio NO es "hoy" a propósito: la cámara evalúa la vigencia contra
su **propio** reloj, y una cámara con la hora atrasada (zona horaria mal
puesta, sin NTP) vería las placas recién sincronizadas como "todavía no
vigentes" y las reportaría `otherList` aunque estén en la lista blanca,
hasta que su reloj alcanzara la fecha del Pi. Con el inicio en el pasado la
vigencia no depende de que los dos relojes coincidan. Igual conviene tener la
cámara en hora: `capturedAt` de cada lectura es la hora de la cámara.

**Idempotencia** (obligatoria por contrato): `ADD` de una placa ya presente
responde `200` con `detail: "already_present_noop"`, y `DELETE` de una
inexistente `200` con `"not_found_noop"`. El backend recalcula el estado
deseado contra la base antes de despachar, así que reintentar nunca es
incorrecto.

**Tiempos contra listas grandes.** Tanto `/sync-plates` como `/update-plate`
mueven la lista **completa** (export + import), y la cámara tarda ~2 ms/placa
en generar el export y más de 4 ms/placa en el import (una iDS-2CD7A46G0 con
2655 placas: export ~7 s, import > 12 s). El Pi espera el export hasta 30 s y
el import `4 s + 10 ms × placas` (mínimo 12 s, máximo 120 s): con 2655 placas
~30 s, así que el request entero puede tardar **~40 s**. El backend tiene que
esperar **más que eso**: read-timeout de `/sync-plates` ≥ 60 s en un
`RestTemplate` dedicado (con los 15 s anteriores el Pi devolvía
`CAMERA_TIMEOUT`/504 y el sync nunca se daba por bueno, aunque la cámara
sí terminaba de aplicar la lista por su cuenta). En `/update-plate` el
`RestTemplate` de 5 s vence **antes** de que el Pi termine; el Pi igual completa
la escritura y el reintento del backend cae en el no-op idempotente. Es decir:
un `504`/timeout del lado del backend en una cámara con miles de placas no
significa que la placa no quedó cargada; el reintento lo confirma. Para evitar
el falso fallo, subir también ese read-timeout. Las operaciones contra una
misma cámara se **serializan** en el Pi (lock por IP): dos read-modify-write
solapados se pisarían y perderían una placa.

**Códigos que devuelve el Pi** (el backend solo mira el HTTP: `2xx` = éxito,
cualquier otra cosa = fallo reintentable):

| HTTP | Cuándo | `error` |
|---|---|---|
| `200` | Aplicado o no-op idempotente | — |
| `400` | Falta `action`, `plateNormalized` o `cameras` | — |
| `401` | Bearer ausente/inválido (Pi provisionado) | — |
| `502` | La cámara respondió con error | `CAMERA_ERROR`, `CAMERA_AUTH`, `LIST_FULL` |
| `504` | No se alcanzó la cámara a tiempo | `CAMERA_UNREACHABLE`, `CAMERA_TIMEOUT` |

`LIST_FULL` es explícito a propósito: la cámara tiene un máximo de placas
(`plateListNum` de `/ISAPI/Traffic/capabilities`) y quedarse sin espacio no
debe fallar en silencio.

> El cuerpo de error **nunca** ecoa el request: ni credenciales de cámara, ni
> el bearer. En los logs del Pi solo quedan `requestId`, `action`, `cameraId`,
> `plateNormalized` e `ip`.

**Qué hace el reenvío con cada respuesta de Aditum** (contrato de TAR-1036):

| Respuesta | Acción |
|---|---|
| `200` `RECORDED` o `DUPLICATE` | Éxito — sale de la cola (un duplicado significa que Aditum ya lo tenía) |
| `400` | **Terminal**: el payload nunca va a ser aceptado (placa ilegible, fecha impresentable). Se marca `failed` con el `reason` y se sigue con el siguiente |
| `401` | Reintenta — puede ser una rotación de token en curso |
| `5xx`, timeout, red caída | Reintenta con backoff |

El 400 **tiene** que ser terminal: el reenvío es en orden, así que un solo evento rechazado para
siempre trancaría la cola entera y ninguna lectura posterior llegaría nunca. Las descartadas no se
borran —quedan visibles en `/anpr-status` y en el editor con su motivo— pero salen de la fila de
pendientes.

Reintentar indefinidamente tampoco puede congelar la cola. Tras **5 intentos fallidos** el evento
**cede el turno 10 minutos** (columna `retry_after`) y el reenvío sigue con el siguiente; al vencer
vuelve a la fila y, por ser el más viejo, recupera su lugar. No se descarta nunca. El precio es que
el orden de entrega deja de ser estricto ante un fallo persistente, algo que Aditum tolera: dedup
por `eventUid` y el `capturedAt` de cada lectura viaja en el payload. Así un `401` sostenido (token
del equipo revocado) o un `5xx` sostenido dejan de ser un cuello de botella y pasan a verse como
`deferred` en `/anpr-status`.

De cada fallo se guarda en `last_error` el código HTTP **más un recorte del cuerpo** de la respuesta
(150 chars, en una línea). Un `http_500` a secas no dice qué rechazó Aditum. Si el backend responde
con cuerpo vacío queda solo el código.

**`GET /anpr-status`** — respuesta:

```json
{
  "pending": 6, "sent": 128, "failed": 0, "deferred": 1,
  "discarded": 12, "discardedStored": 9, "duplicates": 3, "onlyAuthorized": true,
  "lists": [
    { "vehicle_list": "whitelist", "queued": 128, "discarded": 0,
      "last_at": "2026-08-24T23:48:55-06:00" },
    { "vehicle_list": "blacklist", "queued": 0, "discarded": 12,
      "last_at": "2026-08-24T23:12:01-06:00" }
  ],
  "recent": [
    { "event_uid": "2026…", "license_plate": "ABC123",
      "captured_at": "2026-08-24T22:41:29-06:00", "status": "pending",
      "attempts": 5, "last_error": "http_500 …", "source_ip": "192.168.100.106",
      "retry_after": "2026-08-24T22:51:29-06:00", "vehicle_list": "allowlist" }
  ],
  "recentDiscarded": [
    { "license_plate": "FLR522", "captured_at": "2026-08-25T10:19:25-06:00",
      "received_at": "2026-08-25T16:19:25-06:00", "source_ip": "192.168.100.102",
      "vehicle_list": "otherlist" }
  ]
}
```

`deferred` cuenta las pendientes que ahora mismo están cediendo el turno (van incluidas en
`pending`, no son una categoría aparte). `retry_after` es `null` salvo en esas. Un `deferred > 0`
sostenido significa que Aditum está rechazando el reenvío: mirar `last_error`.

Las lecturas que el filtro descarta **también se guardan**, como filas con `status: "discarded"`:
nunca se reenvían (el forwarder solo toma `pending`) y sirven para responder *por qué esta placa no
aparece en la bitácora* sin entrar por SSH a leer el log. Van aparte de la cola —`recentDiscarded`
(últimas 10) y `discardedStored` (cuántas hay guardadas)— porque mezclarlas con `recent` haría que el
tráfico de calle (`otherList`) tapara las lecturas que importan. `recent` excluye las descartadas.

No confundir `discarded` con `discardedStored`: el primero es el **acumulado histórico** del contador
`lists`, que sobrevive a la purga; el segundo, cuántas filas hay ahora en la ventana de retención.

`duplicates` son las lecturas **repetidas** que el Pi colapsó con la anterior de la misma placa
(ver *Lecturas repetidas de la misma placa* más abajo): filas `status: "duplicate"` que nunca se
reenvían, no cuentan en `lists` (no fueron ni encoladas ni descartadas por el filtro de allowlist),
`recent` las excluye igual que a las descartadas, y la purga se las lleva a los `purgeDays` días.

**`lists` es lo que hace verificable el filtro de allowlist.** Cuenta cada lectura recibida por el
`<vehicleListName>` que reportó la cámara y qué se hizo con ella. Hace falta porque una lectura
descartada **no queda en ningún lado** (la bitácora es solo de autorizadas), así que sin el contador
los tres escenarios de abajo se ven idénticos desde el equipo — una cola sana. No guarda placas,
solo el nombre de la lista, y es acumulativo (la purga no lo toca).

| Qué se ve en `lists` | Qué significa |
|---|---|
| `whitelist`/`allowlist` con `queued` y `blacklist`/`otherlist` con `discarded` | El filtro está funcionando |
| Una sola entrada con `vehicle_list: ""` y todo en `queued` | **La cámara no reporta la lista**: el filtro no descarta nada y entran todas las lecturas |
| Todo en `discarded`, `queued` en cero | **Se descarta todo**: el firmware reporta un nombre de lista que no es allow list (uno localizado, una lista propia…) y la bitácora quedó vacía |

Los dos casos malos son silenciosos sin este contador. El editor los traduce a un aviso en
`/admin` → ANPR, y cada descarte se loguea (`Evento ANPR descartado por allowlist: placa=… lista=…`).
`onlyAuthorized` viaja en la respuesta porque sin saber si el filtro está encendido los contadores
no se pueden interpretar.

**`POST /anpr-event`** — la cámara postea su `EventNotificationAlert`
(multipart con el XML + jpgs, o XML crudo). El Pi extrae placa, fecha de
captura, confianza y `UUID`, y lo encola en SQLite (`anpr-events.db`). Un
thread los reenvía **en orden** a `POST {api}/aditum-gate/anpr-events` con el
token del dispositivo, con backoff de 5 s a 5 min; Aditum deduplica por
`eventUid`, así que un reintento tras timeout no duplica bitácora. Los
eventos confirmados se purgan a los `anpr.purgeDays` días.

Es el **único** endpoint público además de `/` y el editor: la cámara no sabe
mandar bearer. Se acota filtrando la IP de origen (solo la LAN privada; ver la
nota sobre la dirección de las cámaras más abajo), y
por lo que hace: solo encolar. Un heartbeat o un evento sin placa responde
`200 {"ignored": true}` para que la cámara no reintente.

Solo se encolan lecturas del **allow list**: el evento trae
`<vehicleListName>` con el resultado del match de la cámara, y el Pi descarta lo
que no sea el allow list cuando
`anpr.onlyAuthorized = true` (default; switch en el editor). En `false` se
encolan todas para revisar. Las placas ilegibles (`unknown`) no se encolan
nunca (Aditum no acepta una lectura sin placa), pero **sí quedan en la
bitácora local de no reconocidas** con su foto (ver abajo).

El allow list llega con **dos nombres segun el firmware**: `whiteList` en los
viejos y `allowList` en los nuevos (Hikvision renombro whiteList/blackList a
allowList/blockList). El Pi acepta los dos como autorizadas — comparacion en
minusculas, ver `ALLOW_LIST_NAMES` en `anpr_events.py`. Cualquier otro valor
(`blackList`, `blockList`, `otherList`, un nombre localizado) se descarta.

**Lecturas repetidas de la misma placa.** Las cámaras traían un filtro propio que
no volvía a reportar una placa durante 1 minuto; se quitó a propósito para que un
carro que da vuelta en U y vuelve a pasar por la aguja dentro de ese minuto sí se
lea de nuevo. A cambio, una sola pasada puede llegar como dos o tres eventos
seguidos (el carro frena en la aguja, avanza, la cámara dispara otra vez). El Pi
los colapsa: si la **misma cámara** vuelve a leer la **misma placa** (normalizada,
`ABC-123` = `ABC123`) dentro de `anpr.duplicateWindowSeconds` (default **15 s**,
0 = apagado, máx. 60), solo la primera lectura se encola; las demás responden
`200 {"ignored": "placa repetida", "secondsSinceLast": 4.2, "windowSeconds": 15}`,
quedan como filas `status: "duplicate"` (contador `duplicates` en `/anpr-status`,
nunca se reenvían, la purga se las lleva) y en el historial de la placa con
`outcome: "duplicate"`. La ventana es **deslizante**: cada repetida la renueva, así
que un carro detenido en la aguja que se lee cada pocos segundos es un solo
evento; la vuelta en U sigue contando porque entre una pasada y la otra hay un
silencio mayor que la ventana. Se aplica **después** del filtro de allowlist (una
lectura descartada no arma la ventana) y por cámara (entrada y salida del mismo
Pi son eventos distintos). Es en memoria: tras un reinicio del servicio puede
pasar un duplicado. El reintento de la cámara con el mismo `UUID` sigue siendo
idempotente por `eventUid`, como antes.

**Configuración en el editor local** (`/admin` → **ANPR**). Esa pantalla concentra
las dos patas del flujo: la **URL de Aditum** a la que se envían las lecturas
(`api.baseUrl`, solo lectura), la **URL que hay que configurarle a la cámara**
(`http://<IP del equipo>/anpr-event`, calculada y copiable), la retención y el
estado en vivo de la cola. El token del dispositivo se asigna en *Seguridad* —
si falta, la pantalla lo advierte, porque las lecturas se encolarían sin poder
enviarse.

```json
"anpr": { "enabled": true, "purgeDays": 7,
          "captureUnrecognized": true, "captureRetentionDays": 15, "captureMaxMb": 500,
          "historyDays": 90, "duplicateWindowSeconds": 15 }
```

`purgeDays` rige por igual para las confirmadas y las descartadas: una sola
retención para todo lo ya procesado (la edad de una descartada se mide por
`received_at`, que no tiene `sent_at`). En `0` se borra apenas se procesa. Lo
**pendiente no se borra nunca**: se reintenta hasta que Aditum responda OK.

#### Historial de una placa (`/anpr-plate-history`)

Responde **qué pasó con una placa** cruzando todo lo que el Pi registra sobre
ella. El caso típico: una placa leída como `otherList` que debía estar en el
allow list. El endpoint dice, con evidencia:

- cuándo **entró** y cuándo **salió** de la lista de cada cámara;
- cada vez que la cámara **la leyó**, en qué lista la reportó y si en ese
  momento **estaba en el allow list**;
- si falló una sincronización antes de la lectura;
- si hubo **lecturas de placas parecidas** (mala lectura de la cámara);
- qué evidencia hay de **apertura**.

**Qué registra el Pi para esto** (tablas nuevas en `anpr-events.db`; se
conservan `anpr.historyDays` días, default 90, rango 7–365):

| Tabla | Una fila por… | Origen |
|---|---|---|
| `anpr_plate_change` | placa que **entra** (`ADDED`) o **sale** (`REMOVED`) de la lista de una cámara | Cada escritura ya exporta la lista antes de escribir: antes vs. después da las entradas y salidas. `source`: `SYNC` (`/sync-plates`), `UPDATE` (`/update-plate`), `TEST` (`/anpr-test` ADD/DELETE desde el editor), `BASELINE` (lo que tenía la cámara la primera vez que el Pi escribió en ella), `EXTERNAL` (la cámara tenía algo distinto a lo último que escribió el Pi: la tocaron por fuera o se reseteó) |
| `anpr_sync_log` | escritura sobre la lista, exitosa o fallida | `requestId`, `cameraId` de Aditum, IP, resultado, `error`, cantidad de placas, entradas, salidas y cambios externos |
| `anpr_read_log` | **toda** lectura que postea la cámara (allow list, otherList, blockList, ilegibles) | `/anpr-event`, no solo lo que se reenvía a Aditum; enlaza las fotos de `anpr-captures` |
| `anpr_io_event` | evento IO/alarma que notifique la cámara | `/anpr-event` con `eventType` IO (ver *Apertura* abajo) |

El historial **empieza a contar desde el despliegue**: la primera escritura en
cada cámara (a lo sumo, el full sync nocturno de Aditum) deja la línea base.
Antes de eso la membresía es `"unknown"`. Si falla el registro del historial, la
sincronización con la cámara sigue igual.

**`POST /anpr-plate-history`** — protegido

```json
{ "plate": "ABC-123",
  "cameraIp": "192.168.1.64",                 // opcional; o "cameraId": 12 (id de Aditum)
  "from": "2026-11-01", "to": "2026-11-06",   // opcional; default: últimos 30 días
  "cameras": [ { "ip": "192.168.1.64", "user": "admin", "password": "..." } ] }  // opcional
```

- `plate` se normaliza (`[A-Z0-9]`). Sin cámara se consultan todas.
- `cameraId` se resuelve a la IP con las sincronizaciones que mandó Aditum
  (`404` si ese id no tiene historial en el equipo).
- `from`/`to`: fecha (`YYYY-MM-DD`; `to` cubre el día entero) o ISO 8601.
  `400` si no parsean o `from > to`.
- `cameras` es **opcional** y habilita la consulta en vivo a la cámara. Las
  credenciales no se guardan ni se loguean, igual que en `/anpr-test`, y la IP
  debe ser de la LAN (`400` si no). Con ellas se suman:
  - el `FIND` actual (si hoy está en la lista, en qué grupo y su vigencia);
  - el desfase del reloj de la cámara (`/ISAPI/System/time`);
  - el log de alarmas de la cámara (`/ISAPI/ContentMgmt/logSearch`) alrededor
    de cada lectura, para ver si hubo ALARM OUT.

  Las tres corren en paralelo con un presupuesto de 45 s (nginx corta a los
  60). Si algo no responde, sale con su `error` y el resto de la respuesta
  sigue completa.

Respuesta (`200`), abreviada:

```json
{ "plate": "ABC123",
  "range": { "from": "...", "to": "..." }, "retentionDays": 90,
  "summary": { "lastAdded": { "at": "...", "camera": "192.168.1.64", "change": "ADDED",
                              "source": "SYNC", "requestId": "4711", "cameraId": "12" },
               "lastRemoved": null, "timesAdded": 1, "timesRemoved": 0,
               "lastRead": "...", "reads": 14, "readsAllowlist": 12, "readsOtherList": 2,
               "otherListWhileOnAllowlist": 2, "readsNotOnList": 0,
               "readsNotOpened": 0, "readsWithoutOpenEvidence": 12 },
  "cameras": [ { "ip": "192.168.1.64", "cameraId": "12", "historySince": "...",
                 "lastWrite": "...", "onListNow": true,
                 "lastAdded": { ... }, "lastRemoved": null,
                 "live": { "find": { "ok": true, "found": true, "match": { ... } },
                           "time": { "skewSeconds": 3 },
                           "alarmLog": { "supported": true, "ok": true, "alarmOutEntries": 12 } } } ],
  "listHistory": [ { "at": "...", "camera": "...", "change": "ADDED", "source": "SYNC", "requestId": "4711" } ],
  "syncErrors":  [ { "at": "...", "camera": "...", "kind": "FULL_SYNC", "error": "CAMERA_TIMEOUT", "requestId": "4710" } ],
  "reads": [ { "receivedAt": "...", "capturedAt": "...", "camera": "...", "cameraName": "Entrada",
               "plateRead": "ABC123", "list": "otherlist", "outcome": "discarded",
               "confidence": 91, "direction": "forward",
               "onAllowlistAtThatTime": true, "onAllowlistAtCaptureTime": null,
               "listChangeBefore": { ... },
               "expectedOpen": false, "opened": "unknown", "openStage": null,
               "openEvidence": "...", "clockSkewSeconds": 1,
               "photos": [ "/anpr-captures/20261106-081530_ABC123_..._0-licensePlatePicture.jpg" ] } ],
  "similarReads": [ { "plate": "A8C123", "count": 3, "lists": ["otherlist"], "lastAt": "...", "photos": [ ... ] } ],
  "findings": [ { "code": "OTHERLIST_WHILE_ON_ALLOWLIST", "severity": "high", "count": 2,
                  "message": "...", "occurrences": [ { "at": "...", "camera": "..." } ] } ],
  "timeline": [ { "at": "...", "stage": "LIST|SYNC_ERROR|READ|OPEN_ORDER|PHYSICAL", "camera": "...", ... } ] }
```

- `listHistory`, `summary.timesAdded/timesRemoved` y las entradas `LIST` de
  `timeline` traen **todos** los movimientos de la lista hasta `to`, también
  los anteriores a `from`: sin ellos no se podría decir desde cuándo estaba
  (o no) en la lista al momento de una lectura. `from` acota lecturas, fallos
  de sincronización y eventos IO.
- `cameraIp` puede venir con puerto (`192.168.1.64:8000`, como se configura
  en Aditum); el historial se guarda y consulta por host, sin puerto, porque
  la cámara postea sus lecturas desde su IP a secas.
- `list` de una lectura: `allowlist`, `otherlist`, `blocklist` o `sin_dato`
  (el firmware no reportó `vehicleListName`).
- `onAllowlistAtThatTime`: `true`/`false` según el historial a la hora en que
  el Pi **recibió** la lectura, o `"unknown"` si no hay historial de esa
  cámara para ese momento.
  - Si la hora de la cámara y la del Pi difieren más de 120 s, se agrega
    `onAllowlistAtCaptureTime`, porque la cámara pudo reenviar la lectura tarde
    por ANR.
  - `listChangeBefore` es la entrada o salida que lo determina.
- `photos` solo trae las fotos que siguen en disco (`anpr-captures` las purga
  a los `captureRetentionDays` días). Las lecturas del allow list no traen
  foto.
- En `timeline`, cada `READ` trae también `expectedOpen`, `opened`,
  `openStage` y `openEvidence`. La evidencia de apertura va además como evento
  aparte (`OPEN_ORDER`/`PHYSICAL`) solo para las lecturas del allow list, o
  para una rechazada en la que sí hubo apertura. Que una rechazada no abra es
  lo esperado y no genera evento.

`findings` agrupa los hallazgos por código, de mayor a menor severidad:

| Código | Severidad | Qué significa |
|---|---|---|
| `OTHERLIST_WHILE_ON_ALLOWLIST` | high | La cámara la leyó como otherList/blockList pero **estaba** en su allow list según el historial. El problema está en la cámara: vigencia de la fila, reloj o el match del firmware. Conviene repetir con `cameras` para ver la fila (`live.find`) y el reloj. |
| `NOT_ON_LIST_AT_READ` | high | No estaba en la lista al leerla. El mensaje dice si todavía no había entrado o si la habían sacado (cuándo y por qué vía), y si entró después. |
| `SYNC_FAILED_BEFORE_READ` | high | En las 24 h previas a una lectura rechazada falló alguna escritura en esa cámara. |
| `READ_ALLOWLIST_NOT_OPENED` | high | Se leyó en allow list y el log de la cámara (consultado) no registra ALARM OUT ±15 s. |
| `CAMERA_LIST_DIFFERS` | high | La cámara hoy (`FIND`) dice lo contrario que el historial. |
| `PLATE_IN_BLOCKLIST` / `PLATE_EXPIRED_ON_CAMERA` | high | La fila está en la cámara pero en otra lista, o con la vigencia vencida. |
| `CHANGED_OUTSIDE_ADITUM` | medium | Se detectó un cambio de esta placa hecho directo en la cámara. |
| `ALLOWLIST_READ_NOT_IN_HISTORY` | medium | La cámara la autorizó pero el historial dice que no estaba (cambio externo o historial incompleto). |
| `POSSIBLE_MISREAD` | medium | Lecturas de placas a un carácter de distancia o con confusiones típicas del OCR (0/O/D/Q, 1/I/L, 8/B, 5/S, 2/Z, 6/G, 7/T). |
| `CLOCK_SKEW` / `CAMERA_CLOCK_SKEW` | medium | Reloj de la cámara corrido o lectura reenviada tarde. |
| `NO_HISTORY` / `NO_READS` | info | Sin historial para esa fecha (anterior al despliegue) / ninguna lectura de la placa en el rango. |

**Apertura: tres eventos distintos.** La respuesta nunca los mezcla:

1. **Leída en allow list** (`expectedOpen: true`): la cámara debería abrir
   ella misma, con el linkage *allow list → salida de alarma*. El Pi no
   participa.
2. **Orden de apertura** (`openStage: "OPEN_ORDER"`): entrada de ALARM OUT en
   el log de la cámara. Solo con `cameras` y si el firmware lo registra.
3. **Apertura física** (`openStage: "PHYSICAL"`): evento IO de un sensor de la
   barrera o un lazo cableado a la ALARM IN de la cámara, notificado al Pi por
   el mismo *Alarm Server* que las lecturas (`/anpr-event` responde
   `{"recorded": "io"}`).

`opened` es `true` con evidencia, `false` si el log de la cámara cubre la
lectura y no hay ALARM OUT, o `"unknown"` si no hay ni sensor ni log. Una cámara
sin SD no deja consultar su log (`alarmLog.error: "NO_STORAGE"`), así que queda
en `"unknown"`, sin acusar una falla.

**`POST /anpr-plate-history/probe`** — protegido. Body `{ip, user, password}`
(IP de la LAN). Dice qué expone **esa** cámara para confirmar aperturas. Es de
solo lectura y consulta:

- modelo y firmware;
- reloj y NTP;
- salidas y entradas de alarma (con el pulso de cada salida);
- el trigger de detección de vehículos;
- a dónde postea sus eventos (`httpHosts`);
- almacenamiento y capacidades del log;
- una búsqueda de 24 h en el log;
- `Parking/.../barrierGate`.

Cada sección trae:
- `supported`: `true` (200), `false` (404, el firmware no lo tiene) o `null`
  (403 u otro: existe pero no responde a esa consulta);
- el `reason` del error;
- un `snippet` crudo.

`summary`:

| Campo | Significado |
|---|---|
| `postsTo` | `[{ip, port, url}]`: a qué equipo manda las lecturas. Debe ser este Pi y `/anpr-event` |
| `alarmOutputs`, `alarmOutputPulseMs`, `alarmInputs` | Salidas (las que abren la aguja) con su pulso, y entradas libres para un sensor |
| `linkageToAlarmOut` | `true` si el trigger muestra el linkage a una salida; `null` = **no visible por ISAPI**. Varios firmwares (V5.8.61) lo guardan en otro lado: no significa que la cámara no abra |
| `hasStorage` | Hay SD o NAS montado (no basta con que el firmware los soporte) |
| `logSearchSupported`, `logSearchError` | Si el log se puede consultar. `NO_STORAGE` = la cámara no tiene SD (`invalidMemoryCardOrNAS`) |
| `logKnowsAlarmOut`, `logsAlarmOut` | El firmware registra `alarmOut` / hubo entradas en las últimas 24 h |
| `canConfirmOpenOrder` | Se puede confirmar la orden de apertura (log consultable que registra `alarmOut`) |
| `canConfirmPhysicalOpen` | Hay entradas de alarma para cablear un sensor de la barrera |
| `barrierGateApi` | Modelos de parqueo con barrera por API |

Validado contra una iDS-2CD7A46G0/P-IZHSY V5.8.61. El resultado está en
`docs/anpr-historial-placas.md`.

#### Bitácora local de placas no reconocidas (`/anpr-captures`)

Cuando una placa **no abre**, la cola de eventos solo dice *qué leyó* la
cámara (o nada, si fue ilegible); para saber *qué vio* hace falta la foto.
La cámara la manda en el mismo multipart del evento
(`licensePlatePicture.jpg` = recorte de la placa, `detectionPicture.jpg` =
escena completa) y el Pi la guarda en disco, en `anpr-captures/` (fuera de
git), para **toda lectura no reconocida**:

| Caso | `reason` | Qué se guarda |
|---|---|---|
| El OCR no pudo leer la placa (`unknown`) | `unreadable` | Fecha/hora, `licensePlate: null`, lista, fotos |
| Placa leída pero **fuera del allow list** (`blackList`, `otherList`…) | `not_authorized` | Fecha/hora, placa tal cual la leyó, lista, fotos |

Se guarda **independientemente de `onlyAuthorized`** (con el filtro apagado
la lectura se encola igual, y además queda su foto). Lo que la cámara matcheó
contra el allow list no se guarda: eso ya está en la cola. Nada de esta
bitácora **se reenvía a Aditum** ni abre portones: es diagnóstico en sitio.

**Cómo llega la foto.** La cámara postea `multipart/form-data` (boundary
literal `boundary` en los firmwares Hikvision) con tres partes: `anpr.xml`
(`application/xml`), `licensePlatePicture.jpg` y `detectionPicture.jpg`
(`image/jpeg`). El Pi acepta las partes **con o sin `filename=`** en
`Content-Disposition` (Werkzeug solo trata como archivo las que lo traen;
sin él, se releen del cuerpo crudo), cualquier boundary, partes con el mismo
nombre, y XML crudo sin multipart. Límites: nginx corta en 10 MB y Flask en
16 MB (`MAX_CONTENT_LENGTH`/`MAX_FORM_MEMORY_SIZE`, subido del default de
500 KB que haría responder `413` a una escena sin `filename`). El XML trae
`<picNum>` con cuántas fotos adjuntó la cámara: se guarda como
`picturesDeclared` y, si el multipart no trajo ninguna, queda un WARNING en
el log (`declara N foto(s) en el XML pero el multipart no trajo ninguna`):
casi siempre es el alarm server de la cámara configurado sin *picture*. La
prueba `device/tests/test_anpr_camera_payload.py` replica el cuerpo byte a
byte y comprueba que los JPG se guardan intactos.

Cada registro es un JSON `<fecha-hora>_<placa|SIN-PLACA>_<uid>.json` más sus
fotos con el mismo prefijo (`…_0-licenseplatepicture.jpg`,
`…_1-detectionpicture.jpg`). `<uid>` es una huella (blake2b, 12 hex) del
`UUID` **completo** del evento: un reintento de la cámara (mismo `UUID`) no
duplica, y dos lecturas cuyos `UUID` solo difieren al final son dos registros
(los registros con uid de 8 hex son del formato anterior y siguen siendo
válidos). **Purga automática** (la corre el forwarder ANPR una vez por hora):
por edad (`captureRetentionDays`, default **15 días**) y por tamaño
(`captureMaxMb`, default 500 MB: al pasarse borra las más viejas aunque no
hayan cumplido la retención, para no llenar la SD). Además, con **menos de
1 GB libre** en el disco se guarda solo el JSON del evento, sin fotos
(`imagesSkipped: "disco lleno"` en el registro y aviso en el log): un disco
lleno tumba la cola SQLite y la escritura de config, y ninguna foto de
diagnóstico vale eso. `captureUnrecognized: false` apaga la bitácora por
completo.

Para dimensionar `captureMaxMb`: una foto de escena de una cámara Hikvision
ANPR pesa típicamente 150–500 KB y el recorte de placa 5–30 KB, así que cada
lectura no reconocida ronda los **300 KB**. La respuesta de `/anpr-captures`
trae `count` y `bytes` (el peso real promedio en ese equipo) y `diskFreeMb`.

**`GET /anpr-captures`** — lista paginada y filtrable, del más nuevo al más
viejo. Query string (todo opcional; un valor mal formado se ignora en vez
de responder `400`):

| Parámetro | Formato | Filtra por |
|---|---|---|
| `date` | `YYYY-MM-DD` | Día (hora local del equipo) |
| `from` / `to` | `HH:MM` | Rango de horas, inclusive (`to` cierra en `HH:MM:59`) |
| `plate` | texto | Subcadena de la placa leída (se normaliza a `[A-Z0-9-]`) |
| `reason` | `unreadable` \| `not_authorized` | Motivo |
| `limit` / `offset` | enteros (`limit` ≤ 500, default 50) | Paginación |

Los filtros de fecha y hora van sobre la hora en que **el equipo recibió** el
evento (la del nombre del archivo), que es la de la cámara salvo reloj
desfasado; `capturedAt` viaja igual en cada registro. La respuesta trae
`total` (cuántos cumplen los filtros), `filters` (los que se aplicaron de
verdad, normalizados) y `days` (cuántos registros hay por día en toda la
bitácora, para que el visor sepa qué fechas tienen algo):

```json
{
  "count": 37, "bytes": 8123456, "retentionDays": 15, "maxMb": 500,
  "diskFreeMb": 9876, "minFreeMb": 1024,
  "total": 12, "limit": 50, "offset": 0,
  "filters": { "date": "20261007", "time_from": "080000", "time_to": "183059" },
  "days": { "2026-10-07": 12, "2026-10-06": 25 },
  "captures": [
    { "name": "20261007-081530_SIN-PLACA_0f3a9c2e4b17.json",
      "receivedAt": "2026-10-07T08:15:31-06:00",
      "capturedAt": "2026-10-07T08:15:30-06:00",
      "licensePlate": null, "vehicleList": "otherlist", "confidenceLevel": 41,
      "cameraName": "Entrada", "sourceIp": "192.168.100.106",
      "reason": "unreadable", "eventUid": "0f3a9c2e-…", "picturesDeclared": 2,
      "images": ["20261007-081530_SIN-PLACA_0f3a9c2e4b17_0-licenseplatepicture.jpg",
                 "20261007-081530_SIN-PLACA_0f3a9c2e4b17_1-detectionpicture.jpg"] }
  ]
}
```

`capturedAt` es la hora del evento según la cámara; `receivedAt`, cuándo lo
recibió el Pi. `images` puede venir vacío si la cámara no adjunta fotos
(revisar en la cámara que el alarm server envíe *picture*).

**`GET /anpr-captures/<archivo>`** devuelve el JPG (`image/jpeg`) o el JSON.
Solo acepta nombres con el formato que genera el propio Pi: cualquier otro
(`../`, otro archivo del repo) responde `404`. El editor (`/admin` → ANPR →
*Bitácora de placas no reconocidas* → **Ver bitácora**) abre la página de la
bitácora dentro del mismo editor (no está en el menú lateral; se vuelve con
*Volver a ANPR*): filtros por fecha (con los días que tienen registros como
accesos directos), rango de horas, placa y motivo; miniaturas con la escena
y el recorte de la placa; y al tocar una, la foto en grande con flechas para
recorrer los resultados. Desde la terminal:
`scp pi@<ip>:/home/pi/aditum-gate/anpr-captures/*.jpg .` (ruta de instalación por defecto).

**`DELETE /anpr-captures`** vacía la bitácora (`{"deleted": n}`). Botón
*Borrar bitácora* del editor.

**`POST /anpr-test`** — para validar la instalación en sitio, desde `/admin` →
**ANPR** → *Probar la conexión con una cámara*:

```json
{ "ip": "192.168.68.64", "user": "admin", "password": "…",
  "action": "CHECK" | "LIST" | "FIND" | "ADD" | "DELETE", "plate": "ABC-123" }
```

`CHECK`, `LIST` y `FIND` son de **solo lectura** (exportan la lista de la cámara
y no escriben nada). `ADD` y `DELETE` sí modifican la lista (idempotentes,
mismos `detail` que `/update-plate`). La placa se normaliza igual que en
producción, así que tecleando `sjb-123` se consulta `SJB123`. Los errores se
devuelven con el mismo código del contrato (`CAMERA_AUTH`,
`CAMERA_UNREACHABLE`, `LIST_FULL`…), que el editor traduce a lenguaje de
instalación.

`CHECK` confirma IP, credenciales y soporte ISAPI, y devuelve cuántas placas
tiene la cámara, su capacidad y una muestra de 5.

**`LIST`** — consultar la allowlist entera de la cámara. No lleva `plate`:

```json
{ "ok": true, "action": "LIST", "total": 412, "capacity": 10000,
  "truncated": false, "plates": ["ABC123", "BFB365", "…"] }
```

`plates` viene normalizada, ordenada y **sin repetir** (una lista cargada a mano
puede tener duplicados); `total` son las placas distintas que hay en la cámara,
no las que se devuelven. Con más de 5000 se devuelven las primeras y
`truncated: true`.

**`FIND`** — saber si UNA placa está cargada. Requiere `plate`:

```json
{ "ok": true, "action": "FIND", "plateNormalized": "ABC123", "found": true,
  "total": 412,
  "match": { "plate": "ABC123", "group": "allowlist",
             "validFrom": "2000-01-01", "validTo": "2046-01-01" } }
```

`match` es `null` cuando `found` es `false`. Devuelve la fila y no solo un
booleano **a propósito**: una placa puede estar cargada en `blacklist` o con la
vigencia vencida, y para el que consulta eso no es lo mismo que estar
autorizada. `group` es `allowlist` (grupo `1` del CSV), `blacklist` (`0`) o el
valor crudo si el firmware usa otro. `total` es cuántas placas tiene la cámara,
para dar contexto a un `found: false`.

Todas las acciones usan el timeout largo del export/import (`ISAPI_SYNC_TIMEOUT`,
30 s de lectura para el export; el import escala con la lista, ver
`import_timeout` en `anpr.py`): la cámara genera el CSV **completo** antes de mandar el primer
byte, así que el tiempo escala con la lista aunque se consulte o cambie una
sola placa (una cámara con ~2600 placas tarda 6–7 s en empezar a responder el
export; `CHECK` completo ~9 s). Con el timeout normal de 2,5 s cualquier lista
grande daba `CAMERA_TIMEOUT` aunque la cámara respondiera bien desde el
navegador. Quien llame a `/anpr-test` debe esperar **≥ 15 s** (el editor local
no pone timeout; un cliente con el `RestTemplate` de 5 s cortaría antes).

Las credenciales se reciben **solo para la prueba**: no se guardan ni se
loguean. El `ip` debe ser de la red privada — sin ese guard el endpoint
convertiría al Pi en un proxy para golpear cualquier host de internet con las
credenciales que le pasen (SSRF). Acepta puerto (`192.168.1.64:8000`).

> **La dirección y las credenciales de las cámaras NO se configuran en el Pi.**
> Viven en Aditum (*Acceso y ANPR* → Cámaras ANPR, tabla `anpr_camera`) y llegan
> en el payload de cada `/update-plate` y `/sync-plates`. Duplicarlas en cada
> equipo sería una segunda fuente de verdad que se desincroniza en cuanto alguien
> cambia una IP. Por eso el filtro de `/anpr-event` es la LAN privada y no una
> lista local: lo que autoriza de verdad no es la IP, es que el endpoint solo
> encola.

> El filtro por IP depende de que nginx pase la IP real: el `location =
> /anpr-event` del template setea `X-Forwarded-For $remote_addr` — con
> `$proxy_add_x_forwarded_for` una cámara podría anteponer una IP falsa a la
> real y saltarse el filtro. Sin ese header, Flask vería `127.0.0.1` en todos
> los eventos (filtro inútil con allowlist vacía, y `403` a todo con
> allowlist configurada).

**Configuración de la cámara** (`Event → Alarm Setting → Alarm Server`) — el
cutover del piloto es exactamente este cambio, y el rollback es revertirlo:

| Campo | Antes (flujo legacy) | Ahora (local-first) |
|---|---|---|
| Destination IP or Host Name | `caseta.aditumcr.com` | **IP local del Pi** (ej. `192.168.68.100`) |
| URL | `/api/aditum-gate-plate-reading/{TOKEN_AES}` | `/anpr-event` |
| Protocol Type | `HTTPS` | `HTTP` |
| Port No. | `443` | `80` |
| ANR | ✅ | ✅ (dejarlo: cubre que el Pi esté caído; la cola del Pi cubre que lo esté internet) |

Ya no hace falta token AES en la URL: el evento no viaja por internet, y el
que lo reenvía a Aditum es el Pi con su token de dispositivo. El endpoint
legacy `/api/aditum-gate-plate-reading/{token}` queda intacto en el backend
durante toda la transición, así que una cámara sin migrar sigue funcionando.

### Pantalla (compatibilidad) y mantenimiento

| Endpoint | Método | Notas |
|---|---|---|
| `/code-accepted/<name>` | GET | Reenvía el estado a la pantalla local y enciende el LED verde 4 s (si hay NeoPixel) |
| `/code-denied/<name>` | GET | ídem con LED rojo 4 s |
| `/wait-for-response/<name>` | GET | ídem con LED amarillo parpadeante hasta el veredicto |
| `/restart` | POST | Reinicia el proceso (PM2 lo relanza) — `{"message": "Restarting"}` |
| `/restart-server` | POST | Reinicia **los dos** procesos PM2 — `{"message": "Restarting services", "processes": [...]}` |
| `/reboot` | POST | Reinicia **el equipo** — `{"message": "Rebooting"}` |

### Los tres reinicios, de menor a mayor

Los tres responden **antes** de ejecutar (~1 s de gracia), así que el `200` no
confirma que el equipo volvió: para eso hay que volver a llamar a `GET /status`.

| | Qué reinicia | Corte de acceso | Cuándo |
|---|---|---|---|
| `POST /restart` | solo este proceso (`aditum-device`) | ~2 s | Releer config, destrabar un lector |
| `POST /restart-server` | `aditum-device` + `aditum-web` | ~3 s | Lo anterior **y** la pantalla colgada |
| `POST /reboot` | el equipo entero | ~40 s | USB que no responde, red trabada — último recurso |

`/restart` no toca `aditum-web`: si lo que está mal es la pantalla del
pedestal, el que sirve es `/restart-server`.

Ninguno confirma el resultado por diseño (el proceso muere antes de poder
contestar). Si el binario necesario no está en el equipo se responde `503`
**sin** reiniciar nada: `{"error": "pm2 no disponible en este equipo"}` o
`{"error": "reboot no disponible en este equipo"}`. Firmware viejo sin estos
endpoints responde `405` / `404`.

`POST /reboot` es una orden remota explícita; no confundirlo con el watchdog
de red (`gpio.watchdog.enabled`), que reinicia el equipo por su cuenta cuando
pierde conectividad y no depende de que nadie llame al API.

## Provisión y rotación del token

**Provisión inicial** (cualquiera de las dos):
1. *Manual*: el técnico escribe `device-token.txt` en el Pi al instalar.
2. *Remota (TOFU)*: apenas se registra el Entry Point en el admin, el backend
   genera el token y hace `PUT /token` (el Pi sin provisionar lo acepta).
   Hacerlo inmediatamente: mientras no haya token el API queda abierto
   (cualquiera que alcance el puerto puede operarlo); provisionar es lo que
   activa el enforcement.

**Rotación en dos fases** (responsabilidad del backend — el Pi mantiene un
solo token vigente): al rotar, guardar `device_token_hash` (viejo) y
`pending_token_hash` (nuevo); hacer `PUT /token`; aceptar ambos hashes hasta
confirmar (próximo `GET /status` exitoso con el nuevo token) y recién
entonces descartar el viejo. Esto cubre el caso del `200` perdido en el
túnel. Rotar ante cualquier sospecha de filtración y al desvincular personal.

**Desprovisionar** (`DELETE /token`): al desvincular o resetear un equipo.
Borra el token con efecto inmediato y reabre la provisión TOFU —
re-provisionar de inmediato o dejar el equipo desvinculado a propósito.

## Modelo de amenaza

- **El Entry Point registrado en Aditum debe ser siempre la URL HTTPS del
  túnel del equipo (Cloudflare; remoteiot en los que no migraron), nunca una
  IP/puerto forwardeado del router del condominio** (eso enviaría el token
  en claro por internet).
- Todo túnel entrega las requests de internet al Pi como `127.0.0.1`: por eso
  no hay bypass por loopback y el filtro de IP de `/anpr-event` rechaza
  loopback. Además el túnel Cloudflare no publica `/anpr-event` (404 en el
  borde).
- Token único por dispositivo: el radio de daño de una filtración es un Pi,
  y se cierra rotando (`PUT /token`) o revocando (`DELETE /token`).
- El backend guarda solo SHA-256 de los tokens; el token nunca va al browser.
- Fuera de alcance deliberadamente (no sobre-ingeniar para este despliegue):
  mTLS, firma HMAC por request, anti-replay con nonce.
- Hardening opcional en el Pi: `ufw` limitando :8080 a localhost (el túnel
  entra por localhost).

## Túnel Cloudflare (Entry Point)

Reemplaza a remoteiot. Cada equipo tiene **su propio túnel** administrado
desde Cloudflare (no hay config del túnel en el Pi):

| | |
|---|---|
| URL | `https://<12 caracteres aleatorios>.<dominio>`, ej. `https://k7q2m9x4ta1c.<dominio>`. **Aleatoria a propósito**: no se deriva del deviceId, así que no se puede adivinar ni recorrer la flota. Un solo nivel de subdominio (el certificado comodín gratis cubre `*.dominio` y además evita que cada subdominio aparezca en los logs públicos de Certificate Transparency). Si una URL se filtra: `gate_tunnel.py create <deviceId> --new-hostname` y actualizar el Entry Point. Es una capa extra: la credencial sigue siendo el token del dispositivo. |
| Identificación | El deviceId solo aparece dentro de la cuenta de Cloudflare: el **túnel** se llama igual que el equipo (`GATE-CR-0034`, marcado como de la flota con metadata `fleet: aditum-gate`) y cada pieza se llama `GATE-CR-0034 · API` o `· SSH` (comentario del DNS y app de Access). `gate_tunnel.py list` da equipo → URL, estado y puerto. |
| Destino en el Pi | `127.0.0.1:80` (código nuevo: nginx → API, `/admin`, pantalla) o `127.0.0.1:8080` (instalaciones viejas, igual que remoteiot). Se cambia sin tocar el Pi: `gate_tunnel.py set-port`. |
| No publicado | `/anpr-event` (404 en Cloudflare: solo lo usan las cámaras desde la LAN). |
| Soporte (SSH) | Una URL aleatoria más por equipo: terminal → `127.0.0.1:22`, **siempre detrás de Cloudflare Access** (login por correo con la política reutilizable `aditum-gate-soporte`; la app de Access se crea antes de publicar la regla). Se abre en el navegador, o desde la Mac con `cloudflared access ssh`. `gate_tunnel.py support <deviceId>` da el enlace y el comando. `doctor.sh` avisa si SSH no escucha en el Pi (no se habilita solo). |
| Escritorio | **No va por el túnel**: es Raspberry Pi Connect (compartir pantalla), en todos los equipos. Los túneles de antes tenían una URL de VNC (`→ 127.0.0.1:5900`); `gate_tunnel.py create` o `set-port` sobre ese equipo borra su regla, su DNS y su app de Access sin cambiar el Entry Point. `scripts/rpi-connect.sh` lo instala si falta (`rpi-connect` con escritorio, `rpi-connect-lite` sin él), lo activa para el usuario y lo actualiza: lo corre bootstrap y, una vez al día, el auto-update. Lo único manual es iniciar sesión una vez por equipo (`rpi-connect signin` como el usuario `pi`; bootstrap lo deja en pendientes). Requiere Bookworm o más nuevo, y compartir pantalla requiere Wayland (en X11 solo queda la shell). `doctor.sh` avisa si no está corriendo. |
| En el Pi | servicio systemd `cloudflared` con el token de ese túnel. Estado en `/admin` → Salud y en `doctor.sh`. |

**Para aditum-jh no cambia nada salvo el Entry Point**: mismos endpoints,
mismos headers de token. Cloudflare corta una request a los 100 s (más que
cualquier operación del API, incluida `/anpr-test`).

**Configuración inicial de Cloudflare (una sola vez por cuenta):**

1. *Zero Trust*: activarlo (plan Free) con un *team name*; el panel de los
   técnicos queda en `https://<team>.cloudflareaccess.com`. En *Settings →
   Authentication → Login methods → Add new* agregar *One-time PIN* (login
   con código por correo). **No viene activado**: sin él la única opción es
   "Cloudflare" (la cuenta del dashboard) y cualquier correo que no esté en
   la política ve "That account does not have access".
2. *Política reutilizable* en *Zero Trust → Access controls → Policies*:
   nombre `aditum-gate-soporte`, acción *Allow*, sesión 8 h, *Include →
   Emails* = los correos de soporte. Quién entra por SSH se administra
   **solo** ahí (agregar o quitar un técnico no toca equipos ni código).
3. *API token* custom en *My Profile → API Tokens* con los permisos de
   [`scripts/gate_tunnel.env.example`](../scripts/gate_tunnel.env.example),
   limitado a la zona del dominio de los equipos (`adtgt.com`).
4. En la Mac del operador, la primera vez que se corre `gate_tunnel.py` pide
   esa API key (sin eco) y la guarda en `~/.config/aditum-gate/cloudflare.env`
   (`chmod 600`). Es lo **único** que hay que configurar: el dominio
   (`adtgt.com`), la política y la cuenta/zona tienen default o se deducen
   del dominio, y no son secretos. **La API key nunca se guarda en el repo,
   en un chat ni en un Pi**: controla túneles, DNS y Access de toda la
   flota. Los Pis solo guardan el token de su propio túnel (bootstrap puede
   recibir la key para crear el túnel desde el Pi: la usa en memoria y la
   descarta, ver abajo). Por eso conviene que la key tenga vencimiento y
   rotarla (*Roll*) si se expone.

**Instalación nueva con `bootstrap.sh`** (todo desde el Pi): la tercera
pregunta es la **API key de Cloudflare** (sin eco). Bootstrap baja el repo,
corre `gate_tunnel.py create <deviceId> --port 80 --json` en el Pi con la
key solo en el entorno de ese proceso (nunca a disco, al log ni a `ps`),
instala `cloudflared` con el token resultante, descarta la key y muestra el
**Entry Point** en el resumen final para registrarlo en Aditum. Si el túnel
de ese deviceId ya existía, conserva sus URLs. También acepta el token de un
túnel ya creado (o `ADITUM_TUNNEL_TOKEN=<token>` sin teclado); Enter lo
omite y re-correr bootstrap con el túnel activo no pregunta.

**Enrolar un equipo ya instalado** (migración, código viejo o nuevo):

1. En la Mac del operador: `python3 scripts/gate_tunnel.py create GATE-CR-0034
   --port 80` (o `--port 8080` si el equipo tiene una instalación vieja).
   Crea el túnel, su URL aleatoria y sus reglas, e imprime la URL (el Entry
   Point) y una línea.
2. En el Pi (Raspberry Pi Connect): pegar esa línea. Instala `cloudflared`
   (`.deb` según la arquitectura, 32 o 64 bits) y lo deja como servicio.
3. Verificar `https://<url del equipo>/status` y cambiar el Entry
   Point en Aditum. Rollback: volver a poner la URL de remoteiot mientras
   ambos túneles convivan.

Para la flota entera: `gate_tunnel.py create-bulk equipos.txt` genera un CSV
(permisos 600, **contiene tokens**) con el Entry Point y la línea de cada
equipo. La línea incluye el token del túnel: es una credencial, no se pega
en tickets ni chats.

## Modelo de datos sugerido en aditum-jh

En la entidad `gate_access` (una por Raspberry):

| Columna | Tipo | Notas |
|---|---|---|
| `device_id` | varchar, unique | ej. `GATE-CR-0034` |
| `entry_point_url` | varchar | URL del túnel (base del API) |
| `device_token_hash` | varchar | SHA-256 del token vigente |
| `pending_token_hash` | varchar null | rotación en dos fases |
| `company_id` | FK opcional | condominio |
| `config_json` | clob | documento completo del schema (lo que se pushea) |
| `config_revision` | int | se incrementa en cada guardado |
| `config_backup` | clob | último `GET /backup` (restaurable tal cual) |
| `backed_up_at` | timestamp | cuándo se tomó el respaldo |
| `last_seen_at` | timestamp | actualizar en cada llamada exitosa |

Pantalla de administración sugerida: editor del JSON validado contra
`config.schema.json`, botón **Aplicar** (`PUT /config` vía servidor),
botones provisionar/rotar/quitar token, botón **Abrir editor del equipo**
(link a `{entry_point_url}/admin`, pestaña nueva), botón **Descargar
respaldo** (`config_backup` como archivo `.json`), badges `provisioned` /
`configSource` / revisión aplicada / last seen.
