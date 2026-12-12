# C4 · Nivel 3 — Componentes de `reservations` y `rides`

Los dos servicios críticos del flujo de usuario. Los dos siguen la misma estructura: un módulo
`main.py` (API, eventos y orquestación) y un `repository.py` (DynamoDB), apoyados en
`libs/common/urbanmove_common`.

## reservations

```mermaid
flowchart TB
  client["App de usuarios"]
  lexp["Lambda reservation-expiry"]
  qres[["SQS reservations-events<br/>(RideStarted)"]]
  av["availability"]
  bus{{"EventBridge"}}
  tbl[("urbanmove-reservations")]

  subgraph svc["Servicio reservations (contenedor FastAPI)"]
    app["<b>App y middleware</b><br/>service.create_app: /health, /ready,<br/>X-Correlation-ID, logs JSON, 503"]
    auth["<b>Autenticación</b><br/>auth.require_roles(USER / SERVICE),<br/>ensure_self_or_admin"]
    router["<b>Router</b> main.py<br/>POST /reservations · GET /reservations[/:id]<br/>POST /:id/confirm · /:id/cancel · /:id/expire"]
    lock["<b>Bloqueo de usuario</b><br/>locks.UserLock (clave USERLOCK + user_id)<br/>una reserva activa por usuario"]
    repo["<b>Repositorio</b> repository.py<br/>ReservationRepository: create, finish,<br/>confirm con ConditionExpression"]
    avc["<b>Cliente de availability</b><br/>clients.AvailabilityClient.hold<br/>timeouts + reintentos"]
    pub["<b>Publicador</b><br/>events.build_event + EventPublisher<br/>(publish tras persistir)"]
    cons["<b>Consumidor</b><br/>consumer.EventConsumer +<br/>make_handlers: RideStarted → CONSUMED"]
  end

  client --> app --> auth --> router
  lexp -->|"POST /:id/expire (SERVICE)"| app
  router --> lock --> repo
  router --> avc -->|"POST /vehicles/:id/hold"| av
  router --> repo --> tbl
  router --> pub -->|"VehicleReserved, ReservationConfirmed,<br/>ReservationCancelled, ReservationExpired,<br/>ReservationRejected"| bus
  qres --> cons --> repo
```

| Componente | Código | Responsabilidad |
|---|---|---|
| App y middleware | `urbanmove_common.service.create_app` | `/health`, `/ready` (ping a la tabla), correlation id en la petición, logs JSON, `DependencyUnavailable` → 503, arranque del consumidor |
| Autenticación | `urbanmove_common.auth` | Valida el JWT; `USER` crea, el propio usuario (o `ADMIN`) consulta/confirma/cancela, `SERVICE` expira |
| Router | `reservations/main.py` (`create_reservation`, `confirm_reservation`, `cancel_reservation`, `expire_reservation`) | Orquesta: bloqueo → `hold` → persistir → publicar. Si falla `hold`, libera el bloqueo y publica `ReservationRejected`; si falla la escritura, **compensa** con `ReservationCancelled` (libera el vehículo) |
| Bloqueo de usuario | `urbanmove_common.locks.UserLock` | Escritura condicional `attribute_not_exists`; recupera bloqueos huérfanos |
| Repositorio | `reservations/repository.py` | Transiciones `PENDING → CONFIRMED / CANCELLED / EXPIRED / CONSUMED` con `ConditionExpression` sobre el estado (idempotente: `expire` dos veces es un no-op) |
| Cliente de availability | `urbanmove_common.clients.AvailabilityClient` | `hold` con token `SERVICE`; 409 → `VehicleNotAvailable`, red caída → `DependencyUnavailable` |
| Publicador | `urbanmove_common.events` | Envelope común con `event_id` y `correlation_id` heredado; un fallo al publicar se registra y no deshace la reserva |
| Consumidor | `make_handlers` + `EventConsumer("reservations-events")` | `RideStarted` con `reservation_id` → `CONSUMED` (también desde `EXPIRED`: si se cruzan, gana el viaje) |

## rides

```mermaid
flowchart TB
  client["App de usuarios"]
  av["availability"]
  zn["zones"]
  bus{{"EventBridge"}}
  tbl[("urbanmove-rides")]

  subgraph svc["Servicio rides (contenedor FastAPI)"]
    app["<b>App y middleware</b><br/>service.create_app"]
    auth["<b>Autenticación</b><br/>require_roles(USER), ensure_self_or_admin"]
    router["<b>Router</b> main.py<br/>POST /rides · POST /rides/:id/finish<br/>GET /rides[/:id]"]
    lock["<b>Bloqueo de usuario</b><br/>locks.UserLock<br/>un viaje en curso por usuario"]
    repo["<b>Repositorio</b> repository.py<br/>RideRepository: STARTING → IN_PROGRESS → FINISHED<br/>con ConditionExpression"]
    pricing["<b>Tarifas</b> pricing.py<br/>billable_minutes, ride_cost,<br/>estimated_distance_km"]
    avc["<b>Cliente de availability</b><br/>AvailabilityClient.start_use"]
    znc["<b>Cliente de zones</b><br/>ZonesClient.get_zone<br/>(degradable)"]
    pub["<b>Publicador</b><br/>EventPublisher"]
  end

  client --> app --> auth --> router
  router --> lock --> repo --> tbl
  router --> avc -->|"POST /vehicles/:id/start-use"| av
  router --> znc -.->|"GET /zones/:id"| zn
  router --> pricing
  router --> pub -->|"RideStarted, RideFinished"| bus
```

| Componente | Código | Responsabilidad |
|---|---|---|
| Router | `rides/main.py` (`start_ride`, `finish_ride`) | Inicio: bloqueo → viaje `STARTING` → `start-use` → `IN_PROGRESS` → `RideStarted`. Si `start-use` falla se borra el viaje y se libera el bloqueo: **nunca hay un vehículo `IN_USE` sin viaje**. Fin: duración, coste y `RideFinished` |
| Bloqueo de usuario | `UserLock` | Un viaje en curso por usuario |
| Repositorio | `rides/repository.py` | Cambios de estado condicionales; `finish` solo desde `IN_PROGRESS` |
| Tarifas | `rides/pricing.py` | Desbloqueo + precio por minuto según tipo (`reglas-negocio.md`), minutos redondeados hacia arriba |
| Cliente de availability | `AvailabilityClient.start_use` | Con o sin `reservation_id` (T4/T5); 409 si el vehículo no está libre o la reserva no coincide |
| Cliente de zones | `ZonesClient` | Valida la zona de destino; si `zones` no responde, el viaje termina igual con `zone_validated=false` (degradación) |
| Publicador | `EventPublisher` | `RideFinished` lo consumen availability (libera el vehículo en la zona de destino, T6/T7), telemetry (batería, km, usos), history y datalake-ingest |

`rides` no consume eventos: toda su entrada es síncrona.

Las secuencias completas de ambos flujos están en [secuencias.md](secuencias.md).
