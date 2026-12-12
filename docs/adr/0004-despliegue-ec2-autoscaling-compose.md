# ADR-0004: Despliegue en un Auto Scaling Group de EC2 con Docker Compose (sustituye a ADR-0003)

- **Estado:** aceptada
- **Fecha:** 2026-12-06
- **Sustituye a:** [ADR-0003](0003-despliegue-ecs-fargate.md)

## Contexto / problema

ADR-0003 eligió ECS Fargate. Al desplegar en el **Learner Lab de AWS Academy** comprobamos con la
CLI que la cuenta **no permite ECS** (ni siquiera `ecs:ListClusters`), ni EKS, App Runner o Lightsail
Containers. Sí permite: ECR, EC2 (instancias pequeñas, hasta `t3.small`), Auto Scaling, ALB,
DynamoDB, SQS, EventBridge, SSM, CloudWatch y Lambda, con el perfil `LabInstanceProfile` (rol
`LabRole`).

Hay que seguir cumpliendo: contenedores, despliegue reproducible, escalado horizontal de los
componentes con más carga, health checks y reinicio automático.

## Alternativas consideradas

1. **Una única instancia EC2 con Docker Compose.** Lo más simple, pero sin escalado horizontal y con un
   punto único de fallo.
2. **Una instancia por servicio** (12 grupos de Auto Scaling). Escalado fino, pero 12 `t3.small`
   encendidas multiplican el coste y el tiempo de arranque.
3. **Un Auto Scaling Group de instancias idénticas**, cada una con todos los servicios en Docker
   Compose, detrás del ALB con un target group por servicio.

## Decisión

Alternativa 3:

- **Imágenes en ECR** (las mismas que en local y en el CI). Cada instancia arranca con un *user data*
  que instala Docker, lee los secretos de SSM, descarga las imágenes y levanta el `docker-compose.yml`
  generado por Terraform (`infra/terraform/templates/`).
- **Instancias intercambiables**: no guardan estado (todo vive en DynamoDB, SQS y EventBridge). Dentro
  de cada instancia los servicios se llaman por la red de Compose, igual que en local.
- **ALB con un target group por servicio**: enruta por prefijo de ruta y reparte entre instancias; su
  health check (`/health`) se hace por servicio y por instancia.
- **Tolerancia a fallos**: `restart: unless-stopped` reinicia un contenedor caído; si un servicio de
  una instancia deja de responder al ALB, el Auto Scaling Group (`health_check_type = "ELB"`)
  sustituye la instancia.
- **Escalado horizontal**: 2 instancias por defecto (alta disponibilidad en 2 zonas), máximo 3, con
  *target tracking* sobre la CPU media (60 %). Los consumidores de SQS de varias instancias compiten
  por los mensajes, de modo que el procesamiento de eventos también escala (y es idempotente).
- **Despliegues progresivos**: cambiar `image_tag` crea una versión nueva de la *launch template* y
  las instancias se sustituyen de una en una, sin bajar de una sana. El Learner Lab deniega
  `autoscaling:StartInstanceRefresh` (comprobado en la fase 12), así que lo hace
  `scripts/roll_instances.sh` desde `deploy.sh`: termina una instancia antigua sin reducir la
  capacidad deseada y espera a que la nueva esté sana en todos los target groups. En una cuenta
  normal se puede usar el *instance refresh* del ASG con `-var instance_refresh=true`.
- **Logs** de cada contenedor a CloudWatch Logs (`/urbanmove/<servicio>`, un stream por instancia).
- Se mantienen las decisiones de ADR-0003 sobre red sin NAT, secretos en SSM, estado local de
  Terraform y despliegue desde script local.

## Consecuencias

- ✅ Funciona con los permisos del Learner Lab y conserva escalado horizontal, health checks,
  reinicio automático y despliegue reproducible.
- ✅ Más barato que Fargate: 2 × `t3.small` + ALB ≈ 0,08 $/h.
- ✅ El `docker-compose.yml` de producción es casi idéntico al local: lo que se prueba en local es lo
  que se despliega.
- ⚠️ El escalado es por instancia completa, no por servicio: si solo `reservations` está saturado, se
  añade una instancia con todos los servicios. Con ECS se podría escalar cada servicio por separado.
- ⚠️ Arranque más lento (~5-7 min: instalar Docker y descargar 12 imágenes). Se podría reducir con una
  AMI propia con Docker y las imágenes precargadas.
- ⚠️ Un servicio que falla de forma persistente provoca la sustitución de la instancia entera.
