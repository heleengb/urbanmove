# Escenarios de fallo y garantías (enunciado 7.1 y flujo 11.5)

Ejecutados en local (Docker Compose + LocalStack) el 10 dic con scripts reproducibles en
`scripts/fallos/`. Ambos dejan el sistema como estaba al terminar.

## Escenario 1 — caída del servicio `history`

```bash
uv run python scripts/fallos/history_caido.py
```

```
[11:41:11] 1. Parando el servicio history
[11:41:12]    cola history-events antes: 0 visibles
[11:41:12] 2. Generando 4 flujos completos (registro, reserva, viaje) con history caído
[11:41:16]    ✓ los 4 flujos terminaron bien: reservas y viajes no dependen de history
[11:41:21] 3. Eventos esperando en history-events: 27 (en proceso: 1)
[11:41:21]    ✓ profiles sigue consumiendo su propia cola: perfiles creados = True
[11:41:21]    ✓ history no responde (caído)
[11:41:21] 4. Arrancando history de nuevo
[11:41:45]    cola history-events vaciada en 23 s: (0, 0)
[11:41:45]    2c8cf8f4: 4 eventos ['RideFinished', 'RideStarted', 'UserRegistered', 'VehicleReserved'] · registro con correlation fallo-history-628e30: True
[11:41:45]    744fe5a1: 4 eventos ['RideFinished', 'RideStarted', 'UserRegistered', 'VehicleReserved'] · registro con correlation fallo-history-e8c988: True
[11:41:45]    a1a78a11: 4 eventos ['RideFinished', 'RideStarted', 'UserRegistered', 'VehicleReserved'] · registro con correlation fallo-history-2925ca: True
[11:41:45]    2aeea082: 4 eventos ['RideFinished', 'RideStarted', 'UserRegistered', 'VehicleReserved'] · registro con correlation fallo-history-de0592: True
[11:41:45] 5. Resultado: usuarios con historial incompleto = 0 · mensajes en la DLQ = 0
[11:41:45] ✓ Ningún evento perdido
```

**Qué evita que el fallo se propague** ([ADR-0002](../adr/0002-eventbridge-sqs-por-consumidor.md)):

- Los productores (`identity`, `reservations`, `rides`) solo publican en EventBridge; no llaman a
  `history`, así que sus operaciones no se enteran de la caída.
- Cada consumidor tiene **su propia cola SQS**: los eventos para `history` esperan en
  `history-events` (27 mensajes) mientras `profiles` sigue procesando la suya.
- Al volver, `history` consume la cola (23 s) con **idempotencia** por `event_id` y `correlation_id`
  conservados; si un mensaje fallara 5 veces iría a `history-events-dlq` (vacía al final).

## Escenario 2 — fallo temporal de la Lambda `datamart-builder`

```bash
LOCALSTACK_URL=http://localhost:4567 uv run python scripts/fallos/datamarts_caido.py
```

```
[11:46:53] 0. Estado inicial: última construcción 11:46:12 · stale=False · usuarios nuevos en el mart=73
[11:46:53] 1. Analytics marca desfasado tras 1 min sin construir (DATAMARTS_STALE_MINUTES=1)
[11:46:53] 2. datamart-builder pasa a fallar (FAIL_MODE=true) con 2 reintentos y DLQ, como en AWS
[11:47:07]    invocación síncrona de prueba -> FunctionError=Unhandled: FAIL_MODE=true
[11:47:07]    invocación asíncrona lanzada (igual que la programación cada 5 min)
[11:47:07] 3. La operación sigue mientras los marts no se actualizan
[11:47:08]    ✓ registro + reserva durante el fallo (correlation fallo-marts-070c41)
[11:47:47]    ✓ tras los reintentos, el evento llegó a datamart-builder-dlq en 40 s (condición: RetriesExhausted, intentos: 3)
[11:47:48]    ✓ system-health: status=degraded · data marts stale=True (antigüedad 1.6 min) · analytics sigue sirviendo la última foto
[11:47:48] 4. Se corrige la Lambda (FAIL_MODE=false) y se reprocesa el evento de la DLQ
[11:48:08]    ✓ reprocesado: FunctionError=None · eventos leídos=367
[11:48:08]    ✓ última construcción 11:48:02 · stale=False · usuarios nuevos en el mart 73 -> 74 (incluye al usuario creado durante el fallo)
[11:48:15] ✓ Recuperado sin perder datos: el Data Lake conservó los eventos
```

**Qué evita que el fallo se propague:**

- La capa analítica está **separada de la operación**: reservas y viajes no dependen de los data
  marts (el registro y la reserva durante el fallo funcionan).
- La invocación asíncrona se **reintenta 2 veces** y, al agotarse, el evento va a una **DLQ**
  (`datamart-builder-dlq`, con `RetriesExhausted` y el payload original) para reprocesarlo.
- `analytics` sigue sirviendo **la última foto** de los marts y `/analytics/system-health` pasa a
  `degraded` con `stale=true`, que el dashboard muestra como aviso (**degradación funcional**).
- Los eventos no se pierden porque viven en el **Data Lake** (`trusted/`): al reprocesar, el builder
  recalcula la ventana completa e incluye la actividad ocurrida durante el fallo.
- En AWS la configuración equivalente está en Terraform (`lambdas.tf`: reintentos y DLQ asíncrona,
  `var.datamart_builder_fail_mode`).

## Garantía de no doble reserva con concurrencia real

Dos usuarios reservan **la misma bici a la vez** (barrera entre dos hilos, peticiones HTTP a
`reservations`, que llama a `availability` con DynamoDB de LocalStack), 20 rondas con bicis nuevas:

```
resultados (20 rondas, 2 reservas simultáneas de la misma bici): {(201, 409): 20}
```

En las 20 rondas exactamente una reserva gana y la otra recibe 409: la escritura condicional de
`availability` ([ADR-0001](../adr/0001-availability-dueno-del-estado.md)) es atómica. El test
unitario equivalente usa `moto`, que no es atómico entre hilos; se serializa `update_item` en el
test para reproducir la garantía de DynamoDB.
