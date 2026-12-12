import json

import httpx
import pytest

from maintenance_app.api import ApiError, MaintenanceAPI, ServiceUrls, _clean, _format_detail

URLS = ServiceUrls(
    identity="http://identity",
    zones="http://zones",
    inventory="http://inventory",
    availability="http://availability",
    telemetry="http://telemetry",
    maintenance="http://maintenance",
    relocation="http://relocation",
    history="http://history",
)


def make_api(handler) -> MaintenanceAPI:
    return MaintenanceAPI(urls=URLS, transport=httpx.MockTransport(handler))


def login_response(role: str = "MAINTENANCE") -> httpx.Response:
    user = {"user_id": "t1", "email": "tec@urbanmove.es", "name": "Técnica", "role": role}
    return httpx.Response(200, json={"access_token": "tok", "user": user, "expires_in": 3600})


def logged_api(handler, role: str = "MAINTENANCE") -> MaintenanceAPI:
    def wrapped(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            return login_response(role)
        return handler(request)

    api = make_api(wrapped)
    api.login("tec@urbanmove.es", "x")
    return api


def test_login_accepts_staff_only():
    api = logged_api(lambda r: httpx.Response(200, json=[]))
    assert api.logged_in and not api.is_admin
    assert logged_api(lambda r: httpx.Response(200), role="ADMIN").is_admin

    user_api = make_api(lambda r: login_response("USER"))
    with pytest.raises(ApiError) as exc:
        user_api.login("ana@urbanmove.es", "x")
    assert exc.value.status == 403
    assert not user_api.logged_in


def test_requests_carry_token_and_new_correlation_id():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=[])

    api = logged_api(handler)
    first = api.last_correlation_id
    api.vehicles("LOW_BATTERY")
    request = seen[0]
    assert request.url.host == "availability"
    assert request.url.path == "/vehicles"
    assert request.url.params["status"] == "LOW_BATTERY"
    assert request.headers["authorization"] == "Bearer tok"
    assert request.headers["x-correlation-id"] == api.last_correlation_id != first


def test_maintenance_flow_calls():
    calls = []

    def handler(request):
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.host, request.url.path, body))
        return httpx.Response(200, json={"order_id": "o1"})

    api = logged_api(handler)
    api.create_maintenance_order("bike-001", ["BATTERY_LOW"], "")
    api.assign_maintenance("o1")
    api.withdraw("o1")
    api.start_task("o1", "CHARGE")
    api.complete_task("o1", "t9")
    api.return_to_service("o1", "vegueta")
    assert calls == [
        (
            "POST",
            "maintenance",
            "/maintenance-orders",
            {"vehicle_id": "bike-001", "reasons": ["BATTERY_LOW"]},
        ),
        ("POST", "maintenance", "/maintenance-orders/o1/assign", {}),
        ("POST", "maintenance", "/maintenance-orders/o1/withdraw", None),
        ("POST", "maintenance", "/maintenance-orders/o1/tasks", {"type": "CHARGE"}),
        ("POST", "maintenance", "/maintenance-orders/o1/tasks/t9/complete", None),
        ("POST", "maintenance", "/maintenance-orders/o1/return-to-service", {"zone_id": "vegueta"}),
    ]


def test_relocation_flow_calls():
    calls = []

    def handler(request):
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.path, body))
        return httpx.Response(200, json={"order_id": "r1"})

    api = logged_api(handler)
    api.create_relocation_order("triana", "vegueta", "BIKE", 3)
    api.assign_relocation("r1", "t2")
    api.start_relocation("r1")
    api.complete_relocation("r1")
    assert calls == [
        (
            "POST",
            "/relocation-orders",
            {
                "source_zone_id": "triana",
                "target_zone_id": "vegueta",
                "vehicle_type": "BIKE",
                "quantity": 3,
            },
        ),
        ("POST", "/relocation-orders/r1/assign", {"assigned_to": "t2"}),
        ("POST", "/relocation-orders/r1/start", None),
        ("POST", "/relocation-orders/r1/complete", None),
    ]


def test_register_vehicle_omits_empty_id():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(201, json={"vehicle_id": "bike-ab12"})

    api = logged_api(handler)
    api.register_vehicle("BIKE", "UrbanBike 3", "2026-12-01", 650.0, "triana")
    assert "vehicle_id" not in bodies[0]
    assert bodies[0]["initial_zone_id"] == "triana"


def test_incident_filters_and_report():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(201 if request.method == "POST" else 200, json=[])

    api = logged_api(handler)
    api.incidents(status="OPEN")
    api.report_incident("scooter-003", "BREAKDOWN", "freno roto")
    assert dict(seen[0].url.params) == {"status": "OPEN"}
    assert json.loads(seen[1].content) == {
        "vehicle_id": "scooter-003",
        "kind": "BREAKDOWN",
        "description": "freno roto",
    }


def test_conflict_detail_is_readable():
    def handler(request):
        return httpx.Response(
            409,
            json={
                "detail": {
                    "message": "VEHICLE_TRANSITION_REJECTED",
                    "vehicle_status": "IN_USE",
                    "requested": "WITHDRAWN",
                }
            },
        )

    api = logged_api(handler)
    with pytest.raises(ApiError) as exc:
        api.withdraw("o1")
    assert exc.value.status == 409
    assert exc.value.service == "maintenance"
    assert "vehicle_status=IN_USE" in exc.value.detail


def test_unreachable_service_becomes_503():
    def handler(request):
        raise httpx.ConnectError("caído")

    api = logged_api(handler)
    with pytest.raises(ApiError) as exc:
        api.vehicle_history("bike-001")
    assert exc.value.status == 503
    assert exc.value.service == "history"


def test_helpers():
    assert _clean({"a": None, "b": "", "c": [], "d": 0, "e": "x"}) == {"d": 0, "e": "x"}
    assert _format_detail({"detail": [{"loc": ["body", "zone_id"], "msg": "required"}]}) == (
        "zone_id: required"
    )
