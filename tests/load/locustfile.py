"""Prueba de carga de UrbanMove con Locust (fase 11).

Cada usuario virtual se registra al empezar y repite el flujo típico: consultar zonas y
disponibilidad (lo más frecuente), reservar e iniciar/finalizar un viaje, y ver su historial.
Los 409 esperables (vehículo ya cogido por otro usuario) se cuentan como éxito: son la garantía
de no doble reserva funcionando bajo carga, no un error.

Contra AWS (todo por el ALB):
    URL=$(terraform -chdir=infra/terraform output -raw alb_url)
    uv run --with locust locust -f tests/load/locustfile.py --host "$URL" \
        --headless -u 60 -r 5 -t 8m --csv docs/evidencias/carga/aws

En local (cada servicio en su puerto): exportar LOCAL=1.
"""

import os
import random
import uuid

from locust import HttpUser, between, task

ZONES = ["triana", "vegueta", "mesa-y-lopez", "las-canteras"]
LOCAL_PORTS = {
    "auth": 8002,
    "zones": 8001,
    "availability": 8008,
    "reservations": 8004,
    "rides": 8005,
    "history": 8006,
    "profiles": 8003,
}


def path(prefix: str, rest: str = "") -> str:
    """En AWS todo va por el ALB; en local cada servicio tiene su puerto."""
    if os.environ.get("LOCAL") == "1":
        return f"http://localhost:{LOCAL_PORTS[prefix]}/{prefix}{rest}"
    return f"/{prefix}{rest}"


class Rider(HttpUser):
    wait_time = between(0.5, 2)

    def on_start(self) -> None:
        email = f"load-{uuid.uuid4().hex[:10]}@urbanmove.es"
        self.client.post(
            path("auth", "/register"),
            name="/auth/register",
            json={"email": email, "name": "Carga", "password": "secreto123"},
        )
        body = self.client.post(
            path("auth", "/login"),
            name="/auth/login",
            json={"email": email, "password": "secreto123"},
        ).json()
        self.user_id = body["user"]["user_id"]
        self.headers = {"Authorization": f"Bearer {body['access_token']}"}

    @task(3)
    def list_zones(self) -> None:
        self.client.get(path("zones"), name="/zones")

    @task(6)
    def browse_availability(self) -> None:
        self.client.get(
            path("availability"),
            name="/availability?zone_id",
            params={"zone_id": random.choice(ZONES)},
            headers=self.headers,
        )

    @task(2)
    def reserve_and_ride(self) -> None:
        zone = random.choice(ZONES)
        vehicles = self.client.get(
            path("availability"),
            name="/availability?zone_id",
            params={"zone_id": zone},
            headers=self.headers,
        ).json()
        if not vehicles:
            return
        vehicle = random.choice(vehicles)["vehicle_id"]
        with self.client.post(
            path("reservations"),
            name="/reservations",
            headers=self.headers,
            json={"vehicle_id": vehicle},
            catch_response=True,
        ) as r:
            if r.status_code == 409:
                r.success()  # otro usuario lo reservó antes: comportamiento correcto
                return
        if r.status_code != 201:
            return
        reservation = r.json()["reservation_id"]
        with self.client.post(
            path("rides"),
            name="/rides",
            headers=self.headers,
            json={"vehicle_id": vehicle, "reservation_id": reservation},
            catch_response=True,
        ) as ride:
            if ride.status_code == 409:
                ride.success()
                return
        if ride.status_code != 201:
            return
        self.client.post(
            path("rides", f"/{ride.json()['ride_id']}/finish"),
            name="/rides/{id}/finish",
            headers=self.headers,
            json={"destination_zone_id": random.choice(ZONES)},
        )

    @task(1)
    def my_history(self) -> None:
        self.client.get(
            path("history", f"/users/{self.user_id}"),
            name="/history/users/{id}",
            headers=self.headers,
        )
