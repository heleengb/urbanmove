"""Microservicio Analítica: indicadores para el dashboard (enunciado 8.3 y 11.3).

- **Solo lee** la tabla `urbanmove-datamarts`, que construye la Lambda `datamart-builder` cada
  5 minutos a partir del Data Lake. No accede a las tablas de otros servicios ni consume eventos.
- Rutas `/analytics/<mart>` con filtros `zone_id`, `vehicle_type`, `from`, `to` (ISO 8601; se
  usan con resolución de hora). Devuelven las filas del mart, totales de las filas filtradas y la
  fila resumen de la ventana del builder (últimas 24 h).
- `/analytics/system-health`: `/health` de cada servicio en paralelo (URLs en las variables
  `ANALYTICS_<SERVICIO>_URL`, timeout 2 s), mensajes en cada DLQ (`sqs:GetQueueAttributes`) y
  antigüedad de la última construcción de los data marts.

Todas las rutas son de rol ADMIN.
"""

import logging
import os
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any, Literal

import boto3
import httpx
from fastapi import Depends, Query

from analytics.repository import DatamartsRepository
from urbanmove_common.auth import Principal, Role, require_roles
from urbanmove_common.service import AWS_CONFIG, create_app, dynamodb_table

SERVICE = "analytics"
logger = logging.getLogger(SERVICE)

VehicleType = Literal["BIKE", "SCOOTER"]
URL_VARIABLE = re.compile(r"^ANALYTICS_([A-Z0-9_]+)_URL$")
DEMAND_STATUS_ORDER = {"DEFICIT": 0, "SURPLUS": 1, "OK": 2}

# Campos numéricos que se suman en `totals` para cada mart.
TOTALS = {
    "fleet": (
        "available",
        "reserved",
        "in_use",
        "low_battery",
        "withdrawn",
        "charging",
        "repairing",
        "ready_for_service",
        "retired",
        "total",
    ),
    "demand": ("reservations", "rejections", "rides_started", "demand_last_hour", "available"),
    "reservations": (
        "reservations",
        "confirmed",
        "cancelled",
        "expired",
        "rejected",
        "converted",
        "unused",
    ),
    "rides": ("rides", "revenue_eur"),
    "maintenance": ("orders_created", "withdrawn", "tasks_completed", "returned_to_service"),
    "operations": ("created", "auto", "manual", "completed"),
    "users": ("new_users", "reservations", "rides_started", "cancellations"),
}


@lru_cache
def get_repository() -> DatamartsRepository:
    return DatamartsRepository(dynamodb_table("DATAMARTS_TABLE", "urbanmove-datamarts"))


@lru_cache
def get_sqs():
    return boto3.client("sqs", config=AWS_CONFIG)


@lru_cache
def get_http() -> httpx.Client:
    timeout = float(os.environ.get("HEALTH_TIMEOUT_SECONDS", "2"))
    return httpx.Client(timeout=httpx.Timeout(timeout, connect=timeout))


app = create_app(
    SERVICE,
    "UrbanMove - Analítica",
    "Indicadores de flota, demanda, reservas, viajes, mantenimiento, operaciones y usuarios "
    "(data marts) y estado del sistema.",
    readiness_check=lambda: get_repository().ping(),
)


# ------------------------------------------------------------------------------- utilidades


def filter_rows(
    rows: list[dict[str, Any]], zone_id: str | None, vehicle_type: str | None
) -> list[dict[str, Any]]:
    return [
        r
        for r in rows
        if (zone_id is None or r.get("zone_id") == zone_id)
        and (vehicle_type is None or r.get("vehicle_type") == vehicle_type)
    ]


def totals(mart: str, rows: list[dict[str, Any]]) -> dict[str, float]:
    result = {name: sum(r.get(name) or 0 for r in rows) for name in TOTALS[mart]}
    return {k: round(v, 2) if isinstance(v, float) else v for k, v in result.items()}


def response(
    repo: DatamartsRepository, mart: str, rows: list[dict[str, Any]], **extra: Any
) -> dict[str, Any]:
    build = repo.last_build() or {}
    return {
        "mart": mart,
        "updated_at": build.get("last_build_at"),
        **extra,
        "rows": rows,
        "totals": totals(mart, rows),
        "summary": repo.summary(mart),
    }


def mart_endpoint(
    repo: DatamartsRepository,
    mart: str,
    zone_id: str | None,
    vehicle_type: str | None,
    date_from: str | None,
    date_to: str | None,
) -> dict[str, Any]:
    rows = filter_rows(repo.rows(mart, date_from, date_to), zone_id, vehicle_type)
    rows.sort(key=lambda r: r["bucket"])
    return response(repo, mart, rows)


ADMIN = Depends(require_roles(Role.ADMIN))


# ------------------------------------------------------------------------------- marts


@app.get("/analytics/fleet", tags=["analytics"])
def fleet(
    zone_id: str | None = None,
    vehicle_type: VehicleType | None = None,
    _: Principal = ADMIN,
    repo: DatamartsRepository = Depends(get_repository),
):
    """Vehículos por estado, zona y tipo (foto de la última construcción)."""
    rows = filter_rows(repo.rows("fleet"), zone_id, vehicle_type)
    rows.sort(key=lambda r: r["bucket"])
    return response(repo, "fleet", rows)


@app.get("/analytics/demand", tags=["analytics"])
def demand(
    window: Literal["1h"] = "1h",
    zone_id: str | None = None,
    vehicle_type: VehicleType | None = None,
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
    _: Principal = ADMIN,
    repo: DatamartsRepository = Depends(get_repository),
):
    """Demanda de la última hora frente a disponibles por zona y tipo; déficit/exceso.

    Sin `from`/`to` devuelve la foto más reciente; con ellos, la última foto de cada hora.
    """
    if date_from or date_to:
        rows = repo.rows("demand", date_from, date_to)
    else:
        hour = (repo.last_build() or {}).get("demand_hour")
        rows = repo.rows("demand", hour, hour) if hour else []
    rows = filter_rows(rows, zone_id, vehicle_type)
    rows.sort(
        key=lambda r: (
            r["hour"],
            DEMAND_STATUS_ORDER.get(r.get("status"), 9),
            -r.get("demand_last_hour", 0),
            r["bucket"],
        )
    )
    return response(
        repo,
        "demand",
        rows,
        window=window,
        deficit=[r for r in rows if r.get("status") == "DEFICIT"],
        surplus=[r for r in rows if r.get("status") == "SURPLUS"],
    )


def _hourly(mart: str, description: str):
    def endpoint(
        zone_id: str | None = None,
        vehicle_type: VehicleType | None = None,
        date_from: str | None = Query(default=None, alias="from"),
        date_to: str | None = Query(default=None, alias="to"),
        _: Principal = ADMIN,
        repo: DatamartsRepository = Depends(get_repository),
    ):
        return mart_endpoint(repo, mart, zone_id, vehicle_type, date_from, date_to)

    endpoint.__doc__ = description
    endpoint.__name__ = mart
    app.get(f"/analytics/{mart}", tags=["analytics"])(endpoint)


_hourly(
    "reservations", "Reservas por franja, zona y tipo; tasa de expiración y reservas no usadas."
)
_hourly(
    "rides", "Viajes por franja, zona origen y tipo; duración media, ingresos y rutas frecuentes."
)
_hourly("maintenance", "Órdenes de mantenimiento por estado y tiempo medio fuera de servicio.")
_hourly("operations", "Órdenes de recolocación por estado y origen; retraso medio.")
_hourly("users", "Usuarios activos por franja, top usuarios y cancelaciones por usuario.")


# ------------------------------------------------------------------------------- salud


def service_urls() -> dict[str, str]:
    """`ANALYTICS_RESERVATIONS_URL=http://...` -> {"reservations": "http://..."}."""
    urls = {}
    for name, value in os.environ.items():
        match = URL_VARIABLE.match(name)
        if match and value:
            urls[match.group(1).lower().replace("_", "-")] = value.rstrip("/")
    return dict(sorted(urls.items()))


def check_service(client: httpx.Client, name: str, url: str) -> dict[str, Any]:
    started = time.monotonic()
    try:
        response = client.get(f"{url}/health")
        body = response.json() if response.status_code == 200 else {}
        result = {"service": name, "status": "up" if response.status_code == 200 else "down"}
        if response.status_code != 200:
            result["error"] = f"HTTP {response.status_code}"
        if "consumer" in body:
            result["consumer"] = body["consumer"]
    except Exception as exc:
        result = {"service": name, "status": "down", "error": type(exc).__name__}
    result["latency_ms"] = int((time.monotonic() - started) * 1000)
    return result


def dlq_depths(sqs) -> tuple[list[dict[str, Any]], str | None]:
    try:
        urls = sqs.list_queues().get("QueueUrls", [])
        queues = []
        for url in sorted(u for u in urls if u.endswith("-dlq")):
            attrs = sqs.get_queue_attributes(
                QueueUrl=url, AttributeNames=["ApproximateNumberOfMessages"]
            )["Attributes"]
            queues.append(
                {
                    "queue": url.rsplit("/", 1)[-1],
                    "messages": int(attrs["ApproximateNumberOfMessages"]),
                }
            )
        return queues, None
    except Exception as exc:
        logger.warning(
            "No se pudo consultar las DLQ", extra={"extra_fields": {"error": str(exc)[:200]}}
        )
        return [], type(exc).__name__


def datamarts_status(repo: DatamartsRepository) -> dict[str, Any]:
    build = repo.last_build()
    if not build:
        return {"last_build_at": None, "stale": True}
    age = (datetime.now(UTC) - datetime.fromisoformat(build["last_build_at"])).total_seconds() / 60
    return {
        "last_build_at": build["last_build_at"],
        "age_minutes": round(age, 1),
        "stale": age > float(os.environ.get("DATAMARTS_STALE_MINUTES", "15")),
        "events_read": build.get("events_read"),
        "duration_ms": build.get("duration_ms"),
    }


@app.get("/analytics/system-health", tags=["analytics"])
def system_health(
    _: Principal = ADMIN,
    repo: DatamartsRepository = Depends(get_repository),
    sqs=Depends(get_sqs),
    client: httpx.Client = Depends(get_http),
):
    """Salud de los servicios, mensajes en las DLQ y frescura de los data marts."""
    urls = service_urls()
    with ThreadPoolExecutor(max_workers=max(1, len(urls))) as pool:
        services = list(pool.map(lambda item: check_service(client, *item), urls.items()))
    dlqs, dlq_error = dlq_depths(sqs)
    marts = datamarts_status(repo)
    counts = Counter(s["status"] for s in services)
    dlq_messages = sum(q["messages"] for q in dlqs)
    healthy = counts["down"] == 0 and dlq_messages == 0 and not marts["stale"] and dlq_error is None
    return {
        "status": "ok" if healthy else "degraded",
        "checked_at": datetime.now(UTC).isoformat(),
        "services_up": counts["up"],
        "services_down": counts["down"],
        "services": services,
        "dlq_messages": dlq_messages,
        "dlqs": dlqs,
        "dlq_error": dlq_error,
        "datamarts": marts,
    }
