"""Cliente HTTP de la app de mantenimiento y operaciones.

Encapsula las llamadas a las APIs de UrbanMove que usa el personal (rol MAINTENANCE o ADMIN):
alertas de telemetría, órdenes de mantenimiento, incidencias, recolocación, inventario,
disponibilidad e historial de vehículos. Cada acción usa un `X-Correlation-ID` nuevo, que se
guarda en `last_correlation_id` para mostrarlo en pantalla y seguir el flujo en logs e historial.
"""

import os
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

STAFF_ROLES = ("MAINTENANCE", "ADMIN")
# Estados de las órdenes que todavía requieren trabajo.
ACTIVE_MAINTENANCE = ("OPEN", "ASSIGNED", "IN_PROGRESS")
ACTIVE_RELOCATION = ("CREATED", "ASSIGNED", "IN_PROGRESS")


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).rstrip("/")


@dataclass
class ServiceUrls:
    identity: str = field(default_factory=lambda: _env("IDENTITY_URL", "http://localhost:8002"))
    zones: str = field(default_factory=lambda: _env("ZONES_URL", "http://localhost:8001"))
    inventory: str = field(default_factory=lambda: _env("INVENTORY_URL", "http://localhost:8007"))
    availability: str = field(
        default_factory=lambda: _env("AVAILABILITY_URL", "http://localhost:8008")
    )
    telemetry: str = field(default_factory=lambda: _env("TELEMETRY_URL", "http://localhost:8009"))
    maintenance: str = field(
        default_factory=lambda: _env("MAINTENANCE_URL", "http://localhost:8010")
    )
    relocation: str = field(default_factory=lambda: _env("RELOCATION_URL", "http://localhost:8011"))
    history: str = field(default_factory=lambda: _env("HISTORY_URL", "http://localhost:8006"))


class ApiError(Exception):
    """Error devuelto por un servicio (o servicio inaccesible, status 503)."""

    def __init__(self, status: int, detail: str, service: str) -> None:
        super().__init__(f"[{service}] {status}: {detail}")
        self.status = status
        self.detail = detail
        self.service = service


def _format_detail(body: Any) -> str:
    """Convierte el `detail` de FastAPI (texto, dict o lista de errores 422) en un mensaje legible."""
    detail = body.get("detail", body) if isinstance(body, dict) else body
    if isinstance(detail, list):
        parts = []
        for error in detail:
            location = ".".join(str(p) for p in error.get("loc", [])[1:])
            parts.append(f"{location}: {error.get('msg')}" if location else str(error.get("msg")))
        return "; ".join(parts)
    if isinstance(detail, dict):
        return " | ".join(f"{k}={v}" for k, v in detail.items() if v is not None)
    return str(detail)


def _clean(body: dict[str, Any]) -> dict[str, Any]:
    """Quita los campos vacíos para que el servicio aplique sus valores por defecto."""
    return {k: v for k, v in body.items() if v not in (None, "", [])}


class MaintenanceAPI:
    def __init__(
        self,
        urls: ServiceUrls | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.urls = urls or ServiceUrls()
        self._http = httpx.Client(timeout=timeout, transport=transport)
        self.token: str | None = None
        self.user: dict[str, Any] | None = None
        self.last_correlation_id: str | None = None

    # ------------------------------------------------------------------ infraestructura

    @property
    def logged_in(self) -> bool:
        return self.token is not None

    @property
    def is_admin(self) -> bool:
        return bool(self.user) and self.user.get("role") == "ADMIN"

    def _request(
        self, service: str, method: str, path: str, *, auth: bool = True, **kwargs: Any
    ) -> Any:
        self.last_correlation_id = str(uuid.uuid4())
        headers = {"X-Correlation-ID": self.last_correlation_id}
        if auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        url = getattr(self.urls, service) + path
        try:
            response = self._http.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise ApiError(503, "El servicio no responde", service) from exc
        if response.status_code >= 400:
            try:
                detail = _format_detail(response.json())
            except ValueError:
                detail = response.text or response.reason_phrase
            raise ApiError(response.status_code, detail, service)
        return response.json() if response.content else None

    # ------------------------------------------------------------------ identidad

    def login(self, email: str, password: str) -> dict[str, Any]:
        """Inicia sesión; solo admite personal (MAINTENANCE o ADMIN)."""
        body = self._request(
            "identity",
            "POST",
            "/auth/login",
            auth=False,
            json={"email": email, "password": password},
        )
        user = body["user"]
        if user.get("role") not in STAFF_ROLES:
            raise ApiError(403, "Esta app es solo para personal de mantenimiento", "app")
        self.token = body["access_token"]
        self.user = user
        return user

    def logout(self) -> None:
        self.token = None
        self.user = None

    def create_staff(self, email: str, name: str, password: str, role: str) -> dict[str, Any]:
        """Alta de un técnico o administrador (solo ADMIN)."""
        body = {"email": email, "name": name, "password": password, "role": role}
        return self._request("identity", "POST", "/auth/staff", json=body)

    # ------------------------------------------------------------------ zonas y flota

    def zones(self) -> list[dict[str, Any]]:
        return self._request("zones", "GET", "/zones", auth=False)

    def summary(self) -> dict[str, Any]:
        return self._request("availability", "GET", "/availability/summary")

    def vehicles(self, status: str | None = None) -> list[dict[str, Any]]:
        params = {"status": status} if status else None
        return self._request("availability", "GET", "/vehicles", params=params)

    def vehicle_status(self, vehicle_id: str) -> dict[str, Any]:
        return self._request("availability", "GET", f"/vehicles/{vehicle_id}/status")

    def inventory(self, vehicle_type: str | None = None) -> list[dict[str, Any]]:
        params = {"type": vehicle_type} if vehicle_type else None
        return self._request("inventory", "GET", "/inventory/vehicles", params=params)

    def asset(self, vehicle_id: str) -> dict[str, Any]:
        return self._request("inventory", "GET", f"/inventory/vehicles/{vehicle_id}")

    def register_vehicle(
        self,
        vehicle_type: str,
        model: str,
        purchase_date: str,
        price_eur: float,
        initial_zone_id: str,
        vehicle_id: str | None = None,
    ) -> dict[str, Any]:
        body = {
            "type": vehicle_type,
            "model": model,
            "purchase_date": purchase_date,
            "price_eur": price_eur,
            "initial_zone_id": initial_zone_id,
            "vehicle_id": vehicle_id,
        }
        return self._request("inventory", "POST", "/inventory/vehicles", json=_clean(body))

    def retire_vehicle(self, vehicle_id: str, reason: str | None = None) -> dict[str, Any]:
        body = _clean({"reason": reason})
        return self._request(
            "inventory", "POST", f"/inventory/vehicles/{vehicle_id}/retire", json=body or None
        )

    def vehicle_history(self, vehicle_id: str, limit: int = 100) -> list[dict[str, Any]]:
        return self._request(
            "history", "GET", f"/history/vehicles/{vehicle_id}", params={"limit": limit}
        )

    # ------------------------------------------------------------------ telemetría e incidencias

    def alerts(self) -> list[dict[str, Any]]:
        return self._request("telemetry", "GET", "/telemetry/alerts")

    def telemetry(self, vehicle_id: str) -> dict[str, Any]:
        return self._request("telemetry", "GET", f"/telemetry/{vehicle_id}")

    def incidents(
        self, vehicle_id: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        params = _clean({"vehicle_id": vehicle_id, "status": status})
        return self._request("telemetry", "GET", "/incidents", params=params or None)

    def report_incident(self, vehicle_id: str, kind: str, description: str = "") -> dict[str, Any]:
        body = {"vehicle_id": vehicle_id, "kind": kind, "description": description}
        return self._request("telemetry", "POST", "/incidents", json=body)

    # ------------------------------------------------------------------ mantenimiento

    def maintenance_orders(
        self, status: str | None = None, vehicle_id: str | None = None
    ) -> list[dict[str, Any]]:
        params = _clean({"status": status, "vehicle_id": vehicle_id})
        return self._request("maintenance", "GET", "/maintenance-orders", params=params or None)

    def maintenance_order(self, order_id: str) -> dict[str, Any]:
        return self._request("maintenance", "GET", f"/maintenance-orders/{order_id}")

    def create_maintenance_order(
        self, vehicle_id: str, reasons: list[str] | None = None, notes: str | None = None
    ) -> dict[str, Any]:
        body = _clean({"vehicle_id": vehicle_id, "reasons": reasons, "notes": notes})
        return self._request("maintenance", "POST", "/maintenance-orders", json=body)

    def _maintenance_action(
        self, order_id: str, action: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return self._request(
            "maintenance", "POST", f"/maintenance-orders/{order_id}/{action}", json=body
        )

    def assign_maintenance(self, order_id: str, assigned_to: str | None = None) -> dict[str, Any]:
        return self._maintenance_action(order_id, "assign", _clean({"assigned_to": assigned_to}))

    def withdraw(self, order_id: str) -> dict[str, Any]:
        return self._maintenance_action(order_id, "withdraw")

    def start_task(self, order_id: str, task_type: str) -> dict[str, Any]:
        return self._maintenance_action(order_id, "tasks", {"type": task_type})

    def complete_task(self, order_id: str, task_id: str) -> dict[str, Any]:
        return self._maintenance_action(order_id, f"tasks/{task_id}/complete")

    def return_to_service(self, order_id: str, zone_id: str) -> dict[str, Any]:
        return self._maintenance_action(order_id, "return-to-service", {"zone_id": zone_id})

    def cancel_maintenance(self, order_id: str) -> dict[str, Any]:
        return self._maintenance_action(order_id, "cancel")

    # ------------------------------------------------------------------ recolocación

    def relocation_orders(self, status: str | None = None) -> list[dict[str, Any]]:
        params = {"status": status} if status else None
        return self._request("relocation", "GET", "/relocation-orders", params=params)

    def relocation_order(self, order_id: str) -> dict[str, Any]:
        return self._request("relocation", "GET", f"/relocation-orders/{order_id}")

    def create_relocation_order(
        self,
        source_zone_id: str,
        target_zone_id: str,
        vehicle_type: str,
        quantity: int,
        notes: str | None = None,
    ) -> dict[str, Any]:
        body = {
            "source_zone_id": source_zone_id,
            "target_zone_id": target_zone_id,
            "vehicle_type": vehicle_type,
            "quantity": quantity,
            "notes": notes,
        }
        return self._request("relocation", "POST", "/relocation-orders", json=_clean(body))

    def _relocation_action(
        self, order_id: str, action: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return self._request(
            "relocation", "POST", f"/relocation-orders/{order_id}/{action}", json=body
        )

    def assign_relocation(self, order_id: str, assigned_to: str | None = None) -> dict[str, Any]:
        return self._relocation_action(order_id, "assign", _clean({"assigned_to": assigned_to}))

    def start_relocation(self, order_id: str) -> dict[str, Any]:
        return self._relocation_action(order_id, "start")

    def complete_relocation(self, order_id: str) -> dict[str, Any]:
        return self._relocation_action(order_id, "complete")

    def cancel_relocation(self, order_id: str) -> dict[str, Any]:
        return self._relocation_action(order_id, "cancel")
