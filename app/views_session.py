from __future__ import annotations

import os
from html import escape
from typing import Any


STUDY_QUERY_KEYS = (
    "app_section",
    "study_level",
    "study_pc_key",
    "study_user_key",
    "study_share_ip",
    "study_share_root",
)

_ACCESS_LEVEL_LABELS = {
    "admin": "Acceso total",
    "projects": "Solo proyectos",
    "study": "Solo estudio",
}


def _access_level_label(value: str) -> str:
    return _ACCESS_LEVEL_LABELS.get(str(value or "").strip().lower(), "Solo proyectos")


def _allowed_main_sections(st) -> list[str]:
    access_level = str(st.session_state.get("access_level") or "projects").strip().lower()
    if access_level == "study":
        return ["Estudio"]
    if access_level == "projects":
        return ["Proyectos"]
    return ["Proyectos", "Estudio"]


def _set_main_section_query_params(st, section: str) -> None:
    if section == "Estudio":
        if st.query_params.get("app_section", "") != "Estudio":
            st.query_params["app_section"] = "Estudio"
        if not st.query_params.get("study_level", ""):
            st.query_params["study_level"] = "pcs"
        return
    for key in STUDY_QUERY_KEYS:
        if key in st.query_params:
            del st.query_params[key]


def _is_admin_users_panel_open(st) -> bool:
    return str(st.query_params.get("admin_panel", "") or "").strip().lower() == "usuarios"


def _set_admin_users_panel(st, open_panel: bool) -> None:
    if open_panel:
        st.query_params["admin_panel"] = "usuarios"
        return
    if "admin_panel" in st.query_params:
        del st.query_params["admin_panel"]


def _render_login_user_hierarchy_panel(st) -> None:
    with st.container(border=True):
        st.markdown("**Jerarquia de usuarios**")
        role_cols = st.columns(3)
        with role_cols[0]:
            st.caption("Administrador")
            st.markdown("Control total de usuarios, proyectos y estudio.")
        with role_cols[1]:
            st.caption("Proyectos")
            st.markdown("Gestiona proyectos y revisiones sin acceso al panel de usuarios.")
        with role_cols[2]:
            st.caption("Estudio")
            st.markdown("Acceso operativo al modulo de estudio y red local.")
        st.info("Para administrar usuarios, inicia sesion con una cuenta administradora.")


def _render_main_section_switcher(st) -> str:
    options = _allowed_main_sections(st)
    requested_section = "Estudio" if st.query_params.get("app_section", "") == "Estudio" else "Proyectos"
    if requested_section not in options:
        requested_section = options[0]
        _set_main_section_query_params(st, requested_section)

    if len(options) == 1:
        _set_main_section_query_params(st, options[0])
        return options[0]

    requested_index = options.index(requested_section)

    if hasattr(st, "segmented_control"):
        section = st.segmented_control(
            "Seccion",
            options,
            selection_mode="single",
            default=requested_section,
            label_visibility="collapsed",
        )
    else:
        section = st.radio(
            "Seccion",
            options,
            index=requested_index,
            horizontal=True,
            label_visibility="collapsed",
        )

    section = section or requested_section
    if section != requested_section:
        _set_main_section_query_params(st, section)
        st.rerun()

    return section


def _resolve_topbar_back_destination(
    *,
    in_study_section: bool,
    active_block_id: str,
    has_project: bool,
    current_study_level: str,
    selected_share_ip: str,
    selected_share_root: str,
) -> str | None:
    if str(active_block_id or "").strip():
        return "project_blocks"

    if in_study_section:
        if str(selected_share_root or "").strip():
            return "study_share_ip"
        if str(selected_share_ip or "").strip():
            return "study_share_roots"
        if current_study_level == "extraccion":
            return "study_detail"
        if current_study_level == "detalle":
            return "study_users"
        if current_study_level == "usuarios":
            return "study_pcs"
        if current_study_level in {"pcs", "compartidos"}:
            return "study_redlocal"
        return "study_projects"

    if has_project:
        return "project_selector"
    return None


def _set_study_query_params(st, *, level: str, pc_key: str = "", user_key: str = "", share_ip: str = "", share_root: str = "") -> None:
    st.query_params["app_section"] = "Estudio"
    st.query_params["study_level"] = level

    values = {
        "study_pc_key": pc_key,
        "study_user_key": user_key,
        "study_share_ip": share_ip,
        "study_share_root": share_root,
    }
    for key, value in values.items():
        if value:
            st.query_params[key] = value
        elif key in st.query_params:
            del st.query_params[key]


def _resolve_study_topbar_state(st, ctx: dict[str, Any]) -> tuple[str, str, str]:
    query_level = str(st.query_params.get("study_level", "") or "").strip()
    valid_levels = {"redlocal", "pcs", "compartidos", "usuarios", "detalle", "extraccion"}
    if query_level in valid_levels:
        current_level = query_level
    elif "get_data_level" in ctx:
        current_level = ctx["get_data_level"]()
    else:
        current_level = "redlocal"

    query_share_ip = str(st.query_params.get("study_share_ip", "") or "").strip()
    query_share_root = str(st.query_params.get("study_share_root", "") or "").strip()
    selected_share_ip = query_share_ip or str(st.session_state.get("selected_share_ip") or "").strip()
    selected_share_root = query_share_root or str(st.session_state.get("selected_share_root") or "").strip()
    return current_level, selected_share_ip, selected_share_root


def _apply_topbar_back_destination(ctx: dict[str, Any], destination: str) -> None:
    st = ctx["st"]

    if destination == "project_blocks":
        ctx["_sync_active_block_state"]()
        ctx["_clear_active_block"]()
        return

    if destination == "project_selector":
        if ctx["_active_block_id"]():
            ctx["_sync_active_block_state"]()
        ctx["_clear_active_block"]()
        st.session_state.proyecto_id = None
        st.session_state.proyecto_nombre = None
        return

    if destination == "study_share_ip":
        st.session_state.selected_share_root = ""
        _set_study_query_params(
            st,
            level="compartidos",
            share_ip=str(st.session_state.get("selected_share_ip") or ""),
        )
        return

    if destination == "study_share_roots":
        st.session_state.selected_share_ip = ""
        st.session_state.selected_share_root = ""
        _set_study_query_params(st, level="compartidos")
        return

    if destination == "study_detail":
        pc_key = str(st.session_state.get("focused_pc_map_key") or "")
        user_key = str(st.session_state.get("focused_user_map_key") or "")
        ctx["set_data_level"]("detalle", pc_key=pc_key, user_key=user_key)
        _set_study_query_params(st, level="detalle", pc_key=pc_key, user_key=user_key)
        return

    if destination == "study_users":
        pc_key = str(st.session_state.get("focused_pc_map_key") or "")
        ctx["set_data_level"]("usuarios", pc_key=pc_key)
        _set_study_query_params(st, level="usuarios", pc_key=pc_key)
        return

    if destination == "study_pcs":
        ctx["set_data_level"]("pcs")
        _set_study_query_params(st, level="pcs")
        return

    if destination == "study_redlocal":
        ctx["set_data_level"]("redlocal")
        st.session_state.selected_share_ip = ""
        st.session_state.selected_share_root = ""
        _set_study_query_params(st, level="redlocal")
        return

    if destination == "study_projects":
        ctx["set_data_level"]("redlocal")
        st.session_state.selected_share_ip = ""
        st.session_state.selected_share_root = ""
        _set_main_section_query_params(st, "Proyectos")


def render_session_topbar(ctx: dict[str, Any]) -> None:
    st = ctx["st"]
    models = ctx["_get_available_models"]()
    backend_status = ctx["_get_backend_status"]()
    logged_in = st.session_state.get("logged_in", False)
    usuario = st.session_state.get("usuario", "")
    access_level = str(st.session_state.get("access_level") or "projects").strip().lower()
    active_block_id = ctx["_active_block_id"]() if "_active_block_id" in ctx else ""
    in_study_section = st.query_params.get("app_section", "") == "Estudio"
    current_study_level = "redlocal"
    selected_share_ip = str(st.session_state.get("selected_share_ip") or "")
    selected_share_root = str(st.session_state.get("selected_share_root") or "")
    if in_study_section:
        current_study_level, selected_share_ip, selected_share_root = _resolve_study_topbar_state(st, ctx)
    admin_panel_open = _is_admin_users_panel_open(st)
    back_destination = _resolve_topbar_back_destination(
        in_study_section=in_study_section,
        active_block_id=active_block_id,
        has_project=bool(st.session_state.get("proyecto_id")),
        current_study_level=current_study_level,
        selected_share_ip=selected_share_ip,
        selected_share_root=selected_share_root,
    )

    if logged_in and access_level == "admin":
        col_space, col_admin, col_backend, col_badge = st.columns([2.4, 1.0, 1.5, 1.15])
    elif not logged_in:
        col_space, col_admin, col_backend, col_badge = st.columns([2.4, 1.0, 1.5, 1.15])
    else:
        col_space, col_backend, col_badge = st.columns([3.2, 1.5, 1])
        col_admin = None
    with col_space:
        if back_destination:
            back_cols = st.columns([1.15, 2.05])
            if back_cols[0].button("Volver", use_container_width=True, key=f"btn_topbar_back_{back_destination}"):
                _apply_topbar_back_destination(ctx, back_destination)
                st.rerun()
    with col_backend:
        with st.expander("Backend IA", expanded=False):
            if backend_status["mode"] == "api":
                st.success("API activa")
            elif backend_status["mode"] == "local-fallback":
                st.warning("Modo local")
            else:
                st.error("Sin conexion")
            st.caption(backend_status["url"])
            st.caption("Panel tecnico para revisar conexion y estado del backend.")
            with st.expander("Diagnostico backend", expanded=False):
                st.caption(f"Estado: {backend_status['state_text']}")
                st.caption(f"Servicio: {backend_status['backend']}")
                st.caption(f"Proveedor LLM: {backend_status.get('provider', 'desconocido')}")
                st.caption(
                    "Motor IA: disponible" if backend_status["engine_available"] else "Motor IA: no disponible"
                )
                st.caption(f"Modelos detectados: {len(models)}")
    with col_badge:
        if logged_in:
            label = f"Usuario {usuario}" if usuario else "Sesion"
            with st.popover(label, use_container_width=True):
                st.caption(f"Conectado como **{usuario}**")
                st.caption(f"Nivel: **{_access_level_label(access_level)}**")
                st.divider()
                if models:
                    default_model = backend_status.get("default_model") or ""
                    default_index = models.index(default_model) if default_model in models else 0
                    st.selectbox(
                        "Modelo IA",
                        models,
                        index=default_index,
                        key="topbar_model",
                        format_func=ctx["_model_label"],
                    )
                else:
                    st.caption("Sin modelos disponibles")
                st.divider()
                if access_level == "admin":
                    if st.button("Administrar usuarios", use_container_width=True, key="open_admin_users_panel"):
                        _set_admin_users_panel(st, True)
                        st.rerun()
                    st.divider()
                if st.button("Cerrar sesion", use_container_width=True, type="secondary", key="logout_topbar"):
                    token_actual = st.session_state.get("session_token")
                    if token_actual:
                        ctx["_revocar_token_sesion"](token_actual)
                    st.query_params.clear()
                    for key in [
                        "logged_in",
                        "session_token",
                        "proyecto_id",
                        "proyecto_nombre",
                        "active_analysis_block_id",
                        "active_analysis_block_name",
                        "job_id",
                        "analizando",
                        "observaciones",
                        "usuario",
                        "usuario_id",
                        "access_level",
                    ]:
                        if key == "logged_in":
                            st.session_state[key] = False
                        elif key == "session_token":
                            st.session_state[key] = ""
                        elif key == "observaciones":
                            st.session_state[key] = []
                        else:
                            st.session_state[key] = None
                    st.rerun()
        else:
            with st.popover("Sesion", use_container_width=True):
                st.caption("No has iniciado sesion")
                if models:
                    st.caption("**Modelos disponibles:**")
                    for model in models:
                        provider = "DeepSeek" if model.startswith("llm2::") or "deepseek" in model.lower() else "OpenAI"
                        display = model[6:] if model.startswith("llm2::") else model
                        st.markdown(f"- `{display}` ({provider})")
                else:
                    st.caption("Sin modelos")

    if col_admin is not None:
        with col_admin:
            button_label = "Cerrar" if admin_panel_open else "Usuarios"
            button_type = "primary" if admin_panel_open else "secondary"
            if st.button(
                button_label,
                key="topbar_admin_users_panel_toggle",
                use_container_width=True,
                type=button_type,
            ):
                _set_admin_users_panel(st, not admin_panel_open)
                st.rerun()


def init_session_state(ctx: dict[str, Any]) -> None:
    st = ctx["st"]
    defaults = {
        "logged_in": False,
        "usuario": None,
        "usuario_id": None,
        "access_level": "projects",
        "session_token": "",
        "proyecto_id": None,
        "proyecto_nombre": None,
        "active_analysis_block_id": "",
        "active_analysis_block_name": "",
        "job_id": None,
        "analizando": False,
        "observaciones": [],
        "uploaded_word_path": None,
        "uploaded_cad_path": None,
        "uploaded_word_name": "",
        "uploaded_cad_name": "",
        "uploaded_word_signature": "",
        "uploaded_cad_signature": "",
        "word_review": None,
        "cad_review": None,
        "word_review_future": None,
        "cad_review_future": None,
        "word_review_running": False,
        "cad_review_running": False,
        "word_review_started_at": None,
        "cad_review_started_at": None,
        "word_review_request_id": "",
        "cad_review_request_id": "",
        "word_review_target_path": "",
        "cad_review_target_path": "",
        "auto_refresh_reviews": True,
        "detected_shares": [],
        "auto_detect_computers": False,
        "auto_detect_networks": False,
        "auto_detect_shares": True,
        "auto_scan_after_register": True,
        "smb_user": os.getenv("LUNA_SMB_USER", ""),
        "smb_password": os.getenv("LUNA_SMB_PASSWORD", ""),
        "share_detection_targets": [],
        "selected_pc_map_key": "",
        "focused_pc_map_key": "",
        "selected_user_map_key": "",
        "stable_computer_inventory": True,
        "computer_detection_attempted": False,
        "network_detection_attempted": False,
        "share_detection_attempted": False,
        "auto_share_search_done_in_view": False,
        "selected_share_ip": "",
        "selected_share_root": "",
        "lan_computers": [],
        "local_networks": [],
        "mikrotik_networks": [],
        "mikrotik_gateway": ctx["DEFAULT_MIKROTIK_GATEWAY"],
        "mikrotik_lan_prefix": ctx["DEFAULT_MIKROTIK_LAN_PREFIX"],
        "mikrotik_use_api": True,
        "mikrotik_api_user": ctx["DEFAULT_MIKROTIK_API_USER"],
        "mikrotik_api_password": ctx["DEFAULT_MIKROTIK_API_PASSWORD"],
        "mikrotik_api_port": ctx["DEFAULT_MIKROTIK_API_PORT"],
        "mikrotik_api_ssl": ctx["DEFAULT_MIKROTIK_API_SSL"],
        "mikrotik_panel_open": True,
        "mikrotik_active_section": "Computadoras",
        "main_section": "Proyectos",
        "project_row_edit_id": "",
        "project_row_delete_id": "",
    }
    for key, default in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = default
    st.session_state.auto_detect_computers = False
    st.session_state.auto_detect_networks = False
    st.session_state.auto_detect_shares = True


def render_login_screen(ctx: dict[str, Any]) -> None:
    st = ctx["st"]
    ctx["render_analysis_css"]()
    render_session_topbar(ctx)
    ctx["render_panel_title"]("LUNA", "Iniciar sesion")
    if _is_admin_users_panel_open(st):
        _render_login_user_hierarchy_panel(st)
    if not ctx["_has_users"]():
        st.warning(
            "No hay usuarios registrados. Define APP_USER y APP_PASSWORD en el .env o crea una cuenta con el formulario de registro."
        )
    usuario = st.text_input("Usuario", key="login_user")
    clave = st.text_input("Contrasena", type="password", key="login_pw")

    if st.button("Entrar", use_container_width=True):
        with ctx["get_conn"]() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, password_hash, COALESCE(access_level, 'projects') FROM usuarios WHERE usuario = %s;",
                    (usuario.strip(),),
                )
                row = cur.fetchone()
        if row and ctx["_verify_password"](clave, row[1] or ""):
            st.session_state.logged_in = True
            st.session_state.usuario = usuario.strip()
            st.session_state.usuario_id = row[0]
            st.session_state.access_level = str(row[2] or "projects").strip().lower() or "projects"
            token = ctx["_crear_token_sesion"](usuario.strip())
            st.session_state.session_token = token
            st.query_params["t"] = token
            if ctx["_needs_hash_upgrade"](row[1] or ""):
                try:
                    with ctx["get_conn"]() as conn:
                        with conn.cursor() as cur:
                            cur.execute(
                                "UPDATE usuarios SET password_hash = %s WHERE id = %s;",
                                (ctx["_hash_password"](clave), row[0]),
                            )
                        conn.commit()
                except ctx["psycopg"].Error:
                    pass
            st.rerun()
        else:
            st.error("Usuario o contrasena incorrectos")

    st.divider()
    if not ctx["_has_users"]():
        with st.expander("Crear nueva cuenta"):
            nuevo_usuario = st.text_input("Nuevo usuario", key="reg_user")
            nueva_clave = st.text_input("Nueva contrasena", type="password", key="reg_pw")
            confirmar_clave = st.text_input("Confirmar contrasena", type="password", key="reg_pw2")

            if st.button("Registrar", use_container_width=True):
                if not nuevo_usuario.strip() or not nueva_clave:
                    st.error("Completa todos los campos")
                elif nueva_clave != confirmar_clave:
                    st.error("Las contrasenas no coinciden")
                else:
                    try:
                        ctx["create_user_account"](nuevo_usuario.strip(), nueva_clave, "admin")
                        st.success(f"Usuario '{nuevo_usuario.strip()}' creado. Ya puedes iniciar sesion.")
                    except Exception as exc:
                        text = str(exc).lower()
                        if "unique" in text or "duplicate" in text:
                            st.error("Ese usuario ya existe")
                        else:
                            st.error(f"No se pudo crear el usuario: {exc}")
    else:
        st.caption("Las nuevas cuentas se crean desde el panel del administrador.")


def _summarize_project_stage_labels(labels: list[str], block_count: int) -> str:
    if block_count <= 0:
        return "Sin bloques"
    normalized = [str(label or "").strip() for label in labels]
    if any(label == "Con error" for label in normalized):
        return "Con error"
    if any(label == "En proceso" for label in normalized):
        return "En proceso"
    if normalized and all(label == "Completo" for label in normalized):
        return "Completo"
    if any(label == "Completo" for label in normalized):
        return "Parcial"
    return "Pendiente"


def _build_project_selector_rows(ctx: dict[str, Any], existing_projects: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    list_blocks = ctx.get("list_project_blocks")
    for row in existing_projects:
        project_id = row[0]
        project_name = str(row[1] or "").strip()
        owner_name = str(row[2] or "").strip() if len(row) > 2 else ""
        blocks = list_blocks(ctx["DATA_DIR"], project_name) if callable(list_blocks) else []
        block_count = len(blocks)
        rows.append(
            {
                "project_id": project_id,
                "project_name": project_name or "Proyecto",
                "owner_name": owner_name,
                "blocks_label": str(block_count),
                "word_label": _summarize_project_stage_labels(
                    [ctx["_block_stage_state_label"](block, "word") for block in blocks],
                    block_count,
                ),
                "cad_label": _summarize_project_stage_labels(
                    [ctx["_block_stage_state_label"](block, "cad") for block in blocks],
                    block_count,
                ),
                "comparative_label": _summarize_project_stage_labels(
                    [ctx["_block_stage_state_label"](block, "comparative") for block in blocks],
                    block_count,
                ),
            }
        )
    return rows


def _project_block_count_label(value: str) -> str:
    count = int(str(value or "0") or "0")
    return "1 bloque" if count == 1 else f"{count} bloques"


def _project_status_tone(value: str) -> str:
    normalized = str(value or "").strip().lower()
    if normalized == "completo":
        return "complete"
    if normalized == "parcial":
        return "partial"
    if normalized == "en proceso":
        return "running"
    if normalized == "con error":
        return "error"
    return "pending"


def _render_project_status_rail(project: dict[str, Any]) -> str:
    items = [
        ("Memoria", project["word_label"]),
        ("Planos", project["cad_label"]),
        ("Compat.", project["comparative_label"]),
    ]
    chips = []
    for label, value in items:
        tone = _project_status_tone(value)
        chips.append(
            (
                f'<div class="luna-status-chip is-{tone}">'
                f'<div class="luna-status-chip-label">{escape(label)}</div>'
                f'<div class="luna-status-chip-value">{escape(str(value))}</div>'
                "</div>"
            )
        )
    return '<div class="luna-status-rail">' + "".join(chips) + "</div>"


def _clear_project_row_state(st) -> None:
    st.session_state.project_row_edit_id = ""
    st.session_state.project_row_delete_id = ""


def _activate_project_edit(st, project_id: int) -> None:
    st.session_state.project_row_edit_id = str(project_id)
    st.session_state.project_row_delete_id = ""


def _activate_project_delete(st, project_id: int) -> None:
    st.session_state.project_row_delete_id = str(project_id)
    st.session_state.project_row_edit_id = ""


def _show_new_project_dialog(ctx: dict[str, Any]) -> None:
    st = ctx["st"]

    def _create_project(nombre: str) -> None:
        if not nombre.strip():
            st.error("El nombre es obligatorio")
            return
        try:
            project_id = ctx["save_project"](nombre, st.session_state.get("usuario_id"))
            st.session_state.proyecto_id = project_id
            st.session_state.proyecto_nombre = nombre.strip()
            st.session_state.active_analysis_block_id = ""
            st.session_state.active_analysis_block_name = ""
            _clear_project_row_state(st)
            st.session_state.observaciones = []
            st.session_state.job_id = None
            ctx["hydrate_project_upload_state"](project_id)
            st.rerun()
        except ctx["psycopg"].errors.UniqueViolation:
            st.warning(f"Ya existe un proyecto llamado '{nombre.strip()}'. Seleccionalo abajo.")
        except ctx["psycopg"].Error as exc:
            st.error(f"Error al crear el proyecto: {exc}")

    if hasattr(st, "dialog"):
        @st.dialog("Nuevo proyecto")
        def _project_dialog() -> None:
            nombre = st.text_input("Nombre del proyecto", key="dialog_new_project_name")
            if st.button("Crear proyecto", use_container_width=True, key="btn_create_project_dialog"):
                _create_project(nombre)

        _project_dialog()
        return

    with st.popover("Nuevo proyecto", use_container_width=True):
        nombre = st.text_input("Nombre del proyecto", key="popover_new_project_name")
        if st.button("Crear proyecto", use_container_width=True, key="btn_create_project_popover_fallback"):
            _create_project(nombre)


def render_project_selector(ctx: dict[str, Any]) -> None:
    st = ctx["st"]
    ctx["render_analysis_css"]()
    render_session_topbar(ctx)
    section = _render_main_section_switcher(st)

    if section == "Estudio":
        ctx["render_estudio_tab"]()
        return

    layout_cols = st.columns([1.25, 4.7, 1.05])
    with layout_cols[1]:
        ctx["render_analysis_shell_start"]()
        action_cols = st.columns([4.1, 1.25])
        with action_cols[0]:
            ctx["render_panel_title"]("Proyectos", "Continua un proyecto existente o crea uno nuevo.")
        with action_cols[1]:
            if st.button("Nuevo proyecto", use_container_width=True, key="btn_open_new_project_dialog"):
                _show_new_project_dialog(ctx)

        try:
            existing_projects = ctx["load_projects"]()
        except ctx["psycopg"].Error:
            existing_projects = []

        if existing_projects:
            project_rows = _build_project_selector_rows(ctx, existing_projects)
            editing_project_id = str(st.session_state.get("project_row_edit_id") or "")
            deleting_project_id = str(st.session_state.get("project_row_delete_id") or "")
            for index, project in enumerate(project_rows):
                project_id = project["project_id"]
                project_name = project["project_name"]
                with st.container(border=True):
                    top_cols = st.columns([0.62, 4.0, 2.25])
                    top_cols[0].markdown(
                        f'<div class="luna-index-badge">{index + 1:02d}</div>',
                        unsafe_allow_html=True,
                    )
                    top_cols[1].markdown(f"**{project['project_name']}**")
                    top_cols[1].caption(
                        _project_block_count_label(project["blocks_label"])
                        + (
                            f" | Propietario: {project['owner_name']}"
                            if project.get("owner_name") and str(st.session_state.get("access_level") or "") == "admin"
                            else ""
                        )
                    )
                    with top_cols[2]:
                        action_cols = st.columns(3)
                        if action_cols[0].button(
                            "Editar",
                            key=f"edit_project_{project_id}",
                            use_container_width=True,
                        ):
                            _activate_project_edit(st, project_id)
                            st.rerun()
                        if action_cols[1].button(
                            "Eliminar",
                            key=f"delete_project_{project_id}",
                            use_container_width=True,
                        ):
                            _activate_project_delete(st, project_id)
                            st.rerun()
                        if action_cols[2].button(
                            "Entrar",
                            key=f"enter_project_{project_id}",
                            use_container_width=True,
                        ):
                            _clear_project_row_state(st)
                            st.session_state.proyecto_id = project_id
                            st.session_state.proyecto_nombre = project_name
                            st.session_state.active_analysis_block_id = ""
                            st.session_state.active_analysis_block_name = ""
                            st.session_state.observaciones = []
                            st.session_state.job_id = None
                            ctx["hydrate_project_upload_state"](st.session_state.proyecto_id)
                            st.rerun()

                if editing_project_id == str(project_id):
                    with st.container(border=True):
                        st.caption("Editar nombre del proyecto")
                        edit_cols = st.columns([3.4, 1.0, 1.0])
                        edited_name = edit_cols[0].text_input(
                            "Nombre del proyecto",
                            value=project_name,
                            key=f"edit_project_name_{project_id}",
                            label_visibility="collapsed",
                        )
                        if edit_cols[1].button("Guardar", key=f"save_project_{project_id}", use_container_width=True):
                            final_name = (edited_name or "").strip()
                            if not final_name:
                                st.error("El nombre del proyecto es obligatorio.")
                            else:
                                try:
                                    updated = ctx["update_project_name"](project_id, final_name, ctx["DATA_DIR"])
                                except ValueError as exc:
                                    st.error(str(exc))
                                except ctx["psycopg"].errors.UniqueViolation:
                                    st.error(f"Ya existe un proyecto llamado '{final_name}'.")
                                except ctx["psycopg"].Error as exc:
                                    st.error(f"No se pudo actualizar el proyecto: {exc}")
                                else:
                                    if updated is None:
                                        st.error("No se pudo actualizar el proyecto.")
                                    else:
                                        if st.session_state.get("proyecto_id") == project_id:
                                            st.session_state.proyecto_nombre = updated[1]
                                        _clear_project_row_state(st)
                                        st.rerun()
                        if edit_cols[2].button("Cancelar", key=f"cancel_edit_project_{project_id}", use_container_width=True):
                            _clear_project_row_state(st)
                            st.rerun()

                if deleting_project_id == str(project_id):
                    with st.container(border=True):
                        st.warning(f"Se eliminara el proyecto '{project_name}'. Esta accion no se puede deshacer.")
                        confirm_cols = st.columns([1.15, 1.0, 2.25])
                        if confirm_cols[0].button(
                            "Confirmar",
                            key=f"confirm_delete_project_{project_id}",
                            use_container_width=True,
                            type="primary",
                        ):
                            try:
                                deleted = ctx["delete_project"](project_id, ctx["DATA_DIR"], ctx["UPLOAD_DIR"])
                            except ctx["psycopg"].Error as exc:
                                st.error(f"No se pudo eliminar el proyecto: {exc}")
                            else:
                                if not deleted:
                                    st.error("No se pudo eliminar el proyecto.")
                                else:
                                    if st.session_state.get("proyecto_id") == project_id:
                                        st.session_state.proyecto_id = None
                                        st.session_state.proyecto_nombre = None
                                    _clear_project_row_state(st)
                                    st.rerun()
                        if confirm_cols[1].button(
                            "Cancelar",
                            key=f"cancel_delete_project_{project_id}",
                            use_container_width=True,
                        ):
                            _clear_project_row_state(st)
                            st.rerun()
        else:
            st.info("No hay proyectos guardados aun.")
        ctx["render_analysis_shell_end"]()
