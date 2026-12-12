# UrbanMove

Sistema distribuido de movilidad urbana (bicicletas y patinetes eléctricos) basado en
microservicios, funciones Lambda, eventos y una capa analítica (Data Lake + data marts).

Proyecto final de **Computación en la Nube** — Grado en Ingeniería Informática, ULPGC.

## Estructura del repositorio

```
libs/common/          Utilidades compartidas: envelope de eventos, logging JSON, correlation id
services/<servicio>/  Un microservicio por carpeta (FastAPI + Dockerfile + tests)
lambdas/<nombre>/     Funciones Lambda (paquete Python + tests)
apps/                 Clientes: app de usuarios, app de mantenimiento, dashboard
infra/terraform/      Infraestructura AWS como código (EC2 + ALB, DynamoDB, EventBridge/SQS, Lambdas, S3/Glue/Athena)
infra/localstack/     Inicialización del entorno local (tablas, bus, bucket, semillas)
scripts/aws-lab/      Laboratorios manuales con AWS CLI
docs/                 Arquitectura, ADRs, contratos de API y de eventos
```

## Requisitos

- Docker + Docker Compose
- [uv](https://docs.astral.sh/uv/) (gestor de paquetes Python)
- AWS CLI v2 y Terraform (solo para desplegar en AWS)

## Arranque local

```bash
docker compose up --build
```

Levanta LocalStack (S3, DynamoDB, EventBridge, SQS, SNS, Lambda emulados) y los
microservicios. El script `infra/localstack/init/ready.d/01-bootstrap.sh` crea
automáticamente el bucket del Data Lake, el bus `urbanmove-bus`, las tablas DynamoDB
y los datos semilla.

| Servicio | URL | Documentación API |
|---|---|---|
| zones | http://localhost:8001 | http://localhost:8001/docs |
| identity | http://localhost:8002 | http://localhost:8002/docs |
| profiles | http://localhost:8003 | http://localhost:8003/docs |
| reservations | http://localhost:8004 | http://localhost:8004/docs |
| rides | http://localhost:8005 | http://localhost:8005/docs |
| history | http://localhost:8006 | http://localhost:8006/docs |
| inventory | http://localhost:8007 | http://localhost:8007/docs |
| availability | http://localhost:8008 | http://localhost:8008/docs |
| telemetry | http://localhost:8009 | http://localhost:8009/docs |
| maintenance | http://localhost:8010 | http://localhost:8010/docs |
| relocation | http://localhost:8011 | http://localhost:8011/docs |
| analytics | http://localhost:8012 | http://localhost:8012/docs |
| app-users | http://localhost:8501 | — |
| app-maintenance | http://localhost:8502 | — |
| dashboard | http://localhost:8503 | — |
| LocalStack | http://localhost:4566 | — |

Usuario administrador local: `admin@urbanmove.es` / `admin12345` (configurable con `ADMIN_PASSWORD`).

Prueba rápida del flujo de eventos (registro → `UserRegistered` → perfil e historial):

```bash
curl -X POST localhost:8002/auth/register -H 'Content-Type: application/json' \
  -d '{"email":"ana@urbanmove.es","name":"Ana","password":"secreto123"}'
TOKEN=$(curl -s -X POST localhost:8002/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"ana@urbanmove.es","password":"secreto123"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
curl localhost:8003/profiles/<user_id> -H "Authorization: Bearer $TOKEN"
```

### Flota de prueba

Con el entorno levantado, `scripts/seed_fleet.py` registra 40 vehículos (20 bicis y 20 patinetes,
`bike-001`…, `scooter-001`…) repartidos en las 4 zonas, usando el admin local. Es idempotente:
si los vehículos ya existen no se duplican. `inventory` publica `VehiclePurchased` y
`availability` los deja `AVAILABLE` en su zona en un par de segundos.

```bash
uv run python scripts/seed_fleet.py                      # opciones: --bikes N --scooters N
curl "localhost:8008/availability?zone_id=triana" -H "Authorization: Bearer $TOKEN"
```

Flujo completo: `GET :8008/availability?zone_id=triana` → `POST :8004/reservations`
(`{"vehicle_id"}`) → `POST :8005/rides` (`{"vehicle_id", "reservation_id"}`) →
`POST :8005/rides/{id}/finish` (`{"destination_zone_id": "vegueta"}`) →
`GET :8008/vehicles/{id}/status` muestra `AVAILABLE` en `vegueta`.

### Telemetría y mantenimiento

`telemetry` mantiene batería, km y usos de cada vehículo a partir de los eventos (un viaje de
10 min gasta un 5 % en bici y un 10 % en patinete). `scripts/simulate_telemetry.py` baja la
batería de N vehículos aleatorios para la demo, y `GET :8009/telemetry/alerts` los muestra:

```bash
uv run python scripts/simulate_telemetry.py -n 3          # o --vehicle bike-001 --battery 8
curl localhost:8009/telemetry/alerts -H "Authorization: Bearer $ADMIN"
```

Flujo de mantenimiento (token MAINTENANCE o ADMIN), todo en `:8010/maintenance-orders`:
`POST /` (`{"vehicle_id": "bike-001", "reasons": ["BATTERY_LOW"]}`) → `POST /{id}/withdraw`
(vehículo `WITHDRAWN`) → `POST /{id}/tasks` (`{"type": "CHARGE"}`, vehículo `CHARGING`) →
`POST /{id}/tasks/{task_id}/complete` (`READY_FOR_SERVICE`) → `POST /{id}/return-to-service`
(`{"zone_id": "triana"}`, vehículo `AVAILABLE`). Después `GET :8009/telemetry/bike-001` muestra
la batería al 100 % y `GET :8006/history/vehicles/bike-001` todo el ciclo.

Con la Lambda `maintenance-detector` desplegada (ver [Lambdas](#lambdas)) las órdenes se crean
solas: `simulate_telemetry.py` baja la batería → `TelemetryReported` → la Lambda publica
`VehicleBatteryLow` → `maintenance` abre la orden (`origin=AUTO`) y `availability` pasa el
vehículo a `LOW_BATTERY`:

```bash
uv run python scripts/simulate_telemetry.py --vehicle bike-001 --battery 8
curl "localhost:8010/maintenance-orders?vehicle_id=bike-001" -H "Authorization: Bearer $ADMIN"
curl localhost:8008/vehicles/bike-001/status -H "Authorization: Bearer $ADMIN"   # LOW_BATTERY
```

### Recolocación

`relocation` (`:8011/relocation-orders`) crea órdenes a mano o al recibir `DemandHotspotDetected`
(lo publica `relocation-planner`, ver [Analítica](#analítica-y-recolocación-automática)). Una orden
abierta por zona destino. Para probarlo sin el planificador, publicar el evento a mano en el bus
local (`event_id` debe ser un UUID para que el Data Lake no lo mande a `quarantine/`):

```bash
AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_DEFAULT_REGION=us-east-1   aws --endpoint-url http://localhost:4566 events put-events --entries '[{
    "EventBusName": "urbanmove-bus", "Source": "urbanmove.relocation-planner",
    "DetailType": "DemandHotspotDetected",
    "Detail": "{\"event_id\":\"5f0c8a52-6f7e-4d0a-9a51-0c1d2e3f4a5b\",\"event_type\":\"DemandHotspotDetected\",\"schema_version\":\"1.0\",\"timestamp\":\"2026-12-02T10:00:00+00:00\",\"source\":\"urbanmove.relocation-planner\",\"correlation_id\":\"demo-hotspot\",\"data\":{\"target_zone_id\":\"vegueta\",\"source_zone_id\":\"las-canteras\",\"vehicle_type\":\"BIKE\",\"available\":1,\"demand_last_hour\":14,\"suggested_quantity\":2,\"window_start\":\"2026-12-02T09:00:00+00:00\",\"window_end\":\"2026-12-02T10:00:00+00:00\"}}"
  }]'
curl localhost:8011/relocation-orders -H "Authorization: Bearer $ADMIN"     # orden AUTO CREATED
```

Después: `POST /{id}/assign` (opcional) → `POST /{id}/start` (retira hasta `quantity` bicis
`AVAILABLE` de `las-canteras`, `WITHDRAWN`) → `POST /{id}/complete` (quedan `AVAILABLE` en
`vegueta`; `delay_min` desde la creación). `POST /{id}/cancel` de una orden en curso devuelve los
vehículos a la zona origen. Orden manual: `POST /relocation-orders` con
`{"source_zone_id", "target_zone_id", "vehicle_type", "quantity"}`.

### Analítica y recolocación automática

La Lambda **`datamart-builder`** (cada 5 min) lee de `trusted/` los eventos de las últimas 24 h y
recalcula 7 data marts (`users`, `reservations`, `rides`, `fleet`, `maintenance`, `operations`,
`demand`) por zona, hora y tipo. Los escribe en DynamoDB `urbanmove-datamarts` (lecturas rápidas) y
en `s3://…/curated/domain=<mart>/date=/hour=/part.json` (Athena). **`relocation-planner`** (cada
5 min) lee el mart `demand` y, si una zona tiene < 3 disponibles y > 10 intentos en la última hora,
publica `DemandHotspotDetected` con la zona de mayor exceso como origen (como mucho uno por zona cada
15 min). El servicio **`analytics`** (`:8012`, rol ADMIN) expone los marts al dashboard:
`/analytics/fleet`, `/demand`, `/reservations`, `/rides`, `/maintenance`, `/operations`, `/users` (filtros
`zone_id`, `vehicle_type`, `from`, `to`) y `/analytics/system-health` (salud de cada servicio, mensajes
en las DLQ y antigüedad de los data marts).

**Flujo 11.3 paso a paso** (demanda → orden de recolocación automática):

```bash
docker compose up -d --build --wait
./scripts/deploy_lambdas_local.sh                  # las 5 Lambdas (en Windows: ver Notas)
uv run python scripts/seed_fleet.py                # 40 vehículos, 5 bicis por zona
uv run python scripts/simulate_demand.py           # triana se queda sin bicis, vegueta acumula
```

`simulate_demand.py` crea usuarios de prueba que reservan y usan las 5 bicis de triana, otros 8 que
intentan reservarlas (rechazadas: demanda insatisfecha) y termina los viajes en vegueta. Después, en
lugar de esperar a la programación de 5 min, invocar las Lambdas a mano:

```bash
export AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_DEFAULT_REGION=us-east-1
aws --endpoint-url http://localhost:4566 lambda invoke --function-name datamart-builder /dev/stdout
aws --endpoint-url http://localhost:4566 lambda invoke --function-name relocation-planner /dev/stdout
# {"published": ["triana"], ...}
curl "localhost:8012/analytics/demand?vehicle_type=BIKE" -H "Authorization: Bearer $ADMIN"  # triana DEFICIT, vegueta SURPLUS
curl localhost:8011/relocation-orders -H "Authorization: Bearer $ADMIN"                     # orden AUTO vegueta -> triana
curl -X POST localhost:8011/relocation-orders/<order_id>/start    -H "Authorization: Bearer $ADMIN"
curl -X POST localhost:8011/relocation-orders/<order_id>/complete -H "Authorization: Bearer $ADMIN"
```

También se puede acortar la programación: `DATAMARTS_SCHEDULE="rate(1 minute)" ./scripts/deploy_lambdas_local.sh`.
Escenario de fallo: `FAIL_MODE=true ./scripts/deploy_lambdas_local.sh datamart-builder` (el builder
falla, los marts dejan de actualizarse y `/analytics/system-health` los marca `stale`).
Evidencias en `docs/evidencias/fase-09-analitica-local.md`.

Parar y borrar el entorno: `docker compose down`.

## App de usuarios

App web en Streamlit (estilo terminal) en **http://localhost:8501**, incluida en `docker compose up`.
Cubre el flujo completo del usuario: registro/login, vehículos disponibles por zona con mapa,
reserva con cuenta atrás, confirmar/cancelar, iniciar y finalizar viaje (duración y coste) e
historial de reservas, viajes y eventos. Cada acción muestra su `correlation_id`.

```bash
uv run python scripts/seed_fleet.py           # necesita vehículos para reservar
URBANMOVE_E2E=1 uv run pytest apps/users      # flujo completo pulsando la app contra los servicios
uv run streamlit run apps/users/users_app/app.py   # ejecutarla fuera de Docker (URLs localhost)
```

Capturas en `docs/evidencias/app-usuarios/`.

## App de mantenimiento

App web en Streamlit (mismo estilo terminal) en **http://localhost:8502** (en AWS,
`<URL del ALB>/mantenimiento`), para el personal con rol `MAINTENANCE` (o `ADMIN`). Cubre los
flujos 11.2 y 11.3:

| Pantalla | Qué permite |
|---|---|
| Alertas | Vehículos con batería baja, uso excesivo o incidencias (`/telemetry/alerts`), si ya tienen orden, y vehículos por estado (`/vehicles?status=`) |
| Órdenes de mantenimiento | Listar y filtrar, crear manual, asignar, retirar, iniciar/completar tareas (recarga, reparación, revisión), reincorporar eligiendo zona, cancelar |
| Incidencias | Listar (abiertas/resueltas) y registrar |
| Recolocación | Órdenes automáticas (`relocation-planner`) o manuales: asignar → iniciar → completar, cancelar |
| Flota | Resumen por zona y estado, ficha de un vehículo (estado, telemetría, activo, órdenes e historial), registrar compras, inventario |
| Personal (ADMIN) | Alta de técnicos y administradores (`POST /auth/staff`) |

Cada acción muestra su `correlation_id`. Para la demo, entrar con el admin local o crear un
técnico desde *Personal*.

```bash
uv run python scripts/seed_fleet.py
uv run python scripts/simulate_telemetry.py          # alertas de batería baja
URBANMOVE_E2E=1 uv run pytest apps/maintenance       # flujos 11.2 y 11.3 pulsando la app
uv run streamlit run apps/maintenance/maintenance_app/app.py   # fuera de Docker
```

Capturas en `docs/evidencias/app-mantenimiento/`.

## Documentación

| Documento | Contenido |
|---|---|
| [docs/architecture/c4-contexto.md](docs/architecture/c4-contexto.md) | C4 nivel 1: actores, apps, sistemas externos simulados, límites |
| [docs/architecture/c4-contenedores.md](docs/architecture/c4-contenedores.md) | C4 nivel 2: servicios, Lambdas, tablas, bus, colas, Data Lake; despliegue en AWS y en local |
| [docs/architecture/c4-componentes.md](docs/architecture/c4-componentes.md) | C4 nivel 3: componentes de `reservations` y `rides` |
| [docs/architecture/secuencias.md](docs/architecture/secuencias.md) | Secuencias de reserva, inicio de viaje, retirada por mantenimiento y recolocación |
| [docs/architecture/servicios.md](docs/architecture/servicios.md) | Catálogo de servicios, propiedad de datos, dependencias síncronas |
| [docs/architecture/estados.md](docs/architecture/estados.md) | Máquinas de estado y transiciones T1–T15 |
| [docs/api/endpoints.md](docs/api/endpoints.md) · [docs/api/openapi/](docs/api/openapi/) | Contratos REST (resumen y OpenAPI exportado) |
| [docs/events/catalogo.md](docs/events/catalogo.md) · [docs/events/asyncapi.yaml](docs/events/asyncapi.yaml) | Contratos de eventos (tabla y AsyncAPI 3.0) |
| [docs/analytics/data-marts.md](docs/analytics/data-marts.md) | Los 7 data marts: finalidad, granularidad, fuentes y consultas |
| [docs/adr/](docs/adr/) | Decisiones de arquitectura |

Regenerar los OpenAPI tras cambiar una API: `uv run python scripts/export_openapi.py` (el CI lo comprueba).

## Lambdas

| Lambda | Cola de entrada | Qué hace |
|---|---|---|
| `reservation-expiry` | `reservation-expiry` (retraso = TTL de reserva) | Llama a `POST /reservations/{id}/expire` |
| `datalake-ingest` | `datalake-ingest` (todos los eventos) | Escribe en S3 `raw/`, `trusted/` o `quarantine/` |
| `maintenance-detector` | `maintenance-detector` (`TelemetryReported`, `IncidentReported`) | Publica `VehicleBatteryLow` / `VehicleMaintenanceRequired` (umbrales `BATTERY_LOW_THRESHOLD`, `USES_BEFORE_REVISION`) |
| `datamart-builder` | programada `rate(5 minutes)` | Recalcula los 7 data marts (DynamoDB `urbanmove-datamarts` + S3 `curated/`) |
| `relocation-planner` | programada `rate(5 minutes)` | Publica `DemandHotspotDetected` para zonas en déficit (antirrebote 15 min) |

```bash
./scripts/package_lambda.sh --all     # genera build/lambdas/<nombre>.zip (python3.13, x86_64)
./scripts/deploy_lambdas_local.sh     # crea/actualiza las Lambdas en LocalStack y sus colas
```

Para la demo de expiración, usar un TTL corto en ambos lados:

```bash
RESERVATION_TTL_SECONDS=60 docker compose up -d
RESERVATION_TTL_SECONDS=60 ./scripts/deploy_lambdas_local.sh
```

Consultar el Data Lake local:

```bash
AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_DEFAULT_REGION=us-east-1 \
  aws --endpoint-url http://localhost:4566 s3 ls --recursive s3://urbanmove-datalake-local/trusted/
```

## Dashboard operativo

App Streamlit en **http://localhost:8503** (en AWS, `<URL del ALB>/dashboard`), solo para
administradores. Lee únicamente de `analytics` y muestra: salud del sistema (servicios, DLQs,
antigüedad de los data marts), flota por estado y zona, reservas y viajes por hora/zona/tipo, zonas
con déficit o exceso, órdenes de mantenimiento y recolocación, y usuarios. Filtros de zona, tipo y
ventana temporal, autorrefresco opcional, y cada sección indica qué servicios y eventos la alimentan.

```bash
URBANMOVE_E2E=1 uv run pytest apps/dashboard    # con el entorno y datos de simulate_demand.py
```

Capturas en `docs/evidencias/dashboard/`.

## Escenarios de fallo y prueba de carga

```bash
uv run python scripts/fallos/history_caido.py      # history caído: los eventos esperan en su cola
uv run python scripts/fallos/datamarts_caido.py    # Lambda de data marts falla: reintentos, DLQ, redrive
URL=$(terraform -chdir=infra/terraform output -raw alb_url)
uv run --with locust locust -f tests/load/locustfile.py --host "$URL" --headless -u 60 -r 5 -t 8m
```

Si LocalStack usa otro puerto, exportar `LOCALSTACK_URL` (p. ej. `http://localhost:4567`).
Resultados y explicación de qué evita la propagación de cada fallo en
[`docs/evidencias/fallos.md`](docs/evidencias/fallos.md).

## Observabilidad en AWS

`infra/terraform/observability.tf` crea en CloudWatch: métricas de negocio a partir de los logs JSON
(reservas creadas/rechazadas, viajes finalizados, órdenes), eventos procesados/fallidos y logs
`ERROR` por servicio; 34 alarmas (mensajes en cualquier DLQ, servicios no sanos en el ALB, errores
de Lambda, 5xx, eventos fallidos, sin instancias); y el panel **`urbanmove`** con todo lo anterior,
CPU del Auto Scaling Group y los últimos errores con su `correlation_id`. Para recibir las alarmas
por correo: `-var alarm_email=tu@correo`.

## Despliegue en AWS (Academy)

Infraestructura en `infra/terraform/` ([ADR-0004](docs/adr/0004-despliegue-ec2-autoscaling-compose.md)):
imágenes en ECR; un **Auto Scaling Group de EC2** (2 × `t3.small`, máx. 3, escalado por CPU) donde
cada instancia ejecuta todos los servicios con Docker Compose; un ALB con un target group y una regla
por prefijo de ruta para cada servicio; DynamoDB, EventBridge + SQS/DLQ por consumidor, secretos en
SSM y logs en CloudWatch. Las 5 Lambdas (`lambdas.tf`): las de SQS con *event source mapping*
(lotes de 10, fallo parcial, concurrencia máxima 5) y las programadas con una regla `rate(5 minutes)`
y DLQ de invocación asíncrona. Data Lake en S3 (`datalake.tf`: cifrado SSE-S3, sin acceso público,
`raw/` a Glacier IR a los 30 días) catalogado en Glue con *partition projection* y consultable con
Athena (workgroup `urbanmove`, consultas de ejemplo en
[docs/analytics/consultas-athena.md](docs/analytics/consultas-athena.md)). El Learner Lab no permite
Glue, así que el catálogo y Athena solo se crean con `-var enable_athena=true` en una cuenta normal.
Sin NAT Gateway; todo con `LabRole`/`LabInstanceProfile`.
(ECS no está disponible en el Learner Lab: ver [ADR-0003](docs/adr/0003-despliegue-ecs-fargate.md).)

Requisitos: **Learner Lab** de AWS Academy arrancado (los laboratorios de los módulos de un curso
tienen aún menos permisos), credenciales de *AWS Details > AWS CLI* en `~/.aws/credentials`,
Docker y Terraform.

```bash
./scripts/deploy.sh        # ECR -> imágenes -> zips de Lambdas -> terraform apply -> smoke test (~15 min)
./scripts/roll_instances.sh  # (lo llama deploy.sh) renueva las instancias con la plantilla nueva
./scripts/smoke_aws.sh     # salud de cada servicio, rutas, flujo por eventos, Data Lake y Lambdas
./scripts/destroy.sh       # destruye todo y comprueba que no queda nada de pago
```

Tras desplegar, la URL del ALB abre la app de usuarios. Para cargar la flota:

```bash
URL=$(terraform -chdir=infra/terraform output -raw alb_url)
IDENTITY_URL=$URL INVENTORY_URL=$URL \
  ADMIN_PASSWORD=$(terraform -chdir=infra/terraform output -raw admin_password) \
  uv run python scripts/seed_fleet.py
# Demo de recolocación automática en AWS
IDENTITY_URL=$URL AVAILABILITY_URL=$URL RESERVATIONS_URL=$URL RIDES_URL=$URL \
  ADMIN_PASSWORD=$(terraform -chdir=infra/terraform output -raw admin_password) \
  uv run python scripts/simulate_demand.py
aws lambda invoke --function-name datamart-builder /dev/stdout     # o esperar 5 min
aws lambda invoke --function-name relocation-planner /dev/stdout
```

El escenario de fallo del builder se activa con
`terraform -chdir=infra/terraform apply -var datamart_builder_fail_mode=true` (reintentos de la
invocación asíncrona y, después, mensaje en la DLQ `datamart-builder-dlq`).

**Coste estimado** con todo encendido: ~0,08 $/h (2 × `t3.small` ≈ 0,042 $/h, ALB ≈ 0,025 $/h,
IPs públicas ≈ 0,01 $/h; DynamoDB, SQS, EventBridge y SSM son casi gratis con este volumen).
**Destruir siempre al terminar.** Para pausar sin destruir:
`terraform -chdir=infra/terraform apply -var instances=0` (el ALB sigue costando).

## Desarrollo

```bash
uv sync --all-packages     # instala dependencias de todo el monorepo
uv run pytest              # tests de todos los servicios
uv run ruff check .        # análisis estático
uv run ruff format .       # formato
```

Para ejecutar un servicio fuera de Docker contra LocalStack:

```bash
AWS_ENDPOINT_URL=http://localhost:4566 AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test \
AWS_DEFAULT_REGION=us-east-1 uv run --package zones uvicorn zones.main:app --reload --port 8001
```

## Convenciones

- **Una tabla por servicio.** Ningún servicio accede a la base de datos de otro.
- **Eventos** con envelope común (`libs/common/urbanmove_common/events.py`):
  `event_id`, `event_type`, `schema_version`, `timestamp`, `source`, `correlation_id`, `data`.
- **Correlation id** en la cabecera `X-Correlation-ID`; se propaga a logs y eventos.
- **Health checks**: `/health` (liveness, incluye estado del consumidor de eventos) y `/ready` (readiness).
- **Consumidores de eventos**: los servicios que consumen eventos lo hacen desde su propia cola SQS
  en un hilo del mismo contenedor (`ENABLE_CONSUMER`), con reintentos y DLQ.
- **Autenticación**: JWT emitido por `identity`; llamadas internas con token de rol `SERVICE`.
- **Logs** en JSON por stdout, consultables con CloudWatch Logs Insights.

## CI

`.github/workflows/ci.yml` ejecuta en cada push/PR: ruff (lint + formato), pytest y
build + smoke test de la imagen Docker de cada servicio.

## Notas

- **SELinux (Fedora/RHEL):** los volúmenes del compose usan la opción `:z` y LocalStack usa
  `security_opt: label=disable` para poder lanzar Lambdas a través de `docker.sock`.
- **Windows sin `aws` ni `zip`:** ejecutar `deploy_lambdas_local.sh` dentro de un contenedor en la
  red del compose: `MSYS_NO_PATHCONV=1 docker run --rm --network urbanmove_default -v "$(pwd -W):/repo" -w /repo -e LOCALSTACK_URL=http://localstack:4566 -e UV_PROJECT_ENVIRONMENT=/tmp/venv python:3.13-slim bash -c "apt-get update -qq && apt-get install -y -qq zip && pip install -q awscli uv && ./scripts/deploy_lambdas_local.sh"`.
- **Puerto de LocalStack ocupado** (otro proyecto): `LOCALSTACK_PORT=4567 docker compose up -d` y
  `LOCALSTACK_URL=http://localhost:4567 ./scripts/deploy_lambdas_local.sh`.
- **LocalStack:** se usa `4.14.0` porque las versiones `2026.x` requieren
  `LOCALSTACK_AUTH_TOKEN` (ver `.env.example`).
- **Credenciales:** nunca se versionan. AWS Academy se configura en `~/.aws/credentials`.

## Equipo

Cristian Tomás Vega Appelqvist ([@Pegasos2005](https://github.com/Pegasos2005)) y
Helen González Báez ([@heleengb](https://github.com/heleengb)).
Reparto y calendario en [docs/planificacion.md](docs/planificacion.md); encargo detallado de cada
fase en [docs/fases/](docs/fases/README.md).
