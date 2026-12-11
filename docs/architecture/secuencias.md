# Diagramas de secuencia

Cuatro flujos del enunciado (4.2): **reserva**, **inicio de viaje**, **retirada por
mantenimiento** y **recolocación**. Flechas continuas = llamadas HTTP síncronas; flechas
discontinuas = eventos (EventBridge → cola SQS del consumidor). Todas las llamadas llevan el
`X-Correlation-ID` de la petición original, que viaja en el envelope de cada evento.

`availability` es el único que cambia el estado de un vehículo, siempre con **una escritura
condicional** en DynamoDB ([ADR-0001](../adr/0001-availability-dueno-del-estado.md)), y publica
`VehicleStatusChanged` tras cada transición (se omite en los diagramas para no repetirlo; lo
consumen `history` y `datalake-ingest`).

## 1. Reserva

Código: `services/reservations/reservations/main.py::create_reservation`,
`services/availability/availability/main.py::hold`, `lambdas/reservation-expiry/`.

```mermaid
sequenceDiagram
  autonumber
  actor U as Usuario
  participant APP as app-users
  participant RS as reservations
  participant AV as availability
  participant BUS as EventBridge
  participant Q as SQS reservation-expiry<br/>(retraso 600 s)
  participant EXP as λ reservation-expiry
  participant H as history / datalake-ingest

  U->>APP: Reservar bike-042
  APP->>RS: POST /reservations {vehicle_id} (JWT USER)
  RS->>RS: UserLock.acquire(user_id) — una reserva activa
  alt ya tiene reserva activa
    RS-->>APP: 409 Ya tienes una reserva activa
  end
  RS->>AV: POST /vehicles/bike-042/hold {reservation_id, user_id} (SERVICE)
  AV->>AV: update_item IF status = AVAILABLE → RESERVED (T2)
  alt vehículo no disponible
    AV-->>RS: 409 VEHICLE_NOT_AVAILABLE
    RS->>RS: libera UserLock
    RS--)BUS: ReservationRejected (demanda insatisfecha)
    RS-->>APP: 409 Vehículo no disponible
  else availability no responde
    AV--xRS: timeout (tras reintentos)
    RS->>RS: libera UserLock
    RS-->>APP: 503
  end
  AV-->>RS: 200 {vehicle_type, zone_id, status: RESERVED}
  RS->>RS: put_item reserva PENDING, expires_at = ahora + 10 min
  RS--)BUS: VehicleReserved
  RS-->>APP: 201 PENDING
  BUS--)Q: VehicleReserved
  BUS--)H: VehicleReserved
  Note over Q,EXP: el mensaje se entrega cuando vence el TTL
  Q--)EXP: VehicleReserved
  EXP->>RS: POST /reservations/{id}/expire (SERVICE)
  alt sigue PENDING/CONFIRMED y expires_at ≤ ahora
    RS->>RS: update IF status IN (PENDING, CONFIRMED) → EXPIRED
    RS--)BUS: ReservationExpired
    BUS--)AV: ReservationExpired → RESERVED → AVAILABLE (T3)
  else ya consumida, cancelada o renovada
    RS-->>EXP: 200 sin cambios (idempotente)
  end
```

- **Concurrencia:** dos usuarios reservando el mismo vehículo llegan a `hold`; la escritura
  condicional deja pasar solo a uno y el otro recibe 409.
- **Compensación:** si falla el `put_item` de la reserva tras el `hold`, `reservations` publica
  `ReservationCancelled` (`reason=COMPENSATION`) para que `availability` libere el vehículo.
- `POST /reservations/{id}/confirm` renueva `expires_at` y publica `ReservationConfirmed`, que
  programa otra expiración en la misma cola.

## 2. Inicio (y fin) de viaje

Código: `services/rides/rides/main.py::start_ride` / `finish_ride`,
`services/availability/availability/main.py::start_use`.

```mermaid
sequenceDiagram
  autonumber
  actor U as Usuario
  participant APP as app-users
  participant RD as rides
  participant AV as availability
  participant ZN as zones
  participant BUS as EventBridge
  participant RS as reservations
  participant TE as telemetry
  participant H as history / datalake-ingest

  U->>APP: Iniciar viaje con la reserva
  APP->>RD: POST /rides {vehicle_id, reservation_id}
  RD->>RD: UserLock.acquire(user_id) — un viaje en curso
  RD->>RD: put_item viaje STARTING
  RD->>AV: POST /vehicles/{id}/start-use {ride_id, user_id, reservation_id}
  AV->>AV: update_item IF (RESERVED AND reservation_id, user_id coinciden)<br/>OR AVAILABLE → IN_USE (T4/T5)
  alt 409 (no disponible / RESERVATION_MISMATCH) o 503
    AV-->>RD: error
    RD->>RD: borra el viaje STARTING y libera UserLock
    RD-->>APP: 409 / 503
  end
  AV-->>RD: 200 {vehicle_type, zone_id}
  RD->>RD: update IF STARTING → IN_PROGRESS (origin_zone_id)
  RD--)BUS: RideStarted
  RD-->>APP: 201 IN_PROGRESS
  BUS--)RS: RideStarted → reserva CONSUMED
  BUS--)H: RideStarted

  Note over U,H: … el usuario circula …

  U->>APP: Finalizar en Vegueta
  APP->>RD: POST /rides/{id}/finish {destination_zone_id}
  RD->>ZN: GET /zones/vegueta
  alt zones caído
    ZN--xRD: timeout
    Note right of RD: degradación: zone_validated = false
  end
  RD->>RD: duración (min ↑), coste (pricing.py), IN_PROGRESS → FINISHED
  RD--)BUS: RideFinished
  RD-->>APP: 200 {duration_min, cost_eur}
  BUS--)AV: RideFinished → IN_USE → AVAILABLE en vegueta (T6)<br/>o LOW_BATTERY si hay alerta pendiente (T7)
  BUS--)TE: RideFinished → resta batería, suma km y usos → TelemetryReported
  BUS--)H: RideFinished
```

## 3. Retirada por mantenimiento (flujo 11.2)

Código: `lambdas/maintenance-detector/`, `services/maintenance/maintenance/main.py`
(`make_handlers`, `withdraw_vehicle`, `start_task`, `complete_task`, `return_to_service`),
`apps/maintenance/maintenance_app/app.py` (página *Órdenes de mantenimiento*).

```mermaid
sequenceDiagram
  autonumber
  participant IOT as Flota IoT (simulada)
  participant TE as telemetry
  participant BUS as EventBridge
  participant DET as λ maintenance-detector
  participant AV as availability
  participant MT as maintenance
  actor T as Técnico (app-maintenance)
  participant H as history / datalake-ingest

  IOT->>TE: POST /telemetry/bike-007 {battery_pct: 8}
  TE--)BUS: TelemetryReported
  BUS--)DET: TelemetryReported
  DET->>DET: battery_pct < BATTERY_LOW_THRESHOLD (20)
  DET--)BUS: VehicleBatteryLow
  BUS--)AV: AVAILABLE → LOW_BATTERY (T8), ya no reservable
  BUS--)MT: VehicleLock.acquire(vehicle) → orden OPEN (origin AUTO)<br/>(si ya hay una abierta, añade el motivo)
  MT--)BUS: MaintenanceOrderCreated

  T->>MT: GET /maintenance-orders?status=OPEN (pantalla Alertas / Órdenes)
  T->>MT: POST /maintenance-orders/{id}/assign
  T->>MT: POST /maintenance-orders/{id}/withdraw
  MT->>AV: POST /vehicles/bike-007/transition {to: WITHDRAWN, reason: MAINTENANCE, related_id: order_id}
  AV->>AV: IF status IN (AVAILABLE, LOW_BATTERY, READY_FOR_SERVICE) → WITHDRAWN (T9)
  alt 409 (p. ej. IN_USE)
    AV-->>MT: 409
    MT-->>T: 409 VEHICLE_TRANSITION_REJECTED (la orden no avanza)
  end
  AV-->>MT: 200
  MT->>MT: orden → IN_PROGRESS
  MT--)BUS: VehicleWithdrawnForMaintenance

  T->>MT: POST /maintenance-orders/{id}/tasks {type: CHARGE}
  MT->>AV: transition → CHARGING (T11)
  MT--)BUS: MaintenanceTaskStarted
  T->>MT: POST /maintenance-orders/{id}/tasks/{task_id}/complete
  MT->>AV: transition → READY_FOR_SERVICE (T12)
  MT--)BUS: MaintenanceTaskCompleted
  BUS--)TE: batería al 100 %

  T->>MT: POST /maintenance-orders/{id}/return-to-service {zone_id: vegueta}
  MT->>AV: transition → AVAILABLE, zone_id = vegueta (T13)
  MT->>MT: orden → COMPLETED, out_of_service_min
  MT--)BUS: VehicleReturnedToService
  BUS--)TE: incidencias abiertas → RESOLVED
  BUS--)H: todo el ciclo en /history/vehicles/bike-007 y en el Data Lake
```

- Cada llamada a `transition` es **idempotente por `related_id`** (`order_id`): si `maintenance`
  falla después de que `availability` aplicara el cambio, repetir la acción es seguro.
- Con una avería, el camino es el mismo pero empieza en `POST /incidents` (app de usuarios o de
  mantenimiento) → `IncidentReported` → `VehicleMaintenanceRequired {reason: INCIDENT}`.

## 4. Recolocación (flujo 11.3)

Código: `lambdas/datamart-builder/`, `lambdas/relocation-planner/`,
`services/relocation/relocation/main.py` (`make_handlers`, `start_order`, `complete_order`),
`apps/maintenance/maintenance_app/app.py` (página *Recolocación*).

```mermaid
sequenceDiagram
  autonumber
  participant SCH as Regla programada<br/>EventBridge rate(5 min)
  participant MB as λ datamart-builder
  participant S3 as S3 Data Lake
  participant DM as DynamoDB urbanmove-datamarts
  participant PL as λ relocation-planner
  participant BUS as EventBridge
  participant RL as relocation
  participant AV as availability
  actor T as Técnico (app-maintenance)
  participant H as history / datalake-ingest

  SCH->>MB: invocación programada
  MB->>S3: lee trusted/ (ventana de 24 h)
  MB->>DM: escribe 7 marts (demand incluido)
  MB->>S3: escribe curated/domain=demand/…
  SCH->>PL: invocación programada
  PL->>DM: lee mart demand (si no está stale)
  PL->>PL: triana BIKE: available < 3 y demanda > 10 → DEFICIT<br/>vegueta: SURPLUS → origen
  PL->>DM: marca antirrebote (escritura condicional, 15 min)
  PL--)BUS: DemandHotspotDetected {target: triana, source: vegueta, suggested_quantity}
  BUS--)RL: ZoneLock.acquire(triana) → orden CREATED (origin AUTO)
  RL--)BUS: RelocationOrderCreated

  T->>RL: GET /relocation-orders?status=CREATED
  T->>RL: POST /relocation-orders/{id}/assign
  RL--)BUS: RelocationOrderStatusChanged (→ ASSIGNED)
  T->>RL: POST /relocation-orders/{id}/start
  RL->>RL: claim_start (evita dos inicios a la vez)
  RL->>AV: GET /availability?zone_id=vegueta&type=BIKE
  loop hasta quantity vehículos
    RL->>AV: POST /vehicles/{id}/transition {to: WITHDRAWN, reason: RELOCATION} (T10)
    alt 409 (reservado entretanto)
      AV-->>RL: 409 → se prueba el siguiente
    end
  end
  RL->>RL: orden → IN_PROGRESS (vehicle_ids)
  RL--)BUS: RelocationOrderStatusChanged (→ IN_PROGRESS)
  T->>RL: POST /relocation-orders/{id}/complete
  loop cada vehículo retirado
    RL->>AV: transition {to: AVAILABLE, zone_id: triana} (T14)
  end
  RL->>RL: orden → COMPLETED, delay_min
  RL--)BUS: RelocationOrderCompleted
  BUS--)H: historial + Data Lake → el siguiente builder actualiza demand y operations
```

- Si no hay vehículos disponibles en el origen, `start` devuelve 409 `NO_VEHICLES_AVAILABLE` y la
  orden sigue en `CREATED`/`ASSIGNED`.
- Cancelar una orden `IN_PROGRESS` devuelve los vehículos retirados a la zona origen (T14).
- Si el mart lleva más de 15 min sin construirse (`datamart-builder` caído), el planificador no
  publica nada: no decide con datos viejos ([evidencia](../evidencias/fallos.md)).
