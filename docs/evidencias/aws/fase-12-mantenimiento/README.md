# Evidencias · App de mantenimiento en AWS (fase 12)

Fecha: 2026-12-12 · Learner Lab de AWS Academy · región us-east-1 · imágenes `3c4e638`.
App servida por el ALB en la ruta `/mantenimiento` (regla de prioridad 910,
`STREAMLIT_SERVER_BASE_URL_PATH=mantenimiento`), en las 2 instancias del Auto Scaling Group.

## Despliegue

```
./scripts/deploy.sh --yes
== Comprobación ==
  ✓ app-maintenance (2/2 instancias)      # y los otros 14 target groups, 2/2
  ✓ GET /zones -> 4 zonas
  ✓ POST /auth/login (admin) -> 200
  ✓ perfil creado por evento
  ✓ s3://urbanmove-datalake-…/trusted/event_type=SmokeTestPerformed/…
  ✓ 5 Lambdas Active
```

```
GET /mantenimiento/_stcore/health   200
GET /mantenimiento                  307  -> /mantenimiento/
GET /mantenimiento/                 200
```

Dos problemas encontrados y resueltos al desplegar:

- **`user_data` > 16 KB**: con el contenedor 15 (`app-maintenance`) el `docker-compose.yml`
  embebido ya no cabía en la plantilla de lanzamiento (`InvalidUserData.Malformed`). Ahora va
  comprimido (`base64gzip` en Terraform, `base64 -d | gunzip` en la instancia).
- **Sin *instance refresh***: el Learner Lab deniega `autoscaling:StartInstanceRefresh`, así que al
  actualizar las imágenes las instancias seguían con la plantilla antigua. `scripts/roll_instances.sh`
  (llamado por `deploy.sh`) las sustituye una a una y espera a que la nueva esté sana:

  ```
  Sustituyendo i-0b36b40454c689682 (plantilla antigua) por una instancia con la versión 2...
    ✓ i-00717b1660733f6a6 sana en los 15 target groups
  Sustituyendo i-0e7036f461a3ea514 (plantilla antigua) por una instancia con la versión 2...
    ✓ i-077a9cc708af0262a sana en los 15 target groups
  ```

## Tests extremo a extremo contra AWS

Los mismos tests de la app, con todas las URLs apuntando al ALB y la flota cargada con
`seed_fleet.py`:

```bash
URL=http://<alb>; export IDENTITY_URL=$URL ZONES_URL=$URL INVENTORY_URL=$URL AVAILABILITY_URL=$URL \
  TELEMETRY_URL=$URL MAINTENANCE_URL=$URL RELOCATION_URL=$URL HISTORY_URL=$URL ADMIN_PASSWORD=...
URBANMOVE_E2E=1 uv run pytest apps/maintenance
# 13 passed: cliente, interfaz, test_maintenance_flow (11.2) y test_relocation_flow (11.3)
```

## Capturas

`simulate_telemetry.py -n 3` contra el ALB bajó la batería de bike-019, scooter-002 y scooter-005;
la Lambda `maintenance-detector` abrió una orden AUTO para cada una.

| Captura | Qué se ve |
|---|---|
| [01-usuario-rechazado.png](01-usuario-rechazado.png) | Un usuario con rol `USER` no puede entrar: `403 · Esta app es solo para personal de mantenimiento` |
| [02-alertas.png](02-alertas.png) | Las 3 alertas `BATTERY_LOW` con su orden AUTO `OPEN` y los vehículos en `LOW_BATTERY` |
| [03-orden-auto.png](03-orden-auto.png) | Orden de scooter-002 creada por `detector`, vehículo `LOW_BATTERY` en Vegueta |
| [04-reincorporado.png](04-reincorporado.png) | Tras asignar, retirar, recargar y completar: "Vehículo disponible en Vegueta (1 min fuera de servicio)" |
| [05-flota-resumen.png](05-flota-resumen.png) | 40 vehículos, 39 disponibles y 1 en `LOW_BATTERY` (scooter-005, aún sin atender) |
| [06-flota-historial-vehiculo.png](06-flota-historial-vehiculo.png) | scooter-002 `AVAILABLE`, batería al 100 %, orden `COMPLETED` e historial de eventos |

La primera tanda de capturas destapó un fallo de la pantalla de acceso (también en la app de
usuarios): un login rechazado no mostraba el error hasta la siguiente interacción. Corregido en
`3c4e638` con un test (`test_login_error_is_shown_immediately`) y redesplegado antes de estas capturas.
