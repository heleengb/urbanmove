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

  service_names = [
    "zones", "identity", "profiles", "reservations", "rides", "history", "inventory",
    "availability", "telemetry", "maintenance", "relocation", "analytics",
  ]

  # Dentro de cada instancia los servicios se llaman por la red de Docker Compose (como en local).
  common_env = {
    AWS_DEFAULT_REGION = var.aws_region
    EVENT_BUS_NAME     = local.bus_name
    LOG_LEVEL          = "INFO"
    AVAILABILITY_URL   = "http://availability:8000"
    ZONES_URL          = "http://zones:8000"
  }

  # ------------------------------------------------------------------ microservicios
  # port: puerto en la instancia (el mismo que en local); paths: prefijos que el ALB envía al
  # servicio (máx. 5 por regla).
  services = {
    zones = {
      port  = 8001
      paths = ["/zones", "/zones/*"]
      env   = { ZONES_TABLE = "urbanmove-zones" }
    }
    identity = {
      port  = 8002
      paths = ["/auth/*"]
      env = {
        IDENTITY_TABLE        = "urbanmove-identity"
        BOOTSTRAP_ADMIN_EMAIL = var.admin_email
      }
    }
    profiles = {
      port  = 8003
      paths = ["/profiles/*"]
      env = {
        PROFILES_TABLE = "urbanmove-profiles"
        CONSUMER_QUEUE = "profiles-events"
      }
    }
    inventory = {
      port  = 8007
      paths = ["/inventory/*"]
      env   = { INVENTORY_TABLE = "urbanmove-inventory" }
    }
    availability = {
      port  = 8008
      paths = ["/availability", "/availability/*", "/vehicles", "/vehicles/*"]
      env = {
        AVAILABILITY_TABLE = "urbanmove-availability"
        CONSUMER_QUEUE     = "availability-events"
      }
    }
    telemetry = {
      port  = 8009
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
      port  = 8004
      paths = ["/reservations", "/reservations/*"]
      env = {
        RESERVATIONS_TABLE      = "urbanmove-reservations"
        CONSUMER_QUEUE          = "reservations-events"
        RESERVATION_TTL_SECONDS = tostring(var.reservation_ttl_seconds)
      }
    }
    rides = {
      port  = 8005
      paths = ["/rides", "/rides/*"]
      env   = { RIDES_TABLE = "urbanmove-rides" }
    }
    maintenance = {
      port  = 8010
      paths = ["/maintenance-orders", "/maintenance-orders/*"]
      env = {
        MAINTENANCE_TABLE = "urbanmove-maintenance"
        CONSUMER_QUEUE    = "maintenance-events"
      }
    }
    relocation = {
      port  = 8011
      paths = ["/relocation-orders", "/relocation-orders/*"]
      env = {
        RELOCATION_TABLE = "urbanmove-relocation"
        CONSUMER_QUEUE   = "relocation-events"
      }
    }
    history = {
      port  = 8006
      paths = ["/history/*"]
      env = {
        HISTORY_TABLE  = "urbanmove-history"
        CONSUMER_QUEUE = "history-events"
      }
    }
    analytics = {
      port  = 8012
      paths = ["/analytics/*"]
      # Salud de los demás servicios: dentro de la instancia, por la red de Compose.
      env = merge(
        { DATAMARTS_TABLE = "urbanmove-datamarts" },
        { for name in local.service_names : "ANALYTICS_${upper(name)}_URL" => "http://${name}:8000" },
      )
    }
  }

  # Apps web (Streamlit). La app de usuarios recibe todo lo que no encaja con un servicio.
  apps = {
    app-users = {
      port     = 8501
      paths    = ["/*"]
      priority = 1000
      env = {
        IDENTITY_URL     = "http://identity:8000"
        PROFILES_URL     = "http://profiles:8000"
        ZONES_URL        = "http://zones:8000"
        AVAILABILITY_URL = "http://availability:8000"
        RESERVATIONS_URL = "http://reservations:8000"
        RIDES_URL        = "http://rides:8000"
        HISTORY_URL      = "http://history:8000"
      }
    }
    # App de mantenimiento y operaciones en /mantenimiento (Streamlit con prefijo de ruta).
    app-maintenance = {
      port     = 8502
      paths    = ["/mantenimiento", "/mantenimiento/*"]
      priority = 910
      health   = "/mantenimiento/_stcore/health"
      env = {
        IDENTITY_URL                   = "http://identity:8000"
        ZONES_URL                      = "http://zones:8000"
        INVENTORY_URL                  = "http://inventory:8000"
        AVAILABILITY_URL               = "http://availability:8000"
        TELEMETRY_URL                  = "http://telemetry:8000"
        MAINTENANCE_URL                = "http://maintenance:8000"
        RELOCATION_URL                 = "http://relocation:8000"
        HISTORY_URL                    = "http://history:8000"
        STREAMLIT_SERVER_BASE_URL_PATH = "mantenimiento"
      }
    }
    # Dashboard operativo en /dashboard (Streamlit con prefijo de ruta).
    app-dashboard = {
      port     = 8503
      paths    = ["/dashboard", "/dashboard/*"]
      priority = 900
      health   = "/dashboard/_stcore/health"
      env = {
        IDENTITY_URL                   = "http://identity:8000"
        ANALYTICS_URL                  = "http://analytics:8000"
        STREAMLIT_SERVER_BASE_URL_PATH = "dashboard"
      }
    }
  }

  # Todo lo que corre en cada instancia, con el formato que usa la plantilla de Compose.
  containers = merge(
    { for k, v in local.services : k => {
      port           = v.port
      container_port = 8000
      health         = "/health"
      paths          = v.paths
      env            = merge(local.common_env, v.env)
    } },
    { for k, v in local.apps : k => {
      port           = v.port
      container_port = 8501
      health         = try(v.health, "/_stcore/health")
      paths          = v.paths
      env            = v.env
    } },
  )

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
    "urbanmove-datamarts"           = { hash = "mart", range = "bucket", ttl = "expires_at" }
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
