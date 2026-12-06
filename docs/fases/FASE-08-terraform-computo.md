# Fase 08 — Terraform: red, contenedores, tablas y colas en AWS ✅

| | |
|---|---|
| **Responsable** | Tomás |
| **Fechas** | 2 – 4 dic |
| **Rama** | `fase-08-terraform-computo` |
| **Depende de** | Fases 01–03 (los servicios que existan se despliegan; el resto se añade después) |
| **Bloquea a** | 10, 11 |


> **Cambio de diseño (6 dic):** el Learner Lab de AWS Academy **no permite ECS** (ni EKS ni App
> Runner). El cómputo se hace con un **Auto Scaling Group de EC2 con Docker Compose** detrás del mismo
> ALB ([ADR-0004](../adr/0004-despliegue-ec2-autoscaling-compose.md), que sustituye a ADR-0003). Las
> tareas de abajo que mencionan ECS/Fargate se cumplen con su equivalente en EC2: target group por
> servicio, health checks del ALB, reinicio de contenedores, sustitución de instancias y escalado
> por CPU del grupo.

## Objetivo

Desplegar los microservicios en **AWS Academy** con infraestructura como código: imágenes en ECR,
contenedores en ECS Fargate detrás de un ALB, tablas DynamoDB y colas SQS/EventBridge. Debe poder
crearse y destruirse con un comando por el coste.

## Leer antes

- `docs/fases/README.md` — sección **Restricciones de AWS Academy**
- `docs/architecture/servicios.md` — servicios y tablas
- `docs/events/catalogo.md` — reglas de enrutamiento (colas y patrones)
- `infra/localstack/init/ready.d/01-bootstrap.sh` — lo que hay que replicar en AWS
- `scripts/aws-lab/01-eventos-basicos.sh` — política de cola SQS para EventBridge
- `docs/api/endpoints.md` — prefijos de ruta por servicio (enrutado del ALB)

## Tareas

### 1. Estructura `infra/terraform/`
```
infra/terraform/
  main.tf  variables.tf  outputs.tf  versions.tf  terraform.tfvars.example
  modules/
    dynamodb_table/     # tabla on-demand con GSIs opcionales
    consumer_queue/     # regla EventBridge + cola + DLQ + política (maxReceiveCount=5)
    ecs_service/        # task definition, servicio, target group, regla de listener, logs
```
- Estado local (no versionar `*.tfstate`). Proveedor AWS en `us-east-1`.
- **Roles**: `data "aws_iam_role" "lab" { name = "LabRole" }` para ejecución y tarea de ECS. No crear
  roles IAM.
- **Red**: VPC por defecto y sus subredes públicas; tareas Fargate con IP pública; **sin NAT**.
  Security groups: ALB abierto en 80; tareas solo desde el ALB.

### 2. Recursos
- **ECR**: un repositorio por servicio (`urbanmove/<servicio>`), `force_delete = true`.
- **DynamoDB**: todas las tablas del bootstrap (módulo `dynamodb_table`), on-demand.
- **EventBridge + SQS**: bus `urbanmove-bus` y las 10 colas del catálogo con el módulo
  `consumer_queue` (incluida `reservation-expiry` con delay 600 s).
- **Secreto JWT**: `random_password` → **SSM Parameter Store** `SecureString`
  `/urbanmove/jwt-secret`; las tareas lo reciben con `secrets` de la task definition.
- **ECS**: cluster Fargate; un servicio por microservicio (0,25 vCPU / 0,5 GB), `desired_count = 1`,
  logs en CloudWatch (`/ecs/urbanmove/<servicio>`, retención 7 días), health check `/health`,
  **circuit breaker con rollback** activado.
- **ALB** único con reglas por prefijo de ruta (ver lista en `endpoints.md`), una por servicio.
  Las URLs internas entre servicios (`AVAILABILITY_URL`, `ZONES_URL`, …) apuntan al DNS del ALB.
- **Escalado**: `aws_appautoscaling_target`/`policy` con *target tracking* de CPU (60 %) para
  `reservations`, `rides` y `availability` (min 1, max 3).
- Variables de entorno de cada servicio iguales a las de `docker-compose.yml` (sin `AWS_ENDPOINT_URL`
  ni credenciales).

### 3. Scripts
- `scripts/deploy.sh`: login en ECR → build y push de cada imagen (tag = commit corto) →
  `terraform apply -var image_tag=...` → imprime la URL del ALB.
- `scripts/destroy.sh`: `terraform destroy` + comprobación de que no queda nada caro.
- `scripts/smoke_aws.sh`: llama a `/health` de cada servicio a través del ALB.
- README: sección "Despliegue en AWS" con requisitos, comandos y **coste estimado** por hora.

### 4. ADR
- `docs/adr/0003-despliegue-ecs-fargate.md`: ECS Fargate vs EC2+compose vs App Runner;
  por qué no hay NAT; por qué el despliegue es un script local y no desde el CI (credenciales
  temporales de Academy).

## Criterios de aceptación

- [x] `terraform validate` y `terraform fmt -check` pasan (job `terraform` del CI).
- [x] `scripts/deploy.sh` despliega desde cero en el Learner Lab; `scripts/smoke_aws.sh` → todo ✓ (12 servicios × 2 instancias).
- [x] Registro + login contra el ALB y perfil creado por eventos reales; además, el flujo completo de usuario de la app (`test_app.py`) pasa contra AWS.
- [x] Logs JSON en CloudWatch Logs; Logs Insights sigue un `correlation_id` por identity, history y profiles (en instancias distintas).
- [x] `scripts/destroy.sh` elimina los 139 recursos y comprueba con la CLI que no queda ALB, Auto Scaling Group, instancias, NAT, tablas ni repositorios ECR.
- [x] Capturas de consola en `docs/evidencias/aws/` (Auto Scaling Group, target group, listener del ALB); la consulta de CloudWatch Logs Insights está documentada como texto en `fase-08-despliegue.md`.

## Resultado

- Desplegado en el Learner Lab el 6 dic: ECR (12 imágenes), Auto Scaling Group de 2 × `t3.small` con
  Docker Compose, ALB con 12 target groups y reglas, 13 tablas, bus + 10 colas con DLQ, secretos en
  SSM, 12 grupos de logs y política de escalado por CPU ([ADR-0004](../adr/0004-despliegue-ec2-autoscaling-compose.md)).
- Evidencias en [`docs/evidencias/aws/fase-08-despliegue.md`](../evidencias/aws/fase-08-despliegue.md)
  y capturas de la app servida por el ALB en `docs/evidencias/aws/`.
- Incidencias encontradas y resueltas: laboratorio equivocado (sin permisos), ECS no disponible en el
  Learner Lab (cambio a EC2), dependencia ECR → ALB en el paso `-target`, y rol de servicio de Auto
  Scaling que tarda en estar disponible en su primer uso (reintento automático en `deploy.sh`).
