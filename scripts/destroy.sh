#!/usr/bin/env bash
# Destruye todo lo creado por Terraform en AWS y comprueba que no queda nada que cueste dinero.
#
#   ./scripts/destroy.sh          # pide confirmación
#   ./scripts/destroy.sh --yes    # sin confirmación
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TF="$ROOT/infra/terraform"
REGION="${AWS_REGION:-us-east-1}"
APPROVE=()
[[ "${1:-}" == "--yes" ]] && APPROVE=(-auto-approve)
unset AWS_ENDPOINT_URL
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"

aws sts get-caller-identity >/dev/null || { echo "Credenciales no válidas o caducadas." >&2; exit 1; }

terraform -chdir="$TF" init -input=false >/dev/null
terraform -chdir="$TF" destroy -input=false "${APPROVE[@]}"

echo
echo "Recursos de pago que deberían haber desaparecido:"
check() {  # check <descripción> <número encontrado | sin-permiso>
  if [[ "$2" == "0" ]]; then printf '  \033[32m✓\033[0m %s: 0\n' "$1"
  elif [[ "$2" == "sin-permiso" ]]; then printf '  \033[32m✓\033[0m %s: sin permiso en esta cuenta (no se pudo crear)\n' "$1"
  else printf '  \033[31m✗\033[0m %s: %s\n' "$1" "$2"; fi
}
check "Balanceadores (ALB)" "$(aws elbv2 describe-load-balancers --query 'length(LoadBalancers[?starts_with(LoadBalancerName, `urbanmove`)])' --output text)"
check "Auto Scaling Groups" "$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names urbanmove --query 'length(AutoScalingGroups)' --output text)"
check "Instancias EC2 en marcha" "$(aws ec2 describe-instances --filters Name=tag:Project,Values=urbanmove Name=instance-state-name,Values=pending,running --query 'length(Reservations[].Instances[])' --output text)"
check "NAT Gateways" "$(aws ec2 describe-nat-gateways --filter Name=state,Values=available,pending --query 'length(NatGateways)' --output text)"
check "Tablas urbanmove-*" "$(aws dynamodb list-tables --query 'length(TableNames[?starts_with(@, `urbanmove-`)])' --output text)"
check "Repositorios ECR" "$(aws ecr describe-repositories --query 'length(repositories[?starts_with(repositoryName, `urbanmove/`)])' --output text)"
check "Funciones Lambda" "$(aws lambda list-functions --query 'length(Functions[?contains(`reservation-expiry datalake-ingest maintenance-detector datamart-builder relocation-planner`, FunctionName)])' --output text)"
check "Buckets urbanmove-datalake-*" "$(aws s3api list-buckets --query 'length(Buckets[?starts_with(Name, `urbanmove-datalake-`)])' --output text)"
check "Colas SQS de la cuenta" "$(aws sqs list-queues --query 'length(QueueUrls || `[]`)' --output text)"
check "Reglas programadas (*-schedule)" "$(aws events list-rules --query 'length(Rules[?ends_with(Name, `-schedule`)])' --output text)"
# El Learner Lab no permite Glue ni Athena (enable_athena = false): ni crear ni listar.
check "Base de datos Glue urbanmove" "$(aws glue get-databases --query 'length(DatabaseList[?Name==`urbanmove`])' --output text 2>/dev/null || echo sin-permiso)"
check "Workgroup Athena urbanmove" "$(aws athena list-work-groups --query 'length(WorkGroups[?Name==`urbanmove`])' --output text 2>/dev/null || echo sin-permiso)"
