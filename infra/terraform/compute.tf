# Imágenes, red, balanceador y contenedores.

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

resource "aws_security_group" "tasks" {
  name        = "urbanmove-tasks"
  description = "Tareas ECS: solo aceptan trafico del ALB"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    description     = "Microservicios"
    from_port       = 8000
    to_port         = 8000
    protocol        = "tcp"
    security_groups = [aws_security_group.alb.id]
  }

  ingress {
    description     = "Apps Streamlit"
    from_port       = 8501
    to_port         = 8501
    protocol        = "tcp"
    security_groups = [aws_security_group.alb.id]
  }

  # Salida a Internet con IP pública: ECR, DynamoDB, SQS, EventBridge, SSM y el propio ALB.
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

# ------------------------------------------------------------------------- ECS
resource "aws_ecs_cluster" "main" {
  name = "urbanmove"

  setting {
    name  = "containerInsights"
    value = "disabled" # métricas detalladas de pago; se usan las métricas básicas
  }
}

module "service" {
  source   = "./modules/ecs_service"
  for_each = local.services

  name          = each.key
  cluster_id    = aws_ecs_cluster.main.id
  cluster_name  = aws_ecs_cluster.main.name
  image         = "${aws_ecr_repository.this[each.key].repository_url}:${var.image_tag}"
  desired_count = var.desired_count
  role_arn      = data.aws_iam_role.lab.arn
  aws_region    = var.aws_region

  environment = merge(local.common_env, each.value.env)
  secrets = merge(
    { JWT_SECRET = aws_ssm_parameter.jwt_secret.arn },
    each.key == "identity" ? { BOOTSTRAP_ADMIN_PASSWORD = aws_ssm_parameter.admin_password.arn } : {},
  )

  vpc_id             = data.aws_vpc.default.id
  subnet_ids         = data.aws_subnets.public.ids
  security_group_ids = [aws_security_group.tasks.id]
  listener_arn       = aws_lb_listener.http.arn
  path_patterns      = each.value.paths
  # keys() devuelve las claves ordenadas: prioridades estables 10, 20, 30...
  priority = 10 * (index(keys(local.services), each.key) + 1)

  autoscaling = try(each.value.autoscaling, false) ? {
    min_capacity = 1
    max_capacity = 3
    cpu_target   = 60
  } : null

  log_retention_days = var.log_retention_days
}

module "app" {
  source   = "./modules/ecs_service"
  for_each = local.apps

  name              = each.key
  cluster_id        = aws_ecs_cluster.main.id
  cluster_name      = aws_ecs_cluster.main.name
  image             = "${aws_ecr_repository.this[each.key].repository_url}:${var.image_tag}"
  container_port    = 8501
  health_check_path = "/_stcore/health"
  desired_count     = var.desired_count
  role_arn          = data.aws_iam_role.lab.arn
  aws_region        = var.aws_region
  environment       = { for v in each.value.url_vars : v => local.service_url }

  vpc_id             = data.aws_vpc.default.id
  subnet_ids         = data.aws_subnets.public.ids
  security_group_ids = [aws_security_group.tasks.id]
  listener_arn       = aws_lb_listener.http.arn
  path_patterns      = each.value.paths
  priority           = each.value.priority

  log_retention_days = var.log_retention_days
}
