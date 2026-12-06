# Persistencia operacional y bus de eventos.

module "table" {
  source   = "./modules/dynamodb_table"
  for_each = local.tables

  name          = each.key
  hash_key      = each.value.hash
  range_key     = try(each.value.range, null)
  gsis          = try(each.value.gsis, [])
  ttl_attribute = try(each.value.ttl, null)
}

resource "aws_cloudwatch_event_bus" "main" {
  name = local.bus_name
}

module "queue" {
  source   = "./modules/consumer_queue"
  for_each = local.queues

  name           = each.key
  event_bus_name = aws_cloudwatch_event_bus.main.name
  # Todas las reglas filtran por los eventos propios (source urbanmove.*).
  event_pattern = jsonencode(merge(
    { source = [{ prefix = "urbanmove." }] },
    try({ "detail-type" = each.value.types }, {}),
    try(each.value.pattern, {}),
  ))
  delay_seconds              = try(each.value.delay, 0)
  visibility_timeout_seconds = try(each.value.visibility, 30)
}

# Secretos: generados por Terraform y guardados cifrados en SSM; nunca en el repositorio.
resource "random_password" "jwt" {
  length  = 48
  special = false
}

resource "random_password" "admin" {
  length  = 16
  special = false
}

resource "aws_ssm_parameter" "jwt_secret" {
  name  = "/urbanmove/jwt-secret"
  type  = "SecureString"
  value = random_password.jwt.result
}

resource "aws_ssm_parameter" "admin_password" {
  name  = "/urbanmove/admin-password"
  type  = "SecureString"
  value = random_password.admin.result
}

# Semilla: zonas de operación (en local las crea el bootstrap de LocalStack).
locals {
  seed_zones = {
    triana         = { name = "Triana", lat = "28.1036", lon = "-15.4153", radius = 400, capacity = 20 }
    vegueta        = { name = "Vegueta", lat = "28.1003", lon = "-15.4136", radius = 350, capacity = 15 }
    "mesa-y-lopez" = { name = "Mesa y López", lat = "28.1323", lon = "-15.4335", radius = 500, capacity = 25 }
    "las-canteras" = { name = "Las Canteras", lat = "28.1410", lon = "-15.4352", radius = 600, capacity = 30 }
  }
}

resource "aws_dynamodb_table_item" "zone" {
  for_each   = local.seed_zones
  table_name = module.table["urbanmove-zones"].name
  hash_key   = "zone_id"
  item = jsonencode({
    zone_id         = { S = each.key }
    name            = { S = each.value.name }
    center          = { M = { lat = { N = each.value.lat }, lon = { N = each.value.lon } } }
    radius_m        = { N = tostring(each.value.radius) }
    capacity        = { N = tostring(each.value.capacity) }
    parking_allowed = { BOOL = true }
    active          = { BOOL = true }
  })

  # Las zonas se pueden editar por la API; Terraform solo las crea.
  lifecycle {
    ignore_changes = [item]
  }
}
