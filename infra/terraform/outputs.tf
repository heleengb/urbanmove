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

output "autoscaling_group" {
  value = aws_autoscaling_group.app.name
}

output "target_groups" {
  value = { for k, tg in aws_lb_target_group.this : k => tg.arn }
}

output "log_groups" {
  value = { for k, g in aws_cloudwatch_log_group.this : k => g.name }
}

output "event_bus" {
  value = { name = aws_cloudwatch_event_bus.main.name, arn = aws_cloudwatch_event_bus.main.arn }
}

# Colas de entrada de cada consumidor y sus DLQ.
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

output "datalake_bucket" {
  value = local.datalake_bucket
}

output "lambdas" {
  value = {
    for k, l in module.lambda : k => {
      function  = l.function_name
      log_group = l.log_group
      async_dlq = l.async_dlq_name
    }
  }
}

output "glue_database" {
  value = one(aws_glue_catalog_database.urbanmove[*].name)
}

output "athena_workgroup" {
  value = one(aws_athena_workgroup.urbanmove[*].name)
}
