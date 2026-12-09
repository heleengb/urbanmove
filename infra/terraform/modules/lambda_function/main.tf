# Función Lambda (python3.13, rol LabRole) con su log group y, según el caso:
# - una cola SQS como origen (event source mapping con fallo parcial de lote), o
# - una programación de EventBridge (bus default) con DLQ para la invocación asíncrona.
# El zip lo genera scripts/package_lambda.sh en build/lambdas/<nombre>.zip.

variable "name" {
  type = string
}

variable "zip_path" {
  description = "Ruta del zip generado por scripts/package_lambda.sh."
  type        = string
}

variable "role_arn" {
  description = "En AWS Academy no se pueden crear roles: LabRole."
  type        = string
}

variable "environment" {
  type    = map(string)
  default = {}
}

variable "timeout" {
  type    = number
  default = 30
}

variable "memory_size" {
  type    = number
  default = 256
}

variable "log_retention_days" {
  type    = number
  default = 7
}

variable "queue_arn" {
  description = "Cola SQS de entrada. Obligatoria salvo que la Lambda sea programada (schedule_expression)."
  type        = string
  default     = null
}

variable "batch_size" {
  type    = number
  default = 10
}

variable "maximum_concurrency" {
  description = "Invocaciones simultáneas máximas desde la cola (procesamiento en paralelo acotado; mínimo 2)."
  type        = number
  default     = 5
}

variable "schedule_expression" {
  description = "p. ej. rate(5 minutes); null si la Lambda se alimenta de una cola."
  type        = string
  default     = null
}

variable "async_retries" {
  description = "Reintentos de la invocación asíncrona (programada) antes de ir a la DLQ."
  type        = number
  default     = 2
}

variable "tags" {
  type    = map(string)
  default = {}
}

locals {
  module_name = replace(var.name, "-", "_")
  scheduled   = var.schedule_expression != null
}

resource "aws_cloudwatch_log_group" "this" {
  name              = "/aws/lambda/${var.name}"
  retention_in_days = var.log_retention_days
  tags              = var.tags
}

# DLQ de la invocación asíncrona: solo para las Lambdas programadas (las de SQS usan la DLQ de su cola).
resource "aws_sqs_queue" "async_dlq" {
  count                     = local.scheduled ? 1 : 0
  name                      = "${var.name}-dlq"
  message_retention_seconds = 1209600 # 14 días
  sqs_managed_sse_enabled   = true
  tags                      = var.tags
}

resource "aws_lambda_function" "this" {
  function_name = var.name
  role          = var.role_arn
  runtime       = "python3.13"
  architectures = ["x86_64"]
  handler       = "${local.module_name}.handler.handler"
  filename      = var.zip_path
  # Sin el zip (p. ej. `terraform validate` en el CI) no hay hash; deploy.sh lo genera antes.
  source_code_hash = fileexists(var.zip_path) ? filebase64sha256(var.zip_path) : null
  timeout          = var.timeout
  memory_size      = var.memory_size

  environment {
    variables = var.environment
  }

  dynamic "dead_letter_config" {
    for_each = local.scheduled ? [1] : []
    content {
      target_arn = aws_sqs_queue.async_dlq[0].arn
    }
  }

  logging_config {
    log_format = "Text" # la app ya escribe JSON; así no se envuelve dos veces
    log_group  = aws_cloudwatch_log_group.this.name
  }

  tags = var.tags
}

# ------------------------------------------------------------------------- origen: cola SQS
resource "aws_lambda_event_source_mapping" "queue" {
  # El ARN de la cola no se conoce al planificar: el count sale de schedule_expression (literal).
  count                   = local.scheduled ? 0 : 1
  function_name           = aws_lambda_function.this.arn
  event_source_arn        = var.queue_arn
  batch_size              = var.batch_size
  function_response_types = ["ReportBatchItemFailures"]

  scaling_config {
    maximum_concurrency = var.maximum_concurrency
  }
}

# ------------------------------------------------------------------------- origen: programación
resource "aws_lambda_function_event_invoke_config" "this" {
  count                  = local.scheduled ? 1 : 0
  function_name          = aws_lambda_function.this.function_name
  maximum_retry_attempts = var.async_retries
}

resource "aws_cloudwatch_event_rule" "schedule" {
  count               = local.scheduled ? 1 : 0
  name                = "${var.name}-schedule"
  description         = "Ejecuta ${var.name} periódicamente"
  schedule_expression = var.schedule_expression
  tags                = var.tags
}

resource "aws_cloudwatch_event_target" "schedule" {
  count     = local.scheduled ? 1 : 0
  rule      = aws_cloudwatch_event_rule.schedule[0].name
  target_id = var.name
  arn       = aws_lambda_function.this.arn
}

resource "aws_lambda_permission" "schedule" {
  count         = local.scheduled ? 1 : 0
  statement_id  = "AllowEventBridgeSchedule"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.this.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.schedule[0].arn
}

output "function_name" {
  value = aws_lambda_function.this.function_name
}

output "function_arn" {
  value = aws_lambda_function.this.arn
}

output "log_group" {
  value = aws_cloudwatch_log_group.this.name
}

output "async_dlq_name" {
  value = local.scheduled ? aws_sqs_queue.async_dlq[0].name : null
}
