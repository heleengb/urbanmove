"""Escenario de fallo 1: caída del servicio `history` (enunciado 7.1 y flujo 11.5).

1. Se para `history` (docker compose stop).
2. Se generan flujos reales: registros, reservas y viajes con correlation ids conocidos.
3. Se comprueba que el resto del sistema sigue funcionando y que los eventos para el historial
   se acumulan en su cola SQS (`history-events`) en lugar de perderse.
4. Se vuelve a arrancar `history`: consume la cola y el historial queda completo.

Uso (con `docker compose up`, la flota sembrada y las Lambdas desplegadas):
    uv run python scripts/fallos/history_caido.py
    LOCALSTACK_URL=http://localhost:4567 uv run python scripts/fallos/history_caido.py
"""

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
USERS = int(os.environ.get("USERS", "4"))
http = httpx.Client(timeout=15)
sqs = boto3.client(
    "sqs",
    endpoint_url=LOCALSTACK,
    region_name="us-east-1",
    aws_access_key_id="test",
    aws_secret_access_key="test",
)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def compose(*args: str) -> None:
    subprocess.run(["docker", "compose", *args], cwd=ROOT, check=True, capture_output=True)


def queue_depth(name: str) -> tuple[int, int]:
    url = sqs.get_queue_url(QueueName=name)["QueueUrl"]
    attrs = sqs.get_queue_attributes(
        QueueUrl=url,
        AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
    )["Attributes"]
    return int(attrs["ApproximateNumberOfMessages"]), int(
        attrs["ApproximateNumberOfMessagesNotVisible"]
    )


def call(method: str, url: str, token: str | None = None, cid: str | None = None, **kw):
    headers = {"X-Correlation-ID": cid or str(uuid.uuid4())}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    r = http.request(method, url, headers=headers, **kw)
    r.raise_for_status()
    return r.json()


def user_flow(i: int) -> tuple[str, str, str]:
    """Registro + reserva + viaje completo. Devuelve (user_id, token, correlation id del registro)."""
    cid = f"fallo-history-{uuid.uuid4().hex[:6]}"
    email = f"{cid}@urbanmove.es"
    user = call(
        "POST",
        "http://localhost:8002/auth/register",
        cid=cid,
        json={"email": email, "name": f"Caída {i}", "password": "secreto123"},
    )
    token = call(
        "POST", "http://localhost:8002/auth/login", json={"email": email, "password": "secreto123"}
    )["access_token"]
    zone = ["triana", "vegueta", "mesa-y-lopez", "las-canteras"][i % 4]
    vehicle = call("GET", "http://localhost:8008/availability", token, params={"zone_id": zone})[0][
        "vehicle_id"
    ]
    reservation = call(
        "POST", "http://localhost:8004/reservations", token, json={"vehicle_id": vehicle}
    )
    ride = call(
        "POST",
        "http://localhost:8005/rides",
        token,
        json={"vehicle_id": vehicle, "reservation_id": reservation["reservation_id"]},
    )
    call(
        "POST",
        f"http://localhost:8005/rides/{ride['ride_id']}/finish",
        token,
        json={"destination_zone_id": zone},
    )
    return user["user_id"], token, cid


def main() -> int:
    log("1. Parando el servicio history")
    compose("stop", "history")
    before = queue_depth("history-events")
    log(f"   cola history-events antes: {before[0]} visibles")

    log(f"2. Generando {USERS} flujos completos (registro, reserva, viaje) con history caído")
    flows = [user_flow(i) for i in range(USERS)]
    log(f"   ✓ los {USERS} flujos terminaron bien: reservas y viajes no dependen de history")

    time.sleep(5)
    visible, in_flight = queue_depth("history-events")
    log(f"3. Eventos esperando en history-events: {visible} (en proceso: {in_flight})")
    profile_ok = all(
        http.get(
            f"http://localhost:8003/profiles/{uid}", headers={"Authorization": f"Bearer {tok}"}
        ).status_code
        == 200
        for uid, tok, _ in flows
    )
    log(f"   ✓ profiles sigue consumiendo su propia cola: perfiles creados = {profile_ok}")
    try:
        http.get("http://localhost:8006/health", timeout=2)
        log("   ✗ history debería estar caído")
    except httpx.HTTPError:
        log("   ✓ history no responde (caído)")

    log("4. Arrancando history de nuevo")
    compose("start", "history")
    start = time.time()
    while time.time() - start < 120:
        try:
            if http.get("http://localhost:8006/health", timeout=2).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(1)
    while time.time() - start < 180 and sum(queue_depth("history-events")) > 0:
        time.sleep(2)
    log(
        f"   cola history-events vaciada en {time.time() - start:.0f} s: {queue_depth('history-events')}"
    )

    missing = 0
    for uid, token, cid in flows:
        events = call("GET", f"http://localhost:8006/history/users/{uid}", token)
        kinds = sorted({e["event_type"] for e in events})
        has_registration = any(e["correlation_id"] == cid for e in events)
        if not {"UserRegistered", "VehicleReserved", "RideStarted", "RideFinished"} <= set(kinds):
            missing += 1
        log(
            f"   {uid[:8]}: {len(events)} eventos {kinds} · registro con correlation {cid}: {has_registration}"
        )
    dlq = queue_depth("history-events-dlq")
    log(
        f"5. Resultado: usuarios con historial incompleto = {missing} · mensajes en la DLQ = {dlq[0]}"
    )
    ok = missing == 0 and dlq[0] == 0
    log("✓ Ningún evento perdido" if ok else "✗ Hay eventos perdidos")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
