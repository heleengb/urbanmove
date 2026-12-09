"""Lambda `datamart-builder`.

Programada cada 5 minutos (EventBridge `rate(5 minutes)`). Recalcula los 7 data marts
(`marts.py`) a partir de los eventos de `trusted/` de la **ventana reciente** (por defecto 24 h),
recorriendo solo las particiones `year/month/day` necesarias: nunca reprocesa todo el histórico.

Pasos:
1. Lee de S3 los eventos de la ventana (`trusted/event_type=<tipo>/year=/month=/day=/`).
2. Actualiza el último estado conocido de cada vehículo (`mart = vehicle_state`) con escrituras
   condicionales: solo gana un estado más reciente, así la foto de la flota no depende de la
   ventana (un vehículo que no cambia en días sigue contando).
3. Lee la capacidad de las zonas (`GET /zones`, público) para la regla de exceso.
4. Escribe cada mart en DynamoDB (`urbanmove-datamarts`, clave `mart` + `bucket`) para lecturas
   rápidas del servicio `analytics`, y en S3 `curated/domain=<mart>/date=/hour=/part.json`
   (JSON Lines) para Athena.
5. Registra la ejecución en `mart = meta`, `bucket = datamart-builder`.

Es idempotente: cada ejecución sobrescribe las mismas claves con valores recalculados.
`FAIL_MODE=true` hace que falle a propósito (escenario de fallo de la fase 11: reintentos de la
invocación asíncrona y, después, mensaje en su DLQ).
"""

import json
import os
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from botocore.exceptions import ClientError

from datamart_builder.marts import (
    SOURCE_EVENTS,
    SUMMARY,
    Inputs,
    Thresholds,
    build_marts,
    latest_vehicle_states,
    parse_ts,
)
from urbanmove_common.dynamo import from_dynamo, is_condition_failure, to_dynamo
from urbanmove_common.http import ServiceClient
from urbanmove_common.logging import configure_logging

FUNCTION = "datamart-builder"
logger = configure_logging(FUNCTION, os.environ.get("LOG_LEVEL", "INFO"))

VEHICLE_STATE = "vehicle_state"
META = "meta"


class InducedFailure(RuntimeError):
    """Fallo provocado con FAIL_MODE=true para probar reintentos y DLQ."""


# Hilos que leen trusted/ en paralelo; el cliente S3 necesita al menos tantas conexiones.
READ_WORKERS = 16


@lru_cache
def s3_client():
    return boto3.client("s3", config=Config(max_pool_connections=READ_WORKERS))


@lru_cache
def table():
    return boto3.resource("dynamodb").Table(
        os.environ.get("DATAMARTS_TABLE", "urbanmove-datamarts")
    )


def bucket_name() -> str:
    return os.environ.get("DATALAKE_BUCKET", "urbanmove-datalake-local")


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def thresholds() -> Thresholds:
    return Thresholds(
        min_available=int(_env_float("DEFICIT_MIN_AVAILABLE", 3)),
        min_demand=int(_env_float("DEFICIT_MIN_DEMAND", 10)),
        surplus_ratio=_env_float("SURPLUS_RATIO", 0.5),
    )


# ------------------------------------------------------------------------------- lectura


def day_prefixes(event_type: str, start: datetime, end: datetime) -> list[str]:
    """Particiones `trusted/` (una por día) que cubren [start, end]."""
    prefixes = []
    day = start.date()
    while day <= end.date():
        prefixes.append(
            f"trusted/event_type={event_type}/year={day:%Y}/month={day:%m}/day={day:%d}/"
        )
        day += timedelta(days=1)
    return prefixes


def _list_keys(prefix: str) -> list[str]:
    paginator = s3_client().get_paginator("list_objects_v2")
    keys = []
    for page in paginator.paginate(Bucket=bucket_name(), Prefix=prefix):
        keys += [o["Key"] for o in page.get("Contents", []) if o["Key"].endswith(".json")]
    return keys


def _read(key: str) -> dict[str, Any] | None:
    try:
        body = s3_client().get_object(Bucket=bucket_name(), Key=key)["Body"].read()
        return json.loads(body)
    except (ClientError, json.JSONDecodeError):
        logger.warning("Objeto ilegible en trusted/", extra={"extra_fields": {"key": key}})
        return None


def load_events(start: datetime, end: datetime) -> list[dict[str, Any]]:
    prefixes = [p for t in SOURCE_EVENTS for p in day_prefixes(t, start, end)]
    with ThreadPoolExecutor(max_workers=READ_WORKERS) as pool:
        keys = [k for keys in pool.map(_list_keys, prefixes) for k in keys]
        events = [e for e in pool.map(_read, keys) if e]
    return [e for e in events if start <= parse_ts(e["timestamp"]) <= end]


# ------------------------------------------------------------------------------- flota


def update_fleet_state(states: dict[str, dict[str, Any]]) -> int:
    """Guarda el último estado de cada vehículo si es más reciente que el ya guardado."""
    updated = 0
    for vehicle_id, state in states.items():
        try:
            table().put_item(
                Item=to_dynamo({"mart": VEHICLE_STATE, "bucket": vehicle_id, **state}),
                ConditionExpression="attribute_not_exists(updated_at) OR updated_at < :ts",
                ExpressionAttributeValues={":ts": state["updated_at"]},
            )
            updated += 1
        except ClientError as exc:
            if not is_condition_failure(exc):
                raise
    return updated


def _query_all(mart: str) -> list[dict[str, Any]]:
    kwargs: dict[str, Any] = {"KeyConditionExpression": Key("mart").eq(mart)}
    items = []
    while True:
        page = table().query(**kwargs)
        items += page.get("Items", [])
        if "LastEvaluatedKey" not in page:
            return from_dynamo(items)
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def load_fleet_state() -> dict[str, dict[str, Any]]:
    return {item["bucket"]: item for item in _query_all(VEHICLE_STATE)}


_zones_client: ServiceClient | None = None


def load_capacities() -> dict[str, int]:
    """Capacidad de cada zona activa. Si zones no responde, sin capacidades (no hay exceso)."""
    global _zones_client
    if _zones_client is None:
        _zones_client = ServiceClient(
            "zones", os.environ.get("ZONES_URL", "http://zones:8000"), FUNCTION, retries=1
        )
    try:
        response = _zones_client.get("/zones", params={"only_active": "true"})
        response.raise_for_status()
        return {z["zone_id"]: int(z["capacity"]) for z in response.json()}
    except Exception as exc:
        logger.warning(
            "No se pudo leer la capacidad de las zonas; no se calculará el exceso",
            extra={"extra_fields": {"error": str(exc)[:200]}},
        )
        return {}


# ------------------------------------------------------------------------------- escritura


def write_dynamo(marts: dict[str, list[dict[str, Any]]], now: datetime) -> int:
    expires_at = int(now.timestamp()) + int(_env_float("RETENTION_DAYS", 7)) * 86400
    written = 0
    with table().batch_writer(overwrite_by_pkeys=["mart", "bucket"]) as batch:
        for mart, rows in marts.items():
            for row in rows:
                item = {
                    "mart": mart,
                    **row,
                    "updated_at": now.isoformat(),
                    "expires_at": expires_at,
                }
                batch.put_item(Item=to_dynamo(item))
                written += 1
    return written


def curated_key(mart: str, hour: str) -> str:
    return f"curated/domain={mart}/date={hour[:10]}/hour={hour[11:13]}/part.json"


def write_curated(marts: dict[str, list[dict[str, Any]]]) -> int:
    """Un objeto JSON Lines por mart y hora (las filas resumen solo van a DynamoDB)."""
    objects: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for mart, rows in marts.items():
        for row in rows:
            if row["bucket"] != SUMMARY:
                objects[curated_key(mart, row["hour"])].append(row)

    def put(item: tuple[str, list[dict[str, Any]]]) -> None:
        key, rows = item
        body = "\n".join(json.dumps(r, ensure_ascii=False, default=str) for r in rows) + "\n"
        s3_client().put_object(
            Bucket=bucket_name(), Key=key, Body=body.encode(), ContentType="application/x-ndjson"
        )

    with ThreadPoolExecutor(max_workers=READ_WORKERS) as pool:
        list(pool.map(put, objects.items()))
    return len(objects)


# ------------------------------------------------------------------------------- handler


def build(now: datetime | None = None) -> dict[str, Any]:
    started = time.monotonic()
    now = now or datetime.now(UTC)
    window = timedelta(hours=_env_float("WINDOW_HOURS", 24))
    start = now - window

    events = load_events(start, now)
    vehicles_updated = update_fleet_state(latest_vehicle_states(events))
    inputs = Inputs(
        events=events,
        now=now,
        fleet_state=load_fleet_state(),
        capacities=load_capacities(),
        demand_window=timedelta(minutes=_env_float("DEMAND_WINDOW_MINUTES", 60)),
        thresholds=thresholds(),
    )
    marts = build_marts(inputs)
    rows = write_dynamo(marts, now)
    objects = write_curated(marts)

    result = {
        "window_start": start.isoformat(),
        "window_end": now.isoformat(),
        "demand_hour": marts["demand"][-1]["hour"],
        "events_read": len(events),
        "vehicles_updated": vehicles_updated,
        "rows_written": rows,
        "curated_objects": objects,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }
    table().put_item(
        Item=to_dynamo(
            {"mart": META, "bucket": FUNCTION, "last_build_at": now.isoformat(), **result}
        )
    )
    logger.info("Data marts actualizados", extra={"extra_fields": result})
    return result


def handler(event: dict[str, Any] | None = None, context: Any = None) -> dict[str, Any]:
    if os.environ.get("FAIL_MODE", "false").lower() == "true":
        logger.error("FAIL_MODE activo: fallo provocado del datamart-builder")
        raise InducedFailure("FAIL_MODE=true")
    try:
        return build()
    except Exception:
        logger.exception("Error construyendo los data marts")
        raise
