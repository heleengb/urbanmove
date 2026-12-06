# Evidencias del despliegue en AWS (fase 08)

Fecha: 2026-12-06 15:59 UTC · Learner Lab de AWS Academy · región us-east-1 · imágenes `1406d40`.
Los identificadores de cuenta se han omitido.

## Recursos creados por Terraform

```
      1 aws_autoscaling_group.app
      1 aws_autoscaling_policy.cpu
      1 aws_cloudwatch_event_bus.main
     12 aws_cloudwatch_log_group.this
      4 aws_dynamodb_table_item.zone
     12 aws_ecr_lifecycle_policy.this
     12 aws_ecr_repository.this
      1 aws_launch_template.app
      1 aws_lb_listener.http
     12 aws_lb_listener_rule.this
      1 aws_lb.main
     12 aws_lb_target_group.this
      1 aws_security_group.alb
      1 aws_security_group.instances
      1 aws_ssm_parameter.admin_password
      1 aws_ssm_parameter.jwt_secret
     50 module.queue
     13 module.table
      1 random_password.admin
      1 random_password.jwt
```

## Auto Scaling Group (2 instancias en 2 zonas)

```
---------------------------------------------------------------------------
|                        DescribeAutoScalingGroups                        |
+----------------------+-----------+-------------+------------+-----------+
|  i-05c7e9aeab79a2c21 |  t3.small |  us-east-1c |  InService |  Healthy  |
|  i-0caebd465aef6a2e4 |  t3.small |  us-east-1b |  InService |  Healthy  |
+----------------------+-----------+-------------+------------+-----------+
```

## Comprobación (`scripts/smoke_aws.sh`)

```
Servicios (target groups del ALB):
  ✓ app-users (2/2 instancias)
  ✓ availability (2/2 instancias)
  ✓ history (2/2 instancias)
  ✓ identity (2/2 instancias)
  ✓ inventory (2/2 instancias)
  ✓ maintenance (2/2 instancias)
  ✓ profiles (2/2 instancias)
  ✓ relocation (2/2 instancias)
  ✓ reservations (2/2 instancias)
  ✓ rides (2/2 instancias)
  ✓ telemetry (2/2 instancias)
  ✓ zones (2/2 instancias)
Rutas a través del ALB (http://urbanmove-1332600512.us-east-1.elb.amazonaws.com):
  ✓ GET /zones -> 4 zonas
  ✓ POST /auth/login (admin) -> 200
  ✓ App de usuarios -> 200
Flujo por eventos (registro -> perfil):
  ✓ perfil creado por evento (correlation smoke-smoke-1796572805@urbanmove.es)
```

## Flujo completo de usuario sobre AWS

`URBANMOVE_E2E=1 uv run pytest apps/users/tests/test_app.py` con todas las URLs apuntando al ALB:
registro → reservar → confirmar → iniciar viaje → finalizar en Vegueta → el vehículo vuelve a
`AVAILABLE` en Vegueta (eventos reales por EventBridge y SQS). Resultado: **2 passed**.

Capturas de la app servida por el ALB: `app-01-login.png` … `app-05-historial-eventos.png`.

## Trazabilidad en CloudWatch Logs Insights

Consulta sobre los 12 grupos `/urbanmove/<servicio>`:

```
fields @timestamp, service, message, event_type, @logStream
| filter correlation_id = 'demo-aws-1796572685'
| sort @timestamp asc
```

```
  15:58:05.888 | identity | Evento publicado | UserRegistered | identity-i-0caebd465aef6a2e4
  15:58:05.982 | history | Evento procesado | UserRegistered | history-i-0caebd465aef6a2e4
  15:58:06.010 | profiles | Perfil creado |  | profiles-i-05c7e9aeab79a2c21
  15:58:06.010 | profiles | Evento procesado | UserRegistered | profiles-i-05c7e9aeab79a2c21
```

El registro lo atiende `identity` en la instancia `…6e4` y el evento lo consume `profiles` en la
instancia `…c21`: los consumidores de ambas instancias compiten por la misma cola SQS.

## Capturas de la consola de AWS

| Captura | Qué muestra |
|---|---|
| ![](consola-01-autoscaling-instancias.png) | Auto Scaling Group `urbanmove`: 2 × `t3.small` *InService* y *Healthy* en dos zonas |
| ![](consola-02-target-group-app-users.png) | Target group de la app de usuarios: 2/2 destinos sanos (uno por instancia) |
| ![](consola-03-alb-listener-reglas.png) | Listener HTTP:80 del ALB: 13 reglas por prefijo de ruta y 404 JSON por defecto |

## Limpieza

`./scripts/destroy.sh --yes` → **139 recursos destruidos**. Comprobación posterior con la CLI:

```
✓ Balanceadores (ALB): 0
✓ Auto Scaling Groups: 0
✓ Instancias EC2 en marcha: 0
✓ NAT Gateways: 0
✓ Tablas urbanmove-*: 0
✓ Repositorios ECR: 0
```

Tampoco quedan colas SQS, parámetros SSM `/urbanmove`, grupos de logs `/urbanmove` ni buses de
eventos propios. Tiempo encendido: ~25 min; coste estimado < 0,10 $.
