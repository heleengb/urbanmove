# Las 5 Lambdas (fase 10). Zips generados por scripts/package_lambda.sh --all (lo hace deploy.sh).
# Las que llaman a servicios lo hacen a través del ALB público (las Lambdas no van en la VPC: sin
# NAT Gateway no tendrían salida a Internet).

locals {
  lambda_zip_dir = "${path.module}/../../build/lambdas"
  alb_url        = "http://${aws_lb.main.dns_name}"

  relocation_rule = {
    DEFICIT_MIN_AVAILABLE = "3"
    DEFICIT_MIN_DEMAND    = "10"
    SURPLUS_RATIO         = "0.5"
  }

  lambdas = {
    # ---------------------------------------------------------------- alimentadas por SQS
    "reservation-expiry" = {
      queue = "reservation-expiry"
      env = {
        RESERVATIONS_URL = local.alb_url
        JWT_SECRET       = aws_ssm_parameter.jwt_secret.value
      }
    }
    "datalake-ingest" = {
      queue = "datalake-ingest"
      env   = { DATALAKE_BUCKET = local.datalake_bucket }
    }
    "maintenance-detector" = {
      queue = "maintenance-detector"
      env = {
        EVENT_BUS_NAME        = aws_cloudwatch_event_bus.main.name
        BATTERY_LOW_THRESHOLD = "20"
        USES_BEFORE_REVISION  = "50"
      }
    }
    # ---------------------------------------------------------------- programadas
    "datamart-builder" = {
      schedule = var.datamarts_schedule
      # Con ~15.000 eventos en 24 h agotaba 120 s/512 MB (prueba de carga, docs/evidencias/carga).
      # Más memoria da más CPU y red en Lambda: 13.242 eventos en 79 s con 1024 MB.
      timeout = 600
      memory  = 1024
      env = merge(local.relocation_rule, {
        DATALAKE_BUCKET = local.datalake_bucket
        DATAMARTS_TABLE = module.table["urbanmove-datamarts"].name
        ZONES_URL       = local.alb_url
        JWT_SECRET      = aws_ssm_parameter.jwt_secret.value
        FAIL_MODE       = tostring(var.datamart_builder_fail_mode)
      })
    }
    "relocation-planner" = {
      schedule = var.datamarts_schedule
      env = merge(local.relocation_rule, {
        DATAMARTS_TABLE = module.table["urbanmove-datamarts"].name
        EVENT_BUS_NAME  = aws_cloudwatch_event_bus.main.name
      })
    }
  }
}

module "lambda" {
  source   = "./modules/lambda_function"
  for_each = local.lambdas

  name                = each.key
  zip_path            = "${local.lambda_zip_dir}/${each.key}.zip"
  role_arn            = data.aws_iam_role.lab.arn
  timeout             = try(each.value.timeout, 30)
  memory_size         = try(each.value.memory, 256)
  log_retention_days  = var.log_retention_days
  queue_arn           = try(module.queue[each.value.queue].queue_arn, null)
  schedule_expression = try(each.value.schedule, null)
  environment = merge(
    { LOG_LEVEL = "INFO" },
    each.value.env,
  )
}
