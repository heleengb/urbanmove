#!/usr/bin/env bash
# Comprueba un despliegue en AWS:
#   1. Salud de cada servicio en cada instancia según el ALB - espera hasta 12 min a que arranquen
#      (las instancias instalan Docker y descargan las 12 imágenes al arrancar).
#   2. Rutas públicas a través del ALB (zonas, login de admin, app web).
#   3. Flujo por eventos real: registro -> UserRegistered -> EventBridge -> SQS -> perfil creado.
#   4. Data Lake: un evento de prueba publicado en el bus aparece en S3 trusted/ (datalake-ingest).
#   5. Las 5 Lambdas están activas.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TF="$ROOT/infra/terraform"
unset AWS_ENDPOINT_URL
URL="$(terraform -chdir="$TF" output -raw alb_url)"
ok() { printf '  \033[32m✓\033[0m %s\n' "$*"; }
ko() { printf '  \033[31m✗\033[0m %s\n' "$*"; FAILED=1; }
FAILED=0

echo "Servicios (target groups del ALB):"
TGS="$(terraform -chdir="$TF" output -json target_groups)"
deadline=$((SECONDS + 720))
for name in $(echo "$TGS" | python3 -c 'import json,sys; print(" ".join(sorted(json.load(sys.stdin))))'); do
  arn="$(echo "$TGS" | python3 -c "import json,sys; print(json.load(sys.stdin)['$name'])")"
  states=""
  while (( SECONDS < deadline )); do
    states="$(aws elbv2 describe-target-health --target-group-arn "$arn" \
      --query 'TargetHealthDescriptions[].TargetHealth.State' --output text 2>/dev/null || echo error)"
    total=$(wc -w <<< "$states"); healthy=$(grep -ow healthy <<< "$states" | grep -c . || true)
    (( total > 0 && healthy == total )) && break
    sleep 15
  done
  (( total > 0 && healthy == total )) && ok "$name ($healthy/$total instancias)" || ko "$name ($healthy/$total sanas: $states)"
done

echo "Rutas a través del ALB ($URL):"
zones="$(curl -sf "$URL/zones" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))' || echo 0)"
[[ "$zones" -ge 4 ]] && ok "GET /zones -> $zones zonas" || ko "GET /zones -> $zones zonas"

ADMIN_PASSWORD="$(terraform -chdir="$TF" output -raw admin_password)"
ADMIN_EMAIL="$(terraform -chdir="$TF" output -raw admin_email)"
code="$(curl -s -o /dev/null -w '%{http_code}' -X POST "$URL/auth/login" -H 'Content-Type: application/json' \
  -d "{\"email\":\"$ADMIN_EMAIL\",\"password\":\"$ADMIN_PASSWORD\"}")"
[[ "$code" == "200" ]] && ok "POST /auth/login (admin) -> 200" || ko "POST /auth/login (admin) -> $code"

code="$(curl -s -o /dev/null -w '%{http_code}' "$URL/_stcore/health")"
[[ "$code" == "200" ]] && ok "App de usuarios -> 200" || ko "App de usuarios -> $code"

echo "Flujo por eventos (registro -> perfil):"
EMAIL="smoke-$(date +%s)@urbanmove.es"
REG="$(curl -s -X POST "$URL/auth/register" -H 'Content-Type: application/json' -H "X-Correlation-ID: smoke-$EMAIL" \
  -d "{\"email\":\"$EMAIL\",\"name\":\"Smoke\",\"password\":\"secreto123\"}")"
USER_ID="$(echo "$REG" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("user_id",""))' 2>/dev/null || true)"
TOKEN="$(curl -s -X POST "$URL/auth/login" -H 'Content-Type: application/json' \
  -d "{\"email\":\"$EMAIL\",\"password\":\"secreto123\"}" \
  | python3 -c 'import json,sys; print(json.load(sys.stdin).get("access_token",""))' 2>/dev/null || true)"
profile="000"
for _ in $(seq 1 15); do
  profile="$(curl -s -o /dev/null -w '%{http_code}' "$URL/profiles/$USER_ID" -H "Authorization: Bearer $TOKEN")"
  [[ "$profile" == "200" ]] && break
  sleep 2
done
[[ "$profile" == "200" ]] && ok "perfil creado por evento (correlation smoke-$EMAIL)" || ko "perfil no creado ($profile)"

echo "Data Lake (evento de prueba -> EventBridge -> SQS -> datalake-ingest -> S3 trusted/):"
BUCKET="$(terraform -chdir="$TF" output -raw datalake_bucket)"
BUS="$(terraform -chdir="$TF" output -json event_bus | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])')"
EVENT_ID="$(python3 -c 'import uuid; print(uuid.uuid4())')"
NOW="$(date -u +%Y-%m-%dT%H:%M:%S+00:00)"
DETAIL="{\"event_id\":\"$EVENT_ID\",\"event_type\":\"SmokeTestPerformed\",\"schema_version\":\"1.0\",\"timestamp\":\"$NOW\",\"source\":\"urbanmove.smoke\",\"correlation_id\":\"smoke-$EVENT_ID\",\"data\":{\"by\":\"smoke_aws.sh\"}}"
ENTRY="$(python3 -c 'import json,sys; print(json.dumps([{"EventBusName": sys.argv[1], "Source": "urbanmove.smoke", "DetailType": "SmokeTestPerformed", "Detail": sys.argv[2]}]))' "$BUS" "$DETAIL")"
aws events put-events --entries "$ENTRY" >/dev/null
KEY="trusted/event_type=SmokeTestPerformed/year=$(date -u +%Y)/month=$(date -u +%m)/day=$(date -u +%d)/$EVENT_ID.json"
found=""
for _ in $(seq 1 20); do
  aws s3api head-object --bucket "$BUCKET" --key "$KEY" >/dev/null 2>&1 && found=1 && break
  sleep 3
done
[[ -n "$found" ]] && ok "s3://$BUCKET/$KEY" || ko "el evento $EVENT_ID no llegó a trusted/ en 60 s"

echo "Lambdas:"
for fn in reservation-expiry datalake-ingest maintenance-detector datamart-builder relocation-planner; do
  state="$(aws lambda get-function --function-name "$fn" --query Configuration.State --output text 2>/dev/null || echo missing)"
  [[ "$state" == "Active" ]] && ok "$fn ($state)" || ko "$fn ($state)"
done

exit "$FAILED"
