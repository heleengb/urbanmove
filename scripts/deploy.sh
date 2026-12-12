#!/usr/bin/env bash
# Despliega UrbanMove en AWS (Academy) desde cero o actualiza un despliegue existente.
#
#   ./scripts/deploy.sh          # pide confirmación antes de crear recursos (~15 min)
#   ./scripts/deploy.sh --yes    # sin confirmación
#
# Pasos: comprobar credenciales -> crear repositorios ECR -> construir y subir las imágenes
# (etiqueta = commit corto) -> empaquetar las Lambdas -> terraform apply (cómputo, tablas, colas,
# Lambdas, Data Lake, Glue/Athena) -> renovar las instancias con la plantilla nueva
# (scripts/roll_instances.sh) -> comprobación con scripts/smoke_aws.sh.
#
# COSTE: con todo encendido ~0,08 $/h (2 x t3.small + ALB). Al terminar la sesión: ./scripts/destroy.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TF="$ROOT/infra/terraform"
REGION="${AWS_REGION:-us-east-1}"
APPROVE=()
[[ "${1:-}" == "--yes" ]] && APPROVE=(-auto-approve)

# Nunca apuntar a LocalStack desde aquí.
unset AWS_ENDPOINT_URL
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"

step() { printf '\n\033[1;34m== %s ==\033[0m\n' "$*"; }

step "Credenciales"
if ! ACCOUNT=$(aws sts get-caller-identity --query Account --output text 2>/dev/null); then
  echo "Credenciales no válidas o caducadas. Arranca el laboratorio de AWS Academy y copia" >&2
  echo "'AWS Details > AWS CLI' en ~/.aws/credentials." >&2
  exit 1
fi
echo "Cuenta $ACCOUNT, región $REGION"

TAG="${IMAGE_TAG:-$(git -C "$ROOT" rev-parse --short HEAD)}"
if [[ -z "${IMAGE_TAG:-}" && -n "$(git -C "$ROOT" status --porcelain)" ]]; then
  TAG="$TAG-dev$(date +%H%M%S)" # hay cambios sin commit: etiqueta única
fi
echo "Etiqueta de imágenes: $TAG"

step "Repositorios ECR"
terraform -chdir="$TF" init -input=false >/dev/null
if ! terraform -chdir="$TF" apply -input=false -auto-approve -no-color \
  -target=aws_ecr_repository.this -target=aws_ecr_lifecycle_policy.this > /tmp/urbanmove-ecr.log 2>&1; then
  grep -m1 -oE "not authorized to perform: [a-zA-Z:]+" /tmp/urbanmove-ecr.log >&2 || tail -5 /tmp/urbanmove-ecr.log >&2
  echo "No se pudieron crear los repositorios ECR. Comprueba que has abierto el *Learner Lab*" >&2
  echo "de AWS Academy: los laboratorios de los módulos de un curso no permiten ECR, ECS ni SQS." >&2
  exit 1
fi
REGISTRY="$ACCOUNT.dkr.ecr.$REGION.amazonaws.com"
aws ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRY" >/dev/null
echo "Login en $REGISTRY"

step "Construir y subir imágenes ($TAG)"
build_push() {  # build_push <repositorio> <args de docker build...>
  local image="$REGISTRY/urbanmove/$1:$TAG"
  shift
  docker build --quiet --platform linux/amd64 -t "$image" "$@" "$ROOT" >/dev/null
  docker push --quiet "$image" >/dev/null
  echo "  ✓ $image"
}
for dir in "$ROOT"/services/*/; do
  name="$(basename "$dir")"
  [[ -f "$dir/pyproject.toml" ]] || continue
  build_push "$name" -f "$ROOT/services/Dockerfile" --build-arg "SERVICE=$name"
done
for dir in "$ROOT"/apps/*/; do
  name="$(basename "$dir")"
  [[ -f "$dir/Dockerfile" ]] || continue
  build_push "app-$name" -f "$dir/Dockerfile"
done

step "Empaquetar Lambdas"
# Terraform sube build/lambdas/<nombre>.zip (necesita uv y zip).
"$ROOT/scripts/package_lambda.sh" --all

step "Infraestructura (terraform apply)"
apply() { terraform -chdir="$TF" apply -input=false "${APPROVE[@]}" -var "image_tag=$TAG"; }
if ! apply 2>&1 | tee /tmp/urbanmove-apply.log; then
  # En una cuenta nueva, AWS crea el rol de servicio de Auto Scaling en su primer uso y tarda unos
  # segundos en poder asumirse: el grupo se crea pero Terraform lo da por fallido.
  if grep -q "AWSServiceRoleForAutoScaling" /tmp/urbanmove-apply.log; then
    echo "El rol de servicio de Auto Scaling se acaba de crear; reintentando en 30 s..."
    terraform -chdir="$TF" untaint aws_autoscaling_group.app || true
    sleep 30
    apply
  else
    exit 1
  fi
fi

step "Renovar instancias"
# Las instancias que usan una plantilla anterior se sustituyen una a una (el Learner Lab no permite
# instance refresh). En el primer despliegue no hay nada que renovar.
"$ROOT/scripts/roll_instances.sh"

step "Comprobación"
"$ROOT/scripts/smoke_aws.sh"

URL="$(terraform -chdir="$TF" output -raw alb_url)"
cat <<EOF

Desplegado: $URL
  App de usuarios:  $URL/
  Admin:            $(terraform -chdir="$TF" output -raw admin_email) / terraform -chdir=infra/terraform output -raw admin_password
  Cargar la flota:  IDENTITY_URL=$URL INVENTORY_URL=$URL ADMIN_PASSWORD=\$(terraform -chdir=infra/terraform output -raw admin_password) uv run python scripts/seed_fleet.py
  Data Lake:        s3://$(terraform -chdir="$TF" output -raw datalake_bucket) (Athena/Glue solo con -var enable_athena=true; el Learner Lab no los permite)

Recuerda destruirlo al terminar la sesión: ./scripts/destroy.sh
EOF
