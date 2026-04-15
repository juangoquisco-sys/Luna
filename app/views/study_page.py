from __future__ import annotations

import psycopg

from app.core.auth import get_conn
from app.views.components import (
    apply_study_route_query_params,
    get_data_level,
    get_study_level_context,
    render_study_css,
    render_study_level_route,
    render_study_stat_strip,
)
from app.views.redlocal_ui import (
    render_mikrotik_compartidos_panel,
    render_mikrotik_computadoras_panel,
    render_redlocal_home,
)
from app.views.study_support import load_mikrotik_networks_for_ui
from luna.monitoring import (
    describe_gateway_network,
    load_agent_heartbeats,
    load_monitoring_summary,
    load_network_sources,
    load_technical_documents,
    load_workstation_activity,
)


def render_estudio_tab(ctx) -> None:
    st = ctx["st"]
    render_study_css()
    apply_study_route_query_params()
    if not (st.session_state.get("mikrotik_gateway") or "").strip():
        st.session_state.mikrotik_gateway = ctx["DEFAULT_MIKROTIK_GATEWAY"]
    try:
        stored_lan_prefix = int(st.session_state.get("mikrotik_lan_prefix", ctx["DEFAULT_MIKROTIK_LAN_PREFIX"]))
    except (TypeError, ValueError):
        stored_lan_prefix = ctx["DEFAULT_MIKROTIK_LAN_PREFIX"]
    if stored_lan_prefix < 24 or stored_lan_prefix > 30:
        stored_lan_prefix = ctx["DEFAULT_MIKROTIK_LAN_PREFIX"]
    st.session_state.mikrotik_lan_prefix = stored_lan_prefix

    mikrotik_gateway = st.session_state.mikrotik_gateway
    mikrotik_lan_prefix = int(st.session_state.mikrotik_lan_prefix)
    try:
        mikrotik_network = describe_gateway_network(mikrotik_gateway, mikrotik_lan_prefix)
    except ValueError as exc:
        mikrotik_network = None
        st.warning(f"Gateway MikroTik invalido: {exc}")

    try:
        with get_conn() as conn:
            summary = load_monitoring_summary(conn)
            sources = load_network_sources(conn)
            documents = load_technical_documents(conn, limit=10000)
            agents = load_agent_heartbeats(conn)
            activity = load_workstation_activity(conn, limit=200)
    except psycopg.Error as exc:
        st.error("No se pudo cargar la pestana Estudio.")
        st.code(str(exc))
        return

    st.session_state.mikrotik_panel_open = True
    current_level = get_data_level()
    route_pc_name, route_user_name, route_pc_key, route_user_key = get_study_level_context(current_level, agents, activity)
    render_study_level_route(
        current_level,
        pc_name=route_pc_name,
        user_name=route_user_name,
        pc_key=route_pc_key,
        user_key=route_user_key,
    )

    if not st.session_state.mikrotik_panel_open:
        st.info("Entra a MikroTik para ver Computadoras y Compartidos.")
        return

    with st.container():
        if current_level == "redlocal":
            render_redlocal_home(mikrotik_gateway, mikrotik_network, summary, sources)
        elif current_level == "pcs":
            render_mikrotik_computadoras_panel(
                mikrotik_network,
                mikrotik_gateway,
                mikrotik_lan_prefix,
                agents,
                activity,
            )
        elif current_level == "compartidos":
            render_mikrotik_compartidos_panel(
                mikrotik_network,
                mikrotik_gateway,
                mikrotik_lan_prefix,
                sources,
                documents,
            )
        else:
            render_mikrotik_computadoras_panel(
                mikrotik_network,
                mikrotik_gateway,
                mikrotik_lan_prefix,
                agents,
                activity,
            )

        if get_data_level() == "redlocal":
            with st.expander("Herramientas avanzadas de MikroTik", expanded=False):
                st.markdown("**Lectura directa del MikroTik API (mejor deteccion)**")
                st.session_state.mikrotik_use_api = st.checkbox(
                    "Usar API MikroTik si hay credenciales",
                    value=st.session_state.mikrotik_use_api,
                )
                api_cols = st.columns([2, 2, 1, 1])
                api_cols[0].text_input(
                    "Usuario API",
                    key="mikrotik_api_user",
                    placeholder="usuario solo lectura",
                )
                api_cols[1].text_input(
                    "Contrasena API",
                    type="password",
                    key="mikrotik_api_password",
                )
                api_cols[2].number_input(
                    "Puerto",
                    min_value=1,
                    max_value=65535,
                    step=1,
                    key="mikrotik_api_port",
                )
                api_cols[3].checkbox(
                    "SSL",
                    key="mikrotik_api_ssl",
                )
                st.caption(
                    "Recomendado: crear en MikroTik un usuario de solo lectura. "
                    "Si el API no responde, la IA vuelve automaticamente al escaneo por red."
                )

                st.markdown("**Redes MikroTik**")
                network_action_cols = st.columns([2, 1])
                network_action_cols[0].checkbox(
                    "Detectar redes automaticamente",
                    key="auto_detect_networks",
                )
                if network_action_cols[1].button("Actualizar redes", use_container_width=True, key="btn_update_mikrotik_networks"):
                    with st.spinner("Detectando redes desde MikroTik..."):
                        load_mikrotik_networks_for_ui(mikrotik_network, mikrotik_gateway, mikrotik_lan_prefix)

                if (
                    st.session_state.auto_detect_networks
                    and not st.session_state.get("mikrotik_networks")
                    and not st.session_state.network_detection_attempted
                ):
                    with st.spinner("Detectando automaticamente redes desde MikroTik..."):
                        load_mikrotik_networks_for_ui(mikrotik_network, mikrotik_gateway, mikrotik_lan_prefix)

                detected_networks = st.session_state.get("mikrotik_networks") or ([mikrotik_network] if mikrotik_network else [])
                render_study_stat_strip(
                    [
                        ("Redes detectadas", len(detected_networks)),
                        ("Red principal", mikrotik_network["red"] if mikrotik_network else "-"),
                        ("Gateway", mikrotik_gateway or "-"),
                    ]
                )

                if detected_networks:
                    st.write("Lista de redes detectadas por MikroTik:")
                    st.dataframe(detected_networks, width="stretch")
