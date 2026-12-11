# Fase 12 — App de mantenimiento y documentación arquitectónica final ✅

| | |
|---|---|
| **Responsable** | Helen |
| **Fechas** | 6 – 7 dic |
| **Rama** | `fase-12-app-mantenimiento-docs` |
| **Depende de** | Fases 05, 07 y 09 |
| **Estado** | Completada el 11 dic (rama `helen`) |

## Objetivo

Construir la interfaz del personal de mantenimiento y operaciones y completar la **documentación
arquitectónica obligatoria** (enunciado 4.2 y 13).

## Leer antes

- `docs/fases/README.md`
- Enunciado: 3.2, 4.2, 11.2, 11.3 y 13
- `docs/fases/FASE-06-app-usuarios.md` y `apps/users/` (misma estructura y estilo)
- Toda la carpeta `docs/`

## Tareas

### 1. App de mantenimiento (`apps/maintenance/`, Streamlit, puerto 8502)
Mismo estilo que la app de usuarios (funcional, cercano a una CLI). Login con rol MAINTENANCE.

| Pantalla | Funcionalidad (enunciado 3.2) |
|---|---|
| Alertas | Vehículos con batería baja, avería o uso anómalo (`/telemetry/alerts`, `/vehicles?status=LOW_BATTERY`) |
| Órdenes de mantenimiento | Listar, asignar, retirar vehículo, iniciar/completar tareas (recarga, reparación, revisión), reincorporar eligiendo zona |
| Incidencias | Listar y registrar incidencias |
| Recolocación | Órdenes generadas por el sistema; marcar asignada → en curso → completada |
| Flota | Registrar compra de vehículos (`/inventory/vehicles`), resumen por zona y estado (`/availability/summary`), historial de un vehículo |

Capturas en `docs/evidencias/app-mantenimiento/`.

### 2. Documentación arquitectónica (`docs/architecture/`)
Diagramas en **Mermaid** (se renderizan en GitHub) o PlantUML/C4, siempre relacionados con el código real:

- [x] `c4-contexto.md`: actores (usuario, técnico, operador/admin), las 3 apps, sistema UrbanMove,
      sistemas externos simulados (pagos, telemetría IoT), límites del sistema.
- [x] `c4-contenedores.md`: microservicios, Lambdas, tablas, bus, colas, Data Lake, data marts, ALB
      (vista de despliegue en AWS y en local).
- [x] `c4-componentes.md`: componentes internos de **reservations** y **rides** (router, repositorio,
      bloqueo de usuario, cliente de availability, publicador, consumidor).
- [x] `secuencias.md`: diagramas de secuencia de **reserva**, **inicio de viaje**, **retirada por
      mantenimiento** y **recolocación** (incluir llamadas síncronas, eventos y colas).
- [x] Revisar `servicios.md` (tabla de propiedad de datos) y `estados.md` frente al código final.

### 3. Contratos
- [x] `scripts/export_openapi.py`: genera `docs/api/openapi/<servicio>.json` importando cada app
      FastAPI; añadirlo al CI y versionar el resultado.
- [x] `docs/events/asyncapi.yaml` (AsyncAPI 3.0): canales (colas), mensajes con el envelope y el
      esquema de `data` de cada evento del catálogo.
- [x] `docs/analytics/data-marts.md`: descripción de los 7 marts (finalidad, granularidad, fuente,
      ejemplo de consulta y captura).

## Criterios de aceptación

- [x] Flujos 11.2 y 11.3 completos desde la app de mantenimiento.
- [x] Todos los diagramas de 4.2 presentes y coherentes con el código (nombres de servicios, tablas y eventos reales).
- [x] OpenAPI exportado de todos los servicios y AsyncAPI válido.
- [x] Lint, tests y CI en verde.

## Resultado

- **App de mantenimiento** `apps/maintenance/` (`maintenance_app/api.py` + `app.py`, puerto 8502, en
  AWS bajo `/mantenimiento`): pantallas Alertas, Órdenes de mantenimiento, Incidencias,
  Recolocación, Flota y, para ADMIN, Personal (alta de técnicos). Integrada en
  `docker-compose.yml`, la matriz `build-apps` del CI y `infra/terraform/main.tf` (`local.apps`).
- **Tests:** 9 del cliente (`httpx.MockTransport`: login solo de personal, cabeceras, cuerpos de
  cada acción, 409/503), 1 de humo y 2 extremo a extremo con `AppTest` contra el entorno
  (`URBANMOVE_E2E=1`): flujo 11.2 completo (incidencia → orden → retirar → recarga → reincorporar
  → historial) y 11.3 (crear → asignar → iniciar → completar → vehículos en destino). Pasan en local.
- **Capturas** de los dos flujos con datos reales (orden AUTO por batería baja, orden AUTO de
  recolocación del planificador) en `docs/evidencias/app-mantenimiento/`.
- **Documentación:** `docs/architecture/c4-contexto.md`, `c4-contenedores.md` (lógica, AWS y
  local), `c4-componentes.md` (reservations y rides) y `secuencias.md` (4 flujos), todo en Mermaid
  y con los nombres del código. `servicios.md`: tabla de propiedad corregida (claves reales,
  `urbanmove-incidents`, `urbanmove-telemetry-processed`, bloqueos). `estados.md`: corregida la nota
  de asignación al iniciar.
- **Contratos:** `scripts/export_openapi.py` → `docs/api/openapi/*.json` (12 servicios; el CI ejecuta
  `--check`). `docs/events/asyncapi.yaml` (AsyncAPI 3.0: bus + 10 colas, 24 mensajes con envelope y
  esquema de `data`); los esquemas se validaron contra 71 eventos reales del historial local.
  `docs/analytics/data-marts.md` con los 7 marts.

### Pendiente

- Validar `asyncapi.yaml` con el CLI oficial (`npx @asyncapi/cli validate docs/events/asyncapi.yaml`):
  no se ejecutó aquí; sí se comprobó que todas las `$ref` resuelven y que cada esquema es JSON
  Schema válido.
- La app no se ha desplegado en AWS (el entorno se destruyó tras la fase 11); la ruta
  `/mantenimiento` está en Terraform pero sin probar en el ALB.
