# Observabilidad en CloudWatch: métricas de negocio a partir de los logs JSON, alarmas y panel.
# Los logs de cada contenedor van a /urbanmove/<servicio> (compute.tf) y llevan `service`,
# `level`, `message`, `event_type` y `correlation_id`.

locals {
  namespace = "UrbanMove"

  # Métricas de negocio: (grupo de logs, patrón) -> métrica.
  business_metrics = {
    ReservationsCreated  = { group = "reservations", pattern = "{ $.message = \"Evento publicado\" && $.event_type = \"VehicleReserved\" }" }
    ReservationsRejected = { group = "reservations", pattern = "{ $.message = \"Evento publicado\" && $.event_type = \"ReservationRejected\" }" }
    RidesFinished        = { group = "rides", pattern = "{ $.message = \"Evento publicado\" && $.event_type = \"RideFinished\" }" }
    MaintenanceOrders    = { group = "maintenance", pattern = "{ $.message = \"Evento publicado\" && $.event_type = \"MaintenanceOrderCreated\" }" }
    RelocationOrders     = { group = "relocation", pattern = "{ $.message = \"Evento publicado\" && $.event_type = \"RelocationOrderCreated\" }" }
  }

  # Métricas técnicas por servicio (dimensión Service = campo `service` del log).
  service_metrics = {
    EventsProcessed = "{ $.message = \"Evento procesado\" }"
    EventsFailed    = "{ $.message = \"Error procesando evento; se reintentará\" }"
    ErrorLogs       = "{ $.level = \"ERROR\" }"
  }
  service_metric_filters = {
    for pair in setproduct(keys(local.containers), keys(local.service_metrics)) :
    "${pair[0]}-${pair[1]}" => { group = pair[0], metric = pair[1], pattern = local.service_metrics[pair[1]] }
  }

  dlq_names = concat(
    [for q in module.queue : q.dlq_name],
    compact([for l in module.lambda : l.async_dlq_name]),
  )
  alarm_actions = var.alarm_email == "" ? [] : [aws_sns_topic.alarms[0].arn]
}

# ------------------------------------------------------------------------- métricas desde logs
resource "aws_cloudwatch_log_metric_filter" "business" {
  for_each       = local.business_metrics
  name           = each.key
  log_group_name = aws_cloudwatch_log_group.this[each.value.group].name
  pattern        = each.value.pattern

  metric_transformation {
    name          = each.key
    namespace     = local.namespace
    value         = "1"
    default_value = "0"
  }
}

# Total sin dimensión (las alarmas no pueden sumar dimensiones con SEARCH).
resource "aws_cloudwatch_log_metric_filter" "events_failed_total" {
  for_each       = local.containers
  name           = "${each.key}-EventsFailedTotal"
  log_group_name = aws_cloudwatch_log_group.this[each.key].name
  pattern        = local.service_metrics["EventsFailed"]

  metric_transformation {
    name          = "EventsFailedTotal"
    namespace     = local.namespace
    value         = "1"
    default_value = "0"
  }
}

resource "aws_cloudwatch_log_metric_filter" "service" {
  for_each       = local.service_metric_filters
  name           = each.key
  log_group_name = aws_cloudwatch_log_group.this[each.value.group].name
  pattern        = each.value.pattern

  metric_transformation {
    name       = each.value.metric
    namespace  = local.namespace
    value      = "1"
    dimensions = { Service = "$.service" }
  }
}

# ------------------------------------------------------------------------- avisos (opcional)
resource "aws_sns_topic" "alarms" {
  count = var.alarm_email == "" ? 0 : 1
  name  = "urbanmove-alarms"
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alarm_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alarms[0].arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

# ------------------------------------------------------------------------- alarmas
resource "aws_cloudwatch_metric_alarm" "dlq" {
  for_each            = toset(local.dlq_names)
  alarm_name          = "urbanmove-dlq-${each.key}"
  alarm_description   = "Hay mensajes en la DLQ ${each.key}: revisar y reprocesar (redrive)."
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = each.key }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "unhealthy" {
  for_each            = aws_lb_target_group.this
  alarm_name          = "urbanmove-unhealthy-${each.key}"
  alarm_description   = "Alguna instancia no responde al health check de ${each.key}."
  namespace           = "AWS/ApplicationELB"
  metric_name         = "UnHealthyHostCount"
  dimensions          = { TargetGroup = each.value.arn_suffix, LoadBalancer = aws_lb.main.arn_suffix }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "lambda_errors" {
  for_each            = module.lambda
  alarm_name          = "urbanmove-lambda-errors-${each.key}"
  alarm_description   = "La Lambda ${each.key} está fallando."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = each.value.function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "alb_5xx" {
  alarm_name          = "urbanmove-alb-5xx"
  alarm_description   = "Más de 10 respuestas 5xx de los servicios en 5 minutos."
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  dimensions          = { LoadBalancer = aws_lb.main.arn_suffix }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 10
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "events_failed" {
  alarm_name          = "urbanmove-events-failed"
  alarm_description   = "Consumidores de eventos con errores (se reintentan; tras 5 intentos, DLQ)."
  namespace           = local.namespace
  metric_name         = "EventsFailedTotal"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "no_instances" {
  alarm_name          = "urbanmove-sin-instancias"
  alarm_description   = "Menos de una instancia en servicio en el Auto Scaling Group."
  namespace           = "AWS/AutoScaling"
  metric_name         = "GroupInServiceInstances"
  dimensions          = { AutoScalingGroupName = aws_autoscaling_group.app.name }
  statistic           = "Minimum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

# ------------------------------------------------------------------------- panel
resource "aws_cloudwatch_dashboard" "main" {
  dashboard_name = "urbanmove"
  dashboard_body = jsonencode({
    widgets = [
      {
        type       = "text", x = 0, y = 0, width = 24, height = 2
        properties = { markdown = "## UrbanMove · operación\nNegocio y eventos a partir de los logs JSON (`/urbanmove/<servicio>`), salud del ALB, CPU del Auto Scaling Group, Lambdas y DLQs. Las alarmas avisan de mensajes en DLQ, servicios no sanos y errores." }
      },
      {
        type = "metric", x = 0, y = 2, width = 8, height = 6
        properties = {
          title   = "Negocio (por minuto)", region = var.aws_region, view = "timeSeries", stat = "Sum", period = 60
          metrics = [for m in keys(local.business_metrics) : [local.namespace, m]]
        }
      },
      {
        type = "metric", x = 8, y = 2, width = 8, height = 6
        properties = {
          title   = "Eventos procesados por servicio", region = var.aws_region, view = "timeSeries", period = 60
          metrics = [[{ expression = "SEARCH('{${local.namespace},Service} MetricName=\"EventsProcessed\"', 'Sum', 60)", id = "processed" }]]
        }
      },
      {
        type = "metric", x = 16, y = 2, width = 8, height = 6
        properties = {
          title = "Eventos fallidos y logs ERROR", region = var.aws_region, view = "timeSeries", period = 60
          metrics = [
            [{ expression = "SEARCH('{${local.namespace},Service} MetricName=\"EventsFailed\"', 'Sum', 60)", id = "failed" }],
            [{ expression = "SEARCH('{${local.namespace},Service} MetricName=\"ErrorLogs\"', 'Sum', 60)", id = "errors" }],
          ]
        }
      },
      {
        type = "metric", x = 0, y = 8, width = 8, height = 6
        properties = {
          title = "ALB: peticiones, 5xx y latencia p95", region = var.aws_region, view = "timeSeries", period = 60
          metrics = [
            ["AWS/ApplicationELB", "RequestCount", "LoadBalancer", aws_lb.main.arn_suffix, { stat = "Sum" }],
            ["AWS/ApplicationELB", "HTTPCode_Target_5XX_Count", "LoadBalancer", aws_lb.main.arn_suffix, { stat = "Sum" }],
            ["AWS/ApplicationELB", "TargetResponseTime", "LoadBalancer", aws_lb.main.arn_suffix, { stat = "p95", yAxis = "right" }],
          ]
        }
      },
      {
        type = "metric", x = 8, y = 8, width = 8, height = 6
        properties = {
          title = "Auto Scaling: CPU media e instancias", region = var.aws_region, view = "timeSeries", period = 60
          metrics = [
            ["AWS/EC2", "CPUUtilization", "AutoScalingGroupName", aws_autoscaling_group.app.name, { stat = "Average" }],
            ["AWS/AutoScaling", "GroupInServiceInstances", "AutoScalingGroupName", aws_autoscaling_group.app.name, { stat = "Maximum", yAxis = "right" }],
          ]
          annotations = { horizontal = [{ label = "objetivo de escalado", value = 60 }] }
        }
      },
      {
        type = "metric", x = 16, y = 8, width = 8, height = 6
        properties = {
          title = "Lambdas: invocaciones y errores", region = var.aws_region, view = "timeSeries", period = 300
          metrics = concat(
            [for k, l in module.lambda : ["AWS/Lambda", "Invocations", "FunctionName", l.function_name, { stat = "Sum" }]],
            [for k, l in module.lambda : ["AWS/Lambda", "Errors", "FunctionName", l.function_name, { stat = "Sum" }]],
          )
        }
      },
      {
        type = "metric", x = 0, y = 14, width = 12, height = 6
        properties = {
          title   = "Mensajes en DLQs", region = var.aws_region, view = "timeSeries", stat = "Maximum", period = 60
          metrics = [for q in local.dlq_names : ["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", q]]
        }
      },
      {
        type = "alarm", x = 12, y = 14, width = 12, height = 6
        properties = {
          title = "Alarmas"
          alarms = concat(
            [for a in aws_cloudwatch_metric_alarm.dlq : a.arn],
            [for a in aws_cloudwatch_metric_alarm.lambda_errors : a.arn],
            [aws_cloudwatch_metric_alarm.alb_5xx.arn, aws_cloudwatch_metric_alarm.events_failed.arn, aws_cloudwatch_metric_alarm.no_instances.arn],
          )
        }
      },
      {
        type = "log", x = 0, y = 20, width = 24, height = 6
        properties = {
          title  = "Últimos errores (con correlation_id para seguir el flujo)"
          region = var.aws_region
          view   = "table"
          query  = "SOURCE ${join(" | SOURCE ", [for g in aws_cloudwatch_log_group.this : "'${g.name}'"])} | fields @timestamp, service, message, event_type, correlation_id | filter level = \"ERROR\" | sort @timestamp desc | limit 20"
        }
      },
    ]
  })
}
