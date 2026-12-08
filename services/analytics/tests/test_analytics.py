import os
from datetime import UTC, datetime, timedelta

import boto3
import httpx
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from analytics.main import app, get_http, get_repository, get_sqs, service_urls
from analytics.repository import DatamartsRepository
from urbanmove_common.auth import Role
from urbanmove_common.dynamo import to_dynamo
from urbanmove_common.testing import auth_header, create_table

ADMIN = auth_header("admin-1", Role.ADMIN)
NOW = datetime.now(UTC)
HOUR = NOW.strftime("%Y-%m-%dT%H")
PREV = (NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H")


def health_transport(request: httpx.Request) -> httpx.Response:
    if request.url.host == "down":
        raise httpx.ConnectError("refused")
    if request.url.host == "broken":
        return httpx.Response(500)
    return httpx.Response(200, json={"status": "ok", "consumer": {"alive": True}})


@pytest.fixture
def ctx():
    with mock_aws():
        table = create_table("datamarts", "mart", "bucket")
        repo = DatamartsRepository(table)
        sqs = boto3.client("sqs", region_name="us-east-1")
        app.dependency_overrides[get_repository] = lambda: repo
        app.dependency_overrides[get_sqs] = lambda: sqs
        app.dependency_overrides[get_http] = lambda: httpx.Client(
            transport=httpx.MockTransport(health_transport)
        )
        yield TestClient(app), table, sqs
        app.dependency_overrides.clear()


def put(table, mart, bucket, **fields):
    table.put_item(Item=to_dynamo({"mart": mart, "bucket": bucket, "expires_at": 1, **fields}))


def built(table, minutes_ago=2):
    put(
        table,
        "meta",
        "datamart-builder",
        last_build_at=(NOW - timedelta(minutes=minutes_ago)).isoformat(),
        demand_hour=HOUR,
        events_read=10,
        duration_ms=50,
    )


def test_requires_admin(ctx):
    client, *_ = ctx
    assert client.get("/analytics/fleet").status_code == 401
    for role in (Role.USER, Role.MAINTENANCE):
        assert client.get("/analytics/fleet", headers=auth_header("x", role)).status_code == 403


def test_fleet_rows_totals_and_filters(ctx):
    client, table, _ = ctx
    built(table)
    put(
        table,
        "fleet",
        "triana#BIKE",
        zone_id="triana",
        vehicle_type="BIKE",
        available=3,
        in_use=1,
        total=4,
    )
    put(
        table, "fleet", "vegueta#BIKE", zone_id="vegueta", vehicle_type="BIKE", available=5, total=5
    )
    put(table, "fleet", "summary", available=8, total=9)

    body = client.get("/analytics/fleet", headers=ADMIN).json()
    assert [r["zone_id"] for r in body["rows"]] == ["triana", "vegueta"]
    assert body["totals"]["available"] == 8 and body["totals"]["total"] == 9
    assert body["summary"] == {"available": 8, "total": 9}
    assert "mart" not in body["rows"][0] and "expires_at" not in body["rows"][0]
    assert body["updated_at"] is not None

    only = client.get("/analytics/fleet?zone_id=triana", headers=ADMIN).json()
    assert only["totals"]["available"] == 3
    assert client.get("/analytics/fleet?vehicle_type=CAR", headers=ADMIN).status_code == 422


def test_demand_latest_snapshot_and_deficit_first(ctx):
    client, table, _ = ctx
    built(table)
    common = {"vehicle_type": "BIKE", "window_start": "a", "window_end": "b"}
    put(
        table,
        "demand",
        f"{HOUR}#triana#BIKE",
        hour=HOUR,
        zone_id="triana",
        available=0,
        demand_last_hour=13,
        status="DEFICIT",
        **common,
    )
    put(
        table,
        "demand",
        f"{HOUR}#vegueta#BIKE",
        hour=HOUR,
        zone_id="vegueta",
        available=10,
        demand_last_hour=0,
        status="SURPLUS",
        **common,
    )
    put(
        table,
        "demand",
        f"{HOUR}#mesa#BIKE",
        hour=HOUR,
        zone_id="mesa",
        available=5,
        demand_last_hour=2,
        status="OK",
        **common,
    )
    put(
        table,
        "demand",
        f"{PREV}#triana#BIKE",
        hour=PREV,
        zone_id="triana",
        available=5,
        demand_last_hour=1,
        status="OK",
        **common,
    )

    body = client.get("/analytics/demand", headers=ADMIN).json()
    assert [r["zone_id"] for r in body["rows"]] == ["triana", "vegueta", "mesa"]
    assert [r["zone_id"] for r in body["deficit"]] == ["triana"]
    assert [r["zone_id"] for r in body["surplus"]] == ["vegueta"]
    assert body["window"] == "1h"

    history = client.get(
        "/analytics/demand",
        params={"zone_id": "triana", "from": (NOW - timedelta(hours=1)).isoformat()},
        headers=ADMIN,
    ).json()
    assert [r["hour"] for r in history["rows"]] == [PREV, HOUR]


def test_demand_without_builds_is_empty(ctx):
    client, *_ = ctx
    body = client.get("/analytics/demand", headers=ADMIN).json()
    assert body["rows"] == [] and body["updated_at"] is None and body["summary"] is None


@pytest.mark.parametrize("mart", ["reservations", "rides", "maintenance", "operations", "users"])
def test_hourly_marts_filter_by_date_zone_and_type(ctx, mart):
    client, table, _ = ctx
    built(table)
    put(
        table,
        mart,
        f"{PREV}#triana#BIKE",
        hour=PREV,
        zone_id="triana",
        vehicle_type="BIKE",
        reservations=1,
        rides=1,
    )
    put(
        table,
        mart,
        f"{HOUR}#triana#BIKE",
        hour=HOUR,
        zone_id="triana",
        vehicle_type="BIKE",
        reservations=2,
        rides=2,
    )
    put(
        table,
        mart,
        f"{HOUR}#vegueta#SCOOTER",
        hour=HOUR,
        zone_id="vegueta",
        vehicle_type="SCOOTER",
        reservations=4,
        rides=4,
    )
    put(table, mart, "summary", note="ventana")

    body = client.get(f"/analytics/{mart}", headers=ADMIN).json()
    assert body["mart"] == mart and len(body["rows"]) == 3
    assert body["summary"] == {"note": "ventana"}

    recent = client.get(
        f"/analytics/{mart}", params={"from": f"{HOUR}:00:00"}, headers=ADMIN
    ).json()
    assert {r["bucket"] for r in recent["rows"]} == {
        f"{HOUR}#triana#BIKE",
        f"{HOUR}#vegueta#SCOOTER",
    }

    upto = client.get(f"/analytics/{mart}", params={"to": f"{PREV}:59:59"}, headers=ADMIN).json()
    assert [r["hour"] for r in upto["rows"]] == [PREV]

    scooters = client.get(
        f"/analytics/{mart}?vehicle_type=SCOOTER&zone_id=vegueta", headers=ADMIN
    ).json()
    assert len(scooters["rows"]) == 1


def test_reservations_totals(ctx):
    client, table, _ = ctx
    put(
        table,
        "reservations",
        f"{HOUR}#triana#BIKE",
        hour=HOUR,
        zone_id="triana",
        reservations=3,
        expired=1,
    )
    put(
        table,
        "reservations",
        f"{HOUR}#vegueta#BIKE",
        hour=HOUR,
        zone_id="vegueta",
        reservations=2,
        expired=0,
    )
    totals = client.get("/analytics/reservations", headers=ADMIN).json()["totals"]
    assert totals["reservations"] == 5 and totals["expired"] == 1


def test_service_urls_from_environment(monkeypatch):
    monkeypatch.setenv("ANALYTICS_ZONES_URL", "http://zones:8000/")
    monkeypatch.setenv("ANALYTICS_APP_USERS_URL", "http://app-users:8501")
    monkeypatch.setenv("ZONES_URL", "http://otra")
    urls = service_urls()
    assert urls["zones"] == "http://zones:8000"
    assert urls["app-users"] == "http://app-users:8501"


def test_system_health_ok(ctx, monkeypatch):
    client, table, sqs = ctx
    built(table)
    monkeypatch.setenv("ANALYTICS_ZONES_URL", "http://zones:8000")
    monkeypatch.setenv("ANALYTICS_RIDES_URL", "http://rides:8000")
    sqs.create_queue(QueueName="rides-events-dlq")
    sqs.create_queue(QueueName="rides-events")

    body = client.get("/analytics/system-health", headers=ADMIN).json()
    assert body["status"] == "ok"
    assert body["services_up"] >= 2 and body["services_down"] == 0
    zones = next(s for s in body["services"] if s["service"] == "zones")
    assert zones["consumer"] == {"alive": True}
    assert body["dlqs"] == [{"queue": "rides-events-dlq", "messages": 0}]
    assert body["datamarts"]["stale"] is False


def test_system_health_degraded(ctx, monkeypatch):
    client, table, sqs = ctx
    built(table, minutes_ago=30)
    for name in [k for k in list(os.environ) if k.startswith("ANALYTICS_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("ANALYTICS_ZONES_URL", "http://zones:8000")
    monkeypatch.setenv("ANALYTICS_RIDES_URL", "http://down:8000")
    monkeypatch.setenv("ANALYTICS_HISTORY_URL", "http://broken:8000")
    url = sqs.create_queue(QueueName="datalake-ingest-dlq")["QueueUrl"]
    sqs.send_message(QueueUrl=url, MessageBody="{}")
    sqs.send_message(QueueUrl=url, MessageBody="{}")

    body = client.get("/analytics/system-health", headers=ADMIN).json()
    assert body["status"] == "degraded"
    assert body["services_down"] == 2
    down = {s["service"]: s["error"] for s in body["services"] if s["status"] == "down"}
    assert down == {"rides": "ConnectError", "history": "HTTP 500"}
    assert body["dlq_messages"] == 2
    assert body["datamarts"]["stale"] is True


def test_health_endpoint(ctx):
    client, *_ = ctx
    assert client.get("/health").json()["service"] == "analytics"
