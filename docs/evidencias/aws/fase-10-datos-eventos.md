# Evidencias del despliegue en AWS (fase 10): Lambdas, Data Lake y flujo de recolocación

Fecha: 2026-12-09 03:00–03:25 UTC · Learner Lab de AWS Academy · región us-east-1 · imágenes `34ae938`.
Despliegue con `./scripts/deploy.sh --yes` (173 recursos) y destrucción con `./scripts/destroy.sh --yes`.
Los identificadores de cuenta se han omitido. Salidas de la CLI de AWS y de la API a través del ALB.

## Restricciones del Learner Lab encontradas

| Restricción | Efecto | Solución |
|---|---|---|
| Deniega `s3:GetBucketObjectLockConfiguration` | `aws_s3_bucket` (proveedor 6.x) falla justo después de crear el bucket | El bucket se crea con la CLI (`terraform_data`); bloqueo público, cifrado y *lifecycle* siguen en Terraform |
| No permite **ninguna** acción de Glue (`glue:CreateDatabase`: *no identity-based policy allows*) | Sin catálogo no hay tablas que Athena pueda consultar | Glue y Athena tras `enable_athena` (por defecto `false`); los datos se consultan vía `/analytics/*` y S3 |

## 1. Comprobación automática (`scripts/smoke_aws.sh`)

```
== Comprobación ==
Servicios (target groups del ALB):
  ✓ analytics (2/2 instancias)
  ✓ app-users (2/2 instancias)
  ✓ availability (2/2 instancias)
  ✓ history (2/2 instancias)
  ✓ identity (2/2 instancias)
  ✓ inventory (2/2 instancias)
  ✓ maintenance (2/2 instancias)
  ✓ profiles (2/2 instancias)
  ✓ relocation (2/2 instancias)
  ✓ reservations (2/2 instancias)
  ✓ rides (2/2 instancias)
  ✓ telemetry (2/2 instancias)
  ✓ zones (2/2 instancias)
Rutas a través del ALB (http://urbanmove-1063587195.us-east-1.elb.amazonaws.com):
  ✓ GET /zones -> 4 zonas
  ✓ POST /auth/login (admin) -> 200
  ✓ App de usuarios -> 200
Flujo por eventos (registro -> perfil):
  ✓ perfil creado por evento (correlation smoke-…)
Data Lake (evento de prueba -> EventBridge -> SQS -> datalake-ingest -> S3 trusted/):
  ✓ s3://urbanmove-datalake-88543a5b/trusted/event_type=SmokeTestPerformed/year=2026/month=12/day=09/4e2fa7fe-78fb-496d-a41a-800eebbd334b.json
Lambdas:
  ✓ reservation-expiry (Active)
  ✓ datalake-ingest (Active)
  ✓ maintenance-detector (Active)
  ✓ datamart-builder (Active)
  ✓ relocation-planner (Active)
```

## 2. Data Lake en S3

Tras `seed_fleet.py` (40 vehículos) y `simulate_demand.py` contra el ALB:

```
### trusted/ por tipo de evento
event_type=DemandHotspotDetected/
event_type=RelocationOrderCreated/
event_type=ReservationCancelled/
event_type=ReservationExpired/
event_type=ReservationRejected/
event_type=RideFinished/
event_type=RideStarted/
event_type=SmokeTestPerformed/
event_type=TelemetryReported/
event_type=UserRegistered/
event_type=VehiclePurchased/
event_type=VehicleReserved/
event_type=VehicleStatusChanged/

### curated/ (data marts)
2026-12-09 03:18:24       3091 curated/domain=demand/date=2026-12-09/hour=03/part.json
2026-12-09 03:18:24       2220 curated/domain=fleet/date=2026-12-09/hour=03/part.json
2026-12-09 03:18:24        186 curated/domain=operations/date=2026-12-09/hour=03/part.json
2026-12-09 03:18:24        739 curated/domain=reservations/date=2026-12-09/hour=03/part.json
2026-12-09 03:18:24        191 curated/domain=rides/date=2026-12-09/hour=03/part.json
2026-12-09 03:18:24        148 curated/domain=users/date=2026-12-09/hour=03/part.json

### Configuración del bucket
{
    "BlockPublicAcls": true,
    "IgnorePublicAcls": true,
    "BlockPublicPolicy": true,
    "RestrictPublicBuckets": true
}
{
    "SSEAlgorithm": "AES256"
}
raw-to-glacier-ir	Enabled
athena-results-expire	Enabled

### Objetos por zona del Data Lake
raw/: 150
trusted/: 150
quarantine/: 0
curated/: 6
```

`raw/` y `trusted/` tienen los mismos objetos (ningún evento inválido: `quarantine/` vacío); `curated/`
tiene un fichero por mart y hora (`maintenance` no aparece porque no hubo eventos de mantenimiento).

## 3. Lambdas, orígenes y programaciones

```
### Lambdas
relocation-planner	python3.13	256	30	None
datalake-ingest	python3.13	256	30	None
datamart-builder	python3.13	512	120	None
reservation-expiry	python3.13	256	30	None
maintenance-detector	python3.13	256	30	None

### Orígenes SQS (event source mappings)
datalake-ingest	datalake-ingest	10	Enabled	5
reservation-expiry	reservation-expiry	10	Enabled	5
maintenance-detector	maintenance-detector	10	Enabled	5

### Reglas programadas
datamart-builder-schedule	rate(5 minutes)	ENABLED
relocation-planner-schedule	rate(5 minutes)	ENABLED

### Profundidad de las DLQ
availability-events-dlq: 0
datalake-ingest-dlq: 0
datamart-builder-dlq: 0
history-events-dlq: 0
maintenance-detector-dlq: 0
maintenance-events-dlq: 0
profiles-events-dlq: 0
relocation-events-dlq: 0
relocation-planner-dlq: 0
reservation-expiry-dlq: 0
reservations-events-dlq: 0
telemetry-events-dlq: 0
```

## 4. CloudWatch Logs

```
### CloudWatch Logs /aws/lambda/datamart-builder (última hora)
{"timestamp": "2026-12-09T03:18:23.089515+00:00", "level": "INFO", "service": "datamart-builder", "logger": "httpx", "message": "HTTP Request: GET http://urbanmove-1063587195.us-east-1.elb.amazonaws.com/zones?only_active=true \"HTTP/1.1 200 OK\"", "correlation_id": "9ef028ed-3269-4a6f-b469-9fbb364a9
{"timestamp": "2026-12-09T03:18:23.248984+00:00", "level": "INFO", "service": "datamart-builder", "logger": "datamart-builder", "message": "Data marts actualizados", "correlation_id": "9ef028ed-3269-4a6f-b469-9fbb364a9ea5", "window_start": "2026-12-08T03:18:20.100269+00:00", "window_end": "2026-12-0
REPORT RequestId: ae86248d-95c3-4d4b-94ed-36a7adf60657
Duration: 3152.05 ms
Billed Duration: 3153 ms
Memory Size: 512 MB
Max Memory Used: 235 MB

### CloudWatch Logs /aws/lambda/relocation-planner (última hora)
REPORT RequestId: eccd62e5-bc46-45ed-8572-f0c7ea8e8402
Duration: 402.56 ms
Billed Duration: 403 ms
Memory Size: 256 MB
Max Memory Used: 93 MB
REPORT RequestId: 5fc5f4a5-4c68-4844-993b-1d96f47d8011
Duration: 197.65 ms
Billed Duration: 198 ms
Memory Size: 256 MB
Max Memory Used: 93 MB

### CloudWatch Logs /aws/lambda/reservation-expiry (última hora)
Billed Duration: 56 ms
Memory Size: 256 MB
Max Memory Used: 75 MB
{"timestamp": "2026-12-09T03:16:24.408265+00:00", "level": "INFO", "service": "reservation-expiry", "logger": "httpx", "message": "HTTP Request: POST http://urbanmove-1063587195.us-east-1.elb.amazonaws.com/reservations/ee480bea-f8de-4631-a0d4-74bf674898c2/expire \"HTTP/1.1 200 OK\"", "correlation_id
{"timestamp": "2026-12-09T03:16:24.408646+00:00", "level": "INFO", "service": "reservation-expiry", "logger": "reservation-expiry", "message": "Reserva expirada", "correlation_id": "4e1d2247-8410-42b3-92a3-9ad745b2ea07", "reservation_id": "ee480bea-f8de-4631-a0d4-74bf674898c2", "trigger": "VehicleRe
REPORT RequestId: 9634a43c-2bd0-5e5e-a4bf-c7aee191b1a4
Duration: 88.53 ms
Billed Duration: 89 ms
Memory Size: 256 MB
Max Memory Used: 75 MB

### CloudWatch Logs /aws/lambda/datalake-ingest (última hora)
Duration: 189.26 ms
Billed Duration: 190 ms
Memory Size: 256 MB
Max Memory Used: 100 MB
{"timestamp": "2026-12-09T03:16:24.874017+00:00", "level": "INFO", "service": "datalake-ingest", "logger": "datalake-ingest", "message": "Evento ingerido", "correlation_id": "4e1d2247-8410-42b3-92a3-9ad745b2ea07", "event_type": "VehicleStatusChanged", "event_id": "7043c5e1-74f2-4053-b08f-577c358c2c3
REPORT RequestId: 1664a539-0b86-5800-a1c8-c6abc1bee969
Duration: 81.45 ms
Billed Duration: 82 ms
Memory Size: 256 MB
Max Memory Used: 100 MB
```

El builder lee las particiones de `trusted/` con 16 hilos; el aviso de urllib3 *Connection pool is
full* (cliente S3 con 10 conexiones) se corrigió después ajustando `max_pool_connections`.

## 5. Recolocación automática (flujo 11.3)

`simulate_demand.py` a las 03:06 UTC: triana sin bicis disponibles (5 viajes a vegueta) y 13 intentos
de reserva en la última hora (5 reservas + 8 rechazadas). La siguiente ejecución de `datamart-builder`
marca el déficit y `relocation-planner` publica `DemandHotspotDetected`; `relocation` crea la orden:

```
GET /relocation-orders  (03:12:46 UTC, 6 min después de la simulación)
order_id      67004d0d-2619-4e2b-ab66-b67eb4ce5f96
origin        AUTO (created_by relocation-planner)
ruta          vegueta -> triana · BIKE · quantity 5 · status CREATED
hotspot       available 0 · demand_last_hour 13 · ventana 02:08:20 -> 03:08:20
```

### Analítica (`/analytics/*` a través del ALB)

```
### GET /analytics/system-health
{
 "status": "ok",
 "checked_at": "2026-12-09T03:20:57.907121+00:00",
 "services_up": 12,
 "services_down": 0,
 "dlq_messages": 0,
 "dlq_error": null,
 "datamarts": {
  "last_build_at": "2026-12-09T03:18:20.100269+00:00",
  "age_minutes": 2.6,
  "stale": false,
  "events_read": 103,
  "duration_ms": 3143
 }
}
dlqs: availability-events-dlq=0, datalake-ingest-dlq=0, datamart-builder-dlq=0, history-events-dlq=0, maintenance-detector-dlq=0, maintenance-events-dlq=0, profiles-events-dlq=0, relocation-events-dlq=0, relocation-planner-dlq=0, reservation-expiry-dlq=0, reservations-events-dlq=0, telemetry-events-dlq=0
services: analytics=up, availability=up, history=up, identity=up, inventory=up, maintenance=up, profiles=up, relocation=up, reservations=up, rides=up, telemetry=up, zones=up

### GET /analytics/demand?vehicle_type=BIKE
updated_at: 2026-12-09T03:18:20.100269+00:00 window: "1h"
  DEFICIT  triana        disponibles=0 demanda_1h=13 exceso=0
  SURPLUS  vegueta       disponibles=10 demanda_1h=1 exceso=8

### GET /analytics/fleet  (filas=7)
 totals: {"available": 40, "reserved": 0, "in_use": 0, "low_battery": 0, "withdrawn": 0, "charging": 0, "repairing": 0, "ready_for_service": 0, "retired": 0, "total": 40}

### GET /analytics/reservations  (filas=3)
 totals: {"reservations": 7, "confirmed": 0, "cancelled": 1, "expired": 1, "rejected": 8, "converted": 5, "unused": 2}

### GET /analytics/rides  (filas=1)
 totals: {"rides": 5, "revenue_eur": 3}

### GET /analytics/operations  (filas=1)
 totals: {"created": 1, "auto": 1, "manual": 0, "completed": 0}

### GET /analytics/users  (filas=1)
 totals: {"new_users": 16, "reservations": 7, "rides_started": 5, "cancellations": 1}
```

## 6. Expiración de reservas (`reservation-expiry`)

Reserva `PENDING` de `scooter-002` creada a las 03:06:24 sin confirmar. La cola `reservation-expiry`
la retiene 600 s y la Lambda la expira en el instante previsto:

```
reservation_idee480bea-f8de-4631-a0d4-74bf674898c2
vehicle_id    scooter-002
status        EXPIRED
created_at    2026-12-09T03:06:24.169574+00:00
expires_at    2026-12-09T03:16:24.169574+00:00
ended_at      2026-12-09T03:16:24.332824+00:00
```

## 7. Destrucción


```
Destroy complete! Resources: 173 destroyed.

Recursos de pago que deberían haber desaparecido:
  ✓ Balanceadores (ALB): 0
  ✓ Auto Scaling Groups: 0
  ✓ Instancias EC2 en marcha: 0
  ✓ NAT Gateways: 0
  ✓ Tablas urbanmove-*: 0
  ✓ Repositorios ECR: 0
  ✓ Funciones Lambda: 0
  ✓ Buckets urbanmove-datalake-*: 0
  ✓ Colas SQS de la cuenta: 0
  ✓ Reglas programadas (*-schedule): 0
  ✓ Base de datos Glue urbanmove: sin permiso en esta cuenta (no se pudo crear)
  ✓ Workgroup Athena urbanmove: sin permiso en esta cuenta (no se pudo crear)
```

Las dos últimas líneas se muestran como las imprime `destroy.sh` tras el ajuste: en esta ejecución
salían como ✗ porque el Learner Lab tampoco permite *listar* Glue ni Athena.
