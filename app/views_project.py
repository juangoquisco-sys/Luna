from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


_BLOCK_STAGE_LABELS = {
    "word": "Memoria",
    "cad": "Planos",
    "compare": "Compatibilizacion",
    "measure": "Metrado",
}


def _render_stage_header(st, title: str) -> None:
    st.markdown(
        """
        <style>
            .project-stage-header {
                margin-bottom: 0.3rem;
            }
            .project-stage-title {
                color: #f8fafc;
                font-size: 0.94rem;
                font-weight: 750;
                line-height: 1.2;
            }
        </style>
        """,
        unsafe_allow_html=True,
    )
    st.markdown(
        (
            '<div class="project-stage-header">'
            f'<div class="project-stage-title">{title}</div>'
            "</div>"
        ),
        unsafe_allow_html=True,
    )


def _render_local_reading_diagnostics(ctx: dict[str, Any]) -> None:
    st = ctx["st"]
    if ctx["backend_api_disponible"]():
        try:
            status = ctx["_backend_json"]("GET", "/api/v1/runtime/local-programs", timeout=10)
            status["_runtime_source"] = "backend_api"
        except Exception as exc:
            status = {
                "runtime": {},
                "document_support": [],
                "programs": [],
                "libraries": [],
                "error": str(exc),
                "_runtime_source": "backend_api",
            }
    else:
        status = ctx["analysis_service"].get_local_program_status()
        status["_runtime_source"] = "local_app"
    with st.expander("Diagnostico local de lectura", expanded=False):
        if status.get("error"):
            st.warning(str(status["error"]))
            return

        runtime = status.get("runtime") or {}
        st.caption(
            "Entorno activo: "
            f"{runtime.get('platform') or '-'} {runtime.get('platform_release') or ''} | "
            f"Python {runtime.get('python_version') or '-'} | "
            f"fuente: {status.get('_runtime_source')}"
        )

        support_rows = status.get("document_support") or []
        if support_rows:
            support_cols = st.columns(len(support_rows))
            for col, row in zip(support_cols, support_rows):
                col.markdown(f"**{row.get('document') or 'Documento'}**")
                col.caption(f"Soporte: {str(row.get('support_level') or '-').replace('_', ' ')}")
                col.caption(str(row.get("details") or "-"))

        program_rows = status.get("programs") or []
        if program_rows:
            st.markdown("**Programas detectados**")
            for item in program_rows:
                row = st.columns([1.3, 0.7, 3.2])
                row[0].caption(str(item.get("name") or "-"))
                row[1].caption("OK" if item.get("available") else "No")
                row[2].caption(str(item.get("path") or item.get("purpose") or "-"))


def _clear_block_row_state(st) -> None:
    st.session_state.project_block_editing_id = ""
    st.session_state.project_block_deleting_id = ""


def _activate_block_edit(st, block_id: str, current_name: str) -> None:
    st.session_state.project_block_editing_id = block_id
    st.session_state.project_block_deleting_id = ""
    st.session_state[f"edit_block_name_{block_id}"] = current_name


def _activate_block_delete(st, block_id: str) -> None:
    st.session_state.project_block_deleting_id = block_id
    st.session_state.project_block_editing_id = ""


def _render_block_row_index(st, value: int) -> None:
    st.markdown(f'<div class="luna-index-badge">{value:02d}</div>', unsafe_allow_html=True)


def _show_new_block_dialog(ctx: dict[str, Any], project_name: str, next_index: int) -> None:
    st = ctx["st"]
    suggested_name = f"Bloque {next_index}"

    def _create_block(block_name: str) -> None:
        final_name = (block_name or "").strip()
        if not final_name:
            st.error("El nombre del bloque es obligatorio.")
            return
        block = ctx["create_project_block"](ctx["DATA_DIR"], project_name, final_name)
        ctx["_set_active_block"](block)
        _clear_block_row_state(st)
        st.rerun()

    if hasattr(st, "dialog"):
        @st.dialog("Nuevo bloque")
        def _block_dialog() -> None:
            block_name = st.text_input("Nombre del bloque", value=suggested_name, key="dialog_new_block_name")
            if st.button("Crear bloque", use_container_width=True, key="btn_create_block_dialog"):
                _create_block(block_name)

        _block_dialog()
        return

    with st.popover("Nuevo bloque", use_container_width=True):
        block_name = st.text_input("Nombre del bloque", value=suggested_name, key="popover_new_block_name")
        if st.button("Crear bloque", use_container_width=True, key="btn_create_block_popover_fallback"):
            _create_block(block_name)


def _processing_stage_key(*, word_running: bool, cad_running: bool, compare_running: bool) -> str | None:
    if compare_running:
        return "compare"
    if word_running:
        return "word"
    if cad_running:
        return "cad"
    return None


def _suggest_block_stage_view(
    current_stage: str,
    *,
    processing_stage: str | None,
    word_status: str,
    cad_status: str,
    compare_status: str,
    measure_status: str = "Pendiente",
) -> str:
    if current_stage in _BLOCK_STAGE_LABELS:
        return current_stage
    if processing_stage in _BLOCK_STAGE_LABELS:
        return str(processing_stage)
    ordered_statuses = {
        "word": word_status,
        "cad": cad_status,
        "compare": compare_status,
        "measure": measure_status,
    }
    for stage_key in ("word", "cad", "compare"):
        if ordered_statuses.get(stage_key) != "Completo":
            return stage_key
    return "word"


def _render_block_stage_selector(
    st,
    *,
    block_id: str,
    processing_stage: str | None,
    word_status: str,
    cad_status: str,
    compare_status: str,
    measure_status: str = "Pendiente",
) -> str:
    selector_key = f"project_block_stage_selector_{block_id or 'default'}"
    suggested = _suggest_block_stage_view(
        str(st.session_state.get(selector_key) or ""),
        processing_stage=processing_stage,
        word_status=word_status,
        cad_status=cad_status,
        compare_status=compare_status,
        measure_status=measure_status,
    )
    if str(st.session_state.get(selector_key) or "") not in _BLOCK_STAGE_LABELS:
        st.session_state[selector_key] = suggested

    options = ["word", "cad", "compare", "measure"]

    def _format_stage_option(stage_key: str) -> str:
        status_map = {
            "word": word_status,
            "cad": cad_status,
            "compare": compare_status,
            "measure": measure_status,
        }
        return f"{_BLOCK_STAGE_LABELS[stage_key]} | {status_map.get(stage_key, 'Pendiente')}"

    if hasattr(st, "segmented_control"):
        selected = st.segmented_control(
            "Etapa del bloque",
            options,
            selection_mode="single",
            key=selector_key,
            format_func=_format_stage_option,
            label_visibility="collapsed",
        )
    else:
        selected = st.radio(
            "Etapa del bloque",
            options,
            horizontal=True,
            key=selector_key,
            format_func=_format_stage_option,
            label_visibility="collapsed",
        )
    return str(selected or suggested)


def _review_run_label(entry: dict[str, Any]) -> str:
    reviewed_at = str(entry.get("reviewed_at") or "").replace("T", " ")[:19] or "sin fecha"
    source_name = str(entry.get("source_name") or "Archivo sin nombre").strip() or "Archivo sin nombre"
    observations = entry.get("observations")
    if isinstance(observations, list):
        observations_count = len(observations)
    else:
        raw_count = entry.get("observations_count")
        if raw_count not in (None, ""):
            try:
                observations_count = int(raw_count)
            except Exception:
                observations_count = 0
        else:
            observations_count = 0
            review_json_path = str(entry.get("review_json_path") or "").strip()
            if review_json_path:
                try:
                    payload = json.loads(Path(review_json_path).read_text(encoding="utf-8", errors="replace"))
                    payload_observations = payload.get("observations")
                    if isinstance(payload_observations, list):
                        observations_count = len(payload_observations)
                except Exception:
                    observations_count = 0
    method = str(entry.get("reading_method") or "").replace("_", " ").strip()
    parts = [reviewed_at, source_name, f"{observations_count} obs"]
    if method:
        parts.append(method)
    return " | ".join(parts)


def _review_model_label(entry: dict[str, Any] | None) -> str:
    payload = entry or {}
    model_name = str(payload.get("model_name") or "").strip()
    provider = str(payload.get("provider") or "").strip()

    review_json_path = str(payload.get("review_json_path") or "").strip()
    if (not model_name or not provider) and review_json_path:
        try:
            review_payload = json.loads(Path(review_json_path).read_text(encoding="utf-8", errors="replace"))
            if not model_name:
                model_name = str(
                    review_payload.get("resolved_model_name")
                    or review_payload.get("model_name")
                    or review_payload.get("model")
                    or ""
                ).strip()
            if not provider:
                provider = str(review_payload.get("provider") or "").strip()
        except Exception:
            pass

    if model_name and provider:
        return f"{model_name} ({provider})"
    return model_name or provider or "-"


def _render_review_run_selector(ctx: dict[str, Any], block: dict, kind: str, section_label: str) -> dict | None:
    st = ctx["st"]
    history = ctx["_block_review_history"](block, kind)
    if not history:
        st.caption(f"Aun no hay corridas guardadas de {section_label.lower()}.")
        return None

    option_map = {str(item.get("run_id") or "").strip(): item for item in history if item.get("run_id")}
    option_ids = [item for item in option_map if item]
    if not option_ids:
        st.caption(f"Aun no hay corridas guardadas de {section_label.lower()}.")
        return None

    selected_run = ctx["_resolve_selected_review_run"](block, kind)
    selected_run_id = str((selected_run or {}).get("run_id") or option_ids[0]).strip()
    widget_key = f"selected_compare_run_{kind}_{ctx['_active_block_id']()}"
    if widget_key not in st.session_state or st.session_state.get(widget_key) not in option_map:
        st.session_state[widget_key] = selected_run_id

    st.markdown("**Version usada para compatibilizacion**")
    st.caption(f"Corridas guardadas: {len(option_ids)}")
    selected_option = st.selectbox(
        f"Seleccionar corrida de {section_label}",
        option_ids,
        key=widget_key,
        format_func=lambda run_id: _review_run_label(option_map[run_id]),
        label_visibility="collapsed",
    )

    if selected_option != selected_run_id:
        updated_block = ctx["update_project_block"](
            ctx["DATA_DIR"],
            st.session_state.get("proyecto_nombre") or "",
            ctx["_active_block_id"](),
            {"selected_review_runs": {kind: selected_option}},
        )
        if updated_block is not None:
            ctx["_set_active_block"](updated_block)
        st.rerun()

    selected_entry = option_map.get(selected_option) or selected_run or history[0]
    st.caption(f"Seleccion actual: {_review_run_label(selected_entry)}")
    return selected_entry


def render_project_blocks_home(ctx: dict[str, Any]) -> None:
    st = ctx["st"]
    ctx["render_analysis_css"]()
    project_name = (st.session_state.get("proyecto_nombre") or "").strip()
    blocks = ctx["list_project_blocks"](ctx["DATA_DIR"], project_name)

    ctx["_render_project_breadcrumb"]("Proyectos", project_name, "Bloques")
    ctx["render_analysis_shell_start"]()
    create_cols = st.columns([4.1, 1.25])
    with create_cols[0]:
        ctx["render_panel_title"](project_name or "Proyecto", "Bloques de trabajo para revisar memoria, planos y compatibilizacion.")
    if create_cols[1].button("Crear bloque", use_container_width=True, key="btn_create_analysis_block"):
        _show_new_block_dialog(ctx, project_name, len(blocks) + 1)

    if not blocks:
        st.info("Todavia no hay bloques creados. Crea uno para empezar el analisis por etapas.")
        ctx["render_analysis_shell_end"]()
        return

    editing_block_id = str(st.session_state.get("project_block_editing_id") or "")
    deleting_block_id = str(st.session_state.get("project_block_deleting_id") or "")

    for index, block in enumerate(blocks):
        block_id = str(block.get("block_id") or "")
        block_name = str(block.get("block_name") or "Bloque")
        with st.container(border=True):
            top_cols = st.columns([0.62, 4.0, 2.25])
            _render_block_row_index(top_cols[0], index + 1)
            top_cols[1].markdown(
                (
                    f'<div class="luna-list-name">{block.get("block_name") or "Bloque"}</div>'
                    '<div class="luna-list-meta">Bloque de trabajo</div>'
                ),
                unsafe_allow_html=True,
            )
            with top_cols[2]:
                action_cols = st.columns(3)
                if action_cols[0].button("Editar", key=f"edit_block_{block_id}", use_container_width=True):
                    _activate_block_edit(st, block_id, block_name)
                    st.rerun()
                if action_cols[1].button("Eliminar", key=f"delete_block_{block_id}", use_container_width=True):
                    _activate_block_delete(st, block_id)
                    st.rerun()
                if action_cols[2].button("Entrar", key=f"enter_block_{block_id}", use_container_width=True):
                    _clear_block_row_state(st)
                    ctx["_set_active_block"](block)
                    st.rerun()

        if editing_block_id == block_id:
            with st.container(border=True):
                st.caption("Editar nombre del bloque")
                edit_cols = st.columns([3.4, 1.0, 1.0])
                edited_name = edit_cols[0].text_input(
                    "Nombre del bloque",
                    key=f"edit_block_name_{block_id}",
                    label_visibility="collapsed",
                )
                if edit_cols[1].button("Guardar", key=f"save_block_{block_id}", use_container_width=True):
                    final_name = (edited_name or "").strip()
                    if not final_name:
                        st.error("El nombre del bloque es obligatorio.")
                    else:
                        updated_block = ctx["update_project_block"](
                            ctx["DATA_DIR"],
                            project_name,
                            block_id,
                            {"block_name": final_name},
                        )
                        if updated_block is None:
                            st.error("No se pudo actualizar el bloque.")
                        else:
                            if ctx["_active_block_id"]() == block_id:
                                ctx["_set_active_block"](updated_block)
                            _clear_block_row_state(st)
                            st.rerun()
                if edit_cols[2].button("Cancelar", key=f"cancel_edit_block_{block_id}", use_container_width=True):
                    _clear_block_row_state(st)
                    st.rerun()

        if deleting_block_id == block_id:
            with st.container(border=True):
                st.warning(f"Se eliminara el bloque '{block_name}'. Esta accion no se puede deshacer.")
                confirm_cols = st.columns([1.15, 1.0, 2.25])
                if confirm_cols[0].button(
                    "Confirmar",
                    key=f"confirm_delete_block_{block_id}",
                    use_container_width=True,
                    type="primary",
                ):
                    deleted = ctx["delete_project_block"](ctx["DATA_DIR"], project_name, block_id)
                    if not deleted:
                        st.error("No se pudo eliminar el bloque.")
                    else:
                        if ctx["_active_block_id"]() == block_id:
                            ctx["_clear_active_block"]()
                        _clear_block_row_state(st)
                        st.rerun()
                if confirm_cols[1].button(
                    "Cancelar",
                    key=f"cancel_delete_block_{block_id}",
                    use_container_width=True,
                ):
                    _clear_block_row_state(st)
                    st.rerun()

    ctx["render_analysis_shell_end"]()


def render_block_analysis_workspace(ctx: dict[str, Any]) -> None:
    st = ctx["st"]
    ctx["render_analysis_css"]()
    ctx["_poll_document_review_tasks"]()
    backend_ok = ctx["backend_disponible"]()
    project_name = (st.session_state.get("proyecto_nombre") or "").strip()
    block_name = ctx["_active_block_name"]() or "Bloque"
    block = ctx["_current_project_block"]() or {}

    ctx["_render_project_breadcrumb"]("Proyectos", project_name, block_name, "Analisis")
    ctx["render_analysis_shell_start"]()

    word_stage_summary = ctx["_block_stage_state_label"](block, "word")
    cad_stage_summary = ctx["_block_stage_state_label"](block, "cad")
    comparative_stage_summary = ctx["_block_stage_state_label"](block, "comparative")
    measurement_stage_summary = "Pendiente"

    processing_stage = _processing_stage_key(
        word_running=bool(st.session_state.get("word_review_running")),
        cad_running=bool(st.session_state.get("cad_review_running")),
        compare_running=bool(st.session_state.get("analizando")),
    )
    selected_stage = _render_block_stage_selector(
        st,
        block_id=ctx["_active_block_id"](),
        processing_stage=processing_stage,
        word_status=word_stage_summary,
        cad_status=cad_stage_summary,
        compare_status=comparative_stage_summary,
        measure_status=measurement_stage_summary,
    )

    if processing_stage:
        st.info(
            f"Etapa en proceso: {_BLOCK_STAGE_LABELS[processing_stage]}. Puedes seguir navegando entre las otras etapas."
        )

    word_upload = None
    cad_upload = None
    word_stage_locked = False
    cad_stage_locked = False
    compare_stage_locked = False

    if selected_stage == "word":
        with st.container(border=True):
            _render_stage_header(st, "1. Revision de memoria de calculo")
            st.markdown("**Subir memoria (.docx)**")
            word_upload = st.file_uploader(
                "Subir memoria (.docx)",
                type=["docx", "doc"],
                key=f"uploader_word_{ctx['_active_block_id']()}",
                label_visibility="collapsed",
                disabled=word_stage_locked,
            )
            word_stage_slot = st.container()
    else:
        word_stage_slot = None

    if selected_stage == "cad":
        with st.container(border=True):
            _render_stage_header(st, "2. Revision de planos")
            st.markdown("**Subir plano (.pdf, .dxf, .dwg)**")
            cad_upload = st.file_uploader(
                "Subir plano (.pdf, .dxf, .dwg)",
                type=["pdf", "dxf", "dwg"],
                key=f"uploader_cad_{ctx['_active_block_id']()}",
                label_visibility="collapsed",
                disabled=cad_stage_locked,
            )
            cad_stage_slot = st.container()
    else:
        cad_stage_slot = None

    saved_word_path, saved_cad_path = ctx["resolve_uploaded_project_files"](word_upload, cad_upload)
    current_word_review = st.session_state.get("word_review") or {}
    current_cad_review = st.session_state.get("cad_review") or {}
    current_word_review_path = ctx["_coerce_existing_path"](current_word_review.get("path"))
    current_cad_review_path = ctx["_coerce_existing_path"](current_cad_review.get("path"))
    expected_word_path = st.session_state.get("word_review_target_path") or str(saved_word_path or current_word_review_path or "")
    expected_cad_path = st.session_state.get("cad_review_target_path") or str(saved_cad_path or current_cad_review_path or "")

    if (
        current_word_review.get("error") == "Archivo no disponible"
        and (saved_word_path or current_word_review_path)
        and not st.session_state.get("word_review_running")
    ):
        current_word_review = {}
        st.session_state.word_review = None
    if (
        current_cad_review.get("error") == "Archivo no disponible"
        and (saved_cad_path or current_cad_review_path)
        and not st.session_state.get("cad_review_running")
    ):
        current_cad_review = {}
        st.session_state.cad_review = None
    if current_word_review.get("path") and expected_word_path and current_word_review.get("path") != expected_word_path:
        current_word_review = {}
    if current_cad_review.get("path") and expected_cad_path and current_cad_review.get("path") != expected_cad_path:
        current_cad_review = {}
    if current_word_review:
        current_word_review = ctx["_ensure_review_download"]("word", current_word_review, project_name)
        st.session_state.word_review = current_word_review
    if current_cad_review:
        current_cad_review = ctx["_ensure_review_download"]("cad", current_cad_review, project_name)
        st.session_state.cad_review = current_cad_review
    ctx["_sync_active_block_state"]()
    block = ctx["_current_project_block"]() or block
    selected_word_run = ctx["_resolve_selected_review_run"](block, "word")
    selected_cad_run = ctx["_resolve_selected_review_run"](block, "cad")
    selected_word_source_path = ctx["_selected_review_source_path"](block, "word")
    selected_cad_source_path = ctx["_selected_review_source_path"](block, "cad")
    selected_word_json_path = ctx["_selected_review_json_path"](block, "word")
    selected_cad_json_path = ctx["_selected_review_json_path"](block, "cad")
    effective_word_path = saved_word_path or selected_word_source_path or current_word_review_path
    effective_cad_path = saved_cad_path or selected_cad_source_path or current_cad_review_path
    effective_word_name = st.session_state.get("uploaded_word_name") or (effective_word_path.name if effective_word_path else "")
    effective_cad_name = st.session_state.get("uploaded_cad_name") or (effective_cad_path.name if effective_cad_path else "")

    if word_stage_slot is not None:
        with word_stage_slot:
            if effective_word_path:
                st.success(f"Memoria lista: {effective_word_name}")
            else:
                st.info("Memoria pendiente")
            ctx["render_document_review_progress"](
                "word",
                "Revision de memoria",
                has_file=bool(effective_word_path),
                current_review=current_word_review,
            )
            if st.button(
                "Ejecutar revision de memoria",
                use_container_width=True,
                disabled=(
                    not bool(effective_word_path)
                    or bool(st.session_state.get("word_review_running"))
                    or word_stage_locked
                ),
                key=f"btn_review_word_{ctx['_active_block_id']()}",
            ):
                ctx["_start_document_review_task"]("word", effective_word_path, "MEMORIA")
                ctx["_sync_active_block_state"]()
                st.rerun()
            ctx["_render_review_download_card"](
                ctx,
                "Resultado de memoria",
                current_word_review,
                block=block,
                kind="word",
                key_prefix=f"word_review_{ctx['_active_block_id']()}",
                running=bool(st.session_state.get("word_review_running")),
            )

    if cad_stage_slot is not None:
        with cad_stage_slot:
            if effective_cad_path:
                st.success(f"Plano listo: {effective_cad_name}")
            else:
                st.info("Plano pendiente")
            ctx["render_document_review_progress"](
                "cad",
                "Revision de planos",
                has_file=bool(effective_cad_path),
                current_review=current_cad_review,
            )
            if st.button(
                "Ejecutar revision de planos",
                use_container_width=True,
                disabled=(
                    not bool(effective_cad_path)
                    or bool(st.session_state.get("cad_review_running"))
                    or cad_stage_locked
                ),
                key=f"btn_review_cad_{ctx['_active_block_id']()}",
            ):
                ctx["_start_document_review_task"]("cad", effective_cad_path, "PLANO")
                ctx["_sync_active_block_state"]()
                st.rerun()
            ctx["_render_review_download_card"](
                ctx,
                "Resultado de planos",
                current_cad_review,
                block=block,
                kind="cad",
                key_prefix=f"cad_review_{ctx['_active_block_id']()}",
                running=bool(st.session_state.get("cad_review_running")),
            )

    if selected_stage == "compare":
        with st.container(border=True):
            _render_stage_header(st, "3. Compatibilizacion entre memoria de calculo y planos")
            if not backend_ok:
                st.warning("Motor LUNA no disponible. Revisa el backend HTTP o las dependencias locales.")
            selected_cols = st.columns(2)
            with selected_cols[0]:
                st.markdown("**Memoria elegida**")
                st.caption(_review_run_label(selected_word_run) if selected_word_run else "Sin corrida seleccionada")
                if selected_word_run:
                    st.caption(f"Modelo IA usado en esta revision: {_review_model_label(selected_word_run)}")
                if selected_word_source_path:
                    st.caption(f"Word nativo: {selected_word_source_path.name}")
            with selected_cols[1]:
                st.markdown("**Plano elegido**")
                st.caption(_review_run_label(selected_cad_run) if selected_cad_run else "Sin corrida seleccionada")
                if selected_cad_run:
                    st.caption(f"Modelo IA usado en esta revision: {_review_model_label(selected_cad_run)}")
                if selected_cad_source_path:
                    st.caption(f"Plano nativo: {selected_cad_source_path.name}")
            if not selected_word_run or not selected_cad_run:
                st.info(
                    "Compatibilizacion usa versiones revisadas. Ejecuta Memoria y Planos, y selecciona la corrida que quieres comparar."
                )
            elif not selected_word_source_path or not selected_cad_source_path:
                st.warning(
                    "La corrida seleccionada ya no tiene un archivo fuente disponible. Elige otra corrida o vuelve a revisar el documento."
                )
            elif not selected_word_json_path or not selected_cad_json_path:
                st.warning(
                    "La corrida seleccionada no tiene su snapshot JSON archivado. Se usara la corrida nueva del comparador y la evidencia documental disponible, "
                    "pero la fusion con contexto historico sera parcial hasta que vuelvas a ejecutar la revision."
                )
            if st.button(
                "Ejecutar compatibilizacion",
                use_container_width=True,
                type="primary",
                disabled=(
                    not selected_word_source_path
                    or not selected_cad_source_path
                    or bool(st.session_state.get("analizando"))
                ),
                key=f"btn_compare_{ctx['_active_block_id']()}",
            ):
                if backend_ok:
                    result = ctx["send_files_to_backend"](
                        f"{project_name} - {block_name}",
                        selected_word_source_path,
                        selected_cad_source_path,
                        selected_review_json_paths={
                            "word": selected_word_json_path,
                            "cad": selected_cad_json_path,
                        },
                        selected_review_run_ids={
                            "word": str((selected_word_run or {}).get("run_id") or ""),
                            "cad": str((selected_cad_run or {}).get("run_id") or ""),
                        },
                    )
                    if "error" in result:
                        st.error(f"Error del motor IA: {result['error']}")
                    else:
                        st.session_state.job_id = result["job_id"]
                        st.session_state.analizando = True
                        st.session_state.observaciones = []
                        ctx["_sync_active_block_state"]()
                        st.rerun()
                else:
                    st.error("El backend IA no esta disponible en este momento.")

            ctx["render_analysis_progress"]()
            ctx["render_observations"](
                backend_ok,
                selected_review_json_paths={
                    "word": selected_word_json_path,
                    "cad": selected_cad_json_path,
                },
            )

            if not st.session_state.get("job_id") and not (st.session_state.get("observaciones") or []):
                st.progress(0.0)
                current_compare_model = (st.session_state.get("topbar_model") or "").strip() or "gpt-5.4-pro"
                st.caption(
                    "Compatibilizacion: 0% | memoria y plano listos para procesar | "
                    f"Modelo IA para este analisis: {current_compare_model}"
                )
                with st.container(border=True):
                    ctx["render_panel_title"]("Resultado de compatibilizacion")
                    st.caption("Todavia no hay observaciones, archivos comparativos o informe final para este bloque.")

    if selected_stage == "measure":
        with st.container(border=True):
            _render_stage_header(st, "4. Metrado")
            st.markdown("**Resumen de metrado del bloque**")
            st.caption("Aqui podras consolidar cantidades, partidas y mediciones del bloque analizado.")
            info_cols = st.columns(3)
            info_cols[0].metric("Elementos", "0")
            info_cols[1].metric("Partidas", "0")
            info_cols[2].metric("Estado", measurement_stage_summary)
            st.button(
                "Generar metrado",
                use_container_width=True,
                disabled=True,
                key=f"btn_measure_{ctx['_active_block_id']()}",
            )
            with st.container(border=True):
                ctx["render_panel_title"]("Resultado de metrado")
                st.caption("Todavia no hay cantidades o partidas registradas para este bloque.")

    ctx["_sync_active_block_state"]()
    ctx["render_analysis_shell_end"]()

    if st.session_state.get("auto_refresh_reviews") and (
        st.session_state.get("word_review_running")
        or st.session_state.get("cad_review_running")
        or st.session_state.get("analizando")
    ):
        time.sleep(2)
        st.rerun()
