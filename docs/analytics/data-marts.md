# Data marts

UrbanMove construye **7 data marts**, uno por dominio, a partir de los eventos del Data Lake. Los
calcula la Lambda `datamart-builder` (`lambdas/datamart-builder/datamart_builder/marts.py`) cada
5 minutos sobre los eventos de `trusted/` de las **últimas 24 h** (solo las particiones
`year/month/day` necesarias).

```mermaid
flowchart LR
  ev["Eventos de dominio<br/>(todos los servicios)"] --> ing["λ datalake-ingest"]
  ing --> raw[("S3 raw/")]
  ing --> trusted[("S3 trusted/<br/>event_type=/year=/month=/day=")]
  ing --> q[("S3 quarantine/<br/>(envelope inválido)")]
  trusted --> mb["λ datamart-builder<br/>rate(5 min)"]
  zones["zones GET /zones<br/>(capacidades)"] -.-> mb
  mb --> ddb[("DynamoDB urbanmove-datamarts<br/>mart + bucket")]
  mb --> cur[("S3 curated/domain=#lt;mart#gt;/<br/>date=/hour=/part.json")]
  ddb --> an["analytics<br/>/analytics/#lt;mart#gt;"] --> dash["dashboard"]
  ddb --> pl["λ relocation-planner"]
  cur --> ath["Athena (opcional)"]
```

- **Dos destinos:** DynamoDB para lecturas rápidas (servicio `analytics`, dashboard,
  `relocation-planner`) y S3 `curated/` en JSON Lines para consultas SQL con Athena
  ([consultas-athena.md](consultas-athena.md)).
- **Idempotente:** cada ejecución recalcula la ventana y sobrescribe las mismas claves (`bucket`);
  repetirla no duplica nada. Las filas caducan a los 7 días (`expires_at`, TTL de DynamoDB).
- **Fila resumen:** cada mart añade una fila `bucket = summary` con los totales de la ventana de
  24 h (top usuarios, rutas frecuentes, órdenes por estado…). La API la devuelve en `summary`.
- **Frescura:** la ejecución se registra en `mart = meta`; `GET /analytics/system-health` marca los
  marts como `stale` si llevan más de 15 min sin construirse (escenario de fallo de la fase 11,
  [fallos.md](../evidencias/fallos.md)).
- **Granularidad:** hora (`hour` = `YYYY-MM-DDTHH`), zona y tipo de vehículo salvo donde se indica.

## Resumen

| Mart | Finalidad | Granularidad (`bucket`) | Eventos de origen | Consumidores |
|---|---|---|---|---|
| `fleet` | Foto de la flota: vehículos por estado | `zona#tipo` (foto actual) | `VehicleStatusChanged` (último estado de cada vehículo) | dashboard, Athena |
| `demand` | Demanda frente a disponibilidad; déficit/exceso | `hora#zona#tipo` | `VehicleReserved`, `ReservationRejected`, `RideStarted` sin reserva + flota + capacidad de zonas | **relocation-planner**, dashboard |
| `reservations` | Reservas, conversión y expiración | `hora#zona#tipo` | `VehicleReserved`, `ReservationConfirmed`, `ReservationCancelled`, `ReservationExpired`, `ReservationRejected`, `RideStarted` | dashboard |
| `rides` | Uso, duración e ingresos (facturación simulada) | `hora#zona origen#tipo` | `RideFinished` | dashboard |
| `maintenance` | Carga del taller y tiempo fuera de servicio | `hora` | `MaintenanceOrderCreated`, `VehicleWithdrawnForMaintenance`, `MaintenanceTaskStarted`, `MaintenanceTaskCompleted`, `VehicleReturnedToService` | dashboard |
| `operations` | Recolocaciones y su retraso | `hora#zona destino#tipo` | `RelocationOrderCreated`, `RelocationOrderStatusChanged`, `RelocationOrderCompleted` | dashboard |
| `users` | Actividad de usuarios | `hora` | `UserRegistered`, `VehicleReserved`, `RideStarted`, `ReservationCancelled` | dashboard |

## Detalle

### `fleet` — flota por estado

- **Campos:** `zone_id`, `vehicle_type`, un contador por estado (`available`, `reserved`, `in_use`,
  `low_battery`, `withdrawn`, `charging`, `repairing`, `ready_for_service`, `retired`), `total`,
  `snapshot_at`.
- **Cómo se calcula:** el builder guarda el último `VehicleStatusChanged` de cada vehículo en
  `mart = vehicle_state` con escrituras condicionales (solo gana un estado más reciente), así que
  la foto no depende de la ventana de 24 h. Se escriben también las combinaciones a cero.
- **Indicador:** vehículos disponibles por zona; vehículos fuera de servicio.

```bash
curl "localhost:8012/analytics/fleet?zone_id=triana" -H "Authorization: Bearer $ADMIN"
```

### `demand` — demanda y disponibilidad

- **Campos:** `reservations`, `rejections`, `rides_started` (sin reserva), `demand_last_hour`,
  `available` (del tipo en la zona), `zone_available`, `capacity`, `status` (`DEFICIT`, `SURPLUS`,
  `OK`), `surplus` (vehículos movibles), `window_start`/`window_end`. La API añade `deficit[]` y
  `surplus[]`.
- **Regla** (`reglas-negocio.md`): `DEFICIT` si hay < 3 disponibles y > 10 intentos en la última
  hora; `SURPLUS` si los disponibles de la zona superan el 50 % de su capacidad.
- **Uso:** `relocation-planner` lee este mart y publica `DemandHotspotDetected` (flujo 11.3,
  [secuencias.md](../architecture/secuencias.md#4-recolocación-flujo-113)).

```bash
curl "localhost:8012/analytics/demand?vehicle_type=BIKE" -H "Authorization: Bearer $ADMIN"
# deficit: [{zone_id: triana, available: 0, demand_last_hour: 11}], surplus: [{zone_id: vegueta, ...}]
```

### `reservations` — reservas

- **Campos:** `reservations`, `confirmed`, `cancelled`, `expired`, `rejected`, `converted`
  (reservas que acabaron en viaje), `unused` (`cancelled + expired`), `expiration_rate`.
  Resumen: `expiration_rate` global y `zones_unused` (zonas con más reservas no usadas).
- **Indicador:** tasa de expiración y de conversión por zona y franja.

### `rides` — viajes

- **Campos:** `rides`, `avg_duration_min`, `avg_distance_km`, `revenue_eur`. Resumen:
  `top_routes` (pares origen → destino más frecuentes), duración media e ingresos totales.
- **Indicador:** viajes por franja, ingresos (facturación simulada) y rutas más usadas.

### `maintenance` — mantenimiento

- **Campos:** `orders_created`, `withdrawn`, `tasks_completed`, `returned_to_service`,
  `avg_out_of_service_min`. Resumen: `orders_by_status` (último estado de cada orden), `reasons`
  (`BATTERY_LOW`, `USAGE`, `INCIDENT`, `MANUAL`) y tiempo medio fuera de servicio.
- **Indicador:** órdenes abiertas/en curso/completadas y minutos fuera de servicio (flujo 11.2,
  paso 6).

### `operations` — recolocación

- **Campos:** `created`, `auto`, `manual`, `completed`, `avg_delay_min` (desde `created_at` hasta
  la entrega). Resumen: `orders_by_status` y retraso medio.
- **Indicador:** órdenes de recolocación por estado y su retraso.

### `users` — usuarios

- **Campos:** `active_users` (distintos con actividad en la hora), `new_users`, `reservations`,
  `rides_started`, `cancellations`. Resumen: `top_users` y `cancellations_by_user`.
- **Indicador:** usuarios activos por período y usuarios más activos.

## Consultas de ejemplo

- **API** (`analytics`, rol ADMIN): `GET /analytics/<mart>?zone_id=&vehicle_type=&from=&to=`
  (formato en [endpoints.md](../api/endpoints.md#analytics)).
- **SQL** (Athena sobre `curated/`): una consulta por mart en
  [consultas-athena.md](consultas-athena.md).

## Capturas

El dashboard muestra los 7 marts y, en cada sección, qué servicios y eventos los alimentan:

| Captura | Contenido |
|---|---|
| [01-dashboard-completo.png](../evidencias/dashboard/01-dashboard-completo.png) | Salud del sistema, `fleet`, `reservations`, `rides`, `maintenance`, `operations`, `users` |
| [02-dashboard-bicis-demanda.png](../evidencias/dashboard/02-dashboard-bicis-demanda.png) | `demand` filtrado a bicis: zona en déficit y zona con exceso |
| [aws/fase-11-dashboard/](../evidencias/aws/fase-11-dashboard/) | Los mismos paneles en AWS tras la prueba de carga |
| [fase-09-analitica-local.md](../evidencias/fase-09-analitica-local.md) | Salida de `datamart-builder`, `relocation-planner` y de `/analytics/*` en local |
