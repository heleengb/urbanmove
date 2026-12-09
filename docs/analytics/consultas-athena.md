# Consultas de ejemplo en Athena

El Data Lake (`s3://urbanmove-datalake-<sufijo>/`) se consulta con Athena sobre el catálogo de Glue
que crea Terraform (`infra/terraform/datalake.tf`):

| Tabla (`urbanmove.`) | Datos | Particiones (proyectadas) |
|---|---|---|
| `events` | Eventos validados de `trusted/` (un JSON por evento). `data` es el payload como texto JSON | `event_type`, `year`, `month`, `day` |
| `users`, `reservations`, `rides`, `fleet`, `maintenance`, `operations`, `demand` | Data marts de `curated/` (JSON Lines, una fila por zona/tipo/hora) | `dt` (`YYYY-MM-DD`), `hour` (`HH`) |

- **Partition projection:** Athena deduce las particiones de la ruta; no hacen falta crawlers ni
  `MSCK REPAIR TABLE`. Filtrar siempre por partición (`dt`, `year/month/day`) para leer solo lo
  necesario: el workgroup `urbanmove` corta cualquier consulta que escanee más de 1 GB.
- En los marts, `slot` es la franja horaria de la fila (`YYYY-MM-DDTHH`). Cada ejecución del builder
  (cada 5 min) **sobrescribe** el fichero de su hora, así que el mart es siempre la última foto.
- Abrir la consola de Athena con el workgroup **`urbanmove`** (guarda los resultados en
  `s3://…/athena-results/`) y la base de datos **`urbanmove`**.

Sustituir la fecha (`2026-12-08`) por la del día de la prueba.

## 1. Demanda frente a disponibilidad (mart `demand`)

Zonas en déficit o con exceso en la última foto del día: la entrada de `relocation-planner`.

```sql
SELECT slot, zone_id, vehicle_type, available, zone_available, capacity,
       demand_last_hour, reservations, rejections, status, surplus
FROM urbanmove.demand
WHERE dt = '2026-12-08'
  AND slot = (SELECT max(slot) FROM urbanmove.demand WHERE dt = '2026-12-08')
ORDER BY CASE status WHEN 'DEFICIT' THEN 0 WHEN 'SURPLUS' THEN 1 ELSE 2 END,
         demand_last_hour DESC;
```

## 2. Flota por estado y zona (mart `fleet`)

```sql
SELECT zone_id,
       sum(available) AS disponibles, sum(reserved) AS reservados, sum(in_use) AS en_uso,
       sum(low_battery + charging) AS bateria, sum(withdrawn + repairing) AS taller,
       sum(total) AS total
FROM urbanmove.fleet
WHERE dt = '2026-12-08'
  AND snapshot_at = (SELECT max(snapshot_at) FROM urbanmove.fleet WHERE dt = '2026-12-08')
GROUP BY zone_id
ORDER BY zone_id;
```

## 3. Reservas por hora y tasa de expiración (mart `reservations`)

```sql
SELECT slot, zone_id, vehicle_type, reservations, converted, cancelled, expired, rejected,
       round(100.0 * expired / nullif(reservations, 0), 1) AS pct_expiradas
FROM urbanmove.reservations
WHERE dt = '2026-12-08'
ORDER BY slot, zone_id, vehicle_type;
```

## 4. Viajes, duración media e ingresos por zona de origen (mart `rides`)

```sql
SELECT zone_id, vehicle_type, sum(rides) AS viajes,
       round(sum(avg_duration_min * rides) / nullif(sum(rides), 0), 1) AS duracion_media_min,
       round(sum(revenue_eur), 2) AS ingresos_eur
FROM urbanmove.rides
WHERE dt = '2026-12-08'
GROUP BY zone_id, vehicle_type
ORDER BY ingresos_eur DESC;
```

## 5. Pares origen → destino más frecuentes (tabla `events`)

Los pares origen-destino salen directamente de los eventos `RideFinished` de `trusted/`:

```sql
SELECT json_extract_scalar(data, '$.origin_zone_id')      AS origen,
       json_extract_scalar(data, '$.destination_zone_id') AS destino,
       count(*) AS viajes,
       round(avg(CAST(json_extract_scalar(data, '$.cost_eur') AS double)), 2) AS coste_medio_eur
FROM urbanmove.events
WHERE event_type = 'RideFinished' AND year = '2026' AND month = '12' AND day = '08'
GROUP BY 1, 2
ORDER BY viajes DESC
LIMIT 10;
```

## 6. Órdenes de recolocación y retraso medio (mart `operations`)

```sql
SELECT zone_id AS zona_destino, vehicle_type, sum(created) AS creadas, sum(auto) AS automaticas,
       sum(manual) AS manuales, sum(completed) AS completadas,
       round(sum(avg_delay_min * completed) / nullif(sum(completed), 0), 1) AS retraso_medio_min
FROM urbanmove.operations
WHERE dt = '2026-12-08'
GROUP BY zone_id, vehicle_type;
```

## 7. Mantenimiento: órdenes y tiempo fuera de servicio (mart `maintenance`)

```sql
SELECT slot, orders_created, withdrawn, tasks_completed, returned_to_service, avg_out_of_service_min
FROM urbanmove.maintenance
WHERE dt = '2026-12-08'
ORDER BY slot;
```

## 8. Usuarios activos por hora (mart `users`)

```sql
SELECT slot, active_users, new_users, reservations, rides_started, cancellations
FROM urbanmove.users
WHERE dt = '2026-12-08'
ORDER BY slot;
```

## 9. Trazabilidad de un flujo completo (tabla `events`)

Todos los eventos de una misma petición, en orden, a partir de su `correlation_id`:

```sql
SELECT "timestamp", event_type, service, json_extract_scalar(data, '$.vehicle_id') AS vehiculo
FROM urbanmove.events
WHERE year = '2026' AND month = '12' AND day = '08'
  AND correlation_id = '<correlation-id>'
ORDER BY "timestamp";
```

## Resultados en AWS

**No se pueden ejecutar en el Learner Lab de AWS Academy:** su rol no permite ninguna acción de Glue
(`glue:CreateDatabase` → *no identity-based policy allows the action*), y sin catálogo de Glue Athena
no tiene tablas. Por eso el catálogo y el workgroup se crean solo con `enable_athena = true`
(`infra/terraform/variables.tf`), pensado para una cuenta de AWS normal:

```bash
terraform -chdir=infra/terraform apply -var enable_athena=true
```

En el despliegue del 2026-12-09 (ver
[docs/evidencias/aws/fase-10-datos-eventos.md](../evidencias/aws/fase-10-datos-eventos.md)) los
mismos datos se comprobaron por las otras dos vías:

- **S3:** `trusted/event_type=…/` con 150 eventos y `curated/domain=<mart>/date=2026-12-09/hour=03/`
  con los ficheros JSON Lines que leerían estas tablas.
- **`/analytics/*`** (DynamoDB `urbanmove-datamarts`, mismas filas que `curated/`): p. ej. la
  consulta 1 equivale a `GET /analytics/demand?vehicle_type=BIKE`, que devolvió triana `DEFICIT`
  (0 disponibles, 13 intentos en la última hora) y vegueta `SURPLUS` (10 disponibles, exceso 8).
