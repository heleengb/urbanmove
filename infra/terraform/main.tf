# Datos de la cuenta de AWS Academy y definición de servicios, tablas y colas.
# Fuente de verdad: docs/architecture/servicios.md, docs/events/catalogo.md y el bootstrap de
# LocalStack (infra/localstack/init/ready.d/01-bootstrap.sh), que replica esto en local.

data "aws_caller_identity" "current" {}

# En AWS Academy no se pueden crear roles IAM: todo usa el rol LabRole existente.
data "aws_iam_role" "lab" {
  name = "LabRole"
}

# VPC por defecto con subredes públicas: sin NAT Gateway (el recurso más caro a evitar).
data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "public" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
  filter {
    name   = "default-for-az"
    values = ["true"]
  }
  filter {
    name   = "availability-zone"
    values = var.availability_zones
  }
}

locals {
  bus_name = "urbanmove-bus"

  # Todos los servicios se llaman entre sí a través del ALB (enrutado por prefijo de ruta).
  service_url = "http://${aws_lb.main.dns_name}"

  common_env = {
    AWS_DEFAULT_REGION = var.aws_region
    EVENT_BUS_NAME     = local.bus_name
    LOG_LEVEL          = "INFO"
    AVAILABILITY_URL   = local.service_url
    ZONES_URL          = local.service_url
  }

  # ------------------------------------------------------------------ microservicios
  # paths: prefijos que el ALB envía al servicio (máx. 5 por regla).
  services = {
    zones = {
      paths = ["/zones", "/zones/*"]
      env   = { ZONES_TABLE = "urbanmove-zones" }
    }
    identity = {
      paths = ["/auth/*"]
      env = {
        IDENTITY_TABLE        = "urbanmove-identity"
        BOOTSTRAP_ADMIN_EMAIL = var.admin_email
      }
    }
    profiles = {
      paths = ["/profiles/*"]
      env = {
        PROFILES_TABLE = "urbanmove-profiles"
        CONSUMER_QUEUE = "profiles-events"
      }
    }
    inventory = {
      paths = ["/inventory/*"]
      env   = { INVENTORY_TABLE = "urbanmove-inventory" }
    }
    availability = {
      paths = ["/availability", "/availability/*", "/vehicles", "/vehicles/*"]
      env = {
        AVAILABILITY_TABLE = "urbanmove-availability"
        CONSUMER_QUEUE     = "availability-events"
      }
      autoscaling = true
    }
    telemetry = {
      paths = ["/telemetry/*", "/incidents", "/incidents/*"]
      env = {
        TELEMETRY_TABLE           = "urbanmove-telemetry"
        INCIDENTS_TABLE           = "urbanmove-incidents"
        TELEMETRY_PROCESSED_TABLE = "urbanmove-telemetry-processed"
        CONSUMER_QUEUE            = "telemetry-events"
        BATTERY_DRAIN_BIKE        = "0.5"
        BATTERY_DRAIN_SCOOTER     = "1.0"
        BATTERY_LOW_THRESHOLD     = "20"
        USES_BEFORE_REVISION      = "50"
      }
    }
    reservations = {
      paths = ["/reservations", "/reservations/*"]
      env = {
        RESERVATIONS_TABLE      = "urbanmove-reservations"
        CONSUMER_QUEUE          = "reservations-events"
        RESERVATION_TTL_SECONDS = tostring(var.reservation_ttl_seconds)
      }
      autoscaling = true
    }
    rides = {
      paths       = ["/rides", "/rides/*"]
      env         = { RIDES_TABLE = "urbanmove-rides" }
      autoscaling = true
    }
    maintenance = {
      paths = ["/maintenance-orders", "/maintenance-orders/*"]
      env = {
        MAINTENANCE_TABLE = "urbanmove-maintenance"
        CONSUMER_QUEUE    = "maintenance-events"
      }
    }
    relocation = {
      paths = ["/relocation-orders", "/relocation-orders/*"]
      env = {
        RELOCATION_TABLE = "urbanmove-relocation"
        CONSUMER_QUEUE   = "relocation-events"
      }
    }
    history = {
      paths = ["/history/*"]
      env = {
        HISTORY_TABLE  = "urbanmove-history"
        CONSUMER_QUEUE = "history-events"
      }
    }
  }

  # Apps web (Streamlit). La app de usuarios recibe todo lo que no encaja con un servicio.
  apps = {
    app-users = {
      paths    = ["/*"]
      priority = 1000
      env = {
        IDENTITY_URL     = local.service_url
        PROFILES_URL     = local.service_url
        ZONES_URL        = local.service_url
        AVAILABILITY_URL = local.service_url
        RESERVATIONS_URL = local.service_url
        RIDES_URL        = local.service_url
        HISTORY_URL      = local.service_url
      }
    }
  }

  images = concat(keys(local.services), keys(local.apps))

  # ------------------------------------------------------------------ tablas DynamoDB
  tables = {
    "urbanmove-zones"               = { hash = "zone_id" }
    "urbanmove-identity"            = { hash = "pk" }
    "urbanmove-profiles"            = { hash = "user_id" }
    "urbanmove-reservations"        = { hash = "reservation_id", gsis = [{ name = "user-index", hash_key = "user_id", range_key = "created_at" }] }
    "urbanmove-rides"               = { hash = "ride_id", gsis = [{ name = "user-index", hash_key = "user_id", range_key = "started_at" }] }
    "urbanmove-history"             = { hash = "entity_key", range = "sk", gsis = [{ name = "correlation-index", hash_key = "correlation_id", range_key = "sk" }] }
    "urbanmove-inventory"           = { hash = "vehicle_id" }
    "urbanmove-availability"        = { hash = "vehicle_id", gsis = [{ name = "zone-index", hash_key = "zone_id", range_key = "status" }] }
    "urbanmove-telemetry"           = { hash = "vehicle_id" }
    "urbanmove-incidents"           = { hash = "incident_id", gsis = [{ name = "vehicle-index", hash_key = "vehicle_id", range_key = "created_at" }] }
    "urbanmove-telemetry-processed" = { hash = "event_id", ttl = "expires_at" }
    "urbanmove-maintenance"         = { hash = "order_id", gsis = [{ name = "vehicle-index", hash_key = "vehicle_id", range_key = "created_at" }] }
    "urbanmove-relocation"          = { hash = "order_id" }
  }

  # ------------------------------------------------------------------ colas por consumidor
  # types: lista de detail-type; pattern: patrón completo cuando no basta con una lista.
  lambda_visibility = 180 # >= 6 x timeout de la Lambda (30 s)
  queues = {
    "profiles-events"      = { types = ["UserRegistered"] }
    "reservations-events"  = { types = ["RideStarted"] }
    "availability-events"  = { types = ["VehiclePurchased", "VehicleRetired", "ReservationCancelled", "ReservationExpired", "RideFinished", "VehicleBatteryLow", "VehicleMaintenanceRequired"] }
    "telemetry-events"     = { types = ["VehiclePurchased", "RideFinished", "MaintenanceTaskCompleted", "VehicleReturnedToService"] }
    "maintenance-events"   = { types = ["VehicleBatteryLow", "VehicleMaintenanceRequired"] }
    "relocation-events"    = { types = ["DemandHotspotDetected"] }
    "history-events"       = { pattern = { "detail-type" = [{ "anything-but" = ["TelemetryReported", "ReservationRejected", "DemandHotspotDetected"] }] } }
    "reservation-expiry"   = { types = ["VehicleReserved", "ReservationConfirmed"], delay = var.reservation_ttl_seconds, visibility = local.lambda_visibility }
    "maintenance-detector" = { types = ["TelemetryReported", "IncidentReported"], visibility = local.lambda_visibility }
    "datalake-ingest"      = { pattern = {}, visibility = local.lambda_visibility }
  }
}
