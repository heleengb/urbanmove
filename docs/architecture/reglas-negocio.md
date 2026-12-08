# Reglas de negocio y parámetros

Todos los valores son configurables por variable de entorno en el servicio o Lambda indicado.

| Regla | Valor | Variable | Dónde se aplica |
|---|---|---|---|
| Expiración de reserva sin confirmar o sin iniciar viaje | 10 min | `RESERVATION_TTL_SECONDS=600` | reservations, reservation-expiry |
| Reservas activas por usuario | 1 | — | reservations |
| Viajes en curso por usuario | 1 | — | rides |
| Umbral de batería baja | < 20 % | `BATTERY_LOW_THRESHOLD=20` | maintenance-detector |
| Revisión por uso | cada 50 viajes | `USES_BEFORE_REVISION=50` | maintenance-detector |
| Consumo de batería simulado | bici 0,5 %/min · patinete 1 %/min | `BATTERY_DRAIN_*` | telemetry |
| Coste bicicleta | 0,50 € + 0,10 €/min | `PRICE_BIKE_*` | rides |
| Coste patinete | 0,50 € + 0,20 €/min | `PRICE_SCOOTER_*` | rides |
| Duración facturable | minutos redondeados hacia arriba (mínimo 1) | — | rides |
| Déficit de zona | < 3 disponibles del tipo **y** > 10 intentos (reservas + rechazos + viajes iniciados **sin** reserva, para no contar dos veces el mismo intento) en la última hora | `DEFICIT_MIN_AVAILABLE=3`, `DEFICIT_MIN_DEMAND=10` | relocation-planner |
| Exceso de zona (origen de recolocación) | disponibles de la zona (todos los tipos) por encima del 50 % de su capacidad; excedente = `disponibles zona - ⌊0,5 × capacidad⌋`, limitado a los disponibles del tipo | `SURPLUS_RATIO=0.5` | relocation-planner |
| Vehículos a mover | `min(excedente origen, 3 - disponibles destino + 2)` | — | relocation-planner |
| Frecuencia de data marts y recolocación | cada 5 min | `rate(5 minutes)` | datamart-builder, relocation-planner |
| Antirrebote del planificador | 1 `DemandHotspotDetected` por zona destino cada 15 min | `COOLDOWN_MINUTES=15` | relocation-planner |
| Ventana de los data marts | últimas 24 h (la flota usa el último estado conocido de cada vehículo) | `WINDOW_HOURS=24` | datamart-builder |

## Tipos de vehículo

| Tipo | Valor |
|---|---|
| Bicicleta eléctrica | `BIKE` |
| Patinete eléctrico | `SCOOTER` |

## Roles

| Rol | Puede |
|---|---|
| `USER` | Gestionar su perfil, consultar disponibles, reservar, viajar, ver su historial, reportar incidencias |
| `MAINTENANCE` | Consultar alertas, gestionar órdenes de mantenimiento y recolocación, registrar compras |
| `ADMIN` | Todo lo anterior + gestionar zonas, retirar definitivamente vehículos, ver analítica |
