"""Escenario de fallo 2: fallo temporal de la Lambda `datamart-builder` (enunciado 7.1 y 11.5).

1. La Lambda pasa a fallar (FAIL_MODE=true). Se configura su invocación asíncrona como en AWS:
   2 reintentos y, al agotarlos, el evento va a una DLQ (SQS `datamart-builder-dlq`).
2. Se invoca de forma asíncrona (como hace la programación cada 5 min): falla, se reintenta y
   el evento termina en la DLQ. El error queda en el log con su correlation id.
3. Mientras tanto la operación sigue: un flujo de usuario completo funciona, `analytics` sigue
   sirviendo la última foto de los marts y `/analytics/system-health` los marca como desfasados
   (`stale`), que el dashboard muestra como aviso.
4. Se corrige la Lambda (FAIL_MODE=false) y se reprocesa el mensaje de la DLQ: los marts se
   recalculan desde el Data Lake e incluyen la actividad ocurrida durante el fallo.

Uso (entorno levantado, flota sembrada y Lambdas desplegadas):
    LOCALSTACK_URL=http://localhost:4567 uv run python scripts/fallos/datamarts_caido.py
"""

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import boto3
import httpx

ROOT = Path(__file__).resolve().parents[2]
LOCALSTACK = os.environ.get("LOCALSTACK_URL", "http://localhost:4566")
FUNCTION = "datamart-builder"
DLQ = "datamart-builder-dlq"
AWS = {
    "endpoint_url": LOCALSTACK,
    "region_name": "us-east-1",
    "aws_access_key_id": "test",
    "aws_secret_access_key": "test",
}
lam = boto3.client("lambda", **AWS)
sqs = boto3.client("sqs", **AWS)
http = httpx.Client(timeout=15)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def run(cmd: list[str], **env: str) -> None:
    subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True, env={**os.environ, **env})


def admin_token() -> str:
    body = http.post(
        "http://localhost:8002/auth/login",
        json={
            "email": "admin@urbanmove.es",
            "password": os.environ.get("ADMIN_PASSWORD", "admin12345"),
        },
    )
    body.raise_for_status()
    return body.json()["access_token"]


def marts_status(token: str) -> dict:
    health = http.get(
        "http://localhost:8012/analytics/system-health",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    return health["datamarts"] | {"status": health["status"]}


def new_users(token: str) -> int:
    users = http.get(
        "http://localhost:8012/analytics/users", headers={"Authorization": f"Bearer {token}"}
    ).json()
    return (users.get("totals") or {}).get("new_users", 0)


def user_flow() -> str:
    cid = f"fallo-marts-{uuid.uuid4().hex[:6]}"
    email = f"{cid}@urbanmove.es"
    http.post(
        "http://localhost:8002/auth/register",
        headers={"X-Correlation-ID": cid},
        json={"email": email, "name": "Durante el fallo", "password": "secreto123"},
    ).raise_for_status()
    token = http.post(
        "http://localhost:8002/auth/login", json={"email": email, "password": "secreto123"}
    ).json()["access_token"]
    h = {"Authorization": f"Bearer {token}"}
    vehicle = http.get(
        "http://localhost:8008/availability", params={"zone_id": "triana"}, headers=h
    ).json()[0]["vehicle_id"]
    http.post(
        "http://localhost:8004/reservations", json={"vehicle_id": vehicle}, headers=h
    ).raise_for_status()
    return cid


def dlq_url() -> str:
    return sqs.create_queue(QueueName=DLQ)["QueueUrl"]


def dlq_arn() -> str:
    return sqs.get_queue_attributes(QueueUrl=dlq_url(), AttributeNames=["QueueArn"])["Attributes"][
        "QueueArn"
    ]


def deploy(fail: bool) -> None:
    run(
        ["./scripts/deploy_lambdas_local.sh", FUNCTION],
        FAIL_MODE=str(fail).lower(),
        LOCALSTACK_URL=LOCALSTACK,
    )


def main() -> int:
    token = admin_token()
    before = marts_status(token)
    users_before = new_users(token)
    log(
        f"0. Estado inicial: última construcción {before['last_build_at'][11:19]} · stale={before['stale']} · usuarios nuevos en el mart={users_before}"
    )

    log("1. Analytics marca desfasado tras 1 min sin construir (DATAMARTS_STALE_MINUTES=1)")
    run(["docker", "compose", "up", "-d", "--wait", "analytics"], DATAMARTS_STALE_MINUTES="1")

    log("2. datamart-builder pasa a fallar (FAIL_MODE=true) con 2 reintentos y DLQ, como en AWS")
    deploy(fail=True)
    url = dlq_url()
    sqs.purge_queue(QueueUrl=url)
    lam.put_function_event_invoke_config(
        FunctionName=FUNCTION,
        MaximumRetryAttempts=2,
        DestinationConfig={"OnFailure": {"Destination": dlq_arn()}},
    )
    sync = lam.invoke(FunctionName=FUNCTION, Payload=b"{}")
    log(
        f"   invocación síncrona de prueba -> FunctionError={sync.get('FunctionError')}: "
        f"{json.loads(sync['Payload'].read()).get('errorMessage')}"
    )
    lam.invoke(
        FunctionName=FUNCTION,
        InvocationType="Event",
        Payload=json.dumps({"source": "fallo-demo"}).encode(),
    )
    log("   invocación asíncrona lanzada (igual que la programación cada 5 min)")

    log("3. La operación sigue mientras los marts no se actualizan")
    cid = user_flow()
    log(f"   ✓ registro + reserva durante el fallo (correlation {cid})")
    message = None
    start = time.time()
    while time.time() - start < 420 and message is None:
        got = sqs.receive_message(QueueUrl=url, WaitTimeSeconds=10, MaxNumberOfMessages=1)
        message = (got.get("Messages") or [None])[0]
    if message is None:
        log("   ✗ el evento no llegó a la DLQ")
        return 1
    body = json.loads(message["Body"])
    log(
        f"   ✓ tras los reintentos, el evento llegó a {DLQ} en {time.time() - start:.0f} s "
        f"(condición: {body.get('requestContext', {}).get('condition')}, "
        f"intentos: {body.get('requestContext', {}).get('approximateInvokeCount')})"
    )
    while not marts_status(token)["stale"] and time.time() - start < 180:
        time.sleep(5)
    during = marts_status(token)
    log(
        f"   ✓ system-health: status={during['status']} · data marts stale={during['stale']} "
        f"(antigüedad {during['age_minutes']} min) · analytics sigue sirviendo la última foto"
    )

    log("4. Se corrige la Lambda (FAIL_MODE=false) y se reprocesa el evento de la DLQ")
    deploy(fail=False)
    payload = json.dumps(body.get("requestPayload") or {}).encode()
    result = lam.invoke(FunctionName=FUNCTION, Payload=payload)
    summary = json.loads(result["Payload"].read())
    sqs.delete_message(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])
    log(
        f"   ✓ reprocesado: FunctionError={result.get('FunctionError')} · eventos leídos={summary.get('events_read')}"
    )
    after = marts_status(token)
    users_after = new_users(token)
    log(
        f"   ✓ última construcción {after['last_build_at'][11:19]} · stale={after['stale']} · "
        f"usuarios nuevos en el mart {users_before} -> {users_after} (incluye al usuario creado durante el fallo)"
    )

    run(["docker", "compose", "up", "-d", "--wait", "analytics"], DATAMARTS_STALE_MINUTES="15")
    ok = (
        during["stale"]
        and not after["stale"]
        and users_after > users_before
        and result.get("FunctionError") is None
    )
    log(
        "✓ Recuperado sin perder datos: el Data Lake conservó los eventos"
        if ok
        else "✗ No se recuperó"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
