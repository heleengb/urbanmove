#!/usr/bin/env bash
# Sustituye, una a una, las instancias del Auto Scaling Group que no usan la última versión de la
# plantilla de lanzamiento (p. ej. tras cambiar image_tag). Es el "instance refresh" hecho a mano:
# el Learner Lab deniega autoscaling:StartInstanceRefresh.
#
#   ./scripts/roll_instances.sh        # lo llama scripts/deploy.sh tras terraform apply
#
# Cada instancia antigua se termina sin reducir la capacidad deseada; el ASG lanza otra con la
# plantilla nueva y no se pasa a la siguiente hasta que la nueva está sana en todos los target
# groups del ALB. Con 2 instancias siempre queda una sirviendo (~8 min por instancia).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TF="$ROOT/infra/terraform"
unset AWS_ENDPOINT_URL
ASG="$(terraform -chdir="$TF" output -raw autoscaling_group)"
TGS="$(terraform -chdir="$TF" output -json target_groups | python3 -c 'import json,sys; print(" ".join(json.load(sys.stdin).values()))')"

asg() { aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$ASG" --query "AutoScalingGroups[0].$1" --output text; }

# InstanceId de las instancias en servicio con la versión indicada (o con otra, si se niega con !=).
instances() {  # instances <op> <versión>
  aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$ASG" \
    --query "AutoScalingGroups[0].Instances[?LifecycleState=='InService' && LaunchTemplate.Version$1'$2'].InstanceId" \
    --output text
}

healthy_everywhere() {  # healthy_everywhere <instance_id>
  local tg state
  for tg in $TGS; do
    state="$(aws elbv2 describe-target-health --target-group-arn "$tg" --targets "Id=$1" \
      --query 'TargetHealthDescriptions[0].TargetHealth.State' --output text 2>/dev/null || echo none)"
    [[ "$state" == "healthy" ]] || return 1
  done
}

VERSION="$(asg LaunchTemplate.Version)"
OLD="$(instances '!=' "$VERSION")"
if [[ -z "$OLD" ]]; then
  echo "Todas las instancias usan la versión $VERSION de la plantilla."
  exit 0
fi

for old in $OLD; do
  before="$(instances '==' "$VERSION")"
  echo "Sustituyendo $old (plantilla antigua) por una instancia con la versión $VERSION..."
  aws autoscaling terminate-instance-in-auto-scaling-group --instance-id "$old" \
    --no-should-decrement-desired-capacity >/dev/null
  deadline=$((SECONDS + 900))
  new=""
  while (( SECONDS < deadline )); do
    sleep 20
    for id in $(instances '==' "$VERSION"); do
      grep -qw "$id" <<< "$before" && continue
      healthy_everywhere "$id" && new="$id" && break
    done
    [[ -n "$new" ]] && break
  done
  if [[ -z "$new" ]]; then
    echo "La instancia nueva no quedó sana en 15 min; revisa /var/log/cloud-init-output.log" >&2
    exit 1
  fi
  echo "  ✓ $new sana en los $(wc -w <<< "$TGS") target groups"
done
