from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path

import psycopg
import streamlit as st

from app.core.auth import get_conn
from luna.monitoring import (
    discover_local_ipv4_networks,
    discover_mikrotik_api_computers,
    discover_mikrotik_api_networks,
    discover_mikrotik_lan_computers,
    discover_visible_network_shares,
    ingest_network_source,
    load_managed_computers,
    upsert_managed_computers,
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

    return discover_mikrotik_lan_computers(
        gateway_ip,
        prefix_length,
        max_hosts=254,
    )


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


def safe_metric_count(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def data_editor_records(edited_rows):
    if hasattr(edited_rows, "to_dict"):
        return edited_rows.to_dict("records")
    return list(edited_rows or [])


def split_user_list(value):
    if not value or value in {"Sin agente", "No reportado", "Sin reporte"}:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item.strip() for item in str(value).split(",") if item.strip()]


def user_compare_key(value):
    return str(value or "").strip().lower()


def pc_compare_keys(row):
    ip_address = str((row or {}).get("ip") or "").strip()
    raw_names = [
        (row or {}).get("pc"),
        (row or {}).get("equipo"),
        (row or {}).get("host_name"),
        (row or {}).get("host-name"),
    ]
    names = {
        user_compare_key(name)
        for name in raw_names
        if user_compare_key(name)
    }
    if ip_address:
        names.add(user_compare_key(ip_address))
        names.add(user_compare_key(f"PC {ip_address}"))
    return names


def add_user_once(rows, seen, user_name, session_state, source):
    clean_name = str(user_name or "").strip()
    if not clean_name:
        return
    key = user_compare_key(clean_name)
    if key in seen:
        return
    seen.add(key)
    rows.append(
        {
            "usuario": clean_name,
            "sesion": session_state,
            "origen_usuario": source,
        }
    )


def get_activity_users_for_pc(computer, activity):
    activity_keys = pc_compare_keys(computer)
    if not activity_keys:
        return []

    recent_events = sorted(
        list(activity or []),
        key=lambda item: str(item.get("event_at") or ""),
        reverse=True,
    )
    users = []
    seen = set()
    active_user_key = user_compare_key(computer.get("usuario_activo"))
    for event in recent_events:
        event_pc_key = user_compare_key(event.get("equipo"))
        user_name = (event.get("usuario_pc") or "").strip()
        if not user_name or event_pc_key not in activity_keys:
            continue
        session_state = "activa" if user_compare_key(user_name) == active_user_key and active_user_key else "historial"
        add_user_once(users, seen, user_name, session_state, "historial de actividad")
    return users


def get_pc_user_entries(computer, activity=None):
    active_users = split_user_list(computer.get("usuarios_activos_lista"))
    session_inactive_users = split_user_list(computer.get("usuarios_inactivos_lista"))
    local_enabled_accounts = split_user_list(computer.get("cuentas_locales_activas_lista"))
    local_disabled_accounts = split_user_list(computer.get("cuentas_locales_inactivas_lista"))

    if not active_users and computer.get("usuario_activo") not in {"", "Sin agente", "No reportado", "Sin reporte"}:
        active_users = split_user_list(computer.get("usuario_activo"))

    rows = []
    seen = set()
    for user_name in active_users:
        add_user_once(rows, seen, user_name, "activa", "sesion abierta")
    for user_name in session_inactive_users:
        add_user_once(rows, seen, user_name, "inactiva", "sesion sin actividad")
    for user_name in local_enabled_accounts:
        add_user_once(rows, seen, user_name, "local", "cuenta local habilitada")
    for user_name in local_disabled_accounts:
        add_user_once(rows, seen, user_name, "deshabilitada", "cuenta local deshabilitada")
    for activity_user in get_activity_users_for_pc(computer, activity):
        add_user_once(
            rows,
            seen,
            activity_user.get("usuario"),
            activity_user.get("sesion"),
            activity_user.get("origen_usuario"),
        )

    return rows


def build_user_pc_map(merged_lan, activity):
    activity_by_key = {}
    for event in activity or []:
        user_name = (event.get("usuario_pc") or "").strip()
        computer_name = (event.get("equipo") or "").strip()
        if not user_name and not computer_name:
            continue
        key = (computer_name.lower(), user_name.lower())
        activity_by_key.setdefault(key, []).append(event)

    rows = []
    seen = set()
    for computer in merged_lan or []:
        computer_name = (computer.get("equipo") or "").strip()
        ip_address = (computer.get("ip") or "").strip()
        display_name = computer_name or f"PC {ip_address or 'sin IP'}"
        user_entries = get_pc_user_entries(computer, activity)
        users_on_pc = len(user_entries)

        for user_entry in user_entries:
            user_name = user_entry["usuario"]
            session_state = user_entry["sesion"]
            user_is_active = session_state == "activa"
            key = (computer_name.lower(), ip_address, user_name.lower(), session_state)
            if key in seen:
                continue
            seen.add(key)
            recent_events = activity_by_key.get((computer_name.lower(), user_name.lower()), [])
            last_event = recent_events[0] if recent_events else {}
            rows.append(
                {
                    "usuario": user_name,
                    "pc": display_name,
                    "ip": ip_address,
                    "usuarios_en_pc": users_on_pc,
                    "sesion": session_state,
                    "origen_usuario": user_entry["origen_usuario"],
                    "agente": computer.get("agente", ""),
                    "actividad_actual": computer.get("actividad_actual", ""),
                    "programa_activo": computer.get("programa_activo", ""),
                    "ventana_activa": computer.get("ventana_activa", ""),
                    "paginas_visibles": computer.get("paginas_visibles", "") if user_is_active else "",
                    "paginas_visibles_lista": computer.get("paginas_visibles_lista", []) if user_is_active else [],
                    "navegadores_ventanas_lista": computer.get("navegadores_ventanas_lista", []) if user_is_active else [],
                    "ventanas_visibles_lista": computer.get("ventanas_visibles_lista", []) if user_is_active else [],
                    "contenido_actual_lista": computer.get("contenido_actual_lista", []) if user_is_active else [],
                    "ultimo_reporte": computer.get("ultimo_reporte", ""),
                    "eventos_archivo": len(recent_events),
                    "ultima_accion": last_event.get("accion", ""),
                    "ultimo_proyecto": last_event.get("proyecto", ""),
                    "ultimo_archivo": Path(last_event.get("ruta_archivo", "")).name if last_event.get("ruta_archivo") else "",
                }
            )

    return sorted(rows, key=lambda item: (item["ip"], item["pc"].lower(), item["usuario"].lower(), item["sesion"]))


def build_pc_user_summary(merged_lan, user_map_rows):
    events_by_pc = {}
    users_by_pc = {}
    for row in user_map_rows:
        key = (row.get("ip", ""), row.get("pc", ""))
        events_by_pc[key] = events_by_pc.get(key, 0) + safe_metric_count(row.get("eventos_archivo"))
        users_by_pc.setdefault(key, []).append(row)

    summaries = []
    seen = set()
    for computer in merged_lan or []:
        ip_address = (computer.get("ip") or "").strip()
        computer_name = (computer.get("equipo") or "").strip() or f"PC {ip_address or 'sin IP'}"
        key = (ip_address, computer_name)
        if key in seen:
            continue
        seen.add(key)

        user_entries = users_by_pc.get(key) or get_pc_user_entries(computer)
        users_on_pc = len(user_entries)
        active_users = [row for row in user_entries if row.get("sesion") == "activa"]
        inactive_users = [
            row for row in user_entries if row.get("sesion") in {"inactiva", "local", "deshabilitada"}
        ]
        known_users = ", ".join(row.get("usuario") or "" for row in user_entries if row.get("usuario")) or "Sin reporte"
        has_agent_report = computer.get("agente") == "activo"
        users_value = users_on_pc if users_on_pc or has_agent_report else "Sin reporte"
        active_value = len(active_users) if users_on_pc or has_agent_report else "-"
        inactive_value = len(inactive_users) if users_on_pc or has_agent_report else "-"

        summaries.append(
            {
                "ip": ip_address,
                "pc": computer_name,
                "usuarios_en_pc": users_value,
                "usuarios_activos": active_value,
                "usuarios_inactivos": inactive_value,
                "usuarios_lista": known_users,
                "actividad_actual": computer.get("actividad_actual", ""),
                "programa_activo": computer.get("programa_activo", ""),
                "eventos_archivo": events_by_pc.get(key, 0),
                "ultimo_reporte": computer.get("ultimo_reporte", ""),
                "agente": computer.get("agente", ""),
            }
        )

    return sorted(summaries, key=lambda item: (item["ip"], item["pc"].lower()))


def pc_access_key(row):
    return f"{row.get('ip', '')}|{row.get('pc', '')}"


def user_access_key(row):
    return f"{row.get('ip', '')}|{row.get('pc', '')}|{row.get('usuario', '')}|{row.get('sesion', '')}"


def stable_ui_key(value):
    return hashlib.sha1(str(value or "").encode("utf-8")).hexdigest()[:16]


def compact_text(value, limit=90):
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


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
