output "alb_url" {
  description = "URL pública: la raíz abre la app de usuarios; las APIs por prefijo (/zones, /auth/...)."
  value       = "http://${aws_lb.main.dns_name}"
}

output "account_id" {
  value = data.aws_caller_identity.current.account_id
}

output "lab_role_arn" {
  value = data.aws_iam_role.lab.arn
}

output "ecr_repositories" {
  value = { for k, r in aws_ecr_repository.this : k => r.repository_url }
}

output "ecs_cluster" {
  value = aws_ecs_cluster.main.name
}

output "ecs_services" {
  value = concat([for s in module.service : s.service_name], [for a in module.app : a.service_name])
}

output "target_groups" {
  value = merge(
    { for k, s in module.service : k => s.target_group_arn },
    { for k, a in module.app : k => a.target_group_arn },
  )
}

output "event_bus" {
  value = { name = aws_cloudwatch_event_bus.main.name, arn = aws_cloudwatch_event_bus.main.arn }
}

# Para la fase 10 (Lambdas): colas de entrada y sus DLQ.
output "queues" {
  value = {
    for k, q in module.queue : k => {
      arn     = q.queue_arn
      url     = q.queue_url
      dlq     = q.dlq_name
      dlq_arn = q.dlq_arn
    }
  }
}

output "tables" {
  value = { for k, t in module.table : k => t.arn }
}

output "jwt_secret_parameter" {
  value = aws_ssm_parameter.jwt_secret.name
}

output "admin_email" {
  value = var.admin_email
}

output "admin_password" {
  description = "Ver con: terraform output -raw admin_password"
  value       = random_password.admin.result
  sensitive   = true
}

output "subnet_ids" {
  value = data.aws_subnets.public.ids
}
