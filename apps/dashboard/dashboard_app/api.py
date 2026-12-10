"""Cliente HTTP del dashboard operativo.

El dashboard solo lee del servicio `analytics` (que a su vez solo lee los data marts) y usa
`identity` para iniciar sesión como administrador. No consulta las tablas de otros servicios.
"""

import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

MARTS = ("fleet", "reservations", "rides", "demand", "maintenance", "operations", "users")


class ApiError(Exception):
    def __init__(self, status: int, detail: str, service: str) -> None:
        super().__init__(f"[{service}] {status}: {detail}")
        self.status = status
        self.detail = detail
        self.service = service


def hour_bucket(moment: datetime) -> str:
    """Formato de hora de los data marts: 2026-12-10T11."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H")


def window_filters(hours: int | None, now: datetime | None = None) -> dict[str, str]:
    """Filtros from/to para las últimas `hours` horas (None = sin filtro: foto más reciente)."""
    if not hours:
        return {}
    now = now or datetime.now(UTC)
    return {"from": hour_bucket(now - timedelta(hours=hours - 1)), "to": hour_bucket(now)}


class DashboardAPI:
    def __init__(
        self,
        identity_url: str | None = None,
        analytics_url: str | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.identity_url = (
            identity_url or os.environ.get("IDENTITY_URL", "http://localhost:8002")
        ).rstrip("/")
        self.analytics_url = (
            analytics_url or os.environ.get("ANALYTICS_URL", "http://localhost:8012")
        ).rstrip("/")
        self._http = httpx.Client(timeout=timeout, transport=transport)
        self.token: str | None = None
        self.user: dict[str, Any] | None = None

    @property
    def logged_in(self) -> bool:
        return self.token is not None

    def _request(self, service: str, method: str, url: str, **kwargs: Any) -> Any:
        headers = {"X-Correlation-ID": f"dashboard-{uuid.uuid4()}"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            response = self._http.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise ApiError(503, "El servicio no responde", service) from exc
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail", response.text)
            except ValueError:
                detail = response.text or response.reason_phrase
            raise ApiError(response.status_code, str(detail), service)
        return response.json()

    def login(self, email: str, password: str) -> dict[str, Any]:
        body = self._request(
            "identity",
            "POST",
            f"{self.identity_url}/auth/login",
            json={"email": email, "password": password},
        )
        if body["user"]["role"] != "ADMIN":
            raise ApiError(403, "El dashboard es solo para administradores", "dashboard")
        self.token = body["access_token"]
        self.user = body["user"]
        return self.user

    def logout(self) -> None:
        self.token = None
        self.user = None

    def mart(
        self,
        name: str,
        zone_id: str | None = None,
        vehicle_type: str | None = None,
        hours: int | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        if zone_id:
            params["zone_id"] = zone_id
        if vehicle_type:
            params["vehicle_type"] = vehicle_type
        # La flota es una foto del estado actual: la ventana temporal no aplica.
        if name != "fleet":
            params.update(window_filters(hours))
        return self._request(
            "analytics", "GET", f"{self.analytics_url}/analytics/{name}", params=params
        )

    def system_health(self) -> dict[str, Any]:
        return self._request("analytics", "GET", f"{self.analytics_url}/analytics/system-health")
