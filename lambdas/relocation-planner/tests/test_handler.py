"""Lambda relocation-planner contra DynamoDB simulado (moto) y un publicador en memoria."""

from datetime import UTC, datetime, timedelta

import pytest
from moto import mock_aws

from relocation_planner import handler as lambda_module
from urbanmove_common.dynamo import to_dynamo
from urbanmove_common.testing import FakePublisher, create_table

TABLE = "datamarts-test"
NOW = datetime(2026, 12, 3, 10, 30, tzinfo=UTC)
HOUR = "2026-12-03T10"


class BrokenPublisher:
    def publish(self, event):
        raise RuntimeError("EventBridge caído")


@pytest.fixture
def publisher(monkeypatch):
    monkeypatch.setenv("DATAMARTS_TABLE", TABLE)
    lambda_module.table.cache_clear()
    fake = FakePublisher()
    monkeypatch.setattr(lambda_module, "_publisher", fake)
    with mock_aws():
        create_table(TABLE, "mart", "bucket")
        yield fake
    lambda_module.table.cache_clear()


def row(zone, vtype="BIKE", available=5, demand=0, zone_available=10, capacity=20):
    return {
        "mart": "demand",
        "bucket": f"{HOUR}#{zone}#{vtype}",
        "hour": HOUR,
        "zone_id": zone,
        "vehicle_type": vtype,
        "available": available,
        "zone_available": zone_available,
        "capacity": capacity,
        "demand_last_hour": demand,
        "window_start": (NOW - timedelta(hours=1)).isoformat(),
        "window_end": NOW.isoformat(),
    }


def seed(*rows, built=NOW):
    table = lambda_module.table()
    table.put_item(
        Item={
            "mart": "meta",
            "bucket": "datamart-builder",
            "last_build_at": built.isoformat(),
            "demand_hour": HOUR,
        }
    )
    for r in rows:
        table.put_item(Item=to_dynamo(r))


def deficit_scenario():
    seed(
        row("triana", available=0, demand=13, zone_available=0, capacity=20),
        # vegueta: 15 disponibles, 50 % de 15 = 7 -> puede ceder 8 (tiene 10 bicis)
        row("vegueta", available=10, zone_available=15, capacity=15),
        # las-canteras: 16 de 30 -> cede 1
        row("las-canteras", available=8, zone_available=16, capacity=30),
    )


def test_deficit_publishes_hotspot_from_zone_with_most_surplus(publisher):
    deficit_scenario()
    result = lambda_module.run(NOW)
    assert result["published"] == ["triana"]
    event = publisher.last("DemandHotspotDetected")
    assert event["source"] == "urbanmove.relocation-planner"
    data = event["data"]
    assert data["target_zone_id"] == "triana"
    assert data["source_zone_id"] == "vegueta"
    assert data["vehicle_type"] == "BIKE"
    assert data["available"] == 0 and data["demand_last_hour"] == 13
    # min(excedente 8, 3 - 0 + 2 = 5)
    assert data["suggested_quantity"] == 5
    assert set(data) == {
        "target_zone_id",
        "source_zone_id",
        "vehicle_type",
        "available",
        "demand_last_hour",
        "suggested_quantity",
        "window_start",
        "window_end",
    }


def test_no_deficit_publishes_nothing(publisher):
    seed(
        row("triana", available=2, demand=10),  # demanda no supera 10
        row("vegueta", available=3, demand=40),  # 3 disponibles no es déficit
        row("mesa-y-lopez", available=10, zone_available=20, capacity=25),
    )
    assert lambda_module.run(NOW)["published"] == []
    assert publisher.events == []


def test_deficit_without_surplus_zone_publishes_nothing(publisher):
    seed(
        row("triana", available=0, demand=20),
        row("vegueta", available=5, zone_available=7, capacity=15),
    )
    assert lambda_module.run(NOW)["published"] == []


def test_surplus_must_be_same_vehicle_type(publisher):
    seed(
        row("triana", available=0, demand=20, zone_available=0),
        row("vegueta", vtype="SCOOTER", available=15, zone_available=15, capacity=15),
    )
    assert lambda_module.run(NOW)["published"] == []


def test_cooldown_of_15_minutes(publisher):
    deficit_scenario()
    assert lambda_module.run(NOW)["published"] == ["triana"]
    # 10 min después el déficit sigue, pero no se vuelve a publicar.
    seed(*[], built=NOW + timedelta(minutes=10))
    second = lambda_module.run(NOW + timedelta(minutes=10))
    assert second == {"published": [], "cooldown": ["triana"], "failed": []}
    # Pasados 15 min, sí.
    seed(built=NOW + timedelta(minutes=16))
    assert lambda_module.run(NOW + timedelta(minutes=16))["published"] == ["triana"]
    assert len(publisher.events) == 2


def test_one_hotspot_per_target_zone(publisher):
    seed(
        row("triana", "BIKE", available=0, demand=12, zone_available=0),
        row("triana", "SCOOTER", available=1, demand=20, zone_available=0),
        row("vegueta", "BIKE", available=10, zone_available=20, capacity=15),
        row("vegueta", "SCOOTER", available=10, zone_available=20, capacity=15),
    )
    lambda_module.run(NOW)
    assert len(publisher.events) == 1
    # Gana el tipo con más demanda.
    assert publisher.events[0]["data"]["vehicle_type"] == "SCOOTER"


def test_stale_or_missing_marts_do_nothing(publisher):
    assert lambda_module.run(NOW)["published"] == []
    deficit_scenario()
    assert lambda_module.run(NOW + timedelta(minutes=20))["published"] == []
    assert publisher.events == []


def test_publish_failure_releases_claim_and_handler_fails(publisher, monkeypatch):
    deficit_scenario()
    monkeypatch.setattr(lambda_module, "_publisher", BrokenPublisher())
    monkeypatch.setattr(lambda_module, "datetime", _FrozenDatetime)
    with pytest.raises(RuntimeError):
        lambda_module.handler({}, None)
    # Sin marca: en cuanto EventBridge vuelve, la siguiente ejecución publica.
    monkeypatch.setattr(lambda_module, "_publisher", publisher)
    assert lambda_module.run(NOW)["published"] == ["triana"]


def test_thresholds_from_environment(publisher, monkeypatch):
    monkeypatch.setenv("DEFICIT_MIN_DEMAND", "20")
    deficit_scenario()
    assert lambda_module.run(NOW)["published"] == []


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW
