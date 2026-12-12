# Cómputo: imágenes en ECR y un Auto Scaling Group de instancias EC2 que ejecutan todos los
# servicios con Docker Compose, detrás de un ALB con enrutado por prefijo de ruta (ADR-0004).
# ECS/Fargate no está disponible en el Learner Lab de AWS Academy.

resource "aws_ecr_repository" "this" {
  for_each = toset(local.images)

  name                 = "urbanmove/${each.key}"
  image_tag_mutability = "MUTABLE"
  force_delete         = true # permite destroy aunque tenga imágenes

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "this" {
  for_each   = aws_ecr_repository.this
  repository = each.value.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Conservar solo las 5 últimas imágenes"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 5 }
      action       = { type = "expire" }
    }]
  })
}

locals {
  registry = "${data.aws_caller_identity.current.account_id}.dkr.ecr.${var.aws_region}.amazonaws.com"

  # Prioridad de cada regla del listener: servicios 10, 20, 30... (orden alfabético estable) y las
  # apps con su prioridad propia (la app de usuarios, "/*", la última).
  rule_priority = merge(
    { for i, k in keys(local.services) : k => 10 * (i + 1) },
    { for k, v in local.apps : k => v.priority },
  )

  compose = templatefile("${path.module}/templates/docker-compose.yml.tftpl", {
    services  = local.containers
    registry  = local.registry
    image_tag = var.image_tag
    region    = var.aws_region
  })
}

# ------------------------------------------------------------------------- seguridad de red
resource "aws_security_group" "alb" {
  name        = "urbanmove-alb"
  description = "ALB publico de UrbanMove"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    description = "HTTP"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = var.allowed_cidrs
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "instances" {
  name        = "urbanmove-instances"
  description = "Instancias de la app: solo aceptan trafico del ALB"
  vpc_id      = data.aws_vpc.default.id

  dynamic "ingress" {
    for_each = local.containers
    content {
      description     = ingress.key
      from_port       = ingress.value.port
      to_port         = ingress.value.port
      protocol        = "tcp"
      security_groups = [aws_security_group.alb.id]
    }
  }

  # Salida a Internet con IP pública: ECR, DynamoDB, SQS, EventBridge, SSM y CloudWatch Logs.
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# ------------------------------------------------------------------------- balanceador
resource "aws_lb" "main" {
  name               = "urbanmove"
  load_balancer_type = "application"
  security_groups    = [aws_security_group.alb.id]
  subnets            = data.aws_subnets.public.ids
  idle_timeout       = 120 # Streamlit mantiene websockets abiertos
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.main.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type = "fixed-response"
    fixed_response {
      content_type = "application/json"
      message_body = "{\"detail\":\"Ruta no encontrada\"}"
      status_code  = "404"
    }
  }
}

# Un target group por servicio: el ALB comprueba la salud de cada servicio en cada instancia.
resource "aws_lb_target_group" "this" {
  for_each = local.containers

  name                 = substr("um-${each.key}", 0, 32)
  port                 = each.value.port
  protocol             = "HTTP"
  target_type          = "instance"
  vpc_id               = data.aws_vpc.default.id
  deregistration_delay = 10

  health_check {
    path                = each.value.health
    matcher             = "200"
    interval            = 15
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener_rule" "this" {
  for_each = local.containers

  listener_arn = aws_lb_listener.http.arn
  priority     = local.rule_priority[each.key]

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.this[each.key].arn
  }

  condition {
    path_pattern {
      values = each.value.paths
    }
  }
}

# ------------------------------------------------------------------------- instancias
data "aws_ssm_parameter" "al2023" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

resource "aws_cloudwatch_log_group" "this" {
  for_each          = local.containers
  name              = "/urbanmove/${each.key}"
  retention_in_days = var.log_retention_days
}

resource "aws_launch_template" "app" {
  name_prefix   = "urbanmove-"
  image_id      = data.aws_ssm_parameter.al2023.value
  instance_type = var.instance_type

  # En AWS Academy no se pueden crear roles: LabInstanceProfile da a la instancia el rol LabRole.
  iam_instance_profile {
    name = "LabInstanceProfile"
  }

  network_interfaces {
    associate_public_ip_address = true # sin NAT: salida directa a Internet
    security_groups             = [aws_security_group.instances.id]
  }

  # CPU por minuto: el escalado por CPU (target tracking) evalúa periodos de 60 s; con la
  # monitorización básica (cada 5 min) reacciona tarde o no llega a dispararse.
  monitoring {
    enabled = true
  }

  # IMDSv2 obligatorio; hop limit 2 para que los contenedores obtengan las credenciales del rol.
  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  user_data = base64encode(templatefile("${path.module}/templates/user_data.sh.tftpl", {
    region          = var.aws_region
    registry        = local.registry
    compose_b64     = base64gzip(local.compose) # gzip: el user_data no puede pasar de 16 KB
    compose_version = "v2.29.7"
    jwt_parameter   = aws_ssm_parameter.jwt_secret.name
    admin_parameter = aws_ssm_parameter.admin_password.name
  }))

  tag_specifications {
    resource_type = "instance"
    tags          = { Name = "urbanmove", Project = "urbanmove" }
  }
}

resource "aws_autoscaling_group" "app" {
  name                = "urbanmove"
  vpc_zone_identifier = data.aws_subnets.public.ids
  min_size            = min(var.min_instances, var.instances)
  max_size            = max(var.max_instances, var.instances)
  desired_capacity    = var.instances
  target_group_arns   = [for tg in aws_lb_target_group.this : tg.arn]

  # Si un servicio de una instancia deja de responder al ALB, la instancia se sustituye.
  health_check_type         = "ELB"
  enabled_metrics           = ["GroupInServiceInstances", "GroupDesiredCapacity", "GroupTotalInstances"]
  health_check_grace_period = 420 # instalar Docker y descargar 12 imágenes

  launch_template {
    id      = aws_launch_template.app.id
    version = aws_launch_template.app.latest_version
  }

  # Al cambiar de versión (image_tag), las instancias se sustituyen de forma progresiva. El Learner
  # Lab deniega autoscaling:StartInstanceRefresh, así que por defecto lo hace scripts/deploy.sh
  # (roll_instances); en una cuenta normal se puede activar con -var instance_refresh=true.
  dynamic "instance_refresh" {
    for_each = var.instance_refresh ? [1] : []
    content {
      strategy = "Rolling"
      preferences {
        min_healthy_percentage = 50
        instance_warmup        = 420
      }
    }
  }

  tag {
    key                 = "Project"
    value               = "urbanmove"
    propagate_at_launch = true
  }

  depends_on = [aws_cloudwatch_log_group.this]
}

# Escalado horizontal por CPU media del grupo.
resource "aws_autoscaling_policy" "cpu" {
  name                   = "urbanmove-cpu"
  autoscaling_group_name = aws_autoscaling_group.app.name
  policy_type            = "TargetTrackingScaling"

  target_tracking_configuration {
    target_value = 60
    predefined_metric_specification {
      predefined_metric_type = "ASGAverageCPUUtilization"
    }
  }
}
