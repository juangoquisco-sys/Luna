import streamlit as st
import pandas as pd
import json
import base64
from typing import Any
from pathlib import Path
import time
import os
import psycopg
import sys
import subprocess
import uuid
from datetime import datetime

from app.views.components import *
from app.views.users_ui import *
from app.views.study_support import (
    build_pc_user_summary,
    build_user_pc_map,
    compact_text,
    data_editor_records,
    pc_access_key,
    user_access_key,
)
from app.core.auth import get_conn

from app.core.api_client import (
    backend_api_disponible, _backend_json
)
from luna import analysis_service
from luna.monitoring import (
    describe_gateway_network,
    discover_local_ipv4_networks,
    discover_mikrotik_api_computers,
    discover_mikrotik_api_networks,
    discover_mikrotik_lan_computers,
    discover_visible_network_shares,
    ingest_network_source,
    load_agent_heartbeats,
    load_managed_computers,
    load_monitoring_summary,
    load_network_sources,
    load_technical_documents,
    load_workstation_activity,
    merge_lan_computers_with_agents,
    update_managed_computer_admin,
    upsert_managed_computers,
    upsert_network_source,
)

APP_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = APP_DIR.parent
NETWORK_SCAN_LOG_DIR = APP_DIR / "uploads" / "network_scan_logs"
NETWORK_SCAN_LOG_DIR.mkdir(parents=True, exist_ok=True)

try:
    DEFAULT_MIKROTIK_API_PORT = int(os.getenv("MIKROTIK_API_PORT", "8728"))
except ValueError:
    DEFAULT_MIKROTIK_API_PORT = 8728
DEFAULT_MIKROTIK_API_SSL = os.getenv("MIKROTIK_API_SSL", "0").strip().lower() in {"1", "true", "yes", "si"}


def safe_metric_count(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def scan_sources(source_ids):
    results = []
    with get_conn() as conn:
        for source_id in source_ids:
            results.append(ingest_network_source(conn, source_id))
    return results


def start_network_scan_job(source_ids, label: str):
    source_ids = [int(source_id) for source_id in source_ids if source_id]
    if not source_ids:
        raise ValueError("No hay raices activas para escanear.")

    job_id = f"red_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    log_path = NETWORK_SCAN_LOG_DIR / f"{job_id}.log"
    command = [
        sys.executable,
        str(REPO_DIR / "network_ingest.py"),
        "--unlimited",
        "--source-ids",
        ",".join(str(source_id) for source_id in source_ids),
    ]
    popen_kwargs = {
        "cwd": str(REPO_DIR),
        "stdin": subprocess.DEVNULL,
        "stdout": log_path.open("ab"),
        "stderr": subprocess.STDOUT,
        "close_fds": False,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        process = subprocess.Popen(command, **popen_kwargs)
    finally:
        try:
            popen_kwargs["stdout"].close()
        except Exception:
            pass

    job = {
        "id": job_id,
        "pid": process.pid,
        "label": label,
        "log_path": str(log_path),
        "started_at": datetime.now().isoformat(timespec="seconds"),
    }
    st.session_state.network_scan_job = job
    return job


def is_process_running(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def render_network_scan_job_status():
    job = st.session_state.get("network_scan_job")
    if not job:
        return

    running = is_process_running(job.get("pid"))
    status_text = "en segundo plano" if running else "finalizado"
    st.info(f"Escaneo {status_text}: {job.get('label', 'red local')} | PID {job.get('pid')}")
    log_path = Path(job.get("log_path") or "")
    if log_path.exists():
        try:
            log_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            log_lines = []
        if log_lines:
            with st.expander("Log del escaneo", expanded=not running):
                st.code("\n".join(log_lines[-30:]), language="text")


def build_lan_share_targets(computers, gateway_ip: str = ""):
    targets = []
    seen_targets = set()
    gateway_ip = (gateway_ip or "").strip()
    for computer in computers:
        ip_address = (computer.get("ip") or "").strip()
        computer_name = (computer.get("equipo") or "").strip()
        if gateway_ip and ip_address == gateway_ip:
            continue
        if computer_name.lower() == "mikrotik":
            continue

        for target in (computer_name, ip_address):
            if not target:
                continue
            target_key = target.lower()
            if target_key in seen_targets:
                continue
            seen_targets.add(target_key)
            targets.append(target)
    return targets


def discover_mikrotik_computers_for_ui(gateway_ip: str, prefix_length: int):
    use_api = st.session_state.get("mikrotik_use_api", True)
    api_user = (st.session_state.get("mikrotik_api_user") or "").strip()
    api_password = st.session_state.get("mikrotik_api_password") or ""
    api_port = int(st.session_state.get("mikrotik_api_port") or DEFAULT_MIKROTIK_API_PORT)
    api_ssl = bool(st.session_state.get("mikrotik_api_ssl", DEFAULT_MIKROTIK_API_SSL))

    if use_api and api_user and api_password:
        try:
            computers = discover_mikrotik_api_computers(
                gateway_ip,
                api_user,
                api_password,
                port=api_port,
                use_ssl=api_ssl,
                prefix_length=prefix_length,
            )
            st.success(f"MikroTik API leido correctamente: {len(computers)} equipos o entradas detectadas.")
            return computers
        except (ConnectionError, OSError, TimeoutError, ValueError) as exc:
            st.warning("No se pudo leer el API del MikroTik. Usare deteccion por red como respaldo.")
            st.code(str(exc))

    return discover_mikrotik_lan_computers(gateway_ip, prefix_length, max_hosts=254)


def discover_mikrotik_networks_for_ui(gateway_ip: str, prefix_length: int, mikrotik_network):
    use_api = st.session_state.get("mikrotik_use_api", True)
    api_user = (st.session_state.get("mikrotik_api_user") or "").strip()
    api_password = st.session_state.get("mikrotik_api_password") or ""
    api_port = int(st.session_state.get("mikrotik_api_port") or DEFAULT_MIKROTIK_API_PORT)
    api_ssl = bool(st.session_state.get("mikrotik_api_ssl", DEFAULT_MIKROTIK_API_SSL))

    if use_api and api_user and api_password:
        try:
            networks = discover_mikrotik_api_networks(
                gateway_ip,
                api_user,
                api_password,
                port=api_port,
                use_ssl=api_ssl,
                prefix_length=prefix_length,
            )
            st.success(f"Redes MikroTik leidas por API: {len(networks)}.")
            return networks
        except (ConnectionError, OSError, TimeoutError, ValueError) as exc:
            st.warning("No se pudo leer redes desde el API del MikroTik. Usare deteccion local como respaldo.")
            st.code(str(exc))

    fallback_networks = []
    if mikrotik_network:
        fallback_networks.append(mikrotik_network)
    for network in discover_local_ipv4_networks():
        if not any(item.get("red") == network.get("red") for item in fallback_networks):
            fallback_networks.append({**network, "origen": network.get("origen") or "red_local_windows"})
    return fallback_networks


def load_mikrotik_networks_for_ui(mikrotik_network, gateway_ip: str, prefix_length: int):
    st.session_state.network_detection_attempted = True
    st.session_state.mikrotik_networks = discover_mikrotik_networks_for_ui(
        gateway_ip,
        prefix_length,
        mikrotik_network,
    )
    st.session_state.local_networks = st.session_state.mikrotik_networks
    return st.session_state.mikrotik_networks


def stable_computer_to_lan_row(computer):
    metadata = computer.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    return {
        **metadata,
        "ip": computer.get("ip") or metadata.get("ip") or "",
        "equipo": computer.get("equipo") or metadata.get("equipo") or "",
        "mac": computer.get("mac") or metadata.get("mac") or "",
        "origen": computer.get("origen") or metadata.get("origen") or "inventario_estable",
        "estado_red": metadata.get("estado_red") or computer.get("estado") or "inventario_estable",
        "interfaz": metadata.get("interfaz") or "",
    }


def load_stable_computers_for_ui():
    try:
        with get_conn() as conn:
            managed = [
                computer
                for computer in load_managed_computers(conn)
                if computer.get("estado") != "bloqueada"
            ]
    except psycopg.Error:
        return []

    return [stable_computer_to_lan_row(computer) for computer in managed]


def load_stable_inventory_into_session(mikrotik_network=None):
    stable_computers = load_stable_computers_for_ui()
    if not stable_computers:
        return False
    st.session_state.lan_computers = stable_computers
    if mikrotik_network and not st.session_state.get("local_networks"):
        st.session_state.local_networks = [mikrotik_network]
    return True


def only_real_pcs(computers, gateway_ip: str = ""):
    gateway_ip = (gateway_ip or "").strip()
    real_pcs = []
    for computer in computers or []:
        ip_address = (computer.get("ip") or "").strip()
        computer_name = (computer.get("equipo") or "").strip().lower()
        origin = (computer.get("origen") or "").strip().lower()
        status = str(computer.get("estado_red") or "").strip().lower()
        if gateway_ip and ip_address == gateway_ip:
            continue
        if computer_name == "mikrotik":
            continue
        if "gateway_mikrotik" in origin or status == "gateway_configurado":
            continue
        compact_mac = "".join(character for character in (computer.get("mac") or "").upper() if character in "0123456789ABCDEF")
        if compact_mac in {"000000000000", "FFFFFFFFFFFF"}:
            continue
        real_pcs.append(computer)
    return real_pcs


def load_mikrotik_computers_for_ui(mikrotik_network, gateway_ip: str, prefix_length: int):
    st.session_state.computer_detection_attempted = True
    if not mikrotik_network:
        st.warning("Primero corrige el gateway MikroTik para detectar equipos desde esa red.")
        return False

    if not st.session_state.get("mikrotik_networks") and not st.session_state.network_detection_attempted:
        load_mikrotik_networks_for_ui(mikrotik_network, gateway_ip, prefix_length)
    elif st.session_state.get("mikrotik_networks"):
        st.session_state.local_networks = st.session_state.mikrotik_networks
    else:
        st.session_state.local_networks = [mikrotik_network]

    st.session_state.lan_computers = only_real_pcs(
        discover_mikrotik_computers_for_ui(gateway_ip, prefix_length),
        gateway_ip=gateway_ip,
    )
    try:
        with get_conn() as conn:
            saved_keys = upsert_managed_computers(conn, st.session_state.lan_computers, entregar_a_ia=True)
        if saved_keys:
            st.caption(f"Inventario estable actualizado: {len(saved_keys)} PC(s).")
    except psycopg.Error as exc:
        st.warning("Se detectaron PCs, pero no se pudo guardar el inventario estable.")
        st.code(str(exc))
    return True


def apply_smb_credentials_for_ui():
    smb_user = (st.session_state.get("smb_user") or "").strip()
    smb_password = st.session_state.get("smb_password") or ""
    if smb_user:
        os.environ["LUNA_SMB_USER"] = smb_user
        os.environ["LUNA_SMB_PASSWORD"] = smb_password


def load_mikrotik_shares_for_ui(mikrotik_network, gateway_ip: str, prefix_length: int):
    apply_smb_credentials_for_ui()
    if st.session_state.stable_computer_inventory and not st.session_state.get("lan_computers"):
        load_stable_inventory_into_session(mikrotik_network)
    if not st.session_state.get("lan_computers"):
        if not load_mikrotik_computers_for_ui(mikrotik_network, gateway_ip, prefix_length):
            return

    targets = build_lan_share_targets(
        st.session_state.lan_computers,
        gateway_ip=mikrotik_network["gateway"],
    )
    st.session_state.share_detection_targets = targets
    st.session_state.detected_shares = discover_visible_network_shares(
        max_servers=30,
        target_hosts=targets,
    )
    st.session_state.share_detection_attempted = True

    if st.session_state.detected_shares:
        st.success(f"Se detectaron {len(st.session_state.detected_shares)} compartidos en la red MikroTik.")
    elif targets:
        st.warning(
            f"Se revisaron {len(targets)} equipo(s), pero SMB no dejo listar compartidos. "
            "Si el servidor pide usuario y clave, agrega las credenciales SMB y vuelve a detectar."
        )
    else:
        st.info("No se detectaron equipos con SMB visible desde MikroTik.")

def render_managed_computers_admin(merged_lan):
    st.markdown("**Modo administrador IA de computadoras**")
    st.caption(
        "Esta es la lista de control: aqui decides que PCs quedan entregadas a la IA, "
        "que actividad pueden reportar y con que prioridad se revisan."
    )

    admin_actions = st.columns([2, 1])
    if admin_actions[0].button(
        "Registrar / actualizar detectadas para IA",
        use_container_width=True,
        key="btn_sync_managed_computers",
        disabled=not merged_lan,
    ):
        try:
            with get_conn() as conn:
                saved_keys = upsert_managed_computers(conn, merged_lan, entregar_a_ia=True)
            if saved_keys:
                st.success(f"Inventario IA actualizado con {len(saved_keys)} computadoras.")
            else:
                st.info("No habia PCs nuevas para administrar; se ignoro el gateway MikroTik.")
        except psycopg.Error as exc:
            st.error("No se pudo actualizar el inventario administrado de computadoras.")
            st.code(str(exc))

    admin_actions[1].caption("Usa este boton despues de detectar/actualizar computadoras.")

    try:
        with get_conn() as conn:
            managed_computers = load_managed_computers(conn)
    except psycopg.Error as exc:
        st.error("No se pudo cargar el modo administrador de computadoras.")
        st.code(str(exc))
        return

    if not managed_computers:
        st.info(
            "Todavia no hay computadoras administradas. Detecta las PCs y luego pulsa "
            "'Registrar / actualizar detectadas para IA'."
        )
        return

    render_study_stat_strip(
        [
            ("Administradas", len(managed_computers)),
            ("Entregadas a IA", sum(1 for item in managed_computers if item.get("entregar_a_ia"))),
            ("Con actividad", sum(1 for item in managed_computers if item.get("monitorear_actividad"))),
            ("Paginas visibles", sum(1 for item in managed_computers if item.get("permitir_paginas_visibles"))),
        ]
    )

    role_options = [
        "Por clasificar",
        "Ingenieria",
        "Arquitectura",
        "Servidor/archivo",
        "Gerencia",
        "Campo",
        "Soporte",
    ]
    status_options = ["administrada", "pausada", "bloqueada", "mantenimiento"]
    for computer in managed_computers:
        if computer.get("rol") and computer["rol"] not in role_options:
            role_options.append(computer["rol"])
        if computer.get("estado") and computer["estado"] not in status_options:
            status_options.append(computer["estado"])

    editor_rows = [
        {
            "computer_key": item.get("computer_key", ""),
            "equipo": item.get("equipo", ""),
            "ip": item.get("ip", ""),
            "mac": item.get("mac", ""),
            "rol": item.get("rol") or "Por clasificar",
            "entregar_a_ia": bool(item.get("entregar_a_ia")),
            "monitorear_actividad": bool(item.get("monitorear_actividad")),
            "permitir_paginas_visibles": bool(item.get("permitir_paginas_visibles")),
            "prioridad": safe_metric_count(item.get("prioridad") or 3),
            "estado": item.get("estado") or "administrada",
            "notas": item.get("notas") or "",
            "origen": item.get("origen", ""),
            "ultima_deteccion": format_admin_timestamp(item.get("last_seen_at")),
        }
        for item in managed_computers
    ]

    edited_rows = st.data_editor(
        editor_rows,
        key="managed_computers_editor",
        width="stretch",
        num_rows="fixed",
        hide_index=True,
        column_order=[
            "equipo",
            "ip",
            "rol",
            "entregar_a_ia",
            "monitorear_actividad",
            "permitir_paginas_visibles",
            "prioridad",
            "estado",
            "notas",
            "origen",
            "ultima_deteccion",
            "mac",
            "computer_key",
        ],
        disabled=["computer_key", "equipo", "ip", "mac", "origen", "ultima_deteccion"],
        column_config={
            "computer_key": st.column_config.TextColumn("ID IA"),
            "equipo": st.column_config.TextColumn("PC"),
            "ip": st.column_config.TextColumn("IP"),
            "mac": st.column_config.TextColumn("MAC"),
            "rol": st.column_config.SelectboxColumn("Rol", options=role_options),
            "entregar_a_ia": st.column_config.CheckboxColumn("Entregar a IA"),
            "monitorear_actividad": st.column_config.CheckboxColumn("Actividad"),
            "permitir_paginas_visibles": st.column_config.CheckboxColumn("Paginas visibles"),
            "prioridad": st.column_config.NumberColumn("Prioridad", min_value=1, max_value=5, step=1),
            "estado": st.column_config.SelectboxColumn("Estado", options=status_options),
            "notas": st.column_config.TextColumn("Notas"),
            "origen": st.column_config.TextColumn("Origen"),
            "ultima_deteccion": st.column_config.TextColumn("Ultima deteccion"),
        },
    )

    st.caption(
        "Paginas visibles se refiere a titulos de ventanas/navegadores reportados por agentes autorizados; "
        "no debe usarse para capturar contrasenas ni informacion privada."
    )

    if st.button("Guardar administracion IA", use_container_width=True, type="primary", key="btn_save_managed_computers"):
        rows_to_save = data_editor_records(edited_rows)
        try:
            updated_count = 0
            with get_conn() as conn:
                for row in rows_to_save:
                    if update_managed_computer_admin(
                        conn,
                        row.get("computer_key"),
                        rol=row.get("rol"),
                        entregar_a_ia=row.get("entregar_a_ia"),
                        monitorear_actividad=row.get("monitorear_actividad"),
                        permitir_paginas_visibles=row.get("permitir_paginas_visibles"),
                        prioridad=row.get("prioridad"),
                        notas=row.get("notas"),
                        estado=row.get("estado"),
                    ):
                        updated_count += 1
            st.success(f"Modo administrador guardado para {updated_count} computadoras.")
            st.rerun()
        except psycopg.Error as exc:
            st.error("No se pudo guardar la administracion IA de computadoras.")
            st.code(str(exc))


def render_pc_master_overview(total_pcs, computers_with_agent, total_active_sessions, total_local_accounts, engineering_apps):
    st.markdown(
        """
        <style>
            .pc-master-panel {
                margin: 0.2rem 0 0.75rem 0;
                padding: 0.75rem 0.85rem;
                border: 1px solid #263241;
                border-radius: 6px;
                background: rgba(15, 23, 42, 0.55);
            }
            .pc-master-grid {
                display: grid;
                grid-template-columns: repeat(5, minmax(0, 1fr));
                gap: 0.75rem;
            }
            .pc-master-label {
                color: #94a3b8;
                font-size: 0.78rem;
                font-weight: 650;
                line-height: 1.15;
            }
            .pc-master-value {
                color: #f8fafc;
                font-size: 0.95rem;
                font-weight: 750;
                line-height: 1.25;
                word-break: break-word;
            }
        </style>
        """
        + f"""
        <div class="pc-master-panel">
            <div class="pc-master-grid">
                <div><div class="pc-master-label">PCs en red</div><div class="pc-master-value">{escape(str(total_pcs))}</div></div>
                <div><div class="pc-master-label">Con LUNA</div><div class="pc-master-value">{escape(str(len(computers_with_agent)))}</div></div>
                <div><div class="pc-master-label">Usuarios activos</div><div class="pc-master-value">{escape(str(total_active_sessions if computers_with_agent else 0))}</div></div>
                <div><div class="pc-master-label">Cuentas locales</div><div class="pc-master-value">{escape(str(total_local_accounts if computers_with_agent else 0))}</div></div>
                <div><div class="pc-master-label">Apps detectadas</div><div class="pc-master-value">{escape(str(len(engineering_apps)))}</div></div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_focused_pc_users_panel(selected_pc, user_map_rows, activity):
    selected_ip = selected_pc.get("ip", "")
    selected_name = selected_pc.get("pc", "")
    current_level = get_data_level()
    selected_rows = [
        row
        for row in user_map_rows
        if row.get("ip") == selected_ip and row.get("pc") == selected_name
    ]
    selected_key = st.session_state.get("focused_user_map_key", "")
    selected_user = next((row for row in selected_rows if user_access_key(row) == selected_key), None)
    if not selected_user and selected_rows:
        selected_user = next((row for row in selected_rows if row.get("sesion") == "activa"), selected_rows[0])
    if current_level in {"detalle", "extraccion"} and not selected_user:
        current_level = "usuarios"

    if current_level in {"detalle", "extraccion"} and selected_user:
        render_data_stage(current_level, pc_name=selected_name or selected_ip, user_name=selected_user.get("usuario") or "sin usuario")
    else:
        render_data_stage("usuarios", pc_name=selected_name or selected_ip)

    if current_level in {"detalle", "extraccion"}:
        nav_cols = st.columns([1, 1, 1, 1, 3])
        if nav_cols[0].button("Volver a usuarios", use_container_width=True, key=f"btn_back_users_{pc_access_key(selected_pc)}"):
            set_data_level("usuarios", pc_key=pc_access_key(selected_pc))
            st.rerun()
        if nav_cols[1].button("Volver a PCs", use_container_width=True, key=f"btn_back_pc_list_{pc_access_key(selected_pc)}"):
            set_data_level("pcs")
            st.session_state.selected_user_map_key = ""
            st.rerun()
        if nav_cols[2].button("Refrescar", use_container_width=True, key=f"btn_refresh_pc_{pc_access_key(selected_pc)}"):
            st.rerun()
        if current_level == "detalle":
            if nav_cols[3].button("Extraccion", use_container_width=True, key=f"btn_go_export_{user_access_key(selected_user)}"):
                set_data_level("extraccion", pc_key=pc_access_key(selected_pc), user_key=user_access_key(selected_user))
                st.rerun()
        else:
            if nav_cols[3].button("Volver al detalle", use_container_width=True, key=f"btn_back_detail_{user_access_key(selected_user)}"):
                set_data_level("detalle", pc_key=pc_access_key(selected_pc), user_key=user_access_key(selected_user))
                st.rerun()
    else:
        nav_cols = st.columns([1, 1, 1, 3])
        if nav_cols[0].button("Volver a tabla de PCs", use_container_width=True, key=f"btn_back_pc_list_{pc_access_key(selected_pc)}"):
            set_data_level("pcs")
            st.session_state.selected_user_map_key = ""
            st.rerun()
        if nav_cols[1].button("Refrescar", use_container_width=True, key=f"btn_refresh_pc_{pc_access_key(selected_pc)}"):
            st.rerun()
        if nav_cols[2].button("Cerrar detalle", use_container_width=True, key=f"btn_back_study_top_{pc_access_key(selected_pc)}"):
            set_data_level("pcs")
            st.session_state.selected_user_map_key = ""
            st.rerun()

    if not selected_rows:
        st.info("Esta PC ya fue detectada por red, pero aun no reporta usuarios. Ejecuta el agente LUNA en esa PC.")
        return

    if current_level == "usuarios":
        render_panel_title(f"PC: {selected_name or 'sin nombre'}")
        render_study_stat_strip(
            [
                ("IP", selected_ip or "sin IP"),
                ("Usuarios", selected_pc.get("usuarios_en_pc", "-")),
                ("Activos", selected_pc.get("usuarios_activos", "-")),
                ("Inactivos", selected_pc.get("usuarios_inactivos", "-")),
            ]
        )

    user_display_rows = [
        {
            "Usuario": row.get("usuario") or "sin usuario",
            "Estado": row.get("sesion") or "sin estado",
            "Origen": row.get("origen_usuario") or "",
            "Paginas": len(row.get("navegadores_ventanas_lista") or []),
            "Ventanas": len(row.get("ventanas_visibles_lista") or []),
            "Archivos": row.get("eventos_archivo", 0),
            "Actividad": compact_text(row.get("actividad_actual") or "Sin actividad reportada", 120),
        }
        for row in selected_rows
    ]
    if current_level == "usuarios":
        render_panel_title("Usuarios de esta PC")
        user_selection = st.dataframe(
            user_display_rows,
            width="stretch",
            hide_index=True,
            on_select="rerun",
            selection_mode="single-row",
            key=f"user_selection_table_{stable_ui_key(pc_access_key(selected_pc))}",
            column_config={
                "Usuario": st.column_config.TextColumn("Usuario", width="medium"),
                "Estado": st.column_config.TextColumn("Estado", width="small"),
                "Origen": st.column_config.TextColumn("Origen", width="small"),
                "Paginas": st.column_config.NumberColumn("Paginas", width="small"),
                "Ventanas": st.column_config.NumberColumn("Ventanas", width="small"),
                "Archivos": st.column_config.NumberColumn("Archivos", width="small"),
                "Actividad": st.column_config.TextColumn("Actividad actual", width="large"),
            },
        )
        selected_user_indexes = getattr(user_selection.selection, "rows", []) if user_selection else []
        if selected_user_indexes:
            selected_user = selected_rows[selected_user_indexes[0]]
            selected_user_key = user_access_key(selected_user)
            set_data_level("detalle", pc_key=pc_access_key(selected_pc), user_key=selected_user_key)
            st.rerun()

    if current_level in {"detalle", "extraccion"} and selected_user:
        render_selected_user_access(
            selected_user,
            activity,
            key_prefix=f"focused_pc_user_{user_access_key(selected_user)}",
        )


def render_mikrotik_computadoras_panel(mikrotik_network, mikrotik_gateway, mikrotik_lan_prefix, agents, activity):
    current_level = get_data_level()
    if (
        current_level != "pcs"
        and st.session_state.stable_computer_inventory
        and not st.session_state.get("lan_computers")
    ):
        load_stable_inventory_into_session(mikrotik_network)
    if current_level == "pcs":
        render_data_stage("pcs")

    if (
        st.session_state.auto_detect_computers
        and not st.session_state.stable_computer_inventory
        and not st.session_state.get("lan_computers")
        and not st.session_state.computer_detection_attempted
    ):
        with st.spinner("Detectando automaticamente computadoras desde MikroTik..."):
            if load_mikrotik_computers_for_ui(mikrotik_network, mikrotik_gateway, mikrotik_lan_prefix):
                st.success(f"Computadoras detectadas automaticamente: {len(st.session_state.lan_computers)}.")

    if current_level == "pcs":
        with st.expander("Inventario y escaneo", expanded=False):
            st.session_state.stable_computer_inventory = st.checkbox(
                "Mantener inventario fijo de PCs",
                value=st.session_state.stable_computer_inventory,
                key="stable_computer_inventory_panel",
                help="Usa las PCs ya guardadas y solo vuelve a escanear cuando presionas actualizar.",
            )
            if st.session_state.stable_computer_inventory and not st.session_state.get("lan_computers"):
                if load_stable_inventory_into_session(mikrotik_network):
                    st.caption(f"Inventario estable cargado: {len(st.session_state.lan_computers)} PC(s).")

            action_cols = st.columns(2)
            if action_cols[0].button("Escaneo profundo / actualizar inventario fijo", use_container_width=True, key="btn_mikrotik_computers"):
                with st.spinner("Escaneo profundo: MikroTik, ARP, DHCP, SMB y puertos comunes..."):
                    if load_mikrotik_computers_for_ui(mikrotik_network, mikrotik_gateway, mikrotik_lan_prefix):
                        st.success(f"Computadoras detectadas: {len(st.session_state.lan_computers)}.")

            if action_cols[1].button("Limpiar computadoras", use_container_width=True, key="btn_clear_mikrotik_computers"):
                st.session_state.local_networks = []
                st.session_state.lan_computers = []
                st.session_state.computer_detection_attempted = False
                st.session_state.selected_pc_map_key = ""
                st.session_state.focused_pc_map_key = ""
                st.session_state.selected_user_map_key = ""
                st.rerun()

            if st.session_state.local_networks:
                st.caption(f"Redes base disponibles: {len(st.session_state.local_networks)}.")

    merged_lan = []
    focused_pc = None
    if st.session_state.lan_computers or agents:
        merged_lan = merge_lan_computers_with_agents(st.session_state.lan_computers, agents)
        computers_with_agent = [item for item in merged_lan if item.get("agente") == "activo"]
        total_active_sessions = sum(safe_metric_count(item.get("usuarios_activos")) for item in merged_lan)
        total_local_accounts = sum(safe_metric_count(item.get("cuentas_locales_total")) for item in merged_lan)
        engineering_apps = sorted(
            {
                app.strip()
                for item in merged_lan
                for app in str(item.get("programas_ingenieria") or "").split(",")
                if app.strip()
            }
        )
        user_map_rows = build_user_pc_map(merged_lan, activity)
        pc_summary_rows = build_pc_user_summary(merged_lan, user_map_rows)
        if current_level == "pcs":
            render_pc_master_overview(
                len(merged_lan),
                computers_with_agent,
                total_active_sessions,
                total_local_accounts,
                engineering_apps,
            )
        if pc_summary_rows:
            focused_key = st.session_state.get("focused_pc_map_key", "")
            focused_pc = next((row for row in pc_summary_rows if pc_access_key(row) == focused_key), None)
            if focused_pc and get_data_level() in {"usuarios", "detalle", "extraccion"}:
                render_focused_pc_users_panel(focused_pc, user_map_rows, activity)
            elif current_level != "pcs":
                set_data_level("pcs")
                st.rerun()
            else:
                users_by_pc = {}
                for user_row in user_map_rows:
                    pc_key = pc_access_key(user_row)
                    users_by_pc.setdefault(pc_key, []).append(user_row.get("usuario") or "")
                pc_display_rows = [
                    {
                        "IP": row.get("ip") or "no detectada",
                        "PC": row.get("pc") or "sin nombre",
                        "Usuarios": row.get("usuarios_lista") or ", ".join(users_by_pc.get(pc_access_key(row), [])) or "Sin reporte",
                        "Sesiones": (
                            f"{safe_metric_count(row.get('usuarios_en_pc'))} usuario(s) | "
                            f"{safe_metric_count(row.get('usuarios_activos'))} activo(s) | "
                            f"{safe_metric_count(row.get('usuarios_inactivos'))} inactivo(s)"
                        ),
                        "LUNA": "Activo" if row.get("agente") == "activo" else "Sin agente",
                        "Actividad": compact_text(row.get("actividad_actual") or "Sin actividad reportada", 120),
                    }
                    for row in pc_summary_rows
                ]
                filter_cols = st.columns([2, 1, 1])
                pc_query = filter_cols[0].text_input(
                    "Buscar en PCs",
                    value="",
                    placeholder="IP, PC, usuario o actividad",
                    key="pc_master_search",
                ).strip().lower()
                agent_filter = filter_cols[1].selectbox(
                    "Agente",
                    ["Todos", "Con agente", "Sin agente"],
                    key="pc_master_agent_filter",
                )
                user_filter = filter_cols[2].selectbox(
                    "Usuarios",
                    ["Todos", "Activos", "Sin activos"],
                    key="pc_master_user_filter",
                )
                filtered_pairs = []
                for row, display_row in zip(pc_summary_rows, pc_display_rows):
                    search_text = " ".join(str(value or "") for value in display_row.values()).lower()
                    if pc_query and pc_query not in search_text:
                        continue
                    if agent_filter == "Con agente" and row.get("agente") != "activo":
                        continue
                    if agent_filter == "Sin agente" and row.get("agente") == "activo":
                        continue
                    if user_filter == "Activos" and safe_metric_count(row.get("usuarios_activos")) <= 0:
                        continue
                    if user_filter == "Sin activos" and safe_metric_count(row.get("usuarios_activos")) > 0:
                        continue
                    filtered_pairs.append((row, display_row))
                filtered_pc_rows = [row for row, _ in filtered_pairs]
                filtered_display_rows = [display_row for _, display_row in filtered_pairs]

                st.caption(f"{len(filtered_display_rows)} de {len(pc_display_rows)} PC(s). Selecciona una fila para ver sus usuarios.")
                master_action_cols = st.columns([1, 1, 2])
                with master_action_cols[0]:
                    render_csv_download(
                        "Exportar vista",
                        filtered_display_rows,
                        "luna_pcs_filtradas.csv",
                        key="download_pc_master_filtered",
                    )
                master_action_cols[1].button(
                    "Limpiar filtros",
                    use_container_width=True,
                    key="btn_clear_pc_master_filters",
                    on_click=clear_pc_master_filters,
                )

                if not filtered_display_rows:
                    st.warning("No hay PCs con esos filtros. Limpia filtros o cambia la busqueda.")
                    return

                pc_selection = st.dataframe(
                    filtered_display_rows,
                    width="stretch",
                    hide_index=True,
                    on_select="rerun",
                    selection_mode="single-row",
                    key="pc_summary_selection_table",
                    column_config={
                        "IP": st.column_config.TextColumn("IP", width="small"),
                        "PC": st.column_config.TextColumn("PC", width="medium"),
                        "Usuarios": st.column_config.TextColumn("Usuarios", width="medium"),
                        "Sesiones": st.column_config.TextColumn("Sesiones", width="medium"),
                        "LUNA": st.column_config.TextColumn("LUNA", width="small"),
                        "Actividad": st.column_config.TextColumn("Actividad actual", width="large"),
                    },
                )
                selected_indexes = getattr(pc_selection.selection, "rows", []) if pc_selection else []
                if selected_indexes:
                    selected_index = selected_indexes[0]
                    selected_pc = filtered_pc_rows[selected_index]
                    row_key = pc_access_key(selected_pc)
                    if st.session_state.get("focused_pc_map_key") != row_key or get_data_level() != "usuarios":
                        set_data_level("usuarios", pc_key=row_key)
                        st.session_state.selected_user_map_key = ""
                        st.rerun()

                with st.expander("Datos completos de PCs", expanded=False):
                    st.dataframe(pc_summary_rows, width="stretch", hide_index=True)
        else:
            st.info("Todavia no hay PCs detectadas. Usa Detectar / actualizar computadoras.")

        work_rows = [
            {
                "ip": item.get("ip", ""),
                "equipo": item.get("equipo", ""),
                "usuario_activo": item.get("usuario_activo", ""),
                "programa_activo": item.get("programa_activo", ""),
                "ventana_activa": item.get("ventana_activa", ""),
                "programas_ingenieria": item.get("programas_ingenieria", ""),
                "paginas_visibles": item.get("paginas_visibles", ""),
                "ultimo_reporte": item.get("ultimo_reporte", ""),
                "agente": item.get("agente", ""),
            }
            for item in merged_lan
        ]
        account_activity_rows = [
            {
                "ip": item.get("ip", ""),
                "equipo": item.get("equipo", ""),
                "usuario_activo": item.get("usuario_activo", ""),
                "usuarios_activos": item.get("usuarios_activos", ""),
                "usuarios_inactivos": item.get("usuarios_inactivos", ""),
                "cuentas_locales_activas": item.get("cuentas_locales_activas", ""),
                "cuentas_locales_inactivas": item.get("cuentas_locales_inactivas", ""),
                "cuentas_locales_total": item.get("cuentas_locales_total", ""),
                "actividad_cuenta_local": item.get("actividad_cuenta_local", ""),
                "ultimo_inicio_sesion_local": item.get("ultimo_inicio_sesion_local", ""),
                "agente": item.get("agente", ""),
            }
            for item in merged_lan
        ]
        if not focused_pc:
            with st.expander("Ver tablas tecnicas completas", expanded=False):
                st.write("Trabajo actual por PC:")
                st.dataframe(work_rows, width="stretch")
                if engineering_apps:
                    st.caption(f"Programas de ingenieria detectados: {', '.join(engineering_apps)}")

                st.write("Computadoras detectadas y usuarios reportados:")
                st.dataframe(merged_lan, width="stretch")

                st.write("Actividad de cuentas locales por PC:")
                st.dataframe(account_activity_rows, width="stretch")
    else:
        st.info("Aun no se ha ejecutado la deteccion de computadoras activas y ningun agente ha reportado.")

    if not focused_pc:
        with st.expander("Diagnostico y administracion avanzada", expanded=False):
            render_managed_computers_admin(merged_lan)

            render_panel_title("Actividad de computadoras")
            st.dataframe(activity, width="stretch")

            render_panel_title("Computadoras con agente")
            st.dataframe(agents, width="stretch")

            st.caption(
                "Sugerencia de agente por PC: WATCH_PATHS=Z:\\Proyectos;D:\\Trabajo\\Expedientes y luego "
                "ejecutar python pc_activity_agent.py desde la carpeta LUNA"
            )


def split_share_root(raw_path, fallback_host=""):
    path = str(raw_path or "").strip()
    if path.startswith("\\\\"):
        parts = [part for part in path.split("\\") if part]
        host = parts[0] if parts else fallback_host
        if len(parts) >= 2:
            return host, f"\\\\{parts[0]}\\{parts[1]}"
        return host, path
    return fallback_host, path


def share_root_name(root_path, fallback_name=""):
    host, root = split_share_root(root_path)
    if host and root.startswith("\\\\"):
        parts = [part for part in root.split("\\") if part]
        if len(parts) >= 2:
            return f"{host}-{parts[1]}"
    return fallback_name or root_path or "Compartido"


def source_depth_label(depth):
    try:
        depth_value = int(depth)
    except (TypeError, ValueError):
        return "-"
    if depth_value >= 999:
        return "sin limite"
    return str(depth_value)


def extension_readability_label(extension: str) -> str:
    suffix = str(extension or "").strip().lower()
    if suffix and not suffix.startswith("."):
        suffix = f".{suffix}"
    if suffix in {".pdf", ".doc", ".docx", ".txt", ".csv"}:
        return "legible"
    if suffix in {".xls", ".xlsx", ".xlsm"}:
        return "tabla legible"
    if suffix in {".jpg", ".jpeg", ".png"}:
        return "imagen"
    if suffix in {".dwg", ".dxf"}:
        return "abrir en CAD"
    if suffix in {".ifc"}:
        return "abrir BIM"
    if suffix in {".rvt", ".rfa"}:
        return "abrir Revit"
    if suffix in {".zip", ".rar", ".7z"}:
        return "comprimido"
    if suffix in {".bak", ".s2k", ".f2k", ".edb"}:
        return "requiere app"
    return "sin lectura"


def build_shared_root_rows(detected_shares, sources):
    indexed = {}

    def ensure_row(root_path, host=""):
        root_path = str(root_path or "").strip()
        host = str(host or "").strip()
        if not root_path:
            return None
        row_host, row_root = split_share_root(root_path, fallback_host=host)
        key = row_root.lower()
        if key not in indexed:
            indexed[key] = {
                "IP / host": row_host or "ruta local",
                "Raiz compartida": row_root,
                "Estado": "detectado",
                "Fijo": "no",
                "Origen": set(),
                "Profundidad": "-",
                "Ultimo escaneo": "-",
                "_source_id": None,
            }
        return indexed[key]

    for share in detected_shares or []:
        row = ensure_row(share.get("ruta"), share.get("host"))
        if not row:
            continue
        row["Estado"] = "detectado"
        row["Origen"].add(share.get("origen") or "red")

    for source in sources or []:
        row = ensure_row(source.get("ruta"))
        if not row:
            continue
        row["Estado"] = "fijo activo" if source.get("activo") else "fijo pausado"
        row["Fijo"] = "si"
        row["Origen"].add("fuente registrada")
        row["Profundidad"] = source_depth_label(source.get("max_depth"))
        row["Ultimo escaneo"] = str(source.get("last_scan_at") or "-")
        row["_source_id"] = source.get("id")

    rows = []
    for row in indexed.values():
        visible_row = {key: value for key, value in row.items() if not key.startswith("_")}
        visible_row["Origen"] = ", ".join(sorted(row["Origen"])) or "-"
        visible_row["_source_id"] = row.get("_source_id")
        rows.append(visible_row)
    return sorted(rows, key=lambda item: (item["Fijo"] != "si", item["IP / host"], item["Raiz compartida"]))


def count_documents_under_root(documents, root_path):
    root_text = str(root_path or "").strip().lower().rstrip("\\/")
    if not root_text:
        return 0
    return sum(
        1
        for document in documents or []
        if str(document.get("ruta") or "").strip().lower().startswith(root_text)
    )


def documents_under_root(documents, root_path):
    root_text = str(root_path or "").strip().lower().rstrip("\\/")
    if not root_text:
        return []
    return [
        document
        for document in documents or []
        if str(document.get("ruta") or "").strip().lower().startswith(root_text)
    ]


def shared_root_label(host, root_path):
    root_text = str(root_path or "").strip()
    parts = [part for part in root_text.split("\\") if part]
    share_name = parts[1] if len(parts) >= 2 else (Path(root_text).name if root_text else "sin raiz")
    return share_name


def summarize_shared_ip_group(ip, rows):
    rows = sorted(rows, key=lambda item: (str(item.get("_compartido") or "").lower(), str(item.get("_ruta_raiz") or "").lower()))
    fixed_count = sum(1 for row in rows if row.get("Fijo") == "si")
    files_count = sum(safe_metric_count(row.get("Archivos")) for row in rows)
    state_values = [str(row.get("Estado") or "") for row in rows]
    if any("fijo activo" in state.lower() for state in state_values):
        state = "fijo activo"
    elif any("detectado" in state.lower() for state in state_values):
        state = "detectado"
    elif any("pausado" in state.lower() for state in state_values):
        state = "fijo pausado"
    else:
        state = state_values[0] if state_values else "-"
    origins = sorted(
        {
            origin.strip()
            for row in rows
            for origin in str(row.get("Origen") or "").split(",")
            if origin.strip() and origin.strip() != "-"
        }
    )
    return {
        "IP": ip or "ruta local",
        "Compartidos": len(rows),
        "Fijos": fixed_count,
        "Archivos": files_count,
        "Estado": state,
        "Origen": ", ".join(origins) or "-",
        "_rows": rows,
    }


def render_shared_root_documents(selected_ip, selected_root, documents):
    selected_documents = documents_under_root(documents, selected_root["_ruta_raiz"])
    render_panel_title(f"Trabajos de {selected_ip} / {selected_root['_compartido']}")
    render_study_stat_strip(
        [
            ("Estado", selected_root.get("Estado") or "-"),
            ("Fijo", selected_root.get("Fijo") or "-"),
            ("Profundidad", selected_root.get("Profundidad") or "-"),
            ("Archivos", len(selected_documents)),
        ]
    )
    st.caption("Ruta raiz fija")
    st.code(selected_root["_ruta_raiz"], language="text")

    if selected_documents:
        work_rows = [
            {
                "Trabajo / archivo": document.get("nombre_archivo") or Path(document.get("ruta") or "").name,
                "Proyecto": document.get("proyecto") or "sin proyecto",
                "Tipo": document.get("extension") or "",
                "Lectura": extension_readability_label(document.get("extension")),
                "Modificado": str(document.get("modified_at") or ""),
                "Ruta completa": document.get("ruta") or "",
            }
            for document in selected_documents
        ]
        st.dataframe(
            work_rows,
            width="stretch",
            hide_index=True,
            column_config={
                "Trabajo / archivo": st.column_config.TextColumn("Trabajo / archivo", width="large"),
                "Proyecto": st.column_config.TextColumn("Proyecto", width="medium"),
                "Tipo": st.column_config.TextColumn("Tipo", width="small"),
                "Lectura": st.column_config.TextColumn("Lectura", width="small"),
                "Modificado": st.column_config.TextColumn("Modificado", width="medium"),
                "Ruta completa": st.column_config.TextColumn("Ruta completa", width="large"),
            },
        )
    else:
        st.info("Esta raiz ya esta fija, pero aun no tiene archivos leidos.")
        action_cols = st.columns([1, 1, 3])
        source_id = selected_root.get("_source_id")
        if source_id:
            if action_cols[0].button("Escanear esta raiz", use_container_width=True, key=f"btn_scan_share_root_{source_id}"):
                try:
                    with st.spinner("Leyendo trabajos de esta raiz compartida..."):
                        result = scan_sources([source_id])[0]
                    st.success(f"Escaneo completado. Archivos detectados: {result['documents_found']}.")
                    st.rerun()
                except (psycopg.Error, ValueError, FileNotFoundError, OSError) as exc:
                    st.error("No se pudo leer esta raiz compartida.")
                    st.code(str(exc))
        else:
            if action_cols[0].button("Fijar y escanear", use_container_width=True, key=f"btn_fix_scan_share_root_{stable_ui_key(selected_root['_ruta_raiz'])}"):
                try:
                    with get_conn() as conn:
                        source_id = upsert_network_source(
                            conn,
                            selected_root.get("_compartido") or selected_root["_ruta_raiz"],
                            selected_root["_ruta_raiz"],
                            max_depth=4,
                        )
                    with st.spinner("Leyendo trabajos de esta raiz compartida..."):
                        result = scan_sources([source_id])[0]
                    st.success(f"Raiz fija y escaneada. Archivos detectados: {result['documents_found']}.")
                    st.rerun()
                except (psycopg.Error, ValueError, FileNotFoundError, OSError) as exc:
                    st.error("No se pudo fijar o leer esta raiz compartida.")
                    st.code(str(exc))
        if action_cols[1].button("Volver a compartidos", use_container_width=True, key=f"btn_empty_root_back_{stable_ui_key(selected_root['_ruta_raiz'])}"):
            st.session_state.selected_share_root = ""
            st.rerun()


def render_compact_share_metrics(fixed_roots_count, detected_roots_count, active_sources_count, documents_count):
    metric_items = [
        ("Raices fijas", fixed_roots_count),
        ("Detectadas ahora", detected_roots_count),
        ("Fuentes activas", active_sources_count),
        ("Archivos leidos", documents_count),
    ]
    metrics_html = "".join(
        f"""
        <div class="share-compact-metric">
            <div class="share-compact-label">{escape(str(label))}</div>
            <div class="share-compact-value">{escape(str(value))}</div>
        </div>
        """
        for label, value in metric_items
    )
    st.markdown(
        f"""
        <style>
            .share-compact-metrics {{
                display: grid;
                grid-template-columns: repeat(4, minmax(0, 1fr));
                gap: 0.55rem;
                margin: 0.25rem 0 0.65rem 0;
            }}
            .share-compact-metric {{
                border: 1px solid #263241;
                border-radius: 6px;
                padding: 0.48rem 0.65rem;
                background: rgba(15, 23, 42, 0.42);
            }}
            .share-compact-label {{
                color: #94a3b8;
                font-size: 0.74rem;
                font-weight: 650;
                line-height: 1.1;
            }}
            .share-compact-value {{
                margin-top: 0.12rem;
                color: #f8fafc;
                font-size: 0.98rem;
                font-weight: 750;
                line-height: 1.1;
            }}
            @media (max-width: 760px) {{
                .share-compact-metrics {{
                    grid-template-columns: repeat(2, minmax(0, 1fr));
                }}
            }}
        </style>
        <div class="share-compact-metrics">{metrics_html}</div>
        """,
        unsafe_allow_html=True,
    )


def fix_detected_share_roots(detected_shares, scan_after=False):
    registered_ids = []
    seen_roots = set()
    with get_conn() as conn:
        for share in detected_shares or []:
            host, root = split_share_root(share.get("ruta"), fallback_host=share.get("host"))
            if not root:
                continue
            root_key = root.lower()
            if root_key in seen_roots:
                continue
            seen_roots.add(root_key)
            registered_ids.append(
                upsert_network_source(
                    conn,
                    share_root_name(root, share.get("nombre") or host or "Compartido"),
                    root,
                    max_depth=None,
                    activo=True,
                )
            )
    if scan_after and registered_ids:
        scan_sources(registered_ids)
    return registered_ids


def update_active_share_roots_to_unlimited_depth():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE network_sources
                SET max_depth = 999
                WHERE activo = TRUE AND max_depth <> 999;
                """
            )
            updated_count = cur.rowcount
        conn.commit()
    return updated_count


def render_mikrotik_compartidos_panel(mikrotik_network, mikrotik_gateway, mikrotik_lan_prefix, sources, documents):
    sources = list(sources or [])
    documents = list(documents or [])

    if (
        st.session_state.auto_detect_shares
        and not sources
        and not st.session_state.get("detected_shares")
        and not st.session_state.get("auto_share_search_done_in_view")
    ):
        st.session_state.auto_share_search_done_in_view = True
        st.session_state.share_detection_attempted = True
        try:
            with st.spinner("Buscando automaticamente redes compartidas..."):
                load_mikrotik_shares_for_ui(mikrotik_network, mikrotik_gateway, mikrotik_lan_prefix)
                registered_ids = fix_detected_share_roots(st.session_state.get("detected_shares", []))
            if registered_ids:
                with get_conn() as conn:
                    sources = load_network_sources(conn)
        except (psycopg.Error, ValueError, OSError) as exc:
            st.warning("La busqueda automatica de compartidos no pudo completarse.")
            st.code(str(exc))

    in_share_sublevel = bool(st.session_state.get("selected_share_ip") or st.session_state.get("selected_share_root"))
    detect_mikrotik = False
    detect_visible = False
    clear_detection = False
    scan_active = False
    if not in_share_sublevel:
        controls = st.columns([1, 1, 1, 1])
        detect_mikrotik = controls[0].button("Detectar en MikroTik", use_container_width=True, key="btn_mikrotik_shares")
        detect_visible = controls[1].button("Detectar red local", use_container_width=True, key="btn_visible_shares")
        clear_detection = controls[2].button("Limpiar deteccion", use_container_width=True, key="btn_clear_shares")
        scan_active = controls[3].button(
            "Escanear fijos sin limite",
            use_container_width=True,
            disabled=not any(source.get("activo") for source in sources),
            key="btn_scan_all_sources",
        )

    if clear_detection:
        st.session_state.detected_shares = []
        st.session_state.share_detection_attempted = False
        st.session_state.computer_detection_attempted = False
        st.session_state.auto_share_search_done_in_view = False
        st.rerun()

    if detect_mikrotik:
        try:
            with st.spinner("Detectando raices compartidas desde MikroTik..."):
                load_mikrotik_shares_for_ui(mikrotik_network, mikrotik_gateway, mikrotik_lan_prefix)
                registered_ids = fix_detected_share_roots(
                    st.session_state.get("detected_shares", []),
                    scan_after=False,
                )
            if registered_ids:
                st.success(f"Raices compartidas fijas actualizadas: {len(registered_ids)}.")
                with get_conn() as conn:
                    sources = load_network_sources(conn)
        except (psycopg.Error, ValueError, OSError) as exc:
            st.error("No se pudieron fijar las raices compartidas detectadas.")
            st.code(str(exc))

    if detect_visible:
        try:
            with st.spinner("Detectando compartidos visibles en la red local..."):
                apply_smb_credentials_for_ui()
                st.session_state.detected_shares = discover_visible_network_shares(max_servers=30)
                st.session_state.share_detection_attempted = True
                registered_ids = fix_detected_share_roots(
                    st.session_state.detected_shares,
                    scan_after=False,
                )
            if registered_ids:
                st.success(f"Raices compartidas fijas actualizadas: {len(registered_ids)}.")
                with get_conn() as conn:
                    sources = load_network_sources(conn)
            else:
                st.info("No se detectaron raices compartidas visibles en este momento.")
        except (psycopg.Error, ValueError, OSError) as exc:
            st.error("No se pudieron fijar las raices compartidas visibles.")
            st.code(str(exc))

    if scan_active:
        try:
            active_source_ids = [source["id"] for source in sources if source.get("activo")]
            job = start_network_scan_job(active_source_ids, "todas las raices fijas con profundidad sin limite")
            st.success(f"Escaneo iniciado en segundo plano: {job['label']}.")
            st.rerun()
        except (psycopg.Error, ValueError, FileNotFoundError, OSError) as exc:
            st.error("No se pudo completar el escaneo.")
            st.code(str(exc))

    if not in_share_sublevel:
        render_network_scan_job_status()

    detected_shares = st.session_state.get("detected_shares", [])
    active_sources = [source for source in sources if source.get("activo")]
    root_rows = build_shared_root_rows(detected_shares, sources)
    fixed_roots = [row for row in root_rows if row["Fijo"] == "si"]
    detected_roots = [row for row in root_rows if row["Estado"] == "detectado"]

    if not in_share_sublevel:
        render_compact_share_metrics(
            len(fixed_roots),
            len(detected_roots),
            len(active_sources),
            len(documents),
        )

    root_display_rows = [
        {
            "IP": row.get("IP / host", ""),
            "Estado": row.get("Estado", ""),
            "Fijo": row.get("Fijo", ""),
            "Origen": row.get("Origen", ""),
            "Profundidad": row.get("Profundidad", ""),
            "Archivos": count_documents_under_root(documents, row.get("Raiz compartida", "")),
            "Ultimo escaneo": row.get("Ultimo escaneo", ""),
            "_source_id": row.get("_source_id"),
            "_compartido": shared_root_label(row.get("IP / host", ""), row.get("Raiz compartida", "")),
            "_ruta_raiz": row.get("Raiz compartida", ""),
        }
        for row in root_rows
    ]

    grouped_by_ip_all = {}
    for row in root_display_rows:
        grouped_by_ip_all.setdefault(row.get("IP") or "ruta local", []).append(row)
    all_ip_groups = [
        summarize_shared_ip_group(ip, rows)
        for ip, rows in sorted(grouped_by_ip_all.items(), key=lambda item: item[0])
    ]

    selected_share_ip = st.session_state.get("selected_share_ip", "")
    selected_share_root = st.session_state.get("selected_share_root", "")
    selected_ip_group = next((group for group in all_ip_groups if group["IP"] == selected_share_ip), None)
    if selected_share_ip and not selected_ip_group:
        st.session_state.selected_share_ip = ""
        st.session_state.selected_share_root = ""
        selected_share_ip = ""
        selected_share_root = ""

    selected_root = None
    if selected_ip_group and selected_share_root:
        selected_root = next((row for row in selected_ip_group["_rows"] if row.get("_ruta_raiz") == selected_share_root), None)
        if not selected_root:
            st.session_state.selected_share_root = ""
            selected_share_root = ""

    if selected_ip_group and selected_root:
        selected_source_id = selected_root.get("_source_id")
        auto_scan_key = f"auto_scanned_share_root_{selected_source_id or stable_ui_key(selected_root.get('_ruta_raiz'))}"
        if (
            safe_metric_count(selected_root.get("Archivos")) == 0
            and selected_source_id
            and not st.session_state.get(auto_scan_key)
        ):
            st.session_state[auto_scan_key] = True
            try:
                with st.spinner("Leyendo archivos del compartido seleccionado..."):
                    scan_sources([selected_source_id])
                st.rerun()
            except (psycopg.Error, ValueError, FileNotFoundError, OSError) as exc:
                st.warning("No se pudo leer automaticamente este compartido.")
                st.code(str(exc))

        nav_cols = st.columns([1, 1, 3])
        if nav_cols[0].button("Volver a compartidos", use_container_width=True, key="btn_back_share_roots"):
            st.session_state.selected_share_root = ""
            st.rerun()
        if nav_cols[1].button("Volver a IPs", use_container_width=True, key="btn_back_share_ips_from_detail"):
            st.session_state.selected_share_ip = ""
            st.session_state.selected_share_root = ""
            st.rerun()
        render_shared_root_documents(selected_ip_group["IP"], selected_root, documents)

    elif selected_ip_group:
        nav_cols = st.columns([1, 3])
        if nav_cols[0].button("Volver a IPs", use_container_width=True, key="btn_back_share_ips"):
            st.session_state.selected_share_ip = ""
            st.session_state.selected_share_root = ""
            st.rerun()
        shared_roots = selected_ip_group["_rows"]
        ip_source_ids = [row.get("_source_id") for row in shared_roots if row.get("_source_id")]
        if nav_cols[1].button(
            "Actualizar esta IP sin limite",
            use_container_width=True,
            disabled=not ip_source_ids,
            key=f"btn_update_share_ip_{stable_ui_key(selected_ip_group['IP'])}",
        ):
            try:
                job = start_network_scan_job(ip_source_ids, f"IP {selected_ip_group['IP']} con profundidad sin limite")
                st.success(f"Escaneo iniciado en segundo plano: {job['label']}.")
                st.rerun()
            except (ValueError, OSError) as exc:
                st.error("No se pudo iniciar el escaneo de esta IP.")
                st.code(str(exc))
        render_network_scan_job_status()
        st.markdown(f"**Compartidos de {selected_ip_group['IP']}**")
        st.caption("Selecciona un compartido para ver su ruta, estado y trabajos.")
        root_detail_rows = [
            {
                "Compartido": row.get("_compartido") or "sin nombre",
                "Archivos": row.get("Archivos") or 0,
            }
            for row in shared_roots
        ]
        root_detail_selection = st.dataframe(
            root_detail_rows,
            width="stretch",
            hide_index=True,
            on_select="rerun",
            selection_mode="single-row",
            key=f"share_root_detail_table_{stable_ui_key(selected_ip_group['IP'])}",
            column_config={
                "Compartido": st.column_config.TextColumn("Compartido", width="medium"),
                "Archivos": st.column_config.NumberColumn("Archivos", width="small"),
            },
        )
        selected_root_indexes = getattr(root_detail_selection.selection, "rows", []) if root_detail_selection else []
        if selected_root_indexes:
            selected_root = shared_roots[selected_root_indexes[0]]
            st.session_state.selected_share_root = selected_root.get("_ruta_raiz") or ""
            st.rerun()

    else:
        origins = sorted(
            {
                origin.strip()
                for row in root_display_rows
                for origin in str(row.get("Origen") or "").split(",")
                if origin.strip() and origin.strip() != "-"
            }
        )
        state_options = ["Todos", "Fijas", "Detectadas", "Pausadas"]
        origin_options = ["Todos"] + origins
        if st.session_state.get("share_root_state_filter") not in state_options:
            st.session_state.share_root_state_filter = "Todos"
        if st.session_state.get("share_root_origin_filter") not in origin_options:
            st.session_state.share_root_origin_filter = "Todos"
        filter_cols = st.columns([2, 1, 1])
        share_query = filter_cols[0].text_input(
            "Buscar en compartidos",
            placeholder="IP, servidor, raiz, origen o estado",
            key="share_root_search",
        ).strip().lower()
        state_filter = filter_cols[1].selectbox(
            "Estado",
            state_options,
            key="share_root_state_filter",
        )
        origin_filter = filter_cols[2].selectbox(
            "Origen",
            origin_options,
            key="share_root_origin_filter",
        )

        filtered_share_rows = []
        for row in root_display_rows:
            search_text = " ".join(str(value or "") for value in row.values()).lower()
            if share_query and share_query not in search_text:
                continue
            state_text = str(row.get("Estado") or "").lower()
            if state_filter == "Fijas" and row.get("Fijo") != "si":
                continue
            if state_filter == "Detectadas" and "detectado" not in state_text:
                continue
            if state_filter == "Pausadas" and "pausado" not in state_text:
                continue
            if origin_filter != "Todos" and origin_filter.lower() not in str(row.get("Origen") or "").lower():
                continue
            filtered_share_rows.append(row)

        grouped_by_ip = {}
        for row in filtered_share_rows:
            grouped_by_ip.setdefault(row.get("IP") or "ruta local", []).append(row)
        shared_ip_groups = [
            summarize_shared_ip_group(ip, rows)
            for ip, rows in sorted(grouped_by_ip.items(), key=lambda item: item[0])
        ]
        visible_ip_rows = [
            {key: value for key, value in row.items() if not key.startswith("_")}
            for row in shared_ip_groups
        ]

        st.caption(f"{len(visible_ip_rows)} IP(s). {len(filtered_share_rows)} raiz/raices compartidas en el subnivel.")
        share_action_cols = st.columns([1, 1, 2])
        with share_action_cols[0]:
            render_csv_download(
                "Exportar vista",
                visible_ip_rows,
                "luna_compartidos_filtrados.csv",
                key="download_share_roots_filtered",
            )
        share_action_cols[1].button(
            "Limpiar filtros",
            use_container_width=True,
            key="btn_clear_share_root_filters",
            on_click=clear_share_root_filters,
        )
        filtered_source_ids = sorted(
            {
                int(row.get("_source_id"))
                for row in filtered_share_rows
                if row.get("_source_id")
            }
        )
        if share_action_cols[2].button(
            "Actualizar vista sin limite",
            use_container_width=True,
            disabled=not filtered_source_ids,
            key="btn_update_share_depth_unlimited",
        ):
            try:
                job = start_network_scan_job(filtered_source_ids, "vista filtrada de compartidos con profundidad sin limite")
                st.success(f"Escaneo iniciado en segundo plano: {job['label']}.")
                st.rerun()
            except (ValueError, OSError) as exc:
                st.error("No se pudo iniciar el escaneo de la vista filtrada.")
                st.code(str(exc))

        if shared_ip_groups:
            share_ip_selection = st.dataframe(
                visible_ip_rows,
                width="stretch",
                hide_index=True,
                on_select="rerun",
                selection_mode="single-row",
                key="share_roots_selection_table",
                column_config={
                    "IP": st.column_config.TextColumn("IP", width="small"),
                    "Compartidos": st.column_config.NumberColumn("Compartidos", width="small"),
                    "Fijos": st.column_config.NumberColumn("Fijos", width="small"),
                    "Archivos": st.column_config.NumberColumn("Archivos", width="small"),
                    "Estado": st.column_config.TextColumn("Estado", width="small"),
                    "Origen": st.column_config.TextColumn("Origen", width="medium"),
                },
            )
            selected_ip_indexes = getattr(share_ip_selection.selection, "rows", []) if share_ip_selection else []
            if selected_ip_indexes:
                selected_ip_group = shared_ip_groups[selected_ip_indexes[0]]
                st.session_state.selected_share_ip = selected_ip_group["IP"]
                st.session_state.selected_share_root = ""
                st.rerun()
        elif root_display_rows:
            st.warning("No hay compartidos con esos filtros. Limpia filtros o cambia la busqueda.")
        else:
            st.info("Aun no hay raices compartidas fijas. Usa detectar para registrar las rutas raiz de la red.")

    if not in_share_sublevel:
        with st.expander("Opciones de lectura y credenciales SMB", expanded=False):
            option_cols = st.columns(2)
            st.session_state.auto_detect_shares = option_cols[0].checkbox(
                "Detectar automaticamente desde MikroTik",
                value=st.session_state.auto_detect_shares,
                key="auto_detect_shares_panel",
            )
            st.session_state.auto_scan_after_register = option_cols[1].checkbox(
                "Escanear raiz manual al fijarla",
                value=st.session_state.auto_scan_after_register,
                key="auto_scan_after_register_panel",
            )
            st.text_input(
                "Usuario SMB",
                key="smb_user",
                placeholder="DOMINIO\\usuario o usuario",
            )
            st.text_input(
                "Clave SMB",
                type="password",
                key="smb_password",
            )
            st.caption("Usa rutas raiz UNC como \\\\172.16.10.11\\Compartido.")

        with st.expander("Agregar raiz compartida manualmente", expanded=False):
            with st.form("network_source_form"):
                source_name = st.text_input("Nombre", placeholder="Servidor de proyectos")
                source_path = st.text_input("Ruta raiz", placeholder="\\\\172.16.10.11\\Proyectos")
                depth_mode = st.radio("Profundidad", ["Recomendada", "Avanzada", "Sin limite"], horizontal=True)
                if depth_mode == "Recomendada":
                    max_depth = 4
                elif depth_mode == "Avanzada":
                    max_depth = int(st.number_input("Profundidad maxima", min_value=1, max_value=100, value=8))
                else:
                    max_depth = None
                save_source = st.form_submit_button("Fijar raiz compartida")

            if save_source:
                if not source_name.strip() or not source_path.strip():
                    st.error("Completa el nombre y la ruta raiz.")
                else:
                    try:
                        _, root_path = split_share_root(source_path)
                        with get_conn() as conn:
                            source_id = upsert_network_source(conn, source_name, root_path, max_depth=max_depth)
                        st.success(f"Raiz compartida fija registrada: {source_id}.")
                        if st.session_state.auto_scan_after_register:
                            with st.spinner("Escaneando la raiz compartida..."):
                                result = scan_sources([source_id])[0]
                            st.info(f"Escaneo completado: {result['documents_found']} archivos detectados.")
                    except (psycopg.Error, ValueError, OSError) as exc:
                        st.error("No se pudo registrar la raiz compartida.")
                        st.code(str(exc))

        current_project = (st.session_state.proyecto_nombre or "").strip().lower()
        filtered_documents = [
            document
            for document in documents
            if not current_project
            or (document.get("proyecto") or "").strip().lower() == current_project
            or current_project in (document.get("ruta") or "").lower()
        ]

        with st.expander("Detalle tecnico de fuentes y archivos", expanded=False):
            st.markdown("**Fuentes fijas**")
            st.dataframe(sources, width="stretch", hide_index=True)
            st.markdown("**Archivos leidos**")
            technical_document_rows = [
                {
                    **document,
                    "lectura": extension_readability_label(document.get("extension")),
                }
                for document in (filtered_documents or documents)
            ]
            st.dataframe(technical_document_rows, width="stretch", hide_index=True)


def render_redlocal_home(mikrotik_gateway, mikrotik_network, summary, sources=None):
    red_value = mikrotik_network["red"] if mikrotik_network else "-"
    sources = list(sources or [])
    detected_roots = build_shared_root_rows(st.session_state.get("detected_shares", []), [])
    fixed_sources = [source for source in sources if source.get("activo")]
    pcs_href = build_study_route_href("pcs")
    shares_href = build_study_route_href("compartidos")
    st.markdown(
        """
        <style>
            .redlocal-panel {
                margin: 0.25rem 0 0.65rem 0;
                padding: 0.75rem 0.85rem;
                border: 1px solid #263241;
                border-radius: 6px;
                background: rgba(15, 23, 42, 0.55);
            }
            .redlocal-metrics {
                display: grid;
                grid-template-columns: repeat(5, minmax(0, 1fr));
                gap: 0.75rem;
                margin-bottom: 0.75rem;
            }
            .redlocal-metric-label {
                color: #94a3b8;
                font-size: 0.78rem;
                font-weight: 650;
                line-height: 1.15;
            }
            .redlocal-metric-value {
                color: #f8fafc;
                font-size: 0.92rem;
                font-weight: 750;
                line-height: 1.25;
                word-break: break-word;
            }
            .redlocal-actions {
                display: grid;
                grid-template-columns: repeat(2, minmax(0, 1fr));
                gap: 0.75rem;
            }
            .redlocal-action {
                display: block;
                padding: 0.55rem 0.75rem;
                border: 1px solid #334155;
                border-radius: 6px;
                color: #f8fafc !important;
                text-align: center;
                text-decoration: none !important;
                font-weight: 750;
                background: rgba(2, 6, 23, 0.35);
            }
            .redlocal-action:hover {
                border-color: #22c55e;
                background: rgba(34, 197, 94, 0.12);
            }
        </style>
        """
        + f"""
        <div class="redlocal-panel">
            <div class="redlocal-metrics">
                <div><div class="redlocal-metric-label">Gateway</div><div class="redlocal-metric-value">{escape(str(mikrotik_gateway or "-"))}</div></div>
                <div><div class="redlocal-metric-label">Red local</div><div class="redlocal-metric-value">{escape(str(red_value))}</div></div>
                <div><div class="redlocal-metric-label">Compartidos fijos</div><div class="redlocal-metric-value">{escape(str(len(fixed_sources)))}</div></div>
                <div><div class="redlocal-metric-label">Raices detectadas</div><div class="redlocal-metric-value">{escape(str(len(detected_roots)))}</div></div>
                <div><div class="redlocal-metric-label">Archivos leidos</div><div class="redlocal-metric-value">{escape(str(summary["active_documents"]))}</div></div>
                <div><div class="redlocal-metric-label">PCs activas</div><div class="redlocal-metric-value">{escape(str(summary["live_agents"]))}</div></div>
            </div>
            <div class="redlocal-actions">
                <a class="redlocal-action" target="_self" href="{escape(pcs_href, quote=True)}">Computadoras</a>
                <a class="redlocal-action" target="_self" href="{escape(shares_href, quote=True)}">Compartidos</a>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    with st.expander("Configurar MikroTik", expanded=False):
        mikrotik_cols = st.columns([2, 1])
        mikrotik_cols[0].text_input(
            "Gateway MikroTik",
            key="mikrotik_gateway",
            help="IP del router MikroTik que da acceso a la red local.",
        )
        mikrotik_cols[1].number_input(
            "Prefijo CIDR",
            min_value=24,
            max_value=30,
            step=1,
            key="mikrotik_lan_prefix",
            help="Para 172.16.10.1 normalmente se usa /24, es decir 172.16.10.0/24.",
        )


