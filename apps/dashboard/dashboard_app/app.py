"""Dashboard operativo (Streamlit).

Ejecutar en local:  uv run streamlit run apps/dashboard/dashboard_app/app.py --server.port 8503
Fuente de datos: servicio `analytics` (data marts construidos por la Lambda `datamart-builder`).
Cada sección indica en su pie qué servicios y eventos la alimentan (enunciado 11.4).
"""

from datetime import UTC, datetime
from typing import Any

import pandas as pd
import streamlit as st

from dashboard_app.api import ApiError, DashboardAPI

st.set_page_config(page_title="UrbanMove · dashboard", page_icon="📊", layout="wide")

ZONES = {
    "": "todas",
    "triana": "Triana",
    "vegueta": "Vegueta",
    "mesa-y-lopez": "Mesa y López",
    "las-canteras": "Las Canteras",
}
TYPES = {"": "todos", "BIKE": "bicis", "SCOOTER": "patinetes"}
WINDOWS = {1: "última hora", 6: "últimas 6 h", 24: "últimas 24 h"}
FLEET_STATES = [
    ("available", "disponibles"),
    ("reserved", "reservados"),
    ("in_use", "en uso"),
    ("charging", "en carga"),
    ("repairing", "en reparación"),
    ("low_battery", "batería baja"),
    ("withdrawn", "retirados (mant.)"),
    ("retired", "dados de baja"),
]
SOURCES = {
    "health": "analytics `/analytics/system-health` ← `/health` de cada servicio + profundidad de las DLQ (SQS)",
    "fleet": "mart **fleet** ← `VehicleStatusChanged` (availability) · último estado de cada vehículo",
    "activity": "marts **reservations** y **rides** ← `VehicleReserved`, `ReservationRejected/Cancelled/Expired` (reservations), `RideStarted/Finished` (rides)",
    "demand": "mart **demand** ← reservas + rechazos + viajes de la última hora frente a disponibles (fleet) · lo usa `relocation-planner`",
    "orders": "marts **maintenance** y **operations** ← eventos de maintenance (`MaintenanceOrderCreated`, `VehicleReturnedToService`…) y relocation (`RelocationOrder*`)",
    "users": "mart **users** ← `UserRegistered` (identity), reservas y viajes por usuario",
}


def get_api() -> DashboardAPI:
    if "api" not in st.session_state:
        st.session_state.api = DashboardAPI()
    return st.session_state.api


def load(fn, *args, **kwargs) -> dict[str, Any] | None:
    try:
        return fn(*args, **kwargs)
    except ApiError as exc:
        st.error(f"✗ [{exc.service}] {exc.status} · {exc.detail}")
        return None


def source(key: str, updated_at: str | None = None) -> None:
    extra = f" · actualizado {updated_at[11:19]} UTC" if updated_at else ""
    st.caption(f"fuente: {SOURCES[key]}{extra}")


def df(rows: list[dict[str, Any]]) -> pd.DataFrame:
    return pd.DataFrame(rows) if rows else pd.DataFrame()


# ----------------------------------------------------------------------------- acceso


def page_login() -> None:
    st.title("$ urbanmove --dashboard")
    st.caption("Panel operativo · solo administradores")
    with st.form("login"):
        email = st.text_input("email", value="admin@urbanmove.es")
        password = st.text_input("password", type="password")
        if st.form_submit_button("entrar", type="primary"):
            try:
                get_api().login(email, password)
                st.rerun()
            except ApiError as exc:
                st.error(f"✗ [{exc.service}] {exc.status} · {exc.detail}")


# ----------------------------------------------------------------------------- secciones


def section_health() -> None:
    st.subheader("salud del sistema")
    health = load(get_api().system_health)
    if not health:
        return
    marts = health.get("datamarts") or {}
    c1, c2, c3, c4 = st.columns(4)
    c1.metric(
        "servicios activos",
        f"{health['services_up']}/{health['services_up'] + health['services_down']}",
    )
    c2.metric("mensajes en DLQ", health.get("dlq_messages", 0))
    c3.metric("estado", health["status"].upper())
    built = marts.get("last_build_at") or ""
    age = marts.get("age_minutes")
    c4.metric(
        "último data mart", built[11:19] or "—", help=f"hace {age} min" if age is not None else None
    )
    if marts.get("stale"):
        st.warning(
            "Los data marts no se actualizan desde hace más de lo esperado (¿falla datamart-builder?)."
        )
    services = pd.DataFrame(
        [
            {
                "servicio": s["service"],
                "estado": s["status"],
                "latencia ms": s.get("latency_ms"),
                "eventos procesados": (s.get("consumer") or {}).get("processed"),
                "eventos fallidos": (s.get("consumer") or {}).get("failed"),
            }
            for s in health.get("services", [])
        ]
    )
    for column in ("eventos procesados", "eventos fallidos"):
        if column in services:
            services[column] = services[column].astype("Int64")
    col_services, col_dlq = st.columns([3, 2])
    col_services.dataframe(
        services.astype(object).where(services.notna(), "—"), hide_index=True, width="stretch"
    )
    dlqs = health.get("dlqs") or []
    if dlqs:
        col_dlq.dataframe(pd.DataFrame(dlqs), hide_index=True, width="stretch")
    if health.get("dlq_error"):
        col_dlq.warning(f"DLQ: {health['dlq_error']}")
    source("health", health.get("checked_at"))


def section_fleet(zone: str, vtype: str) -> None:
    st.subheader("flota")
    data = load(get_api().mart, "fleet", zone or None, vtype or None)
    if not data:
        return
    rows = data.get("rows") or []
    totals = {k: sum(r.get(k, 0) for r in rows) for k, _ in FLEET_STATES}
    cols = st.columns(len(FLEET_STATES))
    for col, (key, label) in zip(cols, FLEET_STATES, strict=True):
        col.metric(label, totals[key])
    if rows:
        table = df(rows).groupby("zone_id")[[k for k, _ in FLEET_STATES]].sum()
        table.columns = [label for _, label in FLEET_STATES]
        st.bar_chart(table, horizontal=True, height=220)
    source("fleet", data.get("updated_at"))


def section_activity(zone: str, vtype: str, hours: int) -> None:
    st.subheader("reservas y viajes")
    api = get_api()
    res = load(api.mart, "reservations", zone or None, vtype or None, hours)
    rides = load(api.mart, "rides", zone or None, vtype or None, hours)
    if not res or not rides:
        return
    rt, dt = res.get("totals") or {}, rides.get("totals") or {}
    summary = rides.get("summary") or {}
    c = st.columns(6)
    c[0].metric("reservas", rt.get("reservations", 0))
    c[1].metric("rechazadas", rt.get("rejected", 0))
    c[2].metric("expiradas", rt.get("expired", 0))
    c[3].metric("viajes", dt.get("rides", 0))
    c[4].metric("duración media", f"{summary.get('avg_duration_min', 0)} min")
    c[5].metric("ingresos", f"{dt.get('revenue_eur', 0):.2f} €")

    res_df, ride_df = df(res.get("rows") or []), df(rides.get("rows") or [])
    by_hour, by_zone = st.columns(2)
    with by_hour:
        st.caption("por franja horaria")
        frames = []
        if not res_df.empty:
            frames.append(res_df.groupby("hour")["reservations"].sum().rename("reservas"))
        if not ride_df.empty:
            frames.append(ride_df.groupby("hour")["rides"].sum().rename("viajes"))
        if frames:
            st.line_chart(pd.concat(frames, axis=1).fillna(0), height=220)
    with by_zone:
        st.caption("por zona y tipo")
        if not res_df.empty:
            pivot = res_df.pivot_table(
                index="zone_id",
                columns="vehicle_type",
                values="reservations",
                aggfunc="sum",
                fill_value=0,
            )
            st.bar_chart(pivot, height=220)
    routes = summary.get("top_routes") or []
    if routes:
        st.caption("rutas más frecuentes")
        st.dataframe(pd.DataFrame(routes), hide_index=True, width="stretch")
    source("activity", rides.get("updated_at"))


def _status_style(value: str) -> str:
    return {
        "DEFICIT": "background-color: #5c1f24; color: #ffb4b4",
        "SURPLUS": "background-color: #1f3d5c; color: #b4d8ff",
        "OK": "color: #3ddc84",
    }.get(value, "")


def section_demand(zone: str, vtype: str) -> None:
    st.subheader("demanda: zonas con déficit o exceso")
    data = load(get_api().mart, "demand", zone or None, vtype or None)
    if not data:
        return
    rows = data.get("rows") or []
    c1, c2 = st.columns(2)
    c1.metric("zonas en déficit", len(data.get("deficit") or []))
    c2.metric("zonas con exceso", len(data.get("surplus") or []))
    if rows:
        table = df(rows)[
            [
                "zone_id",
                "vehicle_type",
                "available",
                "demand_last_hour",
                "rejections",
                "surplus",
                "capacity",
                "status",
            ]
        ]
        st.dataframe(
            table.style.map(_status_style, subset=["status"]), hide_index=True, width="stretch"
        )
    source("demand", data.get("updated_at"))


def section_orders(zone: str, vtype: str, hours: int) -> None:
    st.subheader("órdenes de mantenimiento y recolocación")
    api = get_api()
    maint = load(api.mart, "maintenance", zone or None, vtype or None, hours)
    ops = load(api.mart, "operations", zone or None, vtype or None, hours)
    if not maint or not ops:
        return
    ms, os_ = maint.get("summary") or {}, ops.get("summary") or {}
    col_m, col_o = st.columns(2)
    with col_m:
        st.caption("mantenimiento")
        c = st.columns(3)
        c[0].metric("creadas", ms.get("orders_created", 0))
        c[1].metric("reincorporados", ms.get("returned_to_service", 0))
        c[2].metric("fuera de servicio (media)", f"{ms.get('avg_out_of_service_min', 0)} min")
        by_status = ms.get("orders_by_status") or {}
        if by_status:
            st.bar_chart(pd.Series(by_status, name="órdenes"), height=160)
    with col_o:
        st.caption("recolocación")
        c = st.columns(3)
        c[0].metric(
            "creadas",
            os_.get("created", 0),
            help=f"auto {os_.get('auto', 0)} · manual {os_.get('manual', 0)}",
        )
        c[1].metric("completadas", os_.get("completed", 0))
        c[2].metric("retraso medio", f"{os_.get('avg_delay_min', 0)} min")
        by_status = os_.get("orders_by_status") or {}
        if by_status:
            st.bar_chart(pd.Series(by_status, name="órdenes"), height=160)
    source("orders", ops.get("updated_at"))


def section_users(hours: int) -> None:
    st.subheader("usuarios")
    data = load(get_api().mart, "users", None, None, hours)
    if not data:
        return
    summary, totals = data.get("summary") or {}, data.get("totals") or {}
    c = st.columns(3)
    c[0].metric("activos", summary.get("active_users", 0))
    c[1].metric("nuevos", totals.get("new_users", 0))
    c[2].metric("cancelaciones", totals.get("cancellations", 0))
    source("users", data.get("updated_at"))


# ----------------------------------------------------------------------------- main


def main() -> None:
    api = get_api()
    if not api.logged_in:
        page_login()
        return

    with st.sidebar:
        st.markdown(f"**{api.user['name']}**  \n`{api.user['email']}`")
        zone = st.selectbox("zona", list(ZONES), format_func=ZONES.get, key="zone")
        vtype = st.radio("tipo", list(TYPES), format_func=TYPES.get, horizontal=True, key="vtype")
        hours = st.radio("ventana", list(WINDOWS), format_func=WINDOWS.get, index=2, key="hours")
        auto = st.toggle("autorrefresco (30 s)", value=False)
        st.button("actualizar", width="stretch")
        if st.button("cerrar sesión", width="stretch"):
            api.logout()
            st.rerun()
        st.caption(datetime.now(UTC).strftime("%H:%M:%S UTC"))

    st.title("$ urbanmove --dashboard")

    @st.fragment(run_every="30s" if auto else None)
    def body() -> None:
        section_health()
        st.divider()
        section_fleet(zone, vtype)
        st.divider()
        section_activity(zone, vtype, hours)
        st.divider()
        section_demand(zone, vtype)
        st.divider()
        section_orders(zone, vtype, hours)
        st.divider()
        section_users(hours)

    body()


main()
