#!/usr/bin/env bash
# Despliega (crea o actualiza) las Lambdas en LocalStack y las conecta a sus colas SQS o, las
# programadas, a una regla `rate(5 minutes)` de EventBridge (bus default).
# Requiere el entorno levantado: docker compose up -d
#
#   ./scripts/deploy_lambdas_local.sh                 # todas
#   ./scripts/deploy_lambdas_local.sh datalake-ingest # solo una
#
# Variables opcionales:
#   RESERVATION_TTL_SECONDS  retraso de la cola reservation-expiry (por defecto 600). Para la demo
#                            usar un valor bajo (p. ej. 60) y el mismo en docker compose.
#   DATAMARTS_SCHEDULE       programación de datamart-builder y relocation-planner
#                            (por defecto "rate(5 minutes)").
#   FAIL_MODE=true           datamart-builder falla a propósito (escenario de fallo).
#   DEFICIT_MIN_AVAILABLE, DEFICIT_MIN_DEMAND, SURPLUS_RATIO   regla de recolocación.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# Credenciales ficticias: este script nunca debe tocar la cuenta real de AWS.
export AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_DEFAULT_REGION=us-east-1
unset AWS_PROFILE AWS_SESSION_TOKEN
AWS=(aws --endpoint-url "${LOCALSTACK_URL:-http://localhost:4566}")
ROLE="arn:aws:iam::000000000000:role/lambda-role"
JWT_SECRET="${JWT_SECRET:-dev-secret-urbanmove-solo-para-local-0123456789}"
TTL="${RESERVATION_TTL_SECONDS:-600}"

SCHEDULE="${DATAMARTS_SCHEDULE:-rate(5 minutes)}"
THRESHOLDS="DEFICIT_MIN_AVAILABLE=${DEFICIT_MIN_AVAILABLE:-3},DEFICIT_MIN_DEMAND=${DEFICIT_MIN_DEMAND:-10},SURPLUS_RATIO=${SURPLUS_RATIO:-0.5}"

# nombre | variables de entorno | cola origen o "schedule" | timeout (s)
LAMBDAS=(
  "reservation-expiry|RESERVATIONS_URL=http://reservations:8000,JWT_SECRET=$JWT_SECRET,LOG_LEVEL=INFO|reservation-expiry|30"
  "datalake-ingest|DATALAKE_BUCKET=urbanmove-datalake-local,LOG_LEVEL=INFO|datalake-ingest|30"
  "maintenance-detector|EVENT_BUS_NAME=urbanmove-bus,BATTERY_LOW_THRESHOLD=${BATTERY_LOW_THRESHOLD:-20},USES_BEFORE_REVISION=${USES_BEFORE_REVISION:-50},LOG_LEVEL=INFO|maintenance-detector|30"
  "datamart-builder|DATALAKE_BUCKET=urbanmove-datalake-local,DATAMARTS_TABLE=urbanmove-datamarts,ZONES_URL=http://zones:8000,JWT_SECRET=$JWT_SECRET,FAIL_MODE=${FAIL_MODE:-false},$THRESHOLDS,LOG_LEVEL=INFO|schedule|120"
  "relocation-planner|DATAMARTS_TABLE=urbanmove-datamarts,EVENT_BUS_NAME=urbanmove-bus,$THRESHOLDS,LOG_LEVEL=INFO|schedule|30"
)

# Regla programada en el bus default que invoca la Lambda.
schedule() {
  local name="$1" arn
  arn=$("${AWS[@]}" lambda get-function --function-name "$name" --query Configuration.FunctionArn --output text)
  "${AWS[@]}" events put-rule --name "$name-schedule" --schedule-expression "$SCHEDULE" >/dev/null
  "${AWS[@]}" lambda add-permission --function-name "$name" --statement-id "$name-schedule" \
    --action lambda:InvokeFunction --principal events.amazonaws.com >/dev/null 2>&1 || true
  "${AWS[@]}" events put-targets --rule "$name-schedule" --targets "Id=$name,Arn=$arn" >/dev/null
  echo "Lambda $name desplegada y programada: $SCHEDULE"
}

deploy() {
  local name="$1" env="$2" queue="$3" timeout="${4:-30}" module="${1//-/_}"
  "$ROOT/scripts/package_lambda.sh" "$name" >/dev/null
  local zip="fileb://$ROOT/build/lambdas/$name.zip"

  if "${AWS[@]}" lambda get-function --function-name "$name" >/dev/null 2>&1; then
    "${AWS[@]}" lambda update-function-code --function-name "$name" --zip-file "$zip" >/dev/null
    "${AWS[@]}" lambda wait function-updated --function-name "$name"
    "${AWS[@]}" lambda update-function-configuration --function-name "$name" \
      --environment "Variables={$env}" >/dev/null
  else
    "${AWS[@]}" lambda create-function --function-name "$name" --runtime python3.13 \
      --handler "$module.handler.handler" --role "$ROLE" --zip-file "$zip" \
      --timeout "$timeout" --memory-size 256 --environment "Variables={$env}" >/dev/null
  fi
  "${AWS[@]}" lambda wait function-active-v2 --function-name "$name"
  if [[ "$queue" == "schedule" ]]; then schedule "$name"; return; fi

  local queue_arn
  queue_arn=$("${AWS[@]}" sqs get-queue-attributes \
    --queue-url "$("${AWS[@]}" sqs get-queue-url --queue-name "$queue" --query QueueUrl --output text)" \
    --attribute-names QueueArn --query Attributes.QueueArn --output text)
  if [[ -z "$("${AWS[@]}" lambda list-event-source-mappings --function-name "$name" \
        --event-source-arn "$queue_arn" --query 'EventSourceMappings[0].UUID' --output text | grep -v None)" ]]; then
    "${AWS[@]}" lambda create-event-source-mapping --function-name "$name" \
      --event-source-arn "$queue_arn" --batch-size 10 \
      --function-response-types ReportBatchItemFailures >/dev/null
  fi
  echo "Lambda $name desplegada y conectada a la cola $queue"
}

for spec in "${LAMBDAS[@]}"; do
  IFS='|' read -r name env queue timeout <<< "$spec"
  if [[ -z "${1:-}" || "$1" == "$name" ]]; then deploy "$name" "$env" "$queue" "$timeout"; fi
done

# El retraso de la cola actúa como temporizador de expiración (debe coincidir con el TTL).
"${AWS[@]}" sqs set-queue-attributes \
  --queue-url "$("${AWS[@]}" sqs get-queue-url --queue-name reservation-expiry --query QueueUrl --output text)" \
  --attributes "DelaySeconds=$TTL"
echo "Cola reservation-expiry con DelaySeconds=$TTL"
