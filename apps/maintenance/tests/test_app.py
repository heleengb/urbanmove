"""Tests de la interfaz con streamlit.testing (simula clics sin navegador).

- test_login_page_renders: siempre; no necesita backend.
- test_maintenance_flow / test_relocation_flow: extremo a extremo contra los servicios reales
  (flujos 11.2 y 11.3 del enunciado). Requieren `docker compose up`, `scripts/seed_fleet.py` y
  la variable URBANMOVE_E2E=1. Entran con el administrador local (ADMIN pasa todos los permisos
  de MAINTENANCE).
"""

import os
import time
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "maintenance_app" / "app.py")
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@urbanmove.es")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin12345")
E2E = pytest.mark.skipif(
    os.environ.get("URBANMOVE_E2E") != "1", reason="requiere el entorno levantado"
)


def button(at: AppTest, label: str):
    return next(b for b in at.button if b.label == label)


def messages(at: AppTest, kind: str) -> list[str]:
    return [m.value for m in getattr(at, kind)]


def ok(at: AppTest, fragment: str) -> None:
    assert not at.exception, at.exception
    assert any(fragment in m for m in messages(at, "success")), messages(at, "error")


def logged_in_app() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60).run()
    at.text_input[0].input(ADMIN_EMAIL)
    at.text_input[1].input(ADMIN_PASSWORD)
    button(at, "entrar").click().run()
    ok(at, "Sesión iniciada")
    return at


def wait_status(api, vehicle_id: str, expected: str, timeout: int = 30) -> dict:
    status = None
    for _ in range(timeout):
        status = api.vehicle_status(vehicle_id)
        if status["status"] == expected:
            break
        time.sleep(1)
    return status


def test_login_page_renders():
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert at.title[0].value == "$ urbanmove --maintenance"
    assert [b.label for b in at.button] == ["entrar"]


def test_login_error_is_shown_immediately(monkeypatch):
    # Un acceso fallido (aquí, identity caído) debe mostrar el error en el mismo clic.
    monkeypatch.setenv("IDENTITY_URL", "http://127.0.0.1:9")
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.text_input[0].input("ana@urbanmove.es")
    at.text_input[1].input("secreto123")
    button(at, "entrar").click().run()
    assert not at.exception, at.exception
    assert any("[identity] 503" in m for m in messages(at, "error")), messages(at, "error")
    assert at.title[0].value == "$ urbanmove --maintenance"


@E2E
def test_maintenance_flow():
    """11.2: orden → retirar → recarga → reincorporar → disponible e historial."""
    at = logged_in_app()
    api = at.session_state["api"]
    vehicle_id = next(
        v["vehicle_id"]
        for v in api.vehicles("AVAILABLE")
        if not api.maintenance_orders(status="OPEN", vehicle_id=v["vehicle_id"])
    )

    # 1-2. Incidencia de avería registrada desde la app y orden de mantenimiento.
    at.radio(key="page").set_value("Incidencias").run()
    at.text_input(key="incident_vehicle").input(vehicle_id)
    at.selectbox(key="incident_kind").set_value("BREAKDOWN")
    button(at, "registrar").click().run()
    ok(at, "registrada")
    at.radio(key="page").set_value("Órdenes de mantenimiento").run()
    at.text_input(key="new_order_vehicle").input(vehicle_id)
    button(at, "crear").click().run()
    ok(at, "creada")

    # 3. Retirar el vehículo (T9).
    at.text_input(key="mo_vehicle").input(vehicle_id).run()
    button(at, "asignar").click().run()
    ok(at, "asignada")
    button(at, "retirar vehículo").click().run()
    ok(at, "WITHDRAWN")
    assert api.vehicle_status(vehicle_id)["status"] == "WITHDRAWN"

    # 4. Recarga (T11 → CHARGING, T12 → READY_FOR_SERVICE).
    at.radio(key="task_type").set_value("CHARGE")
    button(at, "iniciar tarea").click().run()
    ok(at, "recarga iniciada")
    assert api.vehicle_status(vehicle_id)["status"] == "CHARGING"
    button(at, "completar tarea").click().run()
    ok(at, "READY_FOR_SERVICE")

    # 5. Reincorporar en Vegueta (T13).
    at.selectbox(key="return_zone").set_value("vegueta")
    button(at, "reincorporar a servicio").click().run()
    ok(at, "Vehículo disponible")
    status = api.vehicle_status(vehicle_id)
    assert (status["status"], status["zone_id"]) == ("AVAILABLE", "vegueta")

    # 6. El historial del vehículo refleja el ciclo; la incidencia queda resuelta.
    events: list[str] = []
    for _ in range(30):
        events = [e["event_type"] for e in api.vehicle_history(vehicle_id)]
        if "VehicleReturnedToService" in events:
            break
        time.sleep(1)
    assert {"VehicleWithdrawnForMaintenance", "VehicleReturnedToService"} <= set(events), events
    at.radio(key="page").set_value("Flota").run()
    at.text_input(key="fleet_vehicle").input(vehicle_id).run()
    assert not at.exception


@E2E
def test_relocation_flow():
    """11.3 (pasos 5–6): orden de recolocación consultada y completada desde la app."""
    at = logged_in_app()
    api = at.session_state["api"]
    active = [
        o for o in api.relocation_orders() if o["status"] in ("CREATED", "ASSIGNED", "IN_PROGRESS")
    ]
    for order in active:  # entorno limpio para que la orden nueva no choque (409)
        api.cancel_relocation(order["order_id"])

    at.radio(key="page").set_value("Recolocación").run()
    at.selectbox(key="new_ro_source").set_value("triana")
    at.selectbox(key="new_ro_target").set_value("vegueta")
    at.radio(key="new_ro_type").set_value("BIKE")
    at.number_input(key="new_ro_quantity").set_value(2)
    button(at, "crear").click().run()
    ok(at, "creada")

    button(at, "asignarme").click().run()
    ok(at, "asignada")
    button(at, "iniciar (retirar de origen)").click().run()
    ok(at, "En curso")
    order = next(o for o in api.relocation_orders(status="IN_PROGRESS"))
    assert order["vehicle_ids"]
    button(at, "completar (entregar en destino)").click().run()
    ok(at, "Completada")
    for vehicle_id in order["vehicle_ids"]:
        status = wait_status(api, vehicle_id, "AVAILABLE")
        assert status["zone_id"] == "vegueta", status
