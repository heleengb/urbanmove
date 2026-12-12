# C4 · Nivel 1 — Contexto del sistema

Quién usa UrbanMove, con qué aplicaciones y con qué sistemas externos se comunica. Los sistemas
externos están **simulados** dentro del repositorio (ver la tabla del final).

```mermaid
flowchart TB
  usuario["👤 <b>Usuario final</b><br/>Reserva y usa bicis y patinetes<br/>(rol USER)"]
  tecnico["🔧 <b>Técnico de mantenimiento</b><br/>Atiende alertas, órdenes y recolocaciones<br/>(rol MAINTENANCE)"]
  admin["📊 <b>Operador / administrador</b><br/>Supervisa la operación, da de alta personal<br/>(rol ADMIN)"]

  subgraph urbanmove["Sistema UrbanMove (límite del sistema)"]
    direction TB
    appU["<b>App de usuarios</b><br/>Streamlit · :8501 · ALB /"]
    appM["<b>App de mantenimiento</b><br/>Streamlit · :8502 · ALB /mantenimiento"]
    appD["<b>Dashboard operativo</b><br/>Streamlit · :8503 · ALB /dashboard"]
    core["<b>Plataforma UrbanMove</b><br/>12 microservicios, 5 Lambdas,<br/>bus de eventos, Data Lake y data marts"]
    appU & appM & appD -->|"HTTP/JSON + JWT"| core
  end

  iot["⚙️ <b>Flota IoT</b> (simulada)<br/>scripts/simulate_telemetry.py<br/>batería, km, posición"]
  pagos["💳 <b>Facturación / pagos</b> (simulada)<br/>coste calculado en rides,<br/>sin cobro real"]
  aws["☁️ <b>AWS</b><br/>EC2, ALB, DynamoDB, EventBridge,<br/>SQS, Lambda, S3, CloudWatch"]

  usuario --> appU
  tecnico --> appM
  admin --> appD
  admin --> appM
  iot -->|"POST /telemetry/:id<br/>ruta interna, rol SERVICE"| core
  core -.->|"cost_eur en RideFinished"| pagos
  core ---|se ejecuta sobre| aws
```

## Actores

| Actor | Rol (JWT) | Aplicación | Qué hace (enunciado 3) |
|---|---|---|---|
| Usuario final | `USER` | App de usuarios | Registro, perfil, ver disponibles por zona, reservar, iniciar/finalizar viaje, historial |
| Técnico de mantenimiento | `MAINTENANCE` | App de mantenimiento | Alertas, órdenes de mantenimiento (retirar, recargar/reparar, reincorporar), incidencias, recolocación, compras de flota |
| Operador / administrador | `ADMIN` | Dashboard y app de mantenimiento | Indicadores operativos, salud del sistema; alta de personal (`POST /auth/staff`), bajas definitivas de vehículos |

`ADMIN` pasa todas las comprobaciones de rol (`require_roles` en `libs/common/urbanmove_common/auth.py`).

## Sistemas externos (simulados)

| Sistema | Cómo se simula | Punto de entrada |
|---|---|---|
| Telemetría IoT de los vehículos | `scripts/simulate_telemetry.py` envía lecturas a la ruta interna (rol `SERVICE`; en la demo usa el token del admin, que pasa cualquier rol) | `POST /telemetry/{vehicle_id}` (telemetry) |
| Facturación / pagos | "Facturación simulada" (enunciado 2): `rides` calcula `cost_eur` con las tarifas de `reglas-negocio.md` y lo publica en `RideFinished`; el mart `rides` agrega `revenue_eur`. No hay cobro real | Evento `RideFinished` |
| Demanda de usuarios | `scripts/simulate_demand.py` y `tests/load/locustfile.py` | APIs públicas |

## Límites del sistema

- **Entrada única:** en AWS todo el tráfico entra por un ALB con enrutado por prefijo de ruta
  ([ADR-0004](../adr/0004-despliegue-ec2-autoscaling-compose.md)); en local cada servicio expone su
  puerto (`README.md`).
- **Autenticación:** `identity` emite el JWT; cada servicio lo valida por sí mismo con el secreto
  compartido (no hay llamada a `identity` por petición).
- **Datos:** nada fuera de UrbanMove accede a sus tablas; el Data Lake solo lo escribe
  `datalake-ingest` (ver [servicios.md](servicios.md#propiedad-de-datos)).

Siguiente nivel: [contenedores](c4-contenedores.md).
