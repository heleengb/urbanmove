# Microservicios, propiedad de datos y dependencias

## Visión general

```mermaid
flowchart LR
  subgraph Clientes
    UA[App usuarios<br/>web Streamlit]
    MA[App mantenimiento<br/>web Streamlit]
    DB[Dashboard<br/>web Streamlit]
  end

  subgraph Microservicios
    ID[identity]
    PR[profiles]
    ZN[zones]
    IN[inventory]
    AV[availability]
    TE[telemetry]
    RS[reservations]
    RD[rides]
    MT[maintenance]
    RL[relocation]
    HI[history]
    AN[analytics]
  end

  BUS{{EventBridge<br/>urbanmove-bus}}

  subgraph Lambdas
    L1[reservation-expiry]
    L2[maintenance-detector]
    L3[datalake-ingest]
    L4[datamart-builder]
    L5[relocation-planner]
  end

  subgraph Analítica
    S3[(S3 Data Lake<br/>raw / trusted / curated)]
    DM[(Data marts)]
  end

  UA --> ID & PR & ZN & AV & RS & RD & HI
  MA --> ID & ZN & IN & AV & TE & MT & RL & HI
  DB --> AN

  RS -- hold síncrono --> AV
  RD -- start-use síncrono --> AV
  RD -. valida destino .-> ZN
  MT -- transiciones --> AV
  RL -- transiciones --> AV

  ID & IN & AV & TE & RS & RD & MT & RL --> BUS
  BUS --> PR & AV & TE & MT & RL & HI
  BUS --> L1 & L2 & L3
  L1 --> RS
  L2 --> BUS
  L3 --> S3
  L4 --> S3 & DM
  L5 --> DM
  L5 --> BUS
  AN --> DM
```

Reparto completo en [planificacion.md](../planificacion.md).

Cada flecha desde `BUS` hacia un consumidor pasa por **una cola SQS propia con DLQ**
(ver [ADR-0002](../adr/0002-eventbridge-sqs-por-consumidor.md)).

## Catálogo de microservicios

| Servicio | Responsabilidad | Responsable |
|---|---|---|
| **identity** | Registro de credenciales, login, emisión de JWT y roles (`USER`, `MAINTENANCE`, `ADMIN`) | Tomás |
| **profiles** | Datos personales y preferencias. No emite tokens ni gestiona sesiones | Tomás |
| **zones** | Zonas de operación, capacidad, restricciones de aparcamiento, coordenadas | Tomás |
| **inventory** | Activos físicos (tipo, modelo, fecha de compra, estado administrativo) y **adquisiciones** | Helen |
| **availability** | **Único dueño del estado operativo** de cada vehículo y de su zona actual. Valida todas las transiciones | Helen |
| **telemetry** | Batería, km, usos desde la última revisión e **incidencias** reportadas | Helen |
| **reservations** | Crear, confirmar, cancelar y expirar reservas | Tomás |
| **rides** | Inicio y fin de viaje, duración, zonas y coste preliminar | Tomás |
| **maintenance** | Órdenes de mantenimiento: retirada, recarga, reparación, revisión y reincorporación | Helen |
| **relocation** | Órdenes de recolocación entre zonas y su ciclo de vida | Helen |
| **history** | Histórico de reservas, viajes, incidencias y mantenimiento, construido solo a partir de eventos | Tomás |
| **analytics** | Consultas agregadas sobre los data marts; alimenta el dashboard | Helen |

### Fusiones justificadas (permitidas por la sección 4.1 del enunciado)

- **inventory + adquisiciones:** una adquisición es el alta de un activo en el inventario. Separarlas
  obligaría a una transacción distribuida para algo que es una sola escritura. Se mantiene el evento
  `VehiclePurchased` para que analítica y disponibilidad reaccionen igual que con un servicio independiente.
- **telemetry + incidencias:** ambas son *señales sobre el estado físico* del vehículo y alimentan al
  mismo consumidor (`maintenance-detector`). Ninguna de las dos es un servicio cuya fusión prohíba el enunciado.

Las **notificaciones** se plantean como ampliación (Lambda suscrita a eventos → SNS), no como microservicio.

## Propiedad de datos

Cada tabla tiene **un único servicio dueño**. Ningún otro servicio lee ni escribe en ella; el resto
accede vía API o eventos.

| Servicio | Tabla DynamoDB | Entidad principal | Clave |
|---|---|---|---|
| identity | `urbanmove-identity` | Credenciales y rol | `pk` = `USER#<user_id>` (+ ítem `EMAIL#<email>` para la unicidad del email) |
| profiles | `urbanmove-profiles` | Perfil de usuario | `user_id` |
| zones | `urbanmove-zones` | Zona | `zone_id` |
| inventory | `urbanmove-inventory` | Vehículo (activo) | `vehicle_id` |
| availability | `urbanmove-availability` | Estado operativo del vehículo | `vehicle_id` (+ GSI `zone-index`: `zone_id` + `status`) |
| telemetry | `urbanmove-telemetry` | Lectura actual del vehículo | `vehicle_id` |
| telemetry | `urbanmove-incidents` | Incidencia | `incident_id` (+ GSI `vehicle-index`: `vehicle_id` + `created_at`) |
| telemetry | `urbanmove-telemetry-processed` | Eventos ya aplicados (restar batería no es idempotente) | `event_id` (TTL) |
| reservations | `urbanmove-reservations` | Reserva (+ bloqueo `USERLOCK#<user_id>`: una activa por usuario) | `reservation_id` (+ GSI `user-index`) |
| rides | `urbanmove-rides` | Viaje (+ bloqueo `USERLOCK#<user_id>`: uno en curso por usuario) | `ride_id` (+ GSI `user-index`) |
| maintenance | `urbanmove-maintenance` | Orden de mantenimiento (+ bloqueo `VEHICLELOCK#<vehicle_id>`: una abierta por vehículo) | `order_id` (+ GSI `vehicle-index`) |
| relocation | `urbanmove-relocation` | Orden de recolocación (+ bloqueo `ZONELOCK#<zone_id>`: una activa por zona destino) | `order_id` |
| history | `urbanmove-history` | Entrada de historial | `entity_key` (`USER#id`/`VEHICLE#id`) + `sk` (`timestamp#event_id`) (+ GSI `correlation-index`) |
| analytics | `urbanmove-datamarts` (escrita por `datamart-builder`, leída por `analytics` y `relocation-planner`) | Agregados por mart, estado de flota y marcas del planificador | `mart` + `bucket` (TTL) |

Los bloqueos (`libs/common/urbanmove_common/locks.py`) viven en la tabla del propio servicio, con un
prefijo propio en la clave (`USERLOCK#`, `VEHICLELOCK#`, `ZONELOCK#`), y se adquieren con una escritura condicional. El resto de consumidores
son idempotentes por diseño (escrituras condicionales sobre el estado o claves deterministas con
`event_id`), así que no necesitan tabla de `processed_events`.

El **Data Lake** (S3) pertenece a la capa analítica: lo escribe solo `datalake-ingest` y lo lee solo
`datamart-builder` / Athena. Ningún microservicio lo usa como base de datos transaccional.

## Dependencias síncronas

Solo se usan llamadas síncronas cuando el usuario necesita la respuesta en el momento y hay una
garantía que cumplir. Todas tienen *timeout* (2 s conexión / 5 s lectura) y reintentos acotados.

| Llamante | Llamado | Operación | Si el llamado falla |
|---|---|---|---|
| reservations | availability | `hold` (reservar vehículo) | 503 al usuario; no se crea la reserva |
| rides | availability | `start-use` | 503; no empieza el viaje |
| rides | zones | validar zona de destino | **Degradación:** el viaje se finaliza igualmente con `zone_validated=false` |
| maintenance | availability | retirar / tarea / reincorporar | 503; la orden no avanza |
| relocation | availability | listar disponibles, mover vehículos | 503; la orden no avanza |
| reservation-expiry (Lambda) | reservations | `expire` | Reintento SQS → DLQ |
| dashboard | analytics, `/health` de servicios | lectura | Se muestra el indicador como "sin datos" |

Todo lo que es **consecuencia** de una acción (liberar un vehículo, actualizar historial, telemetría,
Data Lake) se propaga **por eventos**.
