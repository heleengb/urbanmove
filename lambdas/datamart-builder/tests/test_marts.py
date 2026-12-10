"""Cálculo de los data marts con eventos sintéticos (sin AWS)."""

from datetime import UTC, datetime, timedelta

from datamart_builder.marts import (
    SUMMARY,
    Inputs,
    Thresholds,
    build_marts,
    classify,
    latest_vehicle_states,
)
from urbanmove_common.events import build_event

NOW = datetime(2026, 12, 3, 10, 30, tzinfo=UTC)


def ev(event_type, data, minutes_ago=5):
    event = build_event(event_type, "test", data, correlation_id="c")
    event["timestamp"] = (NOW - timedelta(minutes=minutes_ago)).isoformat()
    return event


def fleet(**zones):
    """fleet(triana=(n_bikes_available, n_scooters_available), ...)"""
    state = {}
    for zone, (bikes, scooters) in zones.items():
        for i in range(bikes):
            state[f"{zone}-b{i}"] = {"type": "BIKE", "status": "AVAILABLE", "zone_id": zone}
        for i in range(scooters):
            state[f"{zone}-s{i}"] = {"type": "SCOOTER", "status": "AVAILABLE", "zone_id": zone}
    return state


def rows_by_bucket(rows):
    return {r["bucket"]: r for r in rows}


def reserved(rid, user, zone="triana", vtype="BIKE", vehicle="bike-1", minutes_ago=5):
    data = {
        "reservation_id": rid,
        "user_id": user,
        "vehicle_id": vehicle,
        "vehicle_type": vtype,
        "zone_id": zone,
        "expires_at": NOW.isoformat(),
    }
    return ev("VehicleReserved", data, minutes_ago)


def build(events, **kwargs):
    return build_marts(Inputs(events=events, now=NOW, **kwargs))


def test_users_mart_active_users_top_and_cancellations():
    events = [
        ev("UserRegistered", {"user_id": "u1", "email": "a", "name": "A", "role": "USER"}),
        reserved("r1", "u1"),
        reserved("r2", "u2"),
        ev(
            "ReservationCancelled",
            {"reservation_id": "r2", "user_id": "u2", "vehicle_id": "bike-1", "zone_id": "triana"},
        ),
        ev(
            "RideStarted",
            {
                "ride_id": "x",
                "user_id": "u1",
                "vehicle_id": "bike-1",
                "vehicle_type": "BIKE",
                "reservation_id": "r1",
                "origin_zone_id": "triana",
                "started_at": "t",
            },
        ),
        reserved("r3", "u3", minutes_ago=90),
    ]
    rows = rows_by_bucket(build(events)["users"])
    assert rows["2026-12-03T10"]["active_users"] == 2
    assert rows["2026-12-03T10"]["new_users"] == 1
    assert rows["2026-12-03T10"]["cancellations"] == 1
    assert rows["2026-12-03T09"]["active_users"] == 1
    summary = rows[SUMMARY]
    assert summary["active_users"] == 3
    assert summary["top_users"][0] == {
        "user_id": "u1",
        "rides": 1,
        "reservations": 1,
        "cancellations": 0,
    }
    assert summary["cancellations_by_user"] == [{"user_id": "u2", "cancellations": 1}]


def test_reservations_mart_rates_and_type_from_reservation():
    events = [
        reserved("r1", "u1"),
        reserved("r2", "u2", vehicle="bike-2"),
        reserved("r3", "u3", zone="vegueta", vtype="SCOOTER", vehicle="sc-1"),
        # Expired/Cancelled no traen tipo: se obtiene de la reserva.
        ev(
            "ReservationExpired",
            {"reservation_id": "r1", "user_id": "u1", "vehicle_id": "bike-1", "zone_id": "triana"},
        ),
        ev(
            "ReservationConfirmed",
            {"reservation_id": "r2", "user_id": "u2", "vehicle_id": "bike-2", "expires_at": "t"},
        ),
        ev(
            "ReservationRejected",
            {
                "user_id": "u4",
                "vehicle_id": "bike-1",
                "zone_id": "triana",
                "vehicle_type": "BIKE",
                "reason": "VEHICLE_NOT_AVAILABLE",
            },
        ),
        ev(
            "ReservationCancelled",
            {"reservation_id": "r3", "user_id": "u3", "vehicle_id": "sc-1", "zone_id": "vegueta"},
        ),
    ]
    rows = rows_by_bucket(build(events)["reservations"])
    triana = rows["2026-12-03T10#triana#BIKE"]
    assert triana["reservations"] == 2
    assert triana["expired"] == 1
    assert triana["confirmed"] == 1
    assert triana["rejected"] == 1
    assert triana["expiration_rate"] == 0.5
    vegueta = rows["2026-12-03T10#vegueta#SCOOTER"]
    assert vegueta["cancelled"] == 1 and vegueta["unused"] == 1
    summary = rows[SUMMARY]
    assert summary["reservations"] == 3
    assert summary["zones_unused"] == [
        {"zone_id": "triana", "unused": 1},
        {"zone_id": "vegueta", "unused": 1},
    ]


def test_rides_mart_duration_revenue_and_routes():
    def finished(ride, origin, dest, minutes, cost):
        return ev(
            "RideFinished",
            {
                "ride_id": ride,
                "user_id": "u",
                "vehicle_id": "bike-1",
                "vehicle_type": "BIKE",
                "origin_zone_id": origin,
                "destination_zone_id": dest,
                "started_at": "t",
                "finished_at": (NOW - timedelta(minutes=2)).isoformat(),
                "duration_min": minutes,
                "distance_km": 1.5,
                "cost_eur": cost,
                "zone_validated": True,
            },
        )

    events = [
        finished("a", "triana", "vegueta", 10, 1.5),
        finished("b", "triana", "vegueta", 20, 2.5),
        finished("c", "vegueta", "triana", 5, 1.0),
    ]
    rows = rows_by_bucket(build(events)["rides"])
    triana = rows["2026-12-03T10#triana#BIKE"]
    assert triana["rides"] == 2
    assert triana["avg_duration_min"] == 15
    assert triana["revenue_eur"] == 4.0
    summary = rows[SUMMARY]
    assert summary["rides"] == 3
    assert summary["revenue_eur"] == 5.0
    assert summary["top_routes"][0] == {
        "origin_zone_id": "triana",
        "destination_zone_id": "vegueta",
        "rides": 2,
    }


def test_fleet_mart_counts_by_status_zone_and_type():
    state = fleet(triana=(2, 1))
    state["x"] = {"type": "BIKE", "status": "CHARGING", "zone_id": "triana"}
    rows = rows_by_bucket(build([], fleet_state=state)["fleet"])
    bikes = rows["triana#BIKE"]
    assert bikes["available"] == 2 and bikes["charging"] == 1 and bikes["total"] == 3
    assert rows["triana#SCOOTER"]["available"] == 1
    assert rows[SUMMARY]["total"] == 4


def test_fleet_mart_writes_zero_rows_for_known_zones_that_become_empty():
    # Todas las bicis de vegueta se han ido a triana: la fila vegueta#BIKE debe quedar a 0 para
    # sobrescribir la de la construcción anterior (antes se quedaba con el valor viejo).
    state = fleet(triana=(3, 0))
    rows = rows_by_bucket(
        build([], fleet_state=state, capacities={"triana": 20, "vegueta": 15})["fleet"]
    )
    assert rows["vegueta#BIKE"]["available"] == 0 and rows["vegueta#BIKE"]["total"] == 0
    assert rows["vegueta#SCOOTER"]["total"] == 0
    assert rows["triana#BIKE"]["available"] == 3
    zone_rows = [r for b, r in rows.items() if b != SUMMARY]
    assert sum(r["total"] for r in zone_rows) == rows[SUMMARY]["total"] == 3


def test_latest_vehicle_state_keeps_most_recent_event():
    old = ev(
        "VehicleStatusChanged",
        {
            "vehicle_id": "b1",
            "type": "BIKE",
            "from_status": None,
            "to_status": "AVAILABLE",
            "reason": "x",
            "zone_id": "triana",
            "related_id": None,
        },
        30,
    )
    new = ev(
        "VehicleStatusChanged",
        {
            "vehicle_id": "b1",
            "type": "BIKE",
            "from_status": "AVAILABLE",
            "to_status": "IN_USE",
            "reason": "x",
            "zone_id": "triana",
            "related_id": None,
        },
        10,
    )
    assert latest_vehicle_states([new, old])["b1"]["status"] == "IN_USE"


def test_maintenance_mart_status_and_out_of_service():
    events = [
        ev(
            "MaintenanceOrderCreated",
            {"order_id": "o1", "vehicle_id": "b1", "reasons": ["BATTERY_LOW"]},
            50,
        ),
        ev(
            "VehicleWithdrawnForMaintenance",
            {"order_id": "o1", "vehicle_id": "b1", "zone_id": "triana"},
            40,
        ),
        ev(
            "VehicleReturnedToService",
            {"order_id": "o1", "vehicle_id": "b1", "zone_id": "triana", "out_of_service_min": 30},
            10,
        ),
        ev(
            "MaintenanceOrderCreated",
            {"order_id": "o2", "vehicle_id": "b2", "reasons": ["USAGE", "INCIDENT"]},
            5,
        ),
    ]
    summary = rows_by_bucket(build(events)["maintenance"])[SUMMARY]
    assert summary["orders_by_status"] == {"COMPLETED": 1, "OPEN": 1}
    assert summary["avg_out_of_service_min"] == 30
    assert summary["reasons"] == {"BATTERY_LOW": 1, "USAGE": 1, "INCIDENT": 1}


def test_operations_mart_status_and_delay():
    created = {
        "order_id": "o1",
        "source_zone_id": "vegueta",
        "target_zone_id": "triana",
        "vehicle_type": "BIKE",
        "quantity": 2,
        "origin": "AUTO",
    }
    events = [
        ev("RelocationOrderCreated", created, 30),
        ev(
            "RelocationOrderStatusChanged",
            {"order_id": "o1", "from_status": "CREATED", "to_status": "IN_PROGRESS"},
            20,
        ),
        ev(
            "RelocationOrderCompleted",
            {
                "order_id": "o1",
                "vehicle_ids": ["a"],
                "source_zone_id": "vegueta",
                "target_zone_id": "triana",
                "delay_min": 25,
            },
            5,
        ),
        ev("RelocationOrderCreated", {**created, "order_id": "o2", "origin": "MANUAL"}, 4),
    ]
    rows = rows_by_bucket(build(events)["operations"])
    cell = rows["2026-12-03T10#triana#BIKE"]
    assert cell["created"] == 2 and cell["completed"] == 1 and cell["avg_delay_min"] == 25
    summary = rows[SUMMARY]
    assert summary["orders_by_status"] == {"COMPLETED": 1, "CREATED": 1}
    assert summary["auto"] == 1 and summary["manual"] == 1


def test_demand_mart_detects_deficit_and_surplus():
    events = [reserved(f"r{i}", f"u{i}") for i in range(6)]
    events += [
        ev(
            "ReservationRejected",
            {
                "user_id": f"x{i}",
                "vehicle_id": "bike-1",
                "zone_id": "triana",
                "vehicle_type": "BIKE",
                "reason": "VEHICLE_NOT_AVAILABLE",
            },
        )
        for i in range(4)
    ]
    # Viaje sin reserva cuenta; con reserva no (ya contó la reserva).
    events.append(
        ev(
            "RideStarted",
            {
                "ride_id": "a",
                "user_id": "w",
                "vehicle_id": "bike-9",
                "vehicle_type": "BIKE",
                "reservation_id": None,
                "origin_zone_id": "triana",
                "started_at": "t",
            },
        )
    )
    events.append(
        ev(
            "RideStarted",
            {
                "ride_id": "b",
                "user_id": "u1",
                "vehicle_id": "bike-1",
                "vehicle_type": "BIKE",
                "reservation_id": "r1",
                "origin_zone_id": "triana",
                "started_at": "t",
            },
        )
    )
    # Fuera de la ventana de la última hora: no cuenta.
    events.append(reserved("old", "z", minutes_ago=70))

    marts = build(
        events,
        fleet_state=fleet(triana=(1, 0), vegueta=(8, 4)),
        capacities={"triana": 20, "vegueta": 15},
    )
    rows = rows_by_bucket(marts["demand"])
    triana = rows["2026-12-03T10#triana#BIKE"]
    assert triana["demand_last_hour"] == 11
    assert (triana["reservations"], triana["rejections"], triana["rides_started"]) == (6, 4, 1)
    assert triana["available"] == 1
    assert triana["status"] == "DEFICIT"
    vegueta = rows["2026-12-03T10#vegueta#BIKE"]
    # 12 disponibles en la zona, 50 % de 15 = 7 -> excedente 5 (hay 8 bicis).
    assert vegueta["status"] == "SURPLUS" and vegueta["surplus"] == 5
    assert rows[SUMMARY]["deficit"] == ["triana#BIKE"]


def test_demand_without_capacities_has_no_surplus():
    marts = build([], fleet_state=fleet(vegueta=(10, 10)))
    assert {r["status"] for r in marts["demand"] if r["bucket"] != SUMMARY} == {"OK"}


def test_classify_thresholds():
    t = Thresholds()
    assert classify(2, 11, 2, 20, t) == ("DEFICIT", 0)
    assert classify(2, 10, 2, 20, t) == ("OK", 0)  # demanda no supera 10
    assert classify(3, 50, 3, 20, t) == ("OK", 0)  # 3 disponibles no es déficit
    assert classify(4, 0, 12, 20, t) == ("SURPLUS", 2)  # excedente 2, limitado a lo que hay
