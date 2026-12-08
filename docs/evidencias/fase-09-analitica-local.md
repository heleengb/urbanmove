# Evidencias de la analítica en local (fase 09)

Fecha: 2026-12-08 14:30 UTC · `docker compose up` + LocalStack 4.14 · Lambdas desplegadas con
`DATAMARTS_SCHEDULE="rate(1 minute)" ./scripts/deploy_lambdas_local.sh`.

## Flujo 11.3: demanda → data marts → planificador → orden de recolocación

```console
$ uv run python scripts/seed_fleet.py
Flota: 40 vehículos creados, 0 ya existían.

$ uv run python scripts/simulate_demand.py
5 BIKE disponibles en triana: bike-001, bike-005, bike-009, bike-013, bike-017
Reservas y viajes iniciados en triana: 5
Reservas rechazadas en triana: 8
Viajes terminados en vegueta: 5
Disponibles ahora: triana=0, vegueta=9 (BIKE)
Demanda simulada en triana: 13 intentos (regla: > 10 y < 3 disponibles)
```

Invocación manual de las Lambdas programadas (sin esperar a la programación):

```
datamart-builder   {"demand_hour": "2026-12-08T14", "events_read": 96, "rows_written": 26, "curated_objects": 5, "duration_ms": 8665}
relocation-planner {"published": ["triana"], "cooldown": [], "failed": []}
```

`GET :8012/analytics/demand?vehicle_type=BIKE` (mart `demand`, ventana de la última hora):

| Zona | Disponibles (tipo) | Disponibles (zona) | Capacidad | Demanda | Estado | Excedente |
|---|---:|---:|---:|---:|---|---:|
| triana | 0 | 5 | 20 | 13 | **DEFICIT** | 0 |
| vegueta | 10 | 15 | 15 | 1 | **SURPLUS** | 8 |
| las-canteras | 5 | 10 | 30 | 0 | OK | 0 |
| mesa-y-lopez | 5 | 10 | 25 | 0 | OK | 0 |

`GET :8011/relocation-orders` — orden creada por `relocation` al recibir `DemandHotspotDetected`:

```json
{
  "source_zone_id": "vegueta",
  "target_zone_id": "triana",
  "vehicle_type": "BIKE",
  "quantity": 5,
  "origin": "AUTO",
  "status": "CREATED",
  "created_by": "relocation-planner",
  "hotspot": {"available": 0, "demand_last_hour": 13,
              "window_start": "2026-12-08T13:30:19+00:00", "window_end": "2026-12-08T14:30:19+00:00"}
}
```

`quantity = min(excedente 8, 3 - 0 + 2) = 5`. Al completarla:

```
POST /relocation-orders/{id}/start     -> IN_PROGRESS ['bike-001', 'bike-002', 'bike-005', 'bike-006', 'bike-009']
POST /relocation-orders/{id}/complete  -> COMPLETED delay_min=1
GET  :8008/availability?zone_id=triana&type=BIKE -> ['bike-001', 'bike-002', 'bike-005', 'bike-006', 'bike-009']
```

Siguiente ejecución: triana ya tiene 5 bicis, el planificador no publica nada
(`{"published": [], "cooldown": [], "failed": []}`).

## Resto de marts tras la demo

```
reservations  totals {reservations: 6, cancelled: 1, expired: 0, rejected: 8, converted: 5, unused: 1}
              zones_unused [{zone_id: vegueta, unused: 1}]
rides         totals {rides: 5, revenue_eur: 3.0}
              top_routes [{origin_zone_id: triana, destination_zone_id: vegueta, rides: 5}]
users         totals {new_users: 14, reservations: 6, rides_started: 5, cancellations: 1}; active_users 6
operations    totals {created: 1, auto: 1, manual: 0, completed: 1}; orders_by_status {COMPLETED: 1}; avg_delay_min 1
fleet         totals {available: 40, total: 40}
```

## `GET :8012/analytics/system-health`

```
status=ok  services_up=12  services_down=0  dlq_messages=0  (10 DLQ)
datamarts: last_build_at=2026-12-08T14:31:06Z  age_minutes=0.0  stale=False  events_read=110  duration_ms=741
```
