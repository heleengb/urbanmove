# Evidencias · App de mantenimiento (fase 12)

Capturas tomadas con Chromium (Playwright) contra el entorno local (`docker compose up`, las 5
Lambdas en LocalStack, `seed_fleet.py`, `simulate_telemetry.py -n 3` y `simulate_demand.py`) el
2026-12-11, con el administrador local.

## Flujo 11.2 — mantenimiento (bike-002)

| # | Captura | Qué se ve |
|---|---|---|
| 1 | [01-login.png](01-login.png) | Acceso (solo `MAINTENANCE`/`ADMIN`; un `USER` recibe 403) |
| 2 | [02-alertas.png](02-alertas.png) | `simulate_telemetry.py` bajó la batería de bike-002, bike-016 y scooter-009; `maintenance-detector` publicó `VehicleBatteryLow` y `maintenance` abrió órdenes AUTO (columna *orden*). scooter-003 aparece por una incidencia `BREAKDOWN`. Abajo, vehículos en `LOW_BATTERY` |
| 3 | [03-orden-abierta.png](03-orden-abierta.png) | Orden AUTO `OPEN` de bike-002 (`created_by = detector`, motivo `BATTERY_LOW`) |
| 4 | [04-vehiculo-retirado.png](04-vehiculo-retirado.png) | Asignada y retirada: orden `IN_PROGRESS`, vehículo `WITHDRAWN` (T9) |
| 5 | [05-tarea-recarga.png](05-tarea-recarga.png) | Tarea de recarga en curso: vehículo `CHARGING` (T11) |
| 6 | [06-reincorporado.png](06-reincorporado.png) | Tarea completada (T12) y reincorporación en Vegueta (T13): "Vehículo disponible en Vegueta (1 min fuera de servicio)" |
| 7 | [12-flota-historial-vehiculo.png](12-flota-historial-vehiculo.png) | Ficha de bike-002: `AVAILABLE`, batería al 100 % (telemetry reaccionó a `MaintenanceTaskCompleted`), orden `COMPLETED` y línea temporal de eventos de `history` |

## Flujo 11.3 — recolocación

| # | Captura | Qué se ve |
|---|---|---|
| 8 | [08-recolocacion-auto.png](08-recolocacion-auto.png) | `simulate_demand.py` dejó Triana sin bicis con 11 intentos; `datamart-builder` + `relocation-planner` publicaron `DemandHotspotDetected` y `relocation` creó la orden AUTO Vegueta → Triana (5 bicis) con el `hotspot` que la justifica |
| 9 | [09-recolocacion-en-curso.png](09-recolocacion-en-curso.png) | Asignada e iniciada: 5 bicis retiradas de Vegueta (T10) |
| 10 | [10-recolocacion-completada.png](10-recolocacion-completada.png) | Completada: `delivered_vehicle_ids` disponibles en Triana (T14) y `delay_min` |

## Resto de pantallas

| Captura | Qué se ve |
|---|---|
| [07-incidencias.png](07-incidencias.png) | Incidencias abiertas (la avería `BREAKDOWN` de scooter-003, reportada por el admin) y formulario de alta. Las abiertas se resuelven solas con `VehicleReturnedToService` |
| [11-flota-resumen.png](11-flota-resumen.png) | `GET /availability/summary`: vehículos por zona y estado |
| [13-flota-registrar-compra.png](13-flota-registrar-compra.png) | Registro de una compra (`POST /inventory/vehicles` → `VehiclePurchased` → `AVAILABLE`) |
| [14-personal.png](14-personal.png) | Alta de técnicos (solo ADMIN) |

## Tests extremo a extremo

```bash
URBANMOVE_E2E=1 uv run pytest apps/maintenance
# 13 passed: 11 del cliente y la interfaz + test_maintenance_flow (11.2) + test_relocation_flow (11.3)
```

`test_maintenance_flow` pulsa los botones de la app (con `streamlit.testing.AppTest`) para
registrar una incidencia, crear la orden, asignar, retirar, recargar y reincorporar en Vegueta, y
comprueba en `availability` cada estado y en `history` los eventos
`VehicleWithdrawnForMaintenance` y `VehicleReturnedToService`. `test_relocation_flow` crea una orden
Triana → Vegueta, la inicia y la completa, y comprueba que los vehículos quedan `AVAILABLE` en
Vegueta.
