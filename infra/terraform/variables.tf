variable "aws_region" {
  description = "AWS Academy solo permite us-east-1 y us-west-2."
  type        = string
  default     = "us-east-1"
}

variable "availability_zones" {
  description = "Zonas de disponibilidad de la VPC por defecto donde se despliega (mínimo 2 para el ALB)."
  type        = list(string)
  default     = ["us-east-1a", "us-east-1b", "us-east-1c"]
}

variable "image_tag" {
  description = "Etiqueta de las imágenes en ECR (scripts/deploy.sh usa el commit corto)."
  type        = string
  default     = "latest"
}

variable "instance_type" {
  description = "El Learner Lab de AWS Academy solo permite instancias pequeñas (t3.small como máximo)."
  type        = string
  default     = "t3.small"
}

variable "instances" {
  description = "Instancias deseadas en el Auto Scaling Group. 0 apaga los servicios sin destruir nada."
  type        = number
  default     = 2
}

variable "min_instances" {
  type    = number
  default = 1
}

variable "max_instances" {
  type    = number
  default = 3
}

variable "instance_refresh" {
  description = "Sustituir las instancias con un instance refresh del ASG (el Learner Lab no lo permite; si es false lo hace deploy.sh)."
  type        = bool
  default     = false
}

variable "allowed_cidrs" {
  description = "Rangos IP que pueden acceder al ALB."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "reservation_ttl_seconds" {
  description = "Tiempo para confirmar una reserva o iniciar el viaje (también retraso de la cola reservation-expiry)."
  type        = number
  default     = 600
}

variable "admin_email" {
  description = "Administrador inicial que crea identity al arrancar."
  type        = string
  default     = "admin@urbanmove.es"
}

variable "log_retention_days" {
  type    = number
  default = 7
}

variable "datamarts_schedule" {
  description = "Programación de datamart-builder y relocation-planner."
  type        = string
  default     = "rate(5 minutes)"
}

variable "datamart_builder_fail_mode" {
  description = "true hace fallar a propósito datamart-builder (escenario de fallo: reintentos y DLQ)."
  type        = bool
  default     = false
}

variable "enable_athena" {
  description = "Crear el catálogo de Glue y el workgroup de Athena. AWS Academy (Learner Lab) no permite Glue: false."
  type        = bool
  default     = false
}

variable "alarm_email" {
  description = "Email para recibir las alarmas por SNS (vacío = sin avisos; las alarmas se ven en la consola)."
  type        = string
  default     = ""
}
