"""Lambda `relocation-planner`.

Programada cada 5 minutos (EventBridge `rate(5 minutes)`), justo después de `datamart-builder`.
Lee el mart `demand` de la última construcción (`urbanmove-datamarts`) y aplica la regla de
`docs/architecture/reglas-negocio.md`:

- **Zona destino en déficit:** menos de `DEFICIT_MIN_AVAILABLE` (3) vehículos disponibles del tipo
  y más de `DEFICIT_MIN_DEMAND` (10) intentos en la última hora.
- **Zona origen con exceso:** otra zona cuyos disponibles superan el `SURPLUS_RATIO` (50 %) de su
  capacidad; se elige la de mayor excedente del mismo tipo.
- **Cantidad:** `min(excedente origen, DEFICIT_MIN_AVAILABLE - disponibles destino + 2)`.

Por cada zona en déficit con origen posible publica `DemandHotspotDetected`; el servicio
`relocation` crea la orden `AUTO`.

**Antirrebote:** no se publica para una zona si ya se publicó en los últimos
`COOLDOWN_MINUTES` (15). La marca se guarda con una escritura condicional en
`mart = planner`, `bucket = <zona>`, así que dos ejecuciones concurrentes no publican dos veces.

Si el mart está desactualizado (el builder lleva más de `STALE_MINUTES` sin ejecutarse) no hace
nada: decidir con datos viejos movería vehículos a zonas que quizá ya no lo necesitan.
"""

import math
import os
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from urbanmove_common.context import set_correlation_id
from urbanmove_common.dynamo import from_dynamo, is_condition_failure, to_dynamo
from urbanmove_common.events import EventPublisher, build_event
from urbanmove_common.logging import configure_logging

FUNCTION = "relocation-planner"
logger = configure_logging(FUNCTION, os.environ.get("LOG_LEVEL", "INFO"))

PLANNER = "planner"
META = "meta"
BUILDER = "datamart-builder"

_publisher: EventPublisher | None = None


def get_publisher() -> EventPublisher:
    """Publicador reutilizado entre invocaciones del mismo contenedor Lambda."""
    global _publisher
    if _publisher is None:
        _publisher = EventPublisher()
    return _publisher


@lru_cache
def table():
    return boto3.resource("dynamodb").Table(
        os.environ.get("DATAMARTS_TABLE", "urbanmove-datamarts")
    )


def _env(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


# ------------------------------------------------------------------------------- regla


def surplus(row: dict[str, Any], ratio: float) -> int:
    """Vehículos de ese tipo que la zona puede ceder sin bajar del `ratio` de su capacidad."""
    capacity = row.get("capacity")
    if capacity is None:
        return 0
    spare = row.get("zone_available", 0) - math.floor(ratio * capacity)
    return max(0, min(spare, row.get("available", 0)))


def plan(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Hotspots a publicar (datos de `DemandHotspotDetected`), uno por zona destino como máximo."""
    min_available = int(_env("DEFICIT_MIN_AVAILABLE", 3))
    min_demand = int(_env("DEFICIT_MIN_DEMAND", 10))
    ratio = _env("SURPLUS_RATIO", 0.5)

    deficits = sorted(
        (r for r in rows if r["available"] < min_available and r["demand_last_hour"] > min_demand),
        key=lambda r: (-r["demand_last_hour"], r["zone_id"], r["vehicle_type"]),
    )
    hotspots: list[dict[str, Any]] = []
    targets: set[str] = set()
    for target in deficits:
        if target["zone_id"] in targets:
            continue
        candidates = [
            (surplus(r, ratio), r)
            for r in rows
            if r["vehicle_type"] == target["vehicle_type"] and r["zone_id"] != target["zone_id"]
        ]
        candidates = [(n, r) for n, r in candidates if n > 0]
        if not candidates:
            logger.warning(
                "Zona en déficit sin zona origen con exceso",
                extra={
                    "extra_fields": {
                        "zone_id": target["zone_id"],
                        "vehicle_type": target["vehicle_type"],
                    }
                },
            )
            continue
        spare, source = max(candidates, key=lambda c: (c[0], c[1]["zone_id"]))
        quantity = min(spare, min_available - target["available"] + 2)
        targets.add(target["zone_id"])
        hotspots.append(
            {
                "target_zone_id": target["zone_id"],
                "source_zone_id": source["zone_id"],
                "vehicle_type": target["vehicle_type"],
                "available": target["available"],
                "demand_last_hour": target["demand_last_hour"],
                "suggested_quantity": quantity,
                "window_start": target["window_start"],
                "window_end": target["window_end"],
            }
        )
    return hotspots


# ------------------------------------------------------------------------------- datos


def load_demand(now: datetime) -> list[dict[str, Any]] | None:
    """Filas del mart `demand` de la última construcción, o None si no hay o están viejas."""
    meta = table().get_item(Key={"mart": META, "bucket": BUILDER}).get("Item")
    if not meta:
        logger.warning("Aún no hay data marts construidos")
        return None
    built = datetime.fromisoformat(meta["last_build_at"])
    if now - built > timedelta(minutes=_env("STALE_MINUTES", 15)):
        logger.warning(
            "Mart demand desactualizado; no se planifica",
            extra={"extra_fields": {"last_build_at": meta["last_build_at"]}},
        )
        return None
    items = (
        table()
        .query(
            KeyConditionExpression=Key("mart").eq("demand")
            & Key("bucket").begins_with(f"{meta['demand_hour']}#")
        )
        .get("Items", [])
    )
    return from_dynamo(items)


def claim(zone_id: str, now: datetime) -> bool:
    """Reserva el derecho a publicar para la zona (antirrebote). False si se publicó hace poco."""
    cutoff = now - timedelta(minutes=_env("COOLDOWN_MINUTES", 15))
    try:
        table().put_item(
            Item=to_dynamo(
                {
                    "mart": PLANNER,
                    "bucket": zone_id,
                    "published_at": now.isoformat(),
                    "expires_at": int(now.timestamp()) + 86400,
                }
            ),
            ConditionExpression="attribute_not_exists(published_at) OR published_at < :cutoff",
            ExpressionAttributeValues={":cutoff": cutoff.isoformat()},
        )
        return True
    except ClientError as exc:
        if is_condition_failure(exc):
            return False
        raise


def release(zone_id: str) -> None:
    table().delete_item(Key={"mart": PLANNER, "bucket": zone_id})


# ------------------------------------------------------------------------------- handler


def run(now: datetime | None = None) -> dict[str, list[str]]:
    now = now or datetime.now(UTC)
    result: dict[str, list[str]] = {"published": [], "cooldown": [], "failed": []}
    rows = load_demand(now)
    if not rows:
        return result
    for hotspot in plan(rows):
        zone = hotspot["target_zone_id"]
        if not claim(zone, now):
            result["cooldown"].append(zone)
            continue
        correlation_id = str(uuid.uuid4())
        set_correlation_id(correlation_id)
        try:
            get_publisher().publish(build_event("DemandHotspotDetected", FUNCTION, hotspot))
        except Exception:
            # Sin publicar no debe quedar la marca: la próxima ejecución lo reintentará.
            logger.exception("No se pudo publicar el hotspot", extra={"extra_fields": hotspot})
            release(zone)
            result["failed"].append(zone)
        else:
            logger.info("Hotspot de demanda publicado", extra={"extra_fields": hotspot})
            result["published"].append(zone)
        finally:
            set_correlation_id(None)
    return result


def handler(event: dict[str, Any] | None = None, context: Any = None) -> dict[str, list[str]]:
    result = run()
    if result["failed"]:
        # La invocación asíncrona se reintenta y, si sigue fallando, va a su DLQ.
        raise RuntimeError(f"No se pudieron publicar hotspots: {result['failed']}")
    return result
