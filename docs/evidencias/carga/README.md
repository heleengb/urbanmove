# Prueba de carga y escalado en AWS (fase 11)

10 dic, Learner Lab (us-east-1). Despliegue de la fase 11: Auto Scaling Group de `t3.small`
(mín. 1, máx. 3, *target tracking* al 60 % de CPU) con los 12 servicios y las 2 apps en Docker
Compose, detrás de un ALB ([ADR-0004](../../adr/0004-despliegue-ec2-autoscaling-compose.md)).
Carga generada con Locust desde un portátil (`tests/load/locustfile.py`) contra el ALB, con 40
vehículos sembrados. Datos completos en los CSV de esta carpeta.

## Resultados

**150 usuarios · 10 min**

| Operación | Peticiones | Fallos | Mediana (ms) | p95 (ms) | p99 (ms) | Peticiones/s |
|---|---:|---:|---:|---:|---:|---:|
| /auth/login | 150 | 0 | 8400 | 14000 | 15000 | 0.3 |
| /auth/register | 150 | 0 | 10000 | 17000 | 17832 | 0.3 |
| /availability?zone_id | 38.462 | 5 | 140 | 660 | 1500 | 64.1 |
| /history/users/{id} | 4.685 | 0 | 150 | 250 | 370 | 7.8 |
| /reservations | 2.544 | 0 | 320 | 1600 | 2300 | 4.2 |
| /rides | 2.007 | 0 | 310 | 1500 | 2200 | 3.3 |
| /rides/{id}/finish | 2.007 | 0 | 250 | 430 | 680 | 3.3 |
| /zones | 14.517 | 0 | 140 | 180 | 330 | 24.2 |
| **Total** | 64.522 | 5 | 140 | 670 | 1800 | 107.6 |

**400 usuarios · 8 min**

| Operación | Peticiones | Fallos | Mediana (ms) | p95 (ms) | p99 (ms) | Peticiones/s |
|---|---:|---:|---:|---:|---:|---:|
| /auth/login | 400 | 1 | 26000 | 33000 | 39000 | 0.8 |
| /auth/register | 400 | 0 | 25000 | 39000 | 42000 | 0.8 |
| /availability?zone_id | 76.138 | 10 | 150 | 900 | 2200 | 158.7 |
| /history/users/{id} | 9.545 | 0 | 140 | 200 | 360 | 19.9 |
| /zones | 28.429 | 0 | 150 | 220 | 820 | 59.2 |
| **Total** | 114.912 | 11 | 150 | 780 | 2700 | 239.5 |

- **Disponibilidad:** 179.434 peticiones en total y 16 fallos (0,01 %), todos 502 puntuales del ALB.
- Los 409 al reservar o iniciar un viaje sobre un vehículo ya cogido por otro usuario se cuentan como
  éxito: son la garantía de no doble reserva funcionando bajo carga.
- **En la prueba de 400 usuarios no hay reservas ni viajes:** tras los 2.007 viajes de la primera
  prueba (~50 por vehículo, el umbral de revisión por uso), `maintenance-detector` pasó los 40
  vehículos a `LOW_BATTERY` y abrió 40 órdenes de mantenimiento, así que no quedaban vehículos
  disponibles. Es el comportamiento diseñado (captura `fase-11-dashboard/01-dashboard-completo.png`);
  esa prueba midió solo las lecturas.

## Escalado horizontal

CPU media del grupo (CloudWatch, por minuto) e instancias, registradas cada 30 s
(`asg-timeline.csv`):

```
hora UTC  deseadas  en servicio  CPU media
19:34:21  2         2            —
19:35:27  2         2            —
19:36:34  2         2            87 %
19:37:41  2         2            87 %
19:38:48  2         2            92 %
19:39:54  2         2            66 %
19:41:00  2         2            40 %
19:42:07  2         2            42 %
19:43:12  2         2            42 %
19:44:18  2         2            41 %
19:45:24  2         2            42 %
19:46:31  2         2            86 %
19:47:38  2         2            82 %
19:48:44  2         2            68 %
19:49:51  2         2            68 %
19:50:57  2         2            66 %
19:52:04  3         3            65 %
19:53:10  3         3            62 %
19:54:16  3         3            30 %
19:55:23  3         3            25 %
19:56:29  3         3            23 %
19:57:35  3         3            23 %
19:58:41  3         3            24 %
```

1. **19:36-19:39 (150 usuarios):** CPU al 87-92 %. La alarma pasó a `ALARM` a las 19:39:59 y ejecutó la
   política, pero al recalcular la CPU ya había bajado (~40 %): el pico venía del arranque de las
   instancias y del registro simultáneo de los 150 usuarios. Con la carga estable, 2 instancias
   bastaron (~107 peticiones/s al 40 % de CPU) y el grupo no escaló: decisión correcta.
2. **19:46-19:50 (400 usuarios):** CPU sostenida al 66-86 %. A las **19:50:59** la alarma
   `TargetTracking-urbanmove-AlarmHigh` disparó la política `urbanmove-cpu` y el grupo pasó **de 2 a
   3 instancias** (capturas `fase-11-consola/03-autoscaling-actividad.png` y
   `04-autoscaling-instancias.png`: 3 instancias *InService/Healthy* en 3 zonas).
3. **Hallazgo:** con la monitorización básica de EC2 (CPU cada 5 min) la alarma, que evalúa periodos de
   60 s, no tenía datos. Se activó la **monitorización detallada** en las instancias (y en la
   *launch template* de Terraform para los siguientes despliegues).

## Cuellos de botella identificados y mitigación

| # | Cuello de botella | Evidencia | Mitigación |
|---|---|---|---|
| 1 | **Hash de contraseñas en `identity`** (PBKDF2, 200.000 iteraciones): registrar o iniciar sesión cuesta CPU y, con cientos de altas simultáneas, satura las instancias que comparten con el resto de servicios | Mediana de `/auth/login` 8,4 s (150 usuarios) y 26 s (400 usuarios); picos de CPU del 87-92 % al empezar cada prueba | Escalar `identity` por separado del resto (con ECS sería un servicio independiente; en EC2, un segundo grupo de Auto Scaling solo para identity); limitar la tasa de altas por IP; los tokens JWT de 1 h ya evitan repetir el login en cada petición. No se reducen las iteraciones: es una medida de seguridad |
| 2 | **Data Lake con un objeto por evento:** `datamart-builder` relee los ~13.000-15.000 objetos de las últimas 24 h en cada ejecución | La Lambda agotó sus 120 s en cada ejecución durante la carga; alarmas `urbanmove-lambda-errors-datamart-builder` y `urbanmove-dlq-datamart-builder-dlq` en `ALARM` (captura `02-cloudwatch-alarmas.png`); los marts dejaron de actualizarse y `system-health` pasó a `DEGRADED` | Aplicado: 1024 MB de memoria (más CPU y red) y 600 s de límite → 13.242 eventos en 79 s. Propuesto: procesar solo las particiones horarias nuevas (incremental) y compactar cada hora los eventos en un único JSON Lines (o Kinesis Firehose con *buffering*), lo que reduce las lecturas de S3 en dos órdenes de magnitud |
| 3 | **Escalado por instancia completa y arranque lento:** una instancia nueva tarda ~6-7 min (instalar Docker y descargar 14 imágenes) y añade todos los servicios aunque solo uno esté saturado | La tercera instancia se pidió a las 19:50:59, con la prueba a punto de terminar | AMI propia con Docker y las imágenes precargadas (arranque en ~1 min), escalado programado antes de picos previsibles, y escalado por servicio (ECS) en una cuenta sin las restricciones del Learner Lab |

Las operaciones críticas (`/reservations` y `/rides`, con llamada síncrona a `availability` y
escritura condicional) tuvieron una mediana de ~300 ms y un p95 de ~1,5 s con 150 usuarios, sin errores.

## Limpieza

`./scripts/destroy.sh --yes` al terminar la sesión (~45 min encendido; coste estimado < 0,30 $).
Comprobación posterior: 0 ALB, Auto Scaling Groups, instancias, NAT, tablas, repositorios ECR,
Lambdas, buckets, colas SQS y reglas programadas; también 0 alarmas y paneles de CloudWatch, y el
estado de Terraform vacío.
