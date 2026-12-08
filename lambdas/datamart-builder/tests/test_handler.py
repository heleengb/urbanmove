"""Lambda datamart-builder contra S3 y DynamoDB simulados (moto)."""

import json
from datetime import UTC, datetime, timedelta

import boto3
import pytest
from moto import mock_aws

from datamart_builder import handler as lambda_module
from urbanmove_common.events import build_event
from urbanmove_common.testing import create_table

BUCKET = "datalake-test"
TABLE = "datamarts-test"
NOW = datetime(2026, 12, 3, 10, 30, tzinfo=UTC)


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("DATALAKE_BUCKET", BUCKET)
    monkeypatch.setenv("DATAMARTS_TABLE", TABLE)
    monkeypatch.setattr(lambda_module, "load_capacities", lambda: {"triana": 20, "vegueta": 15})
    lambda_module.s3_client.cache_clear()
    lambda_module.table.cache_clear()
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        create_table(TABLE, "mart", "bucket")
        yield s3
    lambda_module.s3_client.cache_clear()
    lambda_module.table.cache_clear()


def put_trusted(s3, event_type, data, moment):
    event = build_event(event_type, "test", data, correlation_id="c")
    event["timestamp"] = moment.isoformat()
    key = (
        f"trusted/event_type={event_type}/year={moment:%Y}/month={moment:%m}/day={moment:%d}/"
        f"{event['event_id']}.json"
    )
    s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(event).encode())
    return event


def status_changed(s3, vehicle, status, zone, moment, vtype="BIKE"):
    data = {
        "vehicle_id": vehicle,
        "type": vtype,
        "from_status": None,
        "to_status": status,
        "reason": "x",
        "zone_id": zone,
        "related_id": None,
    }
    return put_trusted(s3, "VehicleStatusChanged", data, moment)


def item(mart, bucket):
    return lambda_module.table().get_item(Key={"mart": mart, "bucket": bucket}).get("Item")


def test_builds_marts_into_dynamo_and_curated(aws):
    s3 = aws
    status_changed(s3, "bike-1", "AVAILABLE", "triana", NOW - timedelta(hours=2))
    status_changed(s3, "bike-2", "AVAILABLE", "vegueta", NOW - timedelta(hours=2))
    put_trusted(
        s3,
        "VehicleReserved",
        {
            "reservation_id": "r1",
            "user_id": "u1",
            "vehicle_id": "bike-1",
            "vehicle_type": "BIKE",
            "zone_id": "triana",
            "expires_at": "t",
        },
        NOW - timedelta(minutes=5),
    )

    result = lambda_module.build(NOW)

    assert result["events_read"] == 3
    assert result["vehicles_updated"] == 2
    assert item("reservations", "2026-12-03T10#triana#BIKE")["reservations"] == 1
    assert item("fleet", "triana#BIKE")["available"] == 1
    demand = item("demand", "2026-12-03T10#triana#BIKE")
    assert demand["demand_last_hour"] == 1 and demand["capacity"] == 20
    meta = item("meta", "datamart-builder")
    assert meta["last_build_at"] == NOW.isoformat() and meta["demand_hour"] == "2026-12-03T10"

    body = s3.get_object(
        Bucket=BUCKET, Key="curated/domain=demand/date=2026-12-03/hour=10/part.json"
    )["Body"].read()
    lines = [json.loads(line) for line in body.decode().splitlines()]
    assert {(r["zone_id"], r["vehicle_type"]) for r in lines} >= {
        ("triana", "BIKE"),
        ("vegueta", "BIKE"),
    }
    assert all(r["bucket"] != "summary" for r in lines)


def test_reads_only_the_window_partitions(aws):
    s3 = aws
    put_trusted(s3, "UserRegistered", {"user_id": "old"}, NOW - timedelta(days=3))
    put_trusted(s3, "UserRegistered", {"user_id": "new"}, NOW - timedelta(hours=1))
    assert lambda_module.build(NOW)["events_read"] == 1
    prefixes = lambda_module.day_prefixes("X", NOW - timedelta(hours=24), NOW)
    assert prefixes == [
        "trusted/event_type=X/year=2026/month=12/day=02/",
        "trusted/event_type=X/year=2026/month=12/day=03/",
    ]


def test_fleet_state_survives_outside_the_window_and_only_newer_wins(aws):
    s3 = aws
    status_changed(s3, "bike-1", "IN_USE", "triana", NOW - timedelta(minutes=10))
    lambda_module.build(NOW)
    # Dos días después el evento ya no está en la ventana, pero el vehículo sigue contando.
    later = NOW + timedelta(days=2)
    lambda_module.build(later)
    assert item("fleet", "triana#BIKE")["in_use"] == 1
    # Un estado más antiguo (reprocesado) no pisa al más reciente.
    assert (
        lambda_module.update_fleet_state(
            {
                "bike-1": {
                    "type": "BIKE",
                    "status": "AVAILABLE",
                    "zone_id": "triana",
                    "updated_at": (NOW - timedelta(hours=1)).isoformat(),
                    "event_id": "e",
                }
            }
        )
        == 0
    )
    assert item("vehicle_state", "bike-1")["status"] == "IN_USE"


def test_is_idempotent(aws):
    s3 = aws
    put_trusted(
        s3,
        "VehicleReserved",
        {
            "reservation_id": "r1",
            "user_id": "u1",
            "vehicle_id": "bike-1",
            "vehicle_type": "BIKE",
            "zone_id": "triana",
            "expires_at": "t",
        },
        NOW - timedelta(minutes=5),
    )
    first = lambda_module.build(NOW)
    second = lambda_module.build(NOW)
    assert first["rows_written"] == second["rows_written"]
    assert item("reservations", "2026-12-03T10#triana#BIKE")["reservations"] == 1


def test_fail_mode_raises(aws, monkeypatch):
    monkeypatch.setenv("FAIL_MODE", "true")
    with pytest.raises(lambda_module.InducedFailure):
        lambda_module.handler({}, None)
    assert item("meta", "datamart-builder") is None


def test_handler_runs_build(aws):
    result = lambda_module.handler({"source": "aws.events"}, None)
    assert result["events_read"] == 0
