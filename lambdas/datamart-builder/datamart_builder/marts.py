"""Cálculo de los 7 data marts a partir de eventos del Data Lake (funciones puras, sin AWS).

Cada mart es una lista de filas (dict). Toda fila lleva `bucket`, la clave de ordenación en la
tabla `urbanmove-datamarts`:

- Marts por franja horaria: `bucket = <hora>#<zona>#<tipo>` (o solo `<hora>`), con
  `hora = YYYY-MM-DDTHH` en UTC. Al empezar por la hora, un rango de fechas es un rango de claves.
- `fleet` es una foto del momento: `bucket = <zona>#<tipo>`.
- Fila resumen de la ventana (top usuarios, rutas frecuentes...): `bucket = "summary"`.

Los eventos llegan ya normalizados por `datalake-ingest` (timestamp ISO 8601 en UTC).
"""

import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

VEHICLE_TYPES = ("BIKE", "SCOOTER")
UNKNOWN = "UNKNOWN"
SUMMARY = "summary"
TOP_N = 10

# Estados de availability (docs/architecture/estados.md), como columnas del mart fleet.
FLEET_STATUSES = (
    "AVAILABLE",
    "RESERVED",
    "IN_USE",
    "LOW_BATTERY",
    "WITHDRAWN",
    "CHARGING",
    "REPAIRING",
    "READY_FOR_SERVICE",
    "RETIRED",
)

# Eventos que lee el builder, por mart (docs/fases/FASE-09-analitica.md).
SOURCE_EVENTS = (
    "UserRegistered",
    "VehicleReserved",
    "ReservationConfirmed",
    "ReservationCancelled",
    "ReservationExpired",
    "ReservationRejected",
    "RideStarted",
    "RideFinished",
    "VehicleStatusChanged",
    "MaintenanceOrderCreated",
    "VehicleWithdrawnForMaintenance",
    "MaintenanceTaskStarted",
    "MaintenanceTaskCompleted",
    "VehicleReturnedToService",
    "RelocationOrderCreated",
    "RelocationOrderStatusChanged",
    "RelocationOrderCompleted",
)


@dataclass(frozen=True)
class Thresholds:
    """Regla de déficit/exceso (docs/architecture/reglas-negocio.md)."""

    min_available: int = 3
    min_demand: int = 10
    surplus_ratio: float = 0.5


@dataclass
class Inputs:
    events: list[dict[str, Any]]
    now: datetime
    # Último estado conocido de cada vehículo: vehicle_id -> {type, status, zone_id}
    fleet_state: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Zonas: zone_id -> capacidad (vacío si zones no respondió)
    capacities: dict[str, int] = field(default_factory=dict)
    demand_window: timedelta = timedelta(hours=1)
    thresholds: Thresholds = field(default_factory=Thresholds)


# ------------------------------------------------------------------------------- utilidades


def parse_ts(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def hour_key(moment: datetime | str) -> str:
    if isinstance(moment, str):
        moment = parse_ts(moment)
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H")


def _avg(total: float, count: int) -> float:
    return round(total / count, 2) if count else 0.0


def _by_type(events: Iterable[dict[str, Any]], *types: str) -> list[dict[str, Any]]:
    wanted = set(types)
    return [e for e in events if e["event_type"] in wanted]


class Lookups:
    """Tipos y zonas que no vienen en todos los eventos (p. ej. `ReservationCancelled`)."""

    def __init__(self, inputs: Inputs) -> None:
        self.vehicle_type: dict[str, str] = {
            vid: s["type"] for vid, s in inputs.fleet_state.items() if s.get("type")
        }
        self.reservation: dict[str, dict[str, Any]] = {}
        self.relocation: dict[str, dict[str, Any]] = {}
        for event in inputs.events:
            data = event["data"]
            vtype = data.get("vehicle_type") or data.get("type")
            if data.get("vehicle_id") and vtype in VEHICLE_TYPES:
                self.vehicle_type.setdefault(data["vehicle_id"], vtype)
            if event["event_type"] == "VehicleReserved":
                self.reservation[data["reservation_id"]] = data
            elif event["event_type"] == "RelocationOrderCreated":
                self.relocation[data["order_id"]] = data

    def type_of(self, data: dict[str, Any]) -> str:
        if data.get("vehicle_type"):
            return data["vehicle_type"]
        reservation = self.reservation.get(data.get("reservation_id") or "")
        if reservation:
            return reservation["vehicle_type"]
        return self.vehicle_type.get(data.get("vehicle_id") or "", UNKNOWN)

    def zone_of(self, data: dict[str, Any]) -> str:
        if data.get("zone_id"):
            return data["zone_id"]
        reservation = self.reservation.get(data.get("reservation_id") or "")
        return reservation["zone_id"] if reservation else UNKNOWN


# ------------------------------------------------------------------------------- marts


def users_mart(inputs: Inputs, _: Lookups) -> list[dict[str, Any]]:
    """Usuarios activos por hora, altas, top usuarios y cancelaciones por usuario."""
    hours: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "users": set(),
            "new_users": 0,
            "reservations": 0,
            "rides_started": 0,
            "cancellations": 0,
        }
    )
    per_user: dict[str, Counter] = defaultdict(Counter)
    for event in inputs.events:
        etype, data = event["event_type"], event["data"]
        hour = hours[hour_key(event["timestamp"])]
        user_id = data.get("user_id")
        if etype == "UserRegistered":
            hour["new_users"] += 1
        elif etype == "VehicleReserved":
            hour["reservations"] += 1
            hour["users"].add(user_id)
            per_user[user_id]["reservations"] += 1
        elif etype == "RideStarted":
            hour["rides_started"] += 1
            hour["users"].add(user_id)
            per_user[user_id]["rides"] += 1
        elif etype == "ReservationCancelled":
            hour["cancellations"] += 1
            per_user[user_id]["cancellations"] += 1
    rows = []
    for key, h in sorted(hours.items()):
        users = h.pop("users")
        rows.append({"bucket": key, "hour": key, "active_users": len(users), **h})

    def ranking(item: tuple[str, Counter]) -> tuple:
        return (-(item[1]["rides"] + item[1]["reservations"]), item[0])

    top = [
        {
            "user_id": uid,
            "rides": c["rides"],
            "reservations": c["reservations"],
            "cancellations": c["cancellations"],
        }
        for uid, c in sorted(per_user.items(), key=ranking)[:TOP_N]
    ]
    cancellations = sorted(
        (
            {"user_id": uid, "cancellations": c["cancellations"]}
            for uid, c in per_user.items()
            if c["cancellations"]
        ),
        key=lambda r: (-r["cancellations"], r["user_id"]),
    )[:TOP_N]
    active = {uid for uid, c in per_user.items() if c["rides"] or c["reservations"]}
    rows.append(
        {
            "bucket": SUMMARY,
            "active_users": len(active),
            "new_users": sum(r["new_users"] for r in rows),
            "top_users": top,
            "cancellations_by_user": cancellations,
        }
    )
    return rows


def reservations_mart(inputs: Inputs, look: Lookups) -> list[dict[str, Any]]:
    """Reservas por hora/zona/tipo, tasa de expiración y zonas con reservas no usadas."""
    counters = ("reservations", "confirmed", "cancelled", "expired", "rejected", "converted")
    cells: dict[tuple[str, str, str], Counter] = defaultdict(Counter)
    field_by_type = {
        "VehicleReserved": "reservations",
        "ReservationConfirmed": "confirmed",
        "ReservationCancelled": "cancelled",
        "ReservationExpired": "expired",
        "ReservationRejected": "rejected",
    }
    for event in inputs.events:
        etype, data = event["event_type"], event["data"]
        if etype in field_by_type:
            name = field_by_type[etype]
        elif etype == "RideStarted" and data.get("reservation_id"):
            name = "converted"
        else:
            continue
        zone = data.get("origin_zone_id") or look.zone_of(data)
        key = (hour_key(event["timestamp"]), zone or UNKNOWN, look.type_of(data))
        cells[key][name] += 1

    rows = []
    unused: Counter = Counter()
    for (hour, zone, vtype), c in sorted(cells.items()):
        values = {name: c[name] for name in counters}
        values["unused"] = c["cancelled"] + c["expired"]
        values["expiration_rate"] = (
            round(c["expired"] / c["reservations"], 3) if c["reservations"] else 0.0
        )
        unused[zone] += values["unused"]
        rows.append(
            {
                "bucket": f"{hour}#{zone}#{vtype}",
                "hour": hour,
                "zone_id": zone,
                "vehicle_type": vtype,
                **values,
            }
        )
    total = sum(r["reservations"] for r in rows)
    expired = sum(r["expired"] for r in rows)
    rows.append(
        {
            "bucket": SUMMARY,
            **{name: sum(r[name] for r in rows) for name in counters},
            "expiration_rate": round(expired / total, 3) if total else 0.0,
            "zones_unused": [{"zone_id": z, "unused": n} for z, n in unused.most_common() if n],
        }
    )
    return rows


def rides_mart(inputs: Inputs, look: Lookups) -> list[dict[str, Any]]:
    """Viajes por hora/zona origen/tipo, duración media, ingresos y pares origen→destino."""
    cells: dict[tuple[str, str, str], dict[str, float]] = defaultdict(
        lambda: {"rides": 0, "duration": 0.0, "distance": 0.0, "revenue": 0.0}
    )
    routes: Counter = Counter()
    for event in _by_type(inputs.events, "RideFinished"):
        data = event["data"]
        origin = data.get("origin_zone_id") or UNKNOWN
        destination = data.get("destination_zone_id") or UNKNOWN
        hour = hour_key(data.get("finished_at") or event["timestamp"])
        cell = cells[(hour, origin, look.type_of(data))]
        cell["rides"] += 1
        cell["duration"] += float(data.get("duration_min") or 0)
        cell["distance"] += float(data.get("distance_km") or 0)
        cell["revenue"] += float(data.get("cost_eur") or 0)
        routes[(origin, destination)] += 1

    rows = []
    for (hour, zone, vtype), c in sorted(cells.items()):
        rides = int(c["rides"])
        rows.append(
            {
                "bucket": f"{hour}#{zone}#{vtype}",
                "hour": hour,
                "zone_id": zone,
                "vehicle_type": vtype,
                "rides": rides,
                "avg_duration_min": _avg(c["duration"], rides),
                "avg_distance_km": _avg(c["distance"], rides),
                "revenue_eur": round(c["revenue"], 2),
            }
        )
    total = sum(r["rides"] for r in rows)
    duration = sum(c["duration"] for c in cells.values())
    rows.append(
        {
            "bucket": SUMMARY,
            "rides": total,
            "avg_duration_min": _avg(duration, total),
            "revenue_eur": round(sum(r["revenue_eur"] for r in rows), 2),
            "top_routes": [
                {"origin_zone_id": o, "destination_zone_id": d, "rides": n}
                for (o, d), n in sorted(routes.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_N]
            ],
        }
    )
    return rows


def fleet_counts(fleet_state: dict[str, dict[str, Any]]) -> dict[tuple[str, str], Counter]:
    counts: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for state in fleet_state.values():
        key = (state.get("zone_id") or UNKNOWN, state.get("type") or UNKNOWN)
        counts[key][state.get("status") or UNKNOWN] += 1
    return counts


def fleet_mart(inputs: Inputs, _: Lookups) -> list[dict[str, Any]]:
    """Foto de la flota: vehículos por estado, zona y tipo (último `VehicleStatusChanged`)."""
    hour = hour_key(inputs.now)
    snapshot = inputs.now.isoformat()
    rows = []
    totals: Counter = Counter()
    counts = fleet_counts(inputs.fleet_state)
    # Se escriben todas las combinaciones zona x tipo conocidas, también las vacías: las filas se
    # sobrescriben por `bucket`, y una zona que se queda sin vehículos de un tipo debe pasar a 0 en
    # lugar de conservar la fila de la construcción anterior.
    for zone in inputs.capacities:
        for vtype in VEHICLE_TYPES:
            counts.setdefault((zone, vtype), Counter())
    for (zone, vtype), c in sorted(counts.items()):
        statuses = {s.lower(): c[s] for s in FLEET_STATUSES}
        totals.update(c)
        rows.append(
            {
                "bucket": f"{zone}#{vtype}",
                "hour": hour,
                "snapshot_at": snapshot,
                "zone_id": zone,
                "vehicle_type": vtype,
                **statuses,
                "total": sum(c.values()),
            }
        )
    rows.append(
        {
            "bucket": SUMMARY,
            "snapshot_at": snapshot,
            **{s.lower(): totals[s] for s in FLEET_STATUSES},
            "total": sum(totals.values()),
        }
    )
    return rows


def maintenance_mart(inputs: Inputs, _: Lookups) -> list[dict[str, Any]]:
    """Órdenes de mantenimiento por estado y tiempo medio fuera de servicio."""
    counters = ("orders_created", "withdrawn", "tasks_completed", "returned_to_service")
    field_by_type = {
        "MaintenanceOrderCreated": "orders_created",
        "VehicleWithdrawnForMaintenance": "withdrawn",
        "MaintenanceTaskCompleted": "tasks_completed",
        "VehicleReturnedToService": "returned_to_service",
    }
    status_by_type = {
        "MaintenanceOrderCreated": "OPEN",
        "VehicleWithdrawnForMaintenance": "IN_PROGRESS",
        "MaintenanceTaskStarted": "IN_PROGRESS",
        "MaintenanceTaskCompleted": "IN_PROGRESS",
        "VehicleReturnedToService": "COMPLETED",
    }
    hours: dict[str, Counter] = defaultdict(Counter)
    out_of_service: dict[str, list[float]] = defaultdict(list)
    orders: dict[str, str] = {}
    reasons: Counter = Counter()
    events = sorted(_by_type(inputs.events, *status_by_type), key=lambda e: e["timestamp"])
    for event in events:
        etype, data = event["event_type"], event["data"]
        hour = hour_key(event["timestamp"])
        if etype in field_by_type:
            hours[hour][field_by_type[etype]] += 1
        orders[data["order_id"]] = status_by_type[etype]
        if etype == "MaintenanceOrderCreated":
            reasons.update(data.get("reasons") or [])
        if etype == "VehicleReturnedToService":
            out_of_service[hour].append(float(data.get("out_of_service_min") or 0))

    rows = []
    for hour, c in sorted(hours.items()):
        minutes = out_of_service[hour]
        rows.append(
            {
                "bucket": hour,
                "hour": hour,
                **{name: c[name] for name in counters},
                "avg_out_of_service_min": _avg(sum(minutes), len(minutes)),
            }
        )
    all_minutes = [m for values in out_of_service.values() for m in values]
    rows.append(
        {
            "bucket": SUMMARY,
            **{name: sum(r[name] for r in rows) for name in counters},
            "orders_by_status": dict(Counter(orders.values())),
            "reasons": dict(reasons),
            "avg_out_of_service_min": _avg(sum(all_minutes), len(all_minutes)),
        }
    )
    return rows


def operations_mart(inputs: Inputs, look: Lookups) -> list[dict[str, Any]]:
    """Órdenes de recolocación por estado, origen (AUTO/MANUAL) y retraso medio."""
    cells: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(
        lambda: {"created": 0, "auto": 0, "manual": 0, "completed": 0, "delays": []}
    )
    orders: dict[str, str] = {}
    events = _by_type(
        inputs.events,
        "RelocationOrderCreated",
        "RelocationOrderStatusChanged",
        "RelocationOrderCompleted",
    )
    for event in sorted(events, key=lambda e: e["timestamp"]):
        etype, data = event["event_type"], event["data"]
        order = look.relocation.get(data["order_id"], {})
        target = data.get("target_zone_id") or order.get("target_zone_id") or UNKNOWN
        vtype = data.get("vehicle_type") or order.get("vehicle_type") or UNKNOWN
        cell = cells[(hour_key(event["timestamp"]), target, vtype)]
        if etype == "RelocationOrderCreated":
            cell["created"] += 1
            cell["auto" if data.get("origin") == "AUTO" else "manual"] += 1
            orders[data["order_id"]] = "CREATED"
        elif etype == "RelocationOrderStatusChanged":
            orders[data["order_id"]] = data["to_status"]
        else:
            cell["completed"] += 1
            cell["delays"].append(float(data.get("delay_min") or 0))
            orders[data["order_id"]] = "COMPLETED"

    rows = []
    for (hour, zone, vtype), c in sorted(cells.items()):
        delays = c.pop("delays")
        rows.append(
            {
                "bucket": f"{hour}#{zone}#{vtype}",
                "hour": hour,
                "zone_id": zone,
                "vehicle_type": vtype,
                **c,
                "avg_delay_min": _avg(sum(delays), len(delays)),
            }
        )
    all_delays = [
        float(e["data"].get("delay_min") or 0) for e in _by_type(events, "RelocationOrderCompleted")
    ]
    rows.append(
        {
            "bucket": SUMMARY,
            "created": sum(r["created"] for r in rows),
            "auto": sum(r["auto"] for r in rows),
            "manual": sum(r["manual"] for r in rows),
            "completed": sum(r["completed"] for r in rows),
            "orders_by_status": dict(Counter(orders.values())),
            "avg_delay_min": _avg(sum(all_delays), len(all_delays)),
        }
    )
    return rows


def classify(
    available: int, demand: int, zone_available: int, capacity: int | None, t: Thresholds
) -> tuple[str, int]:
    """Estado de una zona/tipo y excedente movible (reglas-negocio.md)."""
    surplus = 0
    if capacity is not None:
        surplus = max(0, zone_available - math.floor(t.surplus_ratio * capacity))
    if available < t.min_available and demand > t.min_demand:
        return "DEFICIT", 0
    if surplus > 0:
        return "SURPLUS", min(surplus, available)
    return "OK", 0


def demand_mart(inputs: Inputs, look: Lookups) -> list[dict[str, Any]]:
    """Demanda de la última hora frente a vehículos disponibles por zona y tipo.

    Demanda = reservas + reservas rechazadas + viajes iniciados **sin** reserva previa (un viaje
    con reserva ya está contado en su reserva; así un mismo intento no cuenta dos veces).
    """
    end = inputs.now
    start = end - inputs.demand_window
    cells: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for event in inputs.events:
        moment = parse_ts(event["timestamp"])
        if not start <= moment <= end:
            continue
        etype, data = event["event_type"], event["data"]
        if etype == "VehicleReserved":
            name, zone = "reservations", data.get("zone_id")
        elif etype == "ReservationRejected":
            name, zone = "rejections", data.get("zone_id")
        elif etype == "RideStarted" and not data.get("reservation_id"):
            name, zone = "rides_started", data.get("origin_zone_id")
        else:
            continue
        vtype = look.type_of(data)
        if zone and vtype in VEHICLE_TYPES:
            cells[(zone, vtype)][name] += 1

    fleet = fleet_counts(inputs.fleet_state)
    available = {key: c["AVAILABLE"] for key, c in fleet.items()}
    zone_available: Counter = Counter()
    for (zone, _), n in available.items():
        zone_available[zone] += n
    zones = set(inputs.capacities) | {z for z, _ in fleet} | {z for z, _ in cells}
    zones.discard(UNKNOWN)

    hour = hour_key(end)
    rows = []
    for zone in sorted(zones):
        capacity = inputs.capacities.get(zone)
        for vtype in VEHICLE_TYPES:
            c = cells[(zone, vtype)]
            demand = c["reservations"] + c["rejections"] + c["rides_started"]
            avail = available.get((zone, vtype), 0)
            state, surplus = classify(
                avail, demand, zone_available[zone], capacity, inputs.thresholds
            )
            rows.append(
                {
                    "bucket": f"{hour}#{zone}#{vtype}",
                    "hour": hour,
                    "zone_id": zone,
                    "vehicle_type": vtype,
                    "window_start": start.isoformat(),
                    "window_end": end.isoformat(),
                    "reservations": c["reservations"],
                    "rejections": c["rejections"],
                    "rides_started": c["rides_started"],
                    "demand_last_hour": demand,
                    "available": avail,
                    "zone_available": zone_available[zone],
                    "capacity": capacity,
                    "status": state,
                    "surplus": surplus,
                }
            )
    rows.append(
        {
            "bucket": SUMMARY,
            "hour": hour,
            "window_start": start.isoformat(),
            "window_end": end.isoformat(),
            "deficit": [
                f"{r['zone_id']}#{r['vehicle_type']}" for r in rows if r["status"] == "DEFICIT"
            ],
            "surplus": [
                f"{r['zone_id']}#{r['vehicle_type']}" for r in rows if r["status"] == "SURPLUS"
            ],
        }
    )
    return rows


MARTS = {
    "users": users_mart,
    "reservations": reservations_mart,
    "rides": rides_mart,
    "fleet": fleet_mart,
    "maintenance": maintenance_mart,
    "operations": operations_mart,
    "demand": demand_mart,
}


def build_marts(inputs: Inputs) -> dict[str, list[dict[str, Any]]]:
    lookups = Lookups(inputs)
    return {name: build(inputs, lookups) for name, build in MARTS.items()}


def latest_vehicle_states(events: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Último `VehicleStatusChanged` de cada vehículo dentro de los eventos dados."""
    latest: dict[str, dict[str, Any]] = {}
    for event in _by_type(events, "VehicleStatusChanged"):
        data = event["data"]
        current = latest.get(data["vehicle_id"])
        if current is None or event["timestamp"] > current["updated_at"]:
            latest[data["vehicle_id"]] = {
                "type": data.get("type"),
                "status": data.get("to_status"),
                "zone_id": data.get("zone_id"),
                "updated_at": event["timestamp"],
                "event_id": event["event_id"],
            }
    return latest
