"""Tests del dashboard: cliente HTTP (sin red) y la interfaz con streamlit.testing.

test_dashboard_e2e necesita el entorno levantado con datos (docker compose up, seed_fleet.py,
simulate_demand.py, datamart-builder ejecutado) y la variable URBANMOVE_E2E=1.
"""

import os
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from dashboard_app.api import ApiError, DashboardAPI, window_filters

APP = str(Path(__file__).resolve().parents[1] / "dashboard_app" / "app.py")


def make_api(handler) -> DashboardAPI:
    return DashboardAPI(
        "http://identity", "http://analytics", transport=httpx.MockTransport(handler)
    )


def login_ok(request: httpx.Request, role: str = "ADMIN") -> httpx.Response:
    user = {"user_id": "a1", "email": "admin@urbanmove.es", "name": "Admin", "role": role}
    return httpx.Response(200, json={"access_token": "tok", "user": user})


def test_window_filters():
    now = datetime(2026, 12, 10, 11, 30, tzinfo=UTC)
    assert window_filters(None, now) == {}
    assert window_filters(1, now) == {"from": "2026-12-10T11", "to": "2026-12-10T11"}
    assert window_filters(24, now) == {"from": "2026-12-09T12", "to": "2026-12-10T11"}


def test_login_requires_admin():
    api = make_api(lambda r: login_ok(r, role="USER"))
    with pytest.raises(ApiError) as exc:
        api.login("u@urbanmove.es", "x")
    assert exc.value.status == 403
    assert not api.logged_in


def test_mart_sends_filters_and_token():
    seen = []

    def handler(request):
        if request.url.path == "/auth/login":
            return login_ok(request)
        seen.append(request)
        return httpx.Response(200, json={"mart": "rides", "rows": []})

    api = make_api(handler)
    api.login("admin@urbanmove.es", "x")
    api.mart("rides", zone_id="triana", vehicle_type="BIKE", hours=6)
    api.mart("fleet", zone_id="triana", hours=6)
    rides, fleet = seen
    assert rides.url.path == "/analytics/rides"
    assert rides.url.params["zone_id"] == "triana"
    assert rides.url.params["vehicle_type"] == "BIKE"
    assert "from" in rides.url.params and "to" in rides.url.params
    assert rides.headers["authorization"] == "Bearer tok"
    # La flota es una foto actual: no se filtra por ventana.
    assert "from" not in fleet.url.params


def test_analytics_down_is_503():
    def handler(request):
        if request.url.path == "/auth/login":
            return login_ok(request)
        raise httpx.ConnectError("caído")

    api = make_api(handler)
    api.login("admin@urbanmove.es", "x")
    with pytest.raises(ApiError) as exc:
        api.system_health()
    assert exc.value.status == 503
    assert exc.value.service == "analytics"


def test_login_page_renders():
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert at.title[0].value == "$ urbanmove --dashboard"


@pytest.mark.skipif(os.environ.get("URBANMOVE_E2E") != "1", reason="requiere el entorno levantado")
def test_dashboard_e2e():
    at = AppTest.from_file(APP, default_timeout=60).run()
    at.text_input[1].input(os.environ.get("ADMIN_PASSWORD", "admin12345"))
    next(b for b in at.button if b.label == "entrar").click().run()
    assert not at.exception, at.exception
    assert not at.error, [e.value for e in at.error]
    subheaders = [s.value for s in at.subheader]
    for section in (
        "salud del sistema",
        "flota",
        "reservas y viajes",
        "demanda: zonas con déficit o exceso",
        "órdenes de mantenimiento y recolocación",
        "usuarios",
    ):
        assert section in subheaders
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["servicios activos"].startswith(("12/", "13/"))
    assert int(metrics["disponibles"]) > 0
    # Filtro por zona.
    at.selectbox(key="zone").set_value("triana").run()
    assert not at.exception
