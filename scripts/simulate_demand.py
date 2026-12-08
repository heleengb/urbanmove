"""Simulador de demanda para la demo de recolocación automática (enunciado 11.3).

Provoca un **déficit** en una zona y un **exceso** en otra usando la API real (usuarios de prueba):

1. Muchos usuarios reservan e inician viaje con los vehículos del tipo indicado en la zona
   destino (`--target`): la zona se queda sin disponibles.
2. Otros usuarios intentan reservar esos mismos vehículos (ya en uso) → 409 y
   `ReservationRejected`: demanda insatisfecha.
3. Los viajes terminan en la zona origen (`--source`), que acumula vehículos (exceso).
4. En la zona origen hay poca demanda: una reserva que se cancela.

Con las Lambdas desplegadas, en ≤ 5 min (o invocándolas a mano, ver README): `datalake-ingest`
lleva los eventos a `trusted/` → `datamart-builder` calcula el mart `demand` (déficit en destino,
exceso en origen) → `relocation-planner` publica `DemandHotspotDetected` → `relocation` crea la
orden `AUTO` (`GET :8011/relocation-orders`).

Uso (con `docker compose up` y la flota de `scripts/seed_fleet.py`):

    uv run python scripts/simulate_demand.py
    uv run python scripts/simulate_demand.py --target triana --source vegueta --type BIKE --rejections 8

Solo usa la biblioteca estándar.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request


def request(method: str, url: str, body: dict | None = None, token: str | None = None):
    """Devuelve (status, json). No lanza excepción en respuestas 4xx/5xx."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Correlation-ID", f"simulate-demand-{int(time.time())}")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        try:
            return exc.code, json.loads(payload or b"null")
        except json.JSONDecodeError:
            return exc.code, payload.decode(errors="replace")


class Api:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.run_id = int(time.time())
        self.users = 0

    def login(self, email: str, password: str) -> str:
        code, body = request(
            "POST", f"{self.args.identity_url}/auth/login", {"email": email, "password": password}
        )
        if code != 200:
            sys.exit(f"Login fallido para {email} ({code}): {body}")
        return body["access_token"]

    def new_user(self) -> str:
        """Registra un usuario de prueba y devuelve su token."""
        self.users += 1
        email = f"sim-{self.run_id}-{self.users}@urbanmove.es"
        code, body = request(
            "POST",
            f"{self.args.identity_url}/auth/register",
            {"email": email, "name": f"Simulado {self.users}", "password": "simulado123"},
        )
        if code != 201:
            sys.exit(f"No se pudo registrar {email} ({code}): {body}")
        return self.login(email, "simulado123")

    def available(self, token: str, zone: str, vehicle_type: str) -> list[str]:
        code, body = request(
            "GET",
            f"{self.args.availability_url}/availability?zone_id={zone}&type={vehicle_type}",
            token=token,
        )
        if code != 200:
            sys.exit(f"No se pudo consultar la disponibilidad ({code}): {body}")
        return [v["vehicle_id"] for v in body]

    def reserve(self, token: str, vehicle_id: str):
        return request(
            "POST", f"{self.args.reservations_url}/reservations", {"vehicle_id": vehicle_id}, token
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    env = os.environ.get
    parser.add_argument("--identity-url", default=env("IDENTITY_URL", "http://localhost:8002"))
    parser.add_argument(
        "--availability-url", default=env("AVAILABILITY_URL", "http://localhost:8008")
    )
    parser.add_argument(
        "--reservations-url", default=env("RESERVATIONS_URL", "http://localhost:8004")
    )
    parser.add_argument("--rides-url", default=env("RIDES_URL", "http://localhost:8005"))
    parser.add_argument("--email", default=env("ADMIN_EMAIL", "admin@urbanmove.es"))
    parser.add_argument("--password", default=env("ADMIN_PASSWORD", "admin12345"))
    parser.add_argument("--target", default="triana", help="zona que se queda en déficit")
    parser.add_argument("--source", default="vegueta", help="zona que acumula exceso")
    parser.add_argument("--type", default="BIKE", choices=["BIKE", "SCOOTER"])
    parser.add_argument(
        "--rejections", type=int, default=8, help="intentos de reserva rechazados en el destino"
    )
    parser.add_argument(
        "--keep-riding",
        action="store_true",
        help="no terminar los viajes (el destino sigue sin vehículos, el origen no gana)",
    )
    args = parser.parse_args()
    api = Api(args)

    admin = api.login(args.email, args.password)
    vehicles = api.available(admin, args.target, args.type)
    if not vehicles:
        sys.exit(f"No hay {args.type} disponibles en {args.target}: ¿has ejecutado seed_fleet.py?")
    print(f"{len(vehicles)} {args.type} disponibles en {args.target}: {', '.join(vehicles)}")

    # 1. Reserva + inicio de viaje con cada vehículo del destino.
    rides = []
    for vehicle_id in vehicles:
        token = api.new_user()
        code, reservation = api.reserve(token, vehicle_id)
        if code != 201:
            print(f"  reserva de {vehicle_id} rechazada ({code}); se sigue")
            continue
        code, ride = request(
            "POST",
            f"{args.rides_url}/rides",
            {"vehicle_id": vehicle_id, "reservation_id": reservation["reservation_id"]},
            token,
        )
        if code != 201:
            print(f"  no se pudo iniciar viaje con {vehicle_id} ({code}): {ride}")
            continue
        rides.append((token, ride["ride_id"], vehicle_id))
    print(f"Reservas y viajes iniciados en {args.target}: {len(rides)}")

    # 2. Demanda insatisfecha: reservar vehículos que ya están en uso.
    rejected = 0
    for i in range(args.rejections):
        token = api.new_user()
        code, _ = api.reserve(token, vehicles[i % len(vehicles)])
        rejected += code in (404, 409)
    print(f"Reservas rechazadas en {args.target}: {rejected}")

    # 3. Los viajes acaban en la zona origen.
    if not args.keep_riding:
        for token, ride_id, vehicle_id in rides:
            code, body = request(
                "POST",
                f"{args.rides_url}/rides/{ride_id}/finish",
                {"destination_zone_id": args.source, "distance_km": 2.0},
                token,
            )
            if code != 200:
                print(f"  no se pudo terminar el viaje de {vehicle_id} ({code}): {body}")
        print(f"Viajes terminados en {args.source}: {len(rides)}")

    # 4. Poca demanda en el origen: una reserva que se cancela.
    remaining = api.available(admin, args.source, args.type)
    if remaining:
        token = api.new_user()
        code, reservation = api.reserve(token, remaining[0])
        if code == 201:
            request(
                "POST",
                f"{args.reservations_url}/reservations/{reservation['reservation_id']}/cancel",
                token=token,
            )
    print(
        f"Disponibles ahora: {args.target}={len(api.available(admin, args.target, args.type))}, "
        f"{args.source}={len(remaining)} ({args.type})"
    )
    demand = len(rides) + rejected
    print(f"Demanda simulada en {args.target}: {demand} intentos (regla: > 10 y < 3 disponibles)")
    if demand <= 10:
        print("  Aviso: la demanda no supera 10; sube --rejections para provocar el déficit.")


if __name__ == "__main__":
    main()
