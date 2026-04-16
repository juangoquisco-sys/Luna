from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from luna.text_normalization import repair_text


def _report_hooks() -> dict[str, Any]:
    from luna import web_app as wa

    return {
        "build_observation_report_sections": wa._build_observation_report_sections,
        "severity_label": wa._SEVERITY_LABEL,
    }


def _normalize_report_scope(report_scope: str) -> str:
    scope = str(report_scope or "compatibility").strip().lower()
    if scope in {"memory", "plan", "compatibility"}:
        return scope
    return "compatibility"


def _report_copy(report_scope: str) -> dict[str, Any]:
    scope = _normalize_report_scope(report_scope)
    if scope == "memory":
        return {
            "title": "INFORME DE REVISION DE MEMORIA",
            "subtitle": "Observaciones Tecnicas de la Memoria de Calculo",
            "data_rows": lambda project_name, plan_name, memory_name, analysis_started_at, model_name, observations: [
                ("PROYECTO", project_name or "-"),
                ("MEMORIA DE CALCULO", memory_name or "-"),
                ("FECHA DE REVISION", (analysis_started_at or "")[:16].replace("T", " ")),
                ("MODELO IA UTILIZADO", model_name or "auto"),
                ("TOTAL DE OBSERVACIONES", str(len(observations))),
            ],
            "criterion": (
                "revision interna de la memoria de calculo, verificando coherencia entre titulos, secciones, "
                "dimensiones, materiales, armado, notas tecnicas y consistencia documental."
            ),
            "detail_intro": (
                "Las observaciones siguientes corresponden a la revision interna de la memoria de calculo, "
                "identificando omisiones, contradicciones y puntos de ajuste dentro del mismo documento."
            ),
            "reading_intro": (
                "Los siguientes recortes fueron detectados automaticamente en la lectura tecnica. ",
                "Sirven como respaldo directo de lo que el sistema logro abrir y extraer desde la memoria revisada.",
            ),
            "visual_intro": (
                "Las siguientes referencias visuales fueron generadas automaticamente durante la revision. ",
                "Se incluyen para ubicar mejor la pagina o el fragmento asociado a cada observacion de memoria.",
            ),
            "actions": lambda counts: [
                f"Corregir con prioridad las {counts['critico'] + counts['alta']} observaciones criticas o altas antes del cierre de la revision.",
                "Actualizar la memoria de calculo y sus notas, tablas y detalles asociados para mantener consistencia interna.",
                "Emitir una nueva revision de la memoria con control de cambios y validacion final del especialista.",
            ],
            "empty_message": (
                "No se registraron observaciones para esta revision de memoria. "
                "Se recomienda verificar la calidad del insumo documental antes de cerrar la revision."
            ),
            "show_memory": True,
            "show_plan": False,
        }
    if scope == "plan":
        return {
            "title": "INFORME DE REVISION DE PLANO",
            "subtitle": "Observaciones Tecnicas del Plano Revisado",
            "data_rows": lambda project_name, plan_name, memory_name, analysis_started_at, model_name, observations: [
                ("PROYECTO", project_name or "-"),
                ("PLANO / CAD", plan_name or "-"),
                ("FECHA DE REVISION", (analysis_started_at or "")[:16].replace("T", " ")),
                ("MODELO IA UTILIZADO", model_name or "auto"),
                ("TOTAL DE OBSERVACIONES", str(len(observations))),
            ],
            "criterion": (
                "revision interna del plano o archivo CAD, verificando coherencia grafica, notas, dimensiones, "
                "rotulos, identificadores y consistencia documental del mismo insumo."
            ),
            "detail_intro": (
                "Las observaciones siguientes corresponden a la revision interna del plano revisado, "
                "identificando omisiones, contradicciones y puntos de ajuste dentro del mismo archivo."
            ),
            "reading_intro": (
                "Los siguientes recortes fueron detectados automaticamente en la lectura tecnica. ",
                "Sirven como respaldo directo de lo que el sistema logro abrir y extraer desde el plano revisado.",
            ),
            "visual_intro": (
                "Las siguientes referencias visuales fueron generadas automaticamente durante la revision. ",
                "Se incluyen para ubicar mejor el layout, pagina o fragmento asociado a cada observacion del plano.",
            ),
            "actions": lambda counts: [
                f"Corregir con prioridad las {counts['critico'] + counts['alta']} observaciones criticas o altas antes del cierre de la revision.",
                "Actualizar el plano revisado y sus notas para mantener consistencia interna del documento.",
                "Emitir una nueva revision del plano con control de cambios y validacion final del especialista.",
            ],
            "empty_message": (
                "No se registraron observaciones para esta revision de plano. "
                "Se recomienda verificar la calidad del insumo documental antes de cerrar la revision."
            ),
            "show_memory": False,
            "show_plan": True,
        }
    return {
        "title": "INFORME DE COMPATIBILIZACION",
        "subtitle": "Analisis de Interferencias y Observaciones Tecnicas",
        "data_rows": lambda project_name, plan_name, memory_name, analysis_started_at, model_name, observations: [
            ("PROYECTO", project_name or "-"),
            ("PLANO / CAD", plan_name or "-"),
            ("MEMORIA DESCRIPTIVA", memory_name or "-"),
            ("FECHA DE ANALISIS", (analysis_started_at or "")[:16].replace("T", " ")),
            ("MODELO IA UTILIZADO", model_name or "auto"),
            ("TOTAL DE OBSERVACIONES", str(len(observations))),
        ],
        "criterion": (
            "compatibilizacion entre memoria descriptiva/memoria de calculo y planos estructurales, "
            "revisando geometria, armado, materiales, estados, notas tecnicas y consistencia documental."
        ),
        "detail_intro": (
            "Las observaciones siguientes presentan el cruce tecnico entre la memoria y los planos, "
            "identificando incompatibilidades, omisiones y puntos de revision que deben corregirse "
            "antes de la aprobacion final o ejecucion en obra."
        ),
        "reading_intro": (
            "Los siguientes recortes fueron detectados automaticamente en la lectura tecnica. ",
            "Sirven como respaldo directo de lo que el sistema logro abrir y extraer desde memoria y planos antes de compatibilizar.",
        ),
        "visual_intro": (
            "Las siguientes capturas fueron generadas automaticamente durante la revision. ",
            "El modelo de AutoCAD se toma como fuente principal y los layouts se usan como apoyo visual.",
        ),
        "actions": lambda counts: [
            f"Corregir con prioridad las {counts['critico'] + counts['alta']} observaciones criticas o altas antes de la aprobacion final.",
            "Actualizar en paralelo memoria, planos y detalles constructivos para evitar inconsistencias entre especialidades.",
            "Emitir una nueva revision del expediente con control de cambios y validacion final por el especialista estructural.",
        ],
        "empty_message": (
            "No se registraron observaciones para esta sesion. "
            "Se recomienda verificar la calidad del insumo documental antes de cerrar la revision."
        ),
        "show_memory": True,
        "show_plan": True,
    }


def generate_report_docx_bytes(
    *,
    project_name: str,
    plan_name: str,
    memory_name: str,
    analysis_started_at: str,
    model_name: str,
    observations: list[dict[str, Any]],
    evidences: list[dict[str, str]] | None = None,
    reading_evidences: list[dict[str, Any]] | None = None,
    report_scope: str = "compatibility",
) -> bytes | None:
    try:
        from docx import Document  # type: ignore[import-untyped]
        from docx.enum.text import WD_ALIGN_PARAGRAPH  # type: ignore[import-untyped]
        from docx.shared import Pt, RGBColor, Cm  # type: ignore[import-untyped]
    except ImportError:
        return None

    hooks = _report_hooks()
    build_sections = hooks["build_observation_report_sections"]
    severity_label = hooks["severity_label"]
    copy = _report_copy(report_scope)

    observations = [
        obs
        for obs in observations
        if str(obs.get("estado_obs") or obs.get("estado") or "").upper().strip() != "CONFORME"
        and str(obs.get("titulo") or obs.get("titulo_ia") or "").strip().lower() != "analisis ia (texto libre)"
    ]
    evidences = evidences or []
    reading_evidences = reading_evidences or []

    def set_cell_bg(cell, hex_color: str):
        from docx.oxml import parse_xml  # type: ignore[import-untyped]

        tc = cell._tc
        tc_pr = tc.get_or_add_tcPr()
        shd = parse_xml(
            f'<w:shd xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            f'w:fill="{hex_color}" w:color="auto" w:val="clear"/>'
        )
        tc_pr.append(shd)

    def write_cell(cell, text: str, *, bold: bool = False, size: int = 9, color: tuple[int, int, int] | None = None, align=None) -> None:
        cell.paragraphs[0].clear()
        run = cell.paragraphs[0].add_run(text)
        run.bold = bold
        run.font.size = Pt(size)
        if color is not None:
            run.font.color.rgb = RGBColor(*color)
        if align is not None:
            cell.paragraphs[0].alignment = align

    def add_small_spacer(doc) -> None:
        paragraph = doc.add_paragraph()
        paragraph.paragraph_format.space_after = Pt(3)

    def clean_text(value: str, fallback: str = "No especificado") -> str:
        text = " ".join(repair_text(value).split())
        return text if text else fallback

    def severity_fill(severity: str) -> str:
        return {
            "critico": "C00000",
            "alta": "FF0000",
            "media": "FF8500",
            "baja": "0070C0",
        }.get(severity, "4F4F4F")

    def severity_risk_text(severity: str) -> str:
        return {
            "critico": "Riesgo alto de incumplimiento estructural o afectacion directa a la seguridad.",
            "alta": "Requiere correccion previa a la emision final del expediente o ejecucion en obra.",
            "media": "Debe revisarse y alinearse para evitar inconsistencias de construccion o metrados.",
            "baja": "Corresponde a un ajuste de coordinacion o precision documental.",
        }.get(severity, "Requiere revision tecnica adicional.")

    doc = Document()

    for section in doc.sections:
        section.top_margin = Cm(2)
        section.bottom_margin = Cm(2)
        section.left_margin = Cm(2.5)
        section.right_margin = Cm(2.5)

    portada = doc.add_paragraph()
    portada.alignment = WD_ALIGN_PARAGRAPH.CENTER
    portada.add_run("\n\n")

    title = doc.add_heading(copy["title"], level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.runs[0].font.color.rgb = RGBColor(0x1F, 0x39, 0x64)

    subtitle = doc.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = subtitle.add_run(copy["subtitle"])
    run.font.size = Pt(14)
    run.font.bold = True
    run.font.color.rgb = RGBColor(0x2F, 0x54, 0x96)

    add_small_spacer(doc)

    data_rows = copy["data_rows"](project_name, plan_name, memory_name, analysis_started_at, model_name, observations)
    table = doc.add_table(rows=len(data_rows), cols=2)
    table.style = "Table Grid"
    for index, (label, value) in enumerate(data_rows):
        row_cells = table.rows[index].cells
        set_cell_bg(row_cells[0], "DCE6F1")
        write_cell(row_cells[0], label, bold=True, size=9)
        write_cell(row_cells[1], clean_text(value, "-"), size=9)

    add_small_spacer(doc)

    doc.add_heading("1. RESUMEN EJECUTIVO", level=1)

    counts = {"critico": 0, "alta": 0, "media": 0, "baja": 0}
    for obs in observations:
        sev = str(obs.get("severidad") or "media").lower()
        counts[sev if sev in counts else "media"] += 1

    summary_tbl = doc.add_table(rows=2, cols=5)
    summary_tbl.style = "Table Grid"
    headers = ["SEVERIDAD", "CRITICO", "ALTA", "MEDIA", "BAJA"]
    hex_colors = ["DCE6F1", "C00000", "FF0000", "FF8500", "0070C0"]
    text_colors = ["000000", "FFFFFF", "FFFFFF", "FFFFFF", "FFFFFF"]
    values = ["TOTAL", str(counts["critico"]), str(counts["alta"]), str(counts["media"]), str(counts["baja"])]

    for idx, (header, fill, text_color) in enumerate(zip(headers, hex_colors, text_colors)):
        cell = summary_tbl.rows[0].cells[idx]
        set_cell_bg(cell, fill)
        write_cell(
            cell,
            header,
            bold=True,
            size=9,
            color=(int(text_color[:2], 16), int(text_color[2:4], 16), int(text_color[4:], 16)),
            align=WD_ALIGN_PARAGRAPH.CENTER,
        )

    for idx, (value, fill, text_color) in enumerate(zip(values, hex_colors, text_colors)):
        cell = summary_tbl.rows[1].cells[idx]
        set_cell_bg(cell, fill if idx > 0 else "FFFFFF")
        write_cell(
            cell,
            value,
            bold=True,
            size=11,
            color=(int(text_color[:2], 16), int(text_color[2:4], 16), int(text_color[4:], 16)),
            align=WD_ALIGN_PARAGRAPH.CENTER,
        )

    summary = doc.add_paragraph()
    summary.add_run("Hallazgo principal: ").bold = True
    if not observations:
        summary.add_run(copy["empty_message"])
    else:
        severe_count = counts["critico"] + counts["alta"]
        summary.add_run(
            f"Se identificaron {len(observations)} observaciones tecnicas, de las cuales {severe_count} "
            "son de atencion prioritaria (criticas o altas)."
        )

    scope = doc.add_paragraph()
    scope.add_run("Criterio de revision: ").bold = True
    scope.add_run(copy["criterion"])

    add_small_spacer(doc)

    doc.add_heading("2. MATRIZ CONSOLIDADA DE OBSERVACIONES", level=1)
    matrix = doc.add_table(rows=1, cols=5)
    matrix.style = "Table Grid"
    header_items = [("N°", "2F5496"), ("SEVERIDAD", "2F5496"), ("ELEMENTO", "2F5496"), ("UBICACION", "2F5496"), ("ESTADO", "2F5496")]
    for idx, (text, fill) in enumerate(header_items):
        set_cell_bg(matrix.rows[0].cells[idx], fill)
        write_cell(matrix.rows[0].cells[idx], text, bold=True, size=9, color=(255, 255, 255), align=WD_ALIGN_PARAGRAPH.CENTER)

    for idx, obs in enumerate(observations, start=1):
        row = matrix.add_row().cells
        state_label = clean_text((obs.get("estado_obs") or obs.get("estado") or "OBSERVACION").upper(), "OBSERVACION")
        sev = str(obs.get("severidad") or "media").lower()
        write_cell(row[0], str(idx), size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
        set_cell_bg(row[1], severity_fill(sev))
        write_cell(row[1], severity_label.get(sev, sev.upper()), bold=True, size=9, color=(255, 255, 255), align=WD_ALIGN_PARAGRAPH.CENTER)
        write_cell(row[2], clean_text(str(obs.get("elemento") or obs.get("tipo") or "-")), size=9)
        write_cell(row[3], clean_text(str(obs.get("ubicacion") or "-")), size=9)
        write_cell(row[4], state_label, bold=True, size=9, align=WD_ALIGN_PARAGRAPH.CENTER)

    add_small_spacer(doc)

    doc.add_heading(f"3. DETALLE DE OBSERVACIONES TECNICAS ({len(observations)})", level=1)
    doc.add_paragraph(copy["detail_intro"])
    add_small_spacer(doc)

    for index, obs in enumerate(observations, start=1):
        severity = str(obs.get("severidad") or "media").lower()
        sev_label = severity_label.get(severity, severity.upper())
        sections = build_sections(
            {
                "titulo": obs.get("titulo") or obs.get("titulo_ia") or "",
                "elemento": obs.get("elemento") or "",
                "ubicacion": obs.get("ubicacion") or "",
                "estado_obs": obs.get("estado_obs") or obs.get("estado") or "",
                "memoria_calculo": obs.get("memoria_calculo") or "",
                "plano_cad": obs.get("plano_cad") or "",
                "descripcion": obs.get("descripcion") or obs.get("resumen_ia") or "",
                "recomendacion": obs.get("recomendacion") or obs.get("recomendacion_ia") or "",
                "tipo": obs.get("tipo") or "",
            }
        )
        header_tbl = doc.add_table(rows=1, cols=1)
        header_tbl.style = "Table Grid"
        header_cell = header_tbl.rows[0].cells[0]
        set_cell_bg(header_cell, severity_fill(severity))
        write_cell(
            header_cell,
            f"  OBSERVACION N° {index:02d}  [{sev_label}]  -  {clean_text(sections['title'], 'OBSERVACION TECNICA').upper()}",
            bold=True,
            size=10,
            color=(255, 255, 255),
        )

        info_tbl = doc.add_table(rows=3, cols=2)
        info_tbl.style = "Table Grid"
        for row in info_tbl.rows:
            for cell in row.cells:
                set_cell_bg(cell, "EBF3FB")
        write_cell(info_tbl.rows[0].cells[0], f"Elemento: {clean_text(sections['element'])}", bold=True, size=9)
        write_cell(
            info_tbl.rows[0].cells[1],
            f"Pagina de referencia: {clean_text(sections.get('page_reference') or 'No identificada')}",
            bold=True,
            size=9,
        )
        write_cell(info_tbl.rows[1].cells[0], f"Ubicacion: {clean_text(sections['location'])}", bold=True, size=9)
        write_cell(info_tbl.rows[1].cells[1], f"Estado: {clean_text(sections['status'])}", bold=True, size=9)
        write_cell(info_tbl.rows[2].cells[0], f"Tipo: {clean_text(str(obs.get('tipo') or 'revision'))}", bold=True, size=9)
        write_cell(
            info_tbl.rows[2].cells[1],
            f"Donde revisar: {clean_text(sections['location'], 'el fragmento indicado')}",
            bold=True,
            size=9,
        )

        if copy["show_memory"]:
            mem_p = doc.add_paragraph()
            run = mem_p.add_run("Memoria de Calculo: ")
            run.bold = True
            run.font.size = Pt(9)
            mem_p.add_run(clean_text(sections["memory"], "Sin dato explicito en memoria.")).font.size = Pt(9)

        if copy["show_plan"]:
            plan_p = doc.add_paragraph()
            run = plan_p.add_run("Plano CAD / Evidencia: ")
            run.bold = True
            run.font.size = Pt(9)
            plan_p.add_run(clean_text(sections["plan"], "Sin dato explicito en plano.")).font.size = Pt(9)

        status_p = doc.add_paragraph()
        run = status_p.add_run("Estado: ")
        run.bold = True
        run.font.size = Pt(9)
        state_run = status_p.add_run(clean_text(sections["status"], "OBSERVACION"))
        state_run.bold = True
        state_run.font.size = Pt(9)

        analysis_p = doc.add_paragraph()
        run = analysis_p.add_run("Analisis tecnico: ")
        run.bold = True
        run.font.size = Pt(9)
        analysis_p.add_run(clean_text(sections["analysis"], "No se genero una descripcion detallada.")).font.size = Pt(9)

        risk_p = doc.add_paragraph()
        run = risk_p.add_run("Impacto / criterio tecnico: ")
        run.bold = True
        run.font.size = Pt(9)
        risk_p.add_run(severity_risk_text(severity)).font.size = Pt(9)

        rec_p = doc.add_paragraph()
        run = rec_p.add_run("Correccion requerida: ")
        run.bold = True
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor(0x7F, 0x60, 0x00)
        rec_p.add_run(
            clean_text(
                sections["recommendation"],
                "Alinear memoria y plano, corregir la documentacion tecnica y reemitir el expediente revisado.",
            )
        ).font.size = Pt(9)

        visual_label = clean_text(str(obs.get("_visual_evidence_label") or "Referencia visual"), "Referencia visual")
        visual_kind = str(obs.get("_visual_evidence_kind") or "").strip().lower()
        visual_path = Path(str(obs.get("_visual_evidence_path") or "").strip())
        if visual_label:
            visual_title = doc.add_paragraph()
            visual_run = visual_title.add_run(f"Referencia visual: {visual_label}")
            visual_run.bold = True
            visual_run.font.size = Pt(9)
        if visual_path.exists() and visual_kind == "page_capture":
            try:
                doc.add_picture(str(visual_path), width=Cm(15.8))
                doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
            except Exception:
                fallback = doc.add_paragraph()
                fallback.add_run(f"No se pudo insertar la referencia visual: {visual_path.name}").font.size = Pt(8)

        add_small_spacer(doc)

    section_number = 4

    if reading_evidences:
        doc.add_heading(f"{section_number}. EVIDENCIA DE LECTURA VERIFICADA", level=1)
        section_number += 1
        intro = doc.add_paragraph()
        intro_bold, intro_text = copy["reading_intro"]
        intro.add_run(intro_bold).bold = True
        intro.add_run(intro_text)
        add_small_spacer(doc)

        for evidence in reading_evidences[:6]:
            source_title = doc.add_paragraph()
            title_run = source_title.add_run(
                f"{str(evidence.get('source_kind') or '').upper()} | {clean_text(str(evidence.get('source_file') or '-'), '-')}"
            )
            title_run.bold = True
            title_run.font.size = Pt(9)
            method_run = source_title.add_run(f"  |  metodo: {clean_text(str(evidence.get('method') or '-'), '-')}")
            method_run.font.size = Pt(9)
            method_run.font.color.rgb = RGBColor(0x44, 0x44, 0x44)

            for clip in list(evidence.get("snippets") or [])[:3]:
                clip_p = doc.add_paragraph(style="List Bullet")
                clip_p.paragraph_format.left_indent = Cm(0.6)
                clip_p.paragraph_format.space_after = Pt(1)
                clip_label = clip_p.add_run(f"{clean_text(str(clip.get('source') or 'Fragmento'))}: ")
                clip_label.bold = True
                clip_label.font.size = Pt(9)
                clip_text = clip_p.add_run(clean_text(str(clip.get("text") or ""), "-"))
                clip_text.font.size = Pt(9)
            add_small_spacer(doc)

    if evidences:
        doc.add_heading(f"{section_number}. EVIDENCIA VISUAL AUTOMATICA", level=1)
        section_number += 1
        intro = doc.add_paragraph()
        intro_bold, intro_text = copy["visual_intro"]
        intro.add_run(intro_bold).bold = True
        intro.add_run(intro_text)
        add_small_spacer(doc)

        for evidence in evidences[:4]:
            image_path = Path(evidence.get("path") or "")
            if not image_path.exists():
                continue
            caption = doc.add_paragraph()
            caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = caption.add_run(clean_text(evidence.get("label") or image_path.name, image_path.name))
            run.bold = True
            run.font.size = Pt(9)
            try:
                doc.add_picture(str(image_path), width=Cm(16.5))
                doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
            except Exception:
                fallback = doc.add_paragraph()
                fallback.add_run(f"No se pudo insertar la imagen: {image_path.name}").font.size = Pt(8)
            add_small_spacer(doc)

    doc.add_heading(f"{section_number}. CONCLUSIONES Y ACCIONES RECOMENDADAS", level=1)
    if observations:
        actions = copy["actions"](counts)
        for action in actions:
            paragraph = doc.add_paragraph(style="List Bullet")
            paragraph.add_run(action).font.size = Pt(9)
    else:
        paragraph = doc.add_paragraph()
        paragraph.add_run(copy["empty_message"]).font.size = Pt(9)

    add_small_spacer(doc)

    note = doc.add_paragraph()
    note.alignment = WD_ALIGN_PARAGRAPH.CENTER
    note_run = note.add_run(
        f"Informe generado por LUNA IA  |  {analysis_started_at[:10] if analysis_started_at else ''}  |  Modelo: {model_name or 'auto'}"
    )
    note_run.font.size = Pt(8)
    note_run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)
    note_run.italic = True

    buffer = io.BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return buffer.read()
