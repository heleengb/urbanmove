"""App web del personal de mantenimiento y operaciones (Streamlit).

Ejecutar en local:  uv run streamlit run apps/maintenance/maintenance_app/app.py
Las URLs de los servicios se configuran con variables de entorno (ver `api.ServiceUrls`).
Acceso con rol MAINTENANCE (o ADMIN). Cubre los flujos 11.2 (mantenimiento) y 11.3
(recolocación) del enunciado.
"""

from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

import pandas as pd
import streamlit as st

from maintenance_app.api import (
    ACTIVE_MAINTENANCE,
    ACTIVE_RELOCATION,
    ApiError,
    MaintenanceAPI,
)

st.set_page_config(page_title="UrbanMove · mantenimiento", page_icon="🔧", layout="wide")

PAGES = ["Alertas", "Órdenes de mantenimiento", "Incidencias", "Recolocación", "Flota"]
ADMIN_PAGES = ["Personal"]
TYPE_LABEL = {"BIKE": "bici", "SCOOTER": "patinete"}
TASK_LABEL = {"CHARGE": "recarga", "REPAIR": "reparación", "INSPECTION": "revisión"}
VEHICLE_STATUSES = [
    "AVAILABLE",
    "RESERVED",
    "IN_USE",
    "LOW_BATTERY",
    "WITHDRAWN",
    "CHARGING",
    "REPAIRING",
    "READY_FOR_SERVICE",
    "RETIRED",
]
MAINTENANCE_STATUSES = ["OPEN", "ASSIGNED", "IN_PROGRESS", "COMPLETED", "CANCELLED"]
RELOCATION_STATUSES = ["CREATED", "ASSIGNED", "IN_PROGRESS", "COMPLETED", "CANCELLED"]
INCIDENT_KINDS = ["BREAKDOWN", "VANDALISM", "LOCKED", "MISSING", "OTHER"]


# ----------------------------------------------------------------------------- utilidades


def get_api() -> MaintenanceAPI:
    if "api" not in st.session_state:
        st.session_state.api = MaintenanceAPI()
    return st.session_state.api


def flash(kind: str, message: str) -> None:
    """Mensaje que sobrevive a un st.rerun() y se muestra en la siguiente ejecución."""
    st.session_state.setdefault("flash", []).append((kind, message))


def show_flash() -> None:
    for kind, message in st.session_state.pop("flash", []):
        getattr(st, kind)(message)


def trace_caption() -> None:
    cid = get_api().last_correlation_id
    if cid:
        st.caption(f"correlation_id: `{cid}`")


def act(fn: Callable, *args: Any, ok: str | Callable[[Any], str] | None = None, **kwargs: Any):
    """Ejecuta una acción del usuario y guarda el resultado como mensaje flash."""
    api = get_api()
    try:
        result = fn(*args, **kwargs)
    except ApiError as exc:
        flash(
            "error", f"✗ [{exc.service}] {exc.status} · {exc.detail}  \n`{api.last_correlation_id}`"
        )
        return None
    if ok:
        message = ok(result) if callable(ok) else ok
        flash("success", f"✓ {message}  \n`{api.last_correlation_id}`")
    return result


def load(fn: Callable, *args: Any, quiet_404: bool = False, **kwargs: Any):
    """Carga datos para pintar la página; muestra el error en línea."""
    try:
        return fn(*args, **kwargs)
    except ApiError as exc:
        if not (quiet_404 and exc.status == 404):
            st.error(f"✗ [{exc.service}] {exc.status} · {exc.detail}")
        return None


def go_to(page: str, **state: Any) -> None:
    st.session_state.goto = page
    st.session_state.update(state)
    st.rerun()


def zones() -> list[dict[str, Any]]:
    if "zones" not in st.session_state:
        st.session_state.zones = load(get_api().zones) or []
    return st.session_state.zones


def zone_ids() -> list[str]:
    return [z["zone_id"] for z in zones()]


def zone_name(zone_id: str | None) -> str:
    names = {z["zone_id"]: z["name"] for z in zones()}
    return names.get(zone_id, zone_id or "—")


def short(identifier: str | None) -> str:
    return identifier[:8] if identifier else "—"


def table(rows: list[dict[str, Any]], columns: list[str]) -> None:
    df = pd.DataFrame(rows)
    df = df[[c for c in columns if c in df]]
    for col in df.columns:
        if df[col].map(lambda v: isinstance(v, list)).any():
            df[col] = df[col].map(lambda v: ", ".join(map(str, v)) if isinstance(v, list) else v)
    st.dataframe(df, hide_index=True, width="stretch")


def kv_table(data: dict[str, Any], keys: list[str]) -> None:
    def fmt(value: Any) -> str:
        if value is None or value == []:
            return "—"
        return ", ".join(map(str, value)) if isinstance(value, list) else str(value)

    rows = [{"campo": k, "valor": fmt(data.get(k))} for k in keys]
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")


def order_label(order: dict[str, Any]) -> str:
    return f"{short(order['order_id'])} · {order['vehicle_id']} · {order['status']}"


def relocation_label(order: dict[str, Any]) -> str:
    return (
        f"{short(order['order_id'])} · {zone_name(order['source_zone_id'])} → "
        f"{zone_name(order['target_zone_id'])} · {order['quantity']} "
        f"{TYPE_LABEL.get(order['vehicle_type'], order['vehicle_type'])} · {order['status']}"
    )


# ----------------------------------------------------------------------------- acceso


def page_login() -> None:
    st.title("$ urbanmove --maintenance")
    st.caption("Personal de mantenimiento y operaciones · acceso con rol MAINTENANCE o ADMIN")
    show_flash()
    api = get_api()
    with st.form("login"):
        email = st.text_input("email")
        password = st.text_input("password", type="password")
        if st.form_submit_button("entrar", type="primary"):
            act(api.login, email, password, ok=lambda u: f"Sesión iniciada como {u['name']}")
            # Siempre se repinta: si el acceso falla, el error (flash) aparece encima del formulario.
            st.rerun()


# ----------------------------------------------------------------------------- alertas


def page_alerts() -> None:
    st.header("$ alerts")
    api = get_api()
    alerts = load(api.alerts)
    trace_caption()
    orders = load(api.maintenance_orders) or []
    open_by_vehicle = {o["vehicle_id"]: o for o in orders if o["status"] in ACTIVE_MAINTENANCE}

    st.subheader("alertas de telemetría")
    st.caption(
        "Batería baja, uso desde la última revisión por encima del umbral o incidencias abiertas "
        "(`GET /telemetry/alerts`). La Lambda `maintenance-detector` abre órdenes automáticamente."
    )
    if alerts:
        rows = [
            {
                **a,
                "zone": zone_name(a.get("zone_id")),
                "orden": order_label(open_by_vehicle[a["vehicle_id"]])
                if a["vehicle_id"] in open_by_vehicle
                else "—",
            }
            for a in alerts
        ]
        table(
            rows,
            [
                "vehicle_id",
                "reasons",
                "battery_pct",
                "uses_since_revision",
                "zone",
                "open_incidents",
                "orden",
            ],
        )
        c1, c2, c3 = st.columns(3)
        c1.metric("con alerta", len(alerts))
        c2.metric("batería baja", sum("BATTERY_LOW" in a["reasons"] for a in alerts))
        c3.metric("sin orden abierta", sum(a["vehicle_id"] not in open_by_vehicle for a in alerts))

        pending = [a for a in alerts if a["vehicle_id"] not in open_by_vehicle]
        if pending:
            with st.form("order_from_alert"):
                st.write("**abrir orden para un vehículo con alerta**")
                alert = st.selectbox(
                    "vehículo",
                    pending,
                    format_func=lambda a: f"{a['vehicle_id']} · {', '.join(a['reasons'])}",
                )
                if st.form_submit_button("crear orden", type="primary"):
                    result = act(
                        api.create_maintenance_order,
                        alert["vehicle_id"],
                        alert["reasons"],
                        ok=lambda o: f"Orden {short(o['order_id'])} creada",
                    )
                    if result:
                        go_to("Órdenes de mantenimiento", selected_order=result["order_id"])
                    st.rerun()
    elif alerts is not None:
        st.success("Sin alertas.")

    st.subheader("vehículos por estado")
    status = st.selectbox("estado", VEHICLE_STATUSES, index=VEHICLE_STATUSES.index("LOW_BATTERY"))
    vehicles = load(api.vehicles, status)
    if vehicles:
        table(
            [{**v, "zone": zone_name(v.get("zone_id"))} for v in vehicles],
            ["vehicle_id", "vehicle_type", "zone", "status", "reason", "related_id", "updated_at"],
        )
    elif vehicles is not None:
        st.info(f"Ningún vehículo en {status}.")


# ----------------------------------------------------------------------------- mantenimiento


def maintenance_actions(order: dict[str, Any]) -> None:
    """Botones según el estado de la orden (docs/api/endpoints.md, reglas de maintenance)."""
    api = get_api()
    oid = order["order_id"]
    status = order["status"]
    if status in ("OPEN", "ASSIGNED"):
        with st.form("assign"):
            assignee = st.text_input(
                "asignar a (vacío = a mí)", value="", placeholder=api.user["user_id"]
            )
            c1, c2, c3 = st.columns(3)
            if c1.form_submit_button("asignar", width="stretch"):
                act(api.assign_maintenance, oid, assignee.strip() or None, ok="Orden asignada")
                st.rerun()
            if c2.form_submit_button("retirar vehículo", type="primary", width="stretch"):
                act(api.withdraw, oid, ok=f"{order['vehicle_id']} retirado (WITHDRAWN)")
                st.rerun()
            if c3.form_submit_button("cancelar orden", width="stretch"):
                act(api.cancel_maintenance, oid, ok="Orden cancelada")
                st.rerun()
        return
    if status != "IN_PROGRESS":
        st.info(f"Orden cerrada ({status}).")
        return

    active = order.get("active_task_id")
    if active:
        task = next((t for t in order["tasks"] if t["task_id"] == active), {})
        st.write(
            f"tarea en curso: **{TASK_LABEL.get(task.get('type'), task.get('type'))}** "
            f"desde {task.get('started_at', '—')}"
        )
        if st.button("completar tarea", type="primary"):
            act(api.complete_task, oid, active, ok="Tarea completada (READY_FOR_SERVICE)")
            st.rerun()
        return

    c_task, c_return = st.columns(2)
    with c_task, st.form("task"):
        task_type = st.radio(
            "nueva tarea",
            list(TASK_LABEL),
            horizontal=True,
            format_func=TASK_LABEL.get,
            key="task_type",
        )
        if st.form_submit_button("iniciar tarea", width="stretch"):
            act(api.start_task, oid, task_type, ok=f"Tarea de {TASK_LABEL[task_type]} iniciada")
            st.rerun()
    with c_return, st.form("return"):
        ids = zone_ids()
        default = order.get("zone_id")
        zone = st.selectbox(
            "zona de reincorporación",
            ids,
            index=ids.index(default) if default in ids else 0,
            format_func=zone_name,
            key="return_zone",
        )
        done = any(t.get("completed_at") for t in order["tasks"])
        if st.form_submit_button(
            "reincorporar a servicio", type="primary", width="stretch", disabled=not done
        ):
            act(
                api.return_to_service,
                oid,
                zone,
                ok=lambda o: (
                    f"Vehículo disponible en {zone_name(zone)} "
                    f"({o.get('out_of_service_min')} min fuera de servicio)"
                ),
            )
            st.rerun()
        if not done:
            st.caption("Completa al menos una tarea antes de reincorporar.")


def page_maintenance() -> None:
    st.header("$ maintenance-orders")
    api = get_api()
    col_filter, col_vehicle = st.columns([2, 1])
    statuses = col_filter.multiselect(
        "estado", MAINTENANCE_STATUSES, default=list(ACTIVE_MAINTENANCE), key="mo_status"
    )
    vehicle = col_vehicle.text_input("vehículo", key="mo_vehicle").strip() or None
    orders = load(api.maintenance_orders, vehicle_id=vehicle) or []
    trace_caption()
    orders = [o for o in orders if o["status"] in statuses]
    orders.sort(key=lambda o: o["created_at"], reverse=True)

    if orders:
        table(
            [
                {**o, "order": short(o["order_id"]), "zone": zone_name(o.get("zone_id"))}
                for o in orders
            ],
            [
                "order",
                "vehicle_id",
                "status",
                "reasons",
                "origin",
                "assigned_to",
                "zone",
                "created_at",
            ],
        )
        ids = [o["order_id"] for o in orders]
        selected = st.session_state.get("selected_order")
        by_id = {o["order_id"]: o for o in orders}
        oid = st.selectbox(
            "orden",
            ids,
            index=ids.index(selected) if selected in ids else 0,
            format_func=lambda i: order_label(by_id[i]),
        )
        st.session_state.selected_order = oid
        order = load(api.maintenance_order, oid) or by_id[oid]
        col_info, col_tasks = st.columns([1, 1])
        with col_info:
            kv_table(
                order,
                [
                    "order_id",
                    "vehicle_id",
                    "status",
                    "reasons",
                    "origin",
                    "created_by",
                    "assigned_to",
                    "notes",
                    "zone_id",
                    "created_at",
                    "withdrawn_at",
                    "returned_at",
                    "return_zone_id",
                    "out_of_service_min",
                ],
            )
        with col_tasks:
            st.write("**tareas**")
            if order.get("tasks"):
                table(
                    [{**t, "type": TASK_LABEL.get(t["type"], t["type"])} for t in order["tasks"]],
                    ["type", "started_at", "completed_at", "duration_min"],
                )
            else:
                st.caption("Sin tareas.")
            status = load(api.vehicle_status, order["vehicle_id"], quiet_404=True)
            if status:
                st.write(f"vehículo: **{status['status']}** en {zone_name(status.get('zone_id'))}")
        maintenance_actions(order)
    else:
        st.info("No hay órdenes con esos filtros.")

    with st.expander("crear orden manual"), st.form("new_order"):
        vehicle_id = st.text_input(
            "id del vehículo", placeholder="bike-001", key="new_order_vehicle"
        )
        reasons = st.multiselect(
            "motivos", ["MANUAL", "BATTERY_LOW", "USAGE", "INCIDENT"], default=["MANUAL"]
        )
        notes = st.text_input("notas")
        if st.form_submit_button("crear", type="primary") and vehicle_id:
            result = act(
                api.create_maintenance_order,
                vehicle_id.strip(),
                reasons,
                notes,
                ok=lambda o: f"Orden {short(o['order_id'])} creada",
            )
            if result:
                st.session_state.selected_order = result["order_id"]
            st.rerun()


# ----------------------------------------------------------------------------- incidencias


def page_incidents() -> None:
    st.header("$ incidents")
    api = get_api()
    col_status, col_vehicle = st.columns([1, 1])
    status = col_status.radio("estado", ["OPEN", "RESOLVED", "todas"], horizontal=True)
    vehicle = col_vehicle.text_input("vehículo", key="inc_vehicle").strip() or None
    rows = load(api.incidents, vehicle, None if status == "todas" else status)
    trace_caption()
    if rows:
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        table(
            rows,
            [
                "created_at",
                "vehicle_id",
                "kind",
                "status",
                "description",
                "reporter_role",
                "resolved_at",
                "incident_id",
            ],
        )
        st.caption(
            "Las incidencias abiertas se resuelven solas al reincorporar el vehículo "
            "(`VehicleReturnedToService`)."
        )
    elif rows is not None:
        st.info("Sin incidencias.")

    with st.form("incident"):
        st.write("**registrar incidencia**")
        c1, c2 = st.columns([1, 1])
        vehicle_id = c1.text_input(
            "id del vehículo", placeholder="scooter-003", key="incident_vehicle"
        )
        kind = c2.selectbox("tipo", INCIDENT_KINDS, key="incident_kind")
        description = st.text_area("descripción", max_chars=500)
        if st.form_submit_button("registrar", type="primary") and vehicle_id:
            act(
                api.report_incident,
                vehicle_id.strip(),
                kind,
                description,
                ok=lambda i: (
                    f"Incidencia {short(i['incident_id'])} registrada "
                    "(IncidentReported → maintenance-detector)"
                ),
            )
            st.rerun()


# ----------------------------------------------------------------------------- recolocación


def relocation_actions(order: dict[str, Any]) -> None:
    api = get_api()
    oid = order["order_id"]
    status = order["status"]
    if status not in ACTIVE_RELOCATION:
        st.info(f"Orden cerrada ({status}).")
        return
    c1, c2, c3 = st.columns(3)
    if status in ("CREATED", "ASSIGNED"):
        if c1.button("asignarme", width="stretch"):
            act(api.assign_relocation, oid, ok="Orden asignada")
            st.rerun()
        if c2.button("iniciar (retirar de origen)", type="primary", width="stretch"):
            act(
                api.start_relocation,
                oid,
                ok=lambda o: (
                    f"En curso: {len(o['vehicle_ids'])} vehículos retirados de "
                    f"{zone_name(o['source_zone_id'])}"
                ),
            )
            st.rerun()
    if status == "IN_PROGRESS" and c1.button(
        "completar (entregar en destino)", type="primary", width="stretch"
    ):
        act(
            api.complete_relocation,
            oid,
            ok=lambda o: (
                f"Completada: {len(o['delivered_vehicle_ids'])} vehículos disponibles en "
                f"{zone_name(o['target_zone_id'])} · retraso {o.get('delay_min')} min"
            ),
        )
        st.rerun()
    if c3.button("cancelar", width="stretch"):
        act(api.cancel_relocation, oid, ok="Orden cancelada")
        st.rerun()


def page_relocation() -> None:
    st.header("$ relocation-orders")
    api = get_api()
    statuses = st.multiselect(
        "estado", RELOCATION_STATUSES, default=list(ACTIVE_RELOCATION), key="ro_status"
    )
    orders = load(api.relocation_orders) or []
    trace_caption()
    orders = [o for o in orders if o["status"] in statuses]
    orders.sort(key=lambda o: o["created_at"], reverse=True)

    if orders:
        table(
            [
                {
                    **o,
                    "order": short(o["order_id"]),
                    "origen": zone_name(o["source_zone_id"]),
                    "destino": zone_name(o["target_zone_id"]),
                }
                for o in orders
            ],
            [
                "order",
                "status",
                "origin",
                "origen",
                "destino",
                "vehicle_type",
                "quantity",
                "assigned_to",
                "created_at",
            ],
        )
        by_id = {o["order_id"]: o for o in orders}
        oid = st.selectbox("orden", list(by_id), format_func=lambda i: relocation_label(by_id[i]))
        order = load(api.relocation_order, oid) or by_id[oid]
        kv_table(
            order,
            [
                "order_id",
                "status",
                "origin",
                "hotspot",
                "vehicle_type",
                "quantity",
                "assigned_to",
                "vehicle_ids",
                "rejected_vehicle_ids",
                "delivered_vehicle_ids",
                "returned_vehicle_ids",
                "created_at",
                "started_at",
                "completed_at",
                "delay_min",
                "notes",
            ],
        )
        relocation_actions(order)
    else:
        st.info(
            "No hay órdenes con esos filtros. La Lambda `relocation-planner` las genera a partir "
            "del mart de demanda cuando una zona tiene déficit."
        )

    with st.expander("crear orden manual"), st.form("new_relocation"):
        ids = zone_ids()
        c1, c2 = st.columns(2)
        source = c1.selectbox("zona origen", ids, format_func=zone_name, key="new_ro_source")
        target = c2.selectbox(
            "zona destino",
            ids,
            index=1 if len(ids) > 1 else 0,
            format_func=zone_name,
            key="new_ro_target",
        )
        c3, c4 = st.columns(2)
        vtype = c3.radio(
            "tipo",
            ["BIKE", "SCOOTER"],
            horizontal=True,
            format_func=TYPE_LABEL.get,
            key="new_ro_type",
        )
        quantity = c4.number_input(
            "cantidad", min_value=1, max_value=20, value=3, key="new_ro_quantity"
        )
        notes = st.text_input("notas")
        if st.form_submit_button("crear", type="primary"):
            act(
                api.create_relocation_order,
                source,
                target,
                vtype,
                int(quantity),
                notes,
                ok=lambda o: f"Orden {short(o['order_id'])} creada",
            )
            st.rerun()


# ----------------------------------------------------------------------------- flota


def fleet_summary() -> None:
    api = get_api()
    summary = load(api.summary)
    trace_caption()
    if not summary:
        return
    c1, c2, c3 = st.columns(3)
    c1.metric("vehículos", summary["total"])
    c2.metric("disponibles", summary["by_status"].get("AVAILABLE", 0))
    out = sum(
        summary["by_status"].get(s, 0)
        for s in ("LOW_BATTERY", "WITHDRAWN", "CHARGING", "REPAIRING", "READY_FOR_SERVICE")
    )
    c3.metric("fuera de servicio", out)
    by_zone = pd.DataFrame(summary["by_zone"]).fillna(0).astype(int).T
    by_zone.index = [zone_name(z) for z in by_zone.index]
    st.dataframe(by_zone, width="stretch")


def vehicle_detail() -> None:
    api = get_api()
    vehicle_id = st.text_input("id del vehículo", key="fleet_vehicle").strip()
    if not vehicle_id:
        return
    col_state, col_asset = st.columns(2)
    with col_state:
        st.write("**estado (availability)**")
        status = load(api.vehicle_status, vehicle_id)
        if status:
            kv_table(
                {**status, "zone": zone_name(status.get("zone_id"))},
                ["vehicle_id", "vehicle_type", "status", "zone", "updated_at"],
            )
        st.write("**telemetría**")
        reading = load(api.telemetry, vehicle_id, quiet_404=True)
        if reading:
            kv_table(
                reading,
                ["battery_pct", "km_total", "uses_since_revision", "location", "updated_at"],
            )
        else:
            st.caption("Sin lecturas de telemetría.")
    with col_asset:
        st.write("**activo (inventory)**")
        asset = load(api.asset, vehicle_id)
        if asset:
            kv_table(
                asset,
                [
                    "model",
                    "purchase_date",
                    "price_eur",
                    "initial_zone_id",
                    "status",
                    "retired_at",
                    "retire_reason",
                ],
            )
        st.write("**órdenes de mantenimiento**")
        orders = load(api.maintenance_orders, vehicle_id=vehicle_id)
        if orders:
            table(
                [{**o, "order": short(o["order_id"])} for o in orders],
                ["order", "status", "reasons", "created_at", "out_of_service_min"],
            )
        elif orders is not None:
            st.caption("Sin órdenes.")

    st.write("**historial del vehículo**")
    events = load(api.vehicle_history, vehicle_id)
    if events:
        st.dataframe(
            pd.DataFrame(
                {
                    "timestamp": [e["timestamp"] for e in events],
                    "evento": [e["event_type"] for e in events],
                    "origen": [e["source"] for e in events],
                    "detalle": [
                        ", ".join(
                            f"{k}={v}"
                            for k, v in e["data"].items()
                            if k not in ("vehicle_id",) and v not in (None, "")
                        )
                        for e in events
                    ],
                    "correlation_id": [e["correlation_id"] for e in events],
                }
            ),
            hide_index=True,
            width="stretch",
        )
    elif events is not None:
        st.caption("Sin eventos (el historial puede tardar unos segundos).")

    if api.is_admin and asset and asset.get("status") != "RETIRED":
        with st.form("retire"):
            reason = st.text_input("motivo de la baja", value="END_OF_LIFE")
            if st.form_submit_button("dar de baja definitiva"):
                act(api.retire_vehicle, vehicle_id, reason, ok="Vehículo dado de baja (RETIRED)")
                st.rerun()


def register_vehicle_form() -> None:
    api = get_api()
    with st.form("purchase"):
        c1, c2 = st.columns(2)
        vtype = c1.radio("tipo", ["BIKE", "SCOOTER"], horizontal=True, format_func=TYPE_LABEL.get)
        model = c2.text_input("modelo", value="UrbanBike 3")
        c3, c4, c5 = st.columns(3)
        purchase = c3.date_input("fecha de compra", value=date.today())
        price = c4.number_input("precio (€)", min_value=0.0, max_value=100_000.0, value=650.0)
        zone = c5.selectbox("zona inicial", zone_ids(), format_func=zone_name)
        vehicle_id = st.text_input("id (opcional)", placeholder="bike-101")
        if st.form_submit_button("registrar compra", type="primary"):
            act(
                api.register_vehicle,
                vtype,
                model,
                purchase.isoformat(),
                price,
                zone,
                vehicle_id.strip() or None,
                ok=lambda v: (
                    f"{v['vehicle_id']} registrado (VehiclePurchased → AVAILABLE en "
                    f"{zone_name(v['initial_zone_id'])})"
                ),
            )
            st.rerun()


def page_fleet() -> None:
    st.header("$ fleet")
    tab_summary, tab_vehicle, tab_purchase, tab_assets = st.tabs(
        ["resumen", "vehículo", "registrar compra", "inventario"]
    )
    with tab_summary:
        fleet_summary()
    with tab_vehicle:
        vehicle_detail()
    with tab_purchase:
        register_vehicle_form()
    with tab_assets:
        assets = load(get_api().inventory)
        if assets:
            table(
                assets,
                ["vehicle_id", "type", "model", "status", "initial_zone_id", "purchase_date"],
            )


# ----------------------------------------------------------------------------- personal


def page_staff() -> None:
    st.header("$ staff --add")
    api = get_api()
    st.caption("Alta de técnicos de mantenimiento o administradores (`POST /auth/staff`, ADMIN).")
    with st.form("staff"):
        name = st.text_input("nombre")
        email = st.text_input("email")
        password = st.text_input("password (mín. 8)", type="password")
        role = st.radio("rol", ["MAINTENANCE", "ADMIN"], horizontal=True)
        if st.form_submit_button("crear", type="primary"):
            act(
                api.create_staff,
                email,
                name,
                password,
                role,
                ok=lambda u: f"{u['email']} creado con rol {u['role']}",
            )
            st.rerun()


# ----------------------------------------------------------------------------- main


def main() -> None:
    api = get_api()
    if not api.logged_in:
        page_login()
        return

    if "goto" in st.session_state:
        st.session_state.page = st.session_state.pop("goto")

    pages = PAGES + (ADMIN_PAGES if api.is_admin else [])
    with st.sidebar:
        st.markdown(f"**{api.user['name']}** · {api.user['role']}  \n`{api.user['email']}`")
        page = st.radio("menú", pages, key="page", label_visibility="collapsed")
        st.divider()
        if st.button("recargar datos", width="stretch"):
            st.session_state.pop("zones", None)
            st.rerun()
        if st.button("cerrar sesión", width="stretch"):
            api.logout()
            for key in ("zones", "page", "selected_order"):
                st.session_state.pop(key, None)
            st.rerun()
        st.caption(datetime.now(UTC).strftime("%H:%M:%S UTC"))

    show_flash()
    {
        "Alertas": page_alerts,
        "Órdenes de mantenimiento": page_maintenance,
        "Incidencias": page_incidents,
        "Recolocación": page_relocation,
        "Flota": page_fleet,
        "Personal": page_staff,
    }[page]()


main()
