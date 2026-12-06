# ADR-0003: Despliegue en ECS Fargate tras un único ALB, sin NAT y con despliegue desde script local

- **Estado:** sustituida por [ADR-0004](0004-despliegue-ec2-autoscaling-compose.md) (ECS no está disponible en el Learner Lab)
- **Fecha:** 2026-12-06

## Contexto / problema

Hay que desplegar 12 microservicios y una app web en AWS Academy con estas restricciones:

- Presupuesto total de 40 $ y sesiones de laboratorio de ~4 h.
- No se pueden crear roles IAM: solo existe `LabRole`.
- Las credenciales son temporales y cambian en cada sesión.
- El enunciado valora contenedores en ECS, imágenes en ECR, escalado horizontal, health checks,
  reinicio automático e infraestructura como código.

## Alternativas consideradas

1. **EC2 + Docker Compose.** Barato y es el mismo compose que en local, pero una sola máquina: no hay
   escalado por servicio, el reinicio depende de Docker y la instancia es un punto único de fallo.
2. **App Runner.** Muy sencillo por servicio, pero necesita un rol de servicio propio (no permitido en
   Academy) y no está disponible en todas las cuentas del laboratorio.
3. **EKS (Kubernetes).** El plano de control cuesta ~0,10 $/h por sí solo y la complejidad no aporta
   nada al objetivo del proyecto.
4. **ECS Fargate** con una tarea mínima (0,25 vCPU / 0,5 GB) por servicio detrás de **un ALB
   compartido** con enrutado por prefijo de ruta.

Y para la red: subredes privadas + **NAT Gateway** (~0,045 $/h + tráfico, el recurso más caro del
proyecto) frente a **subredes públicas de la VPC por defecto** con IP pública por tarea.

Y para el despliegue: desde **GitHub Actions** frente a un **script local** (`scripts/deploy.sh`).

## Decisión

- **ECS Fargate + un ALB** (alternativa 4). Cada servicio es un `aws_ecs_service` independiente, con
  su imagen en ECR, su target group con health check (`/health`), *circuit breaker* con rollback y
  logs en CloudWatch. `reservations`, `rides` y `availability` escalan de 1 a 3 tareas por CPU (60 %).
- **Sin NAT**: tareas en subredes públicas con IP pública; el security group de las tareas solo
  admite tráfico desde el ALB. Las tareas llegan a ECR, DynamoDB, SQS, EventBridge y SSM por Internet.
- **Rol `LabRole`** como rol de ejecución y de tarea.
- **Secretos** (JWT, contraseña del admin) generados por Terraform (`random_password`) y guardados en
  **SSM Parameter Store** (`SecureString`); las tareas los reciben con `secrets` de la task definition.
- **Despliegue desde script local**: las credenciales de Academy caducan cada pocas horas, así que
  guardarlas en GitHub obligaría a actualizarlas en cada sesión y aumentaría el riesgo de exponerlas.
  El CI construye y prueba las imágenes y valida el Terraform; `scripts/deploy.sh` las publica en ECR
  y aplica Terraform con la etiqueta del commit.
- **Estado de Terraform local** (ignorado por git): la cuenta de Academy puede desaparecer, así que un
  backend remoto en S3 no aportaría continuidad.

## Consecuencias

- ✅ Escalado y reinicio independientes por servicio; un servicio caído no afecta a los demás.
- ✅ Coste ~0,25-0,30 $/h con todo encendido (13 tareas, IPs públicas y ALB); ~1 $ por sesión de 4 h.
  `scripts/destroy.sh` lo elimina todo y comprueba que no queda nada de pago.
- ✅ Despliegue reproducible con un comando y etiqueta de imagen trazable al commit.
- ⚠️ Las llamadas entre servicios pasan por el ALB público (salen y vuelven a entrar): más latencia
  que una red interna. Mitigación posible: ECS Service Connect o un ALB interno (requieren cambios de
  red que no compensan en este proyecto).
- ⚠️ Las tareas tienen IP pública; el security group impide el acceso directo, pero en producción
  irían en subredes privadas con NAT o *VPC endpoints*.
- ⚠️ El estado de Terraform contiene los secretos en claro: no se versiona y se borra con la cuenta.
