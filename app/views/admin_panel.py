from __future__ import annotations

from datetime import datetime

import streamlit as st


_ACCESS_OPTIONS = {
    "admin": "Acceso total",
    "projects": "Solo proyectos",
    "study": "Solo estudio",
}


def _format_admin_timestamp(value) -> str:
    if not value:
        return "-"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    text = str(value).replace("T", " ")
    return text[:16]


def render_user_admin_panel(ctx: dict) -> None:
    ctx["render_analysis_css"]()
    ctx["render_session_topbar"]()

    if str(st.session_state.get("access_level") or "").strip().lower() != "admin":
        st.error("Solo un administrador puede gestionar usuarios.")
        return

    header_cols = st.columns([4, 1.15])
    with header_cols[0]:
        ctx["render_panel_title"]("Administracion", "Controla usuarios, accesos y proyectos creados.")
    with header_cols[1]:
        if st.button("Volver", use_container_width=True, key="admin_users_back"):
            if "admin_panel" in st.query_params:
                del st.query_params["admin_panel"]
            st.rerun()

    with st.container(border=True):
        st.markdown("**Nuevo usuario**")
        create_cols = st.columns([1.6, 1.2, 1.2, 1.2])
        new_user = create_cols[0].text_input("Usuario", key="admin_new_user")
        new_access = create_cols[1].selectbox(
            "Acceso",
            list(_ACCESS_OPTIONS),
            format_func=lambda key: _ACCESS_OPTIONS.get(key, key),
            key="admin_new_user_access",
        )
        new_password = create_cols[2].text_input("Contrasena", type="password", key="admin_new_password")
        confirm_password = create_cols[3].text_input("Confirmar", type="password", key="admin_new_password_2")

        if st.button("Crear usuario", use_container_width=True, key="admin_create_user"):
            if not new_user.strip() or not new_password:
                st.error("Completa usuario y contrasena.")
            elif new_password != confirm_password:
                st.error("Las contrasenas no coinciden.")
            else:
                try:
                    ctx["create_user_account"](new_user.strip(), new_password, new_access)
                    st.success(f"Usuario '{new_user.strip()}' creado.")
                    st.rerun()
                except Exception as exc:
                    text = str(exc).lower()
                    if "unique" in text or "duplicate" in text:
                        st.error("Ese usuario ya existe.")
                    else:
                        st.error(f"No se pudo crear el usuario: {exc}")

    try:
        rows = ctx["list_users"]()
    except Exception as exc:
        st.error(f"No se pudo cargar la lista de usuarios: {exc}")
        return

    if not rows:
        st.info("Todavia no hay usuarios registrados.")
        return

    admin_count = sum(1 for row in rows if row.get("access_level") == "admin")

    st.markdown("**Usuarios registrados**")
    for row in rows:
        user_id = int(row["id"])
        is_self = user_id == int(st.session_state.get("usuario_id") or 0)
        current_access = str(row.get("access_level") or "projects")
        disabled_downgrade = is_self and current_access == "admin" and admin_count <= 1

        with st.container(border=True):
            top_cols = st.columns([2.2, 1.4, 1.1, 1.4, 1.0])
            top_cols[0].markdown(f"**{row.get('usuario') or 'usuario'}**")
            top_cols[0].caption("Tu cuenta" if is_self else "Cuenta registrada")
            top_cols[1].caption(f"Acceso actual: {_ACCESS_OPTIONS.get(current_access, current_access)}")
            top_cols[2].caption(f"Proyectos: {int(row.get('project_count') or 0)}")
            top_cols[3].caption(f"Creado: {_format_admin_timestamp(row.get('created_at'))}")

            new_role = top_cols[4].selectbox(
                "Nivel",
                list(_ACCESS_OPTIONS),
                index=list(_ACCESS_OPTIONS).index(current_access) if current_access in _ACCESS_OPTIONS else 1,
                format_func=lambda key: _ACCESS_OPTIONS.get(key, key),
                key=f"admin_role_{user_id}",
            )

            save_cols = st.columns([4, 1.2])
            if disabled_downgrade:
                save_cols[0].caption("Debes mantener al menos un administrador activo.")
            elif new_role != current_access:
                save_cols[0].caption(f"Cambiar a: {_ACCESS_OPTIONS.get(new_role, new_role)}")
            else:
                save_cols[0].caption("Sin cambios pendientes.")

            if save_cols[1].button("Guardar", key=f"admin_save_role_{user_id}", use_container_width=True):
                if disabled_downgrade and new_role != "admin":
                    st.error("No puedes quitar el ultimo administrador.")
                else:
                    try:
                        ctx["update_user_access_level"](user_id, new_role)
                        if is_self:
                            st.session_state.access_level = new_role
                        st.success("Acceso actualizado.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"No se pudo actualizar el acceso: {exc}")
