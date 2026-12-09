# Fase 10 — Terraform: Lambdas, Data Lake y analítica en AWS

| | |
|---|---|
| **Responsable** | Helen |
| **Fechas** | 5 dic |
| **Rama** | `fase-10-terraform-datos-eventos` |
| **Depende de** | Fases 08 (Terraform base) y 09 (Lambdas analíticas) |
| **Bloquea a** | 11 |

## Objetivo

Completar la infraestructura en AWS con las 5 Lambdas, el Data Lake en S3 consultable con Athena y
las programaciones, reutilizando los módulos de la fase 08.

## Leer antes

- `docs/fases/README.md` — **Restricciones de AWS Academy**
- `docs/fases/FASE-08-terraform-computo.md` y el código de `infra/terraform/`
- `docs/events/catalogo.md` — colas de cada Lambda
- Código de referencia: `scripts/package_lambda.sh`, `lambdas/*/`

## Tareas

### 1. Lambdas (`infra/terraform/lambdas.tf` + módulo `modules/lambda_function/`)
- Las 5 funciones (`reservation-expiry`, `datalake-ingest`, `maintenance-detector`,
  `datamart-builder`, `relocation-planner`), runtime `python3.13`, rol **`LabRole`**, zip de
  `build/lambdas/` (ejecutar `scripts/package_lambda.sh` desde `deploy.sh`).
- Log group por función (retención 7 días).
- *Event source mappings* SQS para las 3 primeras (`batch_size` 10,
  `function_response_types = ["ReportBatchItemFailures"]`, `maximum_concurrency` 5 → procesamiento
  en paralelo acotado).
- Programación `rate(5 minutes)` con EventBridge (regla en el bus `default`) para `datamart-builder` y
  `relocation-planner`; DLQ de invocación asíncrona para ambas.
- Variables de entorno: URLs vía ALB, bucket, tablas, umbrales, `JWT_SECRET` desde SSM.

### 2. Data Lake y analítica
- Bucket S3 `urbanmove-datalake-<sufijo aleatorio>` con bloqueo de acceso público, cifrado SSE-S3,
  `force_destroy = true` y *lifecycle*: `raw/` a Glacier IR a los 30 días (documentarlo aunque el
  proyecto dure menos).
- **Glue Data Catalog**: base de datos `urbanmove` y tablas externas para `trusted` (particionadas por
  `event_type`, `year`, `month`, `day`) y para cada mart de `curated` (JSON). Usar *partition
  projection* para no necesitar crawlers.
- **Athena**: workgroup `urbanmove` con resultados en `s3://…/athena-results/`.
- `docs/analytics/consultas-athena.md`: al menos 6 consultas de ejemplo (una por mart importante) con
  su resultado capturado en AWS.

### 3. Integración con el despliegue
- Incluir el empaquetado y las Lambdas en `scripts/deploy.sh` y verificar que `scripts/destroy.sh`
  lo elimina todo.
- Ampliar `scripts/smoke_aws.sh`: publicar un evento de prueba y comprobar que aparece en `trusted/`.

## Criterios de aceptación

- [x] `terraform validate`/`fmt` en verde en el CI.
- [x] En AWS: registrar un usuario → objeto en `raw/` y `trusted/` en segundos.
- [x] En AWS: el builder se ejecuta cada 5 min (ver CloudWatch Logs). ~~`SELECT … FROM demand` en
      Athena devuelve filas~~: el Learner Lab no permite Glue; se comprueba con `/analytics/demand`
      y `curated/` en S3 (ver Resultado).
- [x] Reserva sin confirmar expira a los 10 min en AWS (Lambda `reservation-expiry`).
- [x] Evidencias de Lambda, S3 y CloudWatch en `docs/evidencias/aws/fase-10-datos-eventos.md`
      (salidas de la CLI; Athena no disponible).
- [x] `scripts/destroy.sh` lo elimina todo.

## Resultado

- `infra/terraform/modules/lambda_function/` (Lambda + log group 7 días + *event source mapping* SQS
  con `ReportBatchItemFailures` y `maximum_concurrency = 5`, o regla programada en el bus `default`
  con DLQ asíncrona y 2 reintentos), `lambdas.tf` (las 5 funciones, `LabRole`, URLs vía ALB,
  `JWT_SECRET` desde SSM), `datalake.tf` (bucket con sufijo aleatorio, SSE-S3, bloqueo público,
  `force_destroy`, *lifecycle* `raw/` → Glacier IR a 30 días; Glue `urbanmove` con tablas `events` y
  una por mart con *partition projection*; workgroup de Athena `urbanmove` con límite de 1 GB).
- `analytics` añadido al cómputo (puerto 8012, `/analytics/*` en el ALB) y tabla `urbanmove-datamarts`.
- `deploy.sh` empaqueta las Lambdas antes del `apply`; `smoke_aws.sh` publica un evento de prueba y
  espera a verlo en `trusted/`, y comprueba las 5 Lambdas; `destroy.sh` verifica también Lambdas,
  bucket, colas, reglas programadas, Glue y Athena.
- Consultas de ejemplo en `docs/analytics/consultas-athena.md`.
- **Desplegado en el Learner Lab el 2026-12-09** ([evidencias](../evidencias/aws/fase-10-datos-eventos.md)):
  `smoke_aws.sh` en verde, 150 eventos en `raw/`/`trusted/`, marts en `curated/`, reserva expirada a
  los 600 s exactos y orden `AUTO` vegueta → triana creada por `relocation-planner` 6 min después de
  `simulate_demand.py`. Después, `destroy.sh` sin restos.
- **Ajustes por el Learner Lab:** deniega `s3:GetBucketObjectLockConfiguration`, que
  `aws_s3_bucket` lee siempre, así que el bucket se crea con la CLI (`terraform_data`) y el resto de
  su configuración sigue en Terraform; y no permite Glue, así que Glue/Athena quedan tras
  `enable_athena` (por defecto `false`). También se corrigió el `count` del *event source mapping*,
  que dependía del ARN de la cola (desconocido al planificar), y se añadió `.dockerignore` (el
  contexto de build pasaba de 1,3 GB a < 2 MB).
