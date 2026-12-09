# Data Lake (S3) consultable con Athena: raw/ trusted/ quarantine/ (datalake-ingest) y
# curated/ (data marts de datamart-builder). Catálogo en Glue con *partition projection*: Athena
# calcula las particiones a partir de la ruta, sin crawlers ni MSCK REPAIR.
#
# AWS Academy (Learner Lab):
#   - Deniega s3:GetBucketObjectLockConfiguration, que aws_s3_bucket lee siempre tras crear el
#     bucket, así que el bucket se crea con la CLI (terraform_data). El resto de su configuración
#     (bloqueo de acceso público, cifrado, ciclo de vida) sí la gestiona Terraform.
#   - No permite ninguna acción de Glue (glue:CreateDatabase...): el catálogo y el workgroup de
#     Athena solo se crean con enable_athena = true (cuenta de AWS normal).

resource "random_id" "datalake" {
  byte_length = 4
}

resource "terraform_data" "datalake_bucket" {
  input = "urbanmove-datalake-${random_id.datalake.hex}"

  provisioner "local-exec" {
    command = "aws s3api head-bucket --bucket ${self.input} 2>/dev/null || aws s3api create-bucket --bucket ${self.input} --region ${var.aws_region}${var.aws_region == "us-east-1" ? "" : " --create-bucket-configuration LocationConstraint=${var.aws_region}"} >/dev/null"
  }

  # Se borra aunque tenga datos (equivale a force_destroy).
  provisioner "local-exec" {
    when    = destroy
    command = "aws s3 rb s3://${self.input} --force"
  }
}

locals {
  datalake_bucket = terraform_data.datalake_bucket.output
}

resource "aws_s3_bucket_public_access_block" "datalake" {
  bucket                  = local.datalake_bucket
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "datalake" {
  bucket = local.datalake_bucket
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256" # SSE-S3
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "datalake" {
  bucket = local.datalake_bucket

  # raw/ solo se relee para reprocesar: a Glacier Instant Retrieval a los 30 días (más barato y
  # se sigue leyendo en milisegundos). El proyecto dura menos, pero queda documentada la política.
  rule {
    id     = "raw-to-glacier-ir"
    status = "Enabled"
    filter {
      prefix = "raw/"
    }
    transition {
      days          = 30
      storage_class = "GLACIER_IR"
    }
  }

  # Resultados de Athena: temporales.
  rule {
    id     = "athena-results-expire"
    status = "Enabled"
    filter {
      prefix = "athena-results/"
    }
    expiration {
      days = 7
    }
  }
}

# ------------------------------------------------------------------------- Glue Data Catalog
locals {
  datalake_uri = "s3://${local.datalake_bucket}"

  # Tipos de evento del catálogo (docs/events/catalogo.md): valores de la partición event_type.
  event_types = [
    "UserRegistered", "VehiclePurchased", "VehicleRetired", "VehicleStatusChanged",
    "VehicleReserved", "ReservationConfirmed", "ReservationRejected", "ReservationCancelled",
    "ReservationExpired", "RideStarted", "RideFinished", "TelemetryReported", "IncidentReported",
    "VehicleBatteryLow", "VehicleMaintenanceRequired", "MaintenanceOrderCreated",
    "VehicleWithdrawnForMaintenance", "MaintenanceTaskStarted", "MaintenanceTaskCompleted",
    "VehicleReturnedToService", "DemandHotspotDetected", "RelocationOrderCreated",
    "RelocationOrderStatusChanged", "RelocationOrderCompleted",
  ]

  # Columnas de cada data mart (filas de curated/, una por línea JSON), como "nombre:tipo".
  # Todas empiezan por bucket y slot (la hora YYYY-MM-DDTHH de la fila, campo "hour" del JSON).
  mart_columns_spec = {
    users        = "active_users:int new_users:int reservations:int rides_started:int cancellations:int"
    reservations = "zone_id:string vehicle_type:string reservations:int confirmed:int cancelled:int expired:int rejected:int converted:int unused:int expiration_rate:double"
    rides        = "zone_id:string vehicle_type:string rides:int avg_duration_min:double avg_distance_km:double revenue_eur:double"
    fleet        = "snapshot_at:string zone_id:string vehicle_type:string available:int reserved:int in_use:int low_battery:int withdrawn:int charging:int repairing:int ready_for_service:int retired:int total:int"
    maintenance  = "orders_created:int withdrawn:int tasks_completed:int returned_to_service:int avg_out_of_service_min:double"
    operations   = "zone_id:string vehicle_type:string created:int auto:int manual:int completed:int avg_delay_min:double"
    demand       = "zone_id:string vehicle_type:string window_start:string window_end:string reservations:int rejections:int rides_started:int demand_last_hour:int available:int zone_available:int capacity:int status:string surplus:int"
  }
  mart_columns = {
    for mart, spec in local.mart_columns_spec : mart => merge(
      { bucket = "string", slot = "string" },
      { for col in split(" ", spec) : split(":", col)[0] => split(":", col)[1] },
    )
  }

  json_serde = {
    name                  = "json"
    serialization_library = "org.openx.data.jsonserde.JsonSerDe"
    # Un valor con un tipo inesperado no debe romper toda la consulta.
    parameters = { "ignore.malformed.json" = "true" }
  }
}

resource "aws_glue_catalog_database" "urbanmove" {
  count       = var.enable_athena ? 1 : 0
  name        = "urbanmove"
  description = "Data Lake de UrbanMove: eventos (trusted) y data marts (curated)"
}

# Eventos validados: trusted/event_type=<tipo>/year=YYYY/month=MM/day=DD/<event_id>.json
resource "aws_glue_catalog_table" "events" {
  count         = var.enable_athena ? 1 : 0
  name          = "events"
  database_name = aws_glue_catalog_database.urbanmove[0].name
  table_type    = "EXTERNAL_TABLE"
  description   = "Eventos de dominio validados (trusted). data es el JSON del payload: usar json_extract_scalar."

  parameters = {
    classification                 = "json"
    "projection.enabled"           = "true"
    "projection.event_type.type"   = "enum"
    "projection.event_type.values" = join(",", local.event_types)
    "projection.year.type"         = "integer"
    "projection.year.range"        = "2026,2030"
    "projection.month.type"        = "integer"
    "projection.month.range"       = "1,12"
    "projection.month.digits"      = "2"
    "projection.day.type"          = "integer"
    "projection.day.range"         = "1,31"
    "projection.day.digits"        = "2"
    "storage.location.template"    = "${local.datalake_uri}/trusted/event_type=$${event_type}/year=$${year}/month=$${month}/day=$${day}/"
  }

  partition_keys {
    name = "event_type"
    type = "string"
  }
  partition_keys {
    name = "year"
    type = "string"
  }
  partition_keys {
    name = "month"
    type = "string"
  }
  partition_keys {
    name = "day"
    type = "string"
  }

  storage_descriptor {
    location      = "${local.datalake_uri}/trusted/"
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      name                  = local.json_serde.name
      serialization_library = local.json_serde.serialization_library
      parameters            = local.json_serde.parameters
    }

    dynamic "columns" {
      for_each = {
        event_id       = "string"
        schema_version = "string"
        timestamp      = "string"
        source         = "string"
        correlation_id = "string"
        service        = "string"
        ingested_at    = "string"
        data           = "string"
      }
      content {
        name = columns.key
        type = columns.value
      }
    }
  }
}

# Data marts: curated/domain=<mart>/date=YYYY-MM-DD/hour=HH/part.json (JSON Lines).
# Particiones: dt (YYYY-MM-DD) y hour (HH).
resource "aws_glue_catalog_table" "mart" {
  for_each      = var.enable_athena ? local.mart_columns : {}
  name          = each.key
  database_name = aws_glue_catalog_database.urbanmove[0].name
  table_type    = "EXTERNAL_TABLE"
  description   = "Data mart ${each.key} (curated), recalculado cada 5 min por datamart-builder"

  parameters = {
    classification                = "json"
    "projection.enabled"          = "true"
    "projection.dt.type"          = "date"
    "projection.dt.format"        = "yyyy-MM-dd"
    "projection.dt.range"         = "2026-11-01,NOW"
    "projection.dt.interval"      = "1"
    "projection.dt.interval.unit" = "DAYS"
    "projection.hour.type"        = "integer"
    "projection.hour.range"       = "0,23"
    "projection.hour.digits"      = "2"
    "storage.location.template"   = "${local.datalake_uri}/curated/domain=${each.key}/date=$${dt}/hour=$${hour}/"
  }

  # "dt" en vez de "date" (palabra reservada en Athena); en la ruta sigue siendo date=.
  partition_keys {
    name = "dt"
    type = "string"
  }
  partition_keys {
    name = "hour"
    type = "string"
  }

  storage_descriptor {
    location      = "${local.datalake_uri}/curated/domain=${each.key}/"
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      name                  = local.json_serde.name
      serialization_library = local.json_serde.serialization_library
      # "hour" ya es partición (HH): el campo "hour" del JSON (YYYY-MM-DDTHH) se lee como "slot".
      parameters = merge(local.json_serde.parameters, { "mapping.slot" = "hour" })
    }

    dynamic "columns" {
      for_each = each.value
      content {
        name = columns.key
        type = columns.value
      }
    }
  }
}

# ------------------------------------------------------------------------- Athena
resource "aws_athena_workgroup" "urbanmove" {
  count         = var.enable_athena ? 1 : 0
  name          = "urbanmove"
  force_destroy = true

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = 1073741824 # 1 GB: protege el presupuesto

    result_configuration {
      output_location = "${local.datalake_uri}/athena-results/"
      encryption_configuration {
        encryption_option = "SSE_S3"
      }
    }
  }
}
