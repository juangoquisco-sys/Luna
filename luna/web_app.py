"""Motor IA de LUNA para compatibilizacion de planos y memorias tecnicas.

Expone:
  - DB_PATH   : ruta al SQLite de sesiones/observaciones
  - jobs       : dict de estado de cada job en memoria
  - ejecutar_pipeline(job_id, nombre, rutas_planos, rutas_memorias)
  - generar_word_bytes(job_id) -> bytes | None
"""
from __future__ import annotations

import io
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import tempfile
import textwrap
import time
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any

from luna.compare_context import build_compare_prompt_appendix, build_fallback_compare_observations, merge_compare_observations
from luna.model_selection import display_model_name, resolve_requested_model
from luna.text_normalization import repair_text

import requests as _http
from requests.exceptions import ConnectionError as _ReqConnError, Timeout as _ReqTimeout
try:
    from dotenv import load_dotenv
except Exception:  # pragma: no cover
    load_dotenv = None

def _infer_reading_method(path: Path, extracted_text: str) -> str:
    suffix = path.suffix.lower()
    text = extracted_text or ""
    upper_text = text.upper()
    if suffix in {".doc", ".docx"}:
        if "=== PAGINA " in upper_text:
            return "word_paginated_export"
        if text.startswith("[DOC") and "MICROSOFT WORD LOCAL" in upper_text:
            return "word_missing_local_reader"
        return "word_text_extract"
    if suffix == ".pdf":
        if "=== PAGINA " in upper_text:
            return "pdf_text_paginated"
        return "pdf_text_or_ocr"
    if suffix == ".dxf":
        return "dxf_entity_text"
    if suffix == ".dwg":
        if "=== MODEL TECNICO PRINCIPAL ===" in upper_text or "=== CAPTURA LAYOUT " in upper_text:
            return "dwg_autocad_capture"
        if "BINARIO" in upper_text:
            return "dwg_binary_strings"
        return "dwg_text_extract"
    return f"{suffix.lstrip('.') or 'file'}_text_extract"


def build_reading_evidence(path: Path, extracted_text: str, max_snippets: int = 8) -> dict[str, Any]:
    method = _infer_reading_method(path, extracted_text)
    snippets: list[dict[str, Any]] = []
    seen: set[str] = set()

    marker_sections: list[tuple[str, list[str]]] = []
    current_label = ""
    current_lines: list[str] = []
    has_markers = False

    for raw_line in (extracted_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("===") and line.endswith("==="):
            has_markers = True
            if current_label or current_lines:
                marker_sections.append((current_label or "Lectura", current_lines))
            current_label = line.strip("= ").strip() or "Lectura"
            current_lines = []
            continue
        current_lines.append(line)

    if current_label or current_lines:
        marker_sections.append((current_label or "Lectura", current_lines))

    if has_markers:
        for label, lines in marker_sections:
            cleaned_lines = [item.strip() for item in lines if item.strip()]
            if not cleaned_lines:
                continue
            clip = " | ".join(cleaned_lines[:3])[:260]
            if not clip or clip in seen:
                continue
            seen.add(clip)
            snippets.append({"source": label, "text": clip})
            if len(snippets) >= max_snippets:
                break
    else:
        cleaned_lines = [line.strip() for line in (extracted_text or "").splitlines() if line.strip()]
        for index in range(0, min(len(cleaned_lines), max_snippets * 3), 3):
            chunk = cleaned_lines[index : index + 3]
            clip = " | ".join(chunk)[:260]
            if not clip or clip in seen:
                continue
            seen.add(clip)
            snippets.append({"source": f"Fragmento {len(snippets) + 1}", "text": clip})
            if len(snippets) >= max_snippets:
                break

    return {
        "file_name": path.name,
        "file_type": path.suffix.lower(),
        "method": method,
        "chars": len(extracted_text or ""),
        "snippets": snippets,
    }


# ---------------------------------------------------------------------------
# Rutas y estado global
# ---------------------------------------------------------------------------

DB_PATH = Path(__file__).resolve().parents[1] / "data" / "luna_ia.db"
EVIDENCE_ROOT = Path(__file__).resolve().parents[1] / "data" / "evidencias"
JOB_ARCHIVE_ROOT = Path(__file__).resolve().parents[1] / "data" / "jobs"

if load_dotenv is not None:
    load_dotenv(Path(__file__).resolve().parents[1] / "app" / ".env")

jobs: dict[str, dict[str, Any]] = {}

OLLAMA_API_URL = os.getenv("OLLAMA_API_URL", "http://localhost:11434").rstrip("/")
LUNA_LLM_PROVIDER = os.getenv("LUNA_LLM_PROVIDER", "ollama").strip().lower()
LUNA_LLM_BASE_URL = os.getenv("LUNA_LLM_BASE_URL", "").strip().rstrip("/")
LUNA_LLM_API_KEY = os.getenv("LUNA_LLM_API_KEY", "").strip()
LUNA_LLM_MODEL = os.getenv("LUNA_LLM_MODEL", "").strip()
LUNA_LLM_MODELS = [item.strip() for item in os.getenv("LUNA_LLM_MODELS", "").split(",") if item.strip()]

# --- Segundo proveedor LLM (opcional) ---
LUNA_LLM2_PROVIDER = os.getenv("LUNA_LLM2_PROVIDER", "").strip().lower()
LUNA_LLM2_BASE_URL = os.getenv("LUNA_LLM2_BASE_URL", "").strip().rstrip("/")
LUNA_LLM2_API_KEY = os.getenv("LUNA_LLM2_API_KEY", "").strip()
LUNA_LLM2_MODEL = os.getenv("LUNA_LLM2_MODEL", "").strip()
LUNA_LLM2_MODELS = [item.strip() for item in os.getenv("LUNA_LLM2_MODELS", "").split(",") if item.strip()]

DEFAULT_MODEL = os.getenv("LUNA_IA_MODEL", "llama3")
MAX_CHARS_PER_DOC = int(os.getenv("LUNA_MAX_CHARS_DOC", "8000"))

# ---------------------------------------------------------------------------
# SQLite — esquema
# ---------------------------------------------------------------------------

def _init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    JOB_ARCHIVE_ROOT.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sesiones (
                id             TEXT    PRIMARY KEY,
                nombre         TEXT    NOT NULL DEFAULT '',
                archivo_plano  TEXT    NOT NULL DEFAULT '',
                archivo_memoria TEXT   NOT NULL DEFAULT '',
                ruta_plano     TEXT    NOT NULL DEFAULT '[]',
                ruta_memoria   TEXT    NOT NULL DEFAULT '[]',
                estado         TEXT    NOT NULL DEFAULT 'procesando',
                fecha_inicio   TEXT    NOT NULL DEFAULT '',
                fecha_fin      TEXT,
                total_obs      INTEGER NOT NULL DEFAULT 0,
                modelo         TEXT    NOT NULL DEFAULT '',
                progreso       INTEGER NOT NULL DEFAULT 0,
                log_texto      TEXT    NOT NULL DEFAULT '',
                estado_texto   TEXT    NOT NULL DEFAULT 'Iniciando...'
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS observaciones (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                sesion_id     TEXT    NOT NULL,
                titulo        TEXT    NOT NULL DEFAULT '',
                tipo          TEXT    NOT NULL DEFAULT 'observacion',
                severidad     TEXT    NOT NULL DEFAULT 'media',
                ubicacion     TEXT    NOT NULL DEFAULT '',
                descripcion   TEXT    NOT NULL DEFAULT '',
                recomendacion TEXT    NOT NULL DEFAULT '',
                elemento      TEXT    NOT NULL DEFAULT '',
                memoria_calculo TEXT  NOT NULL DEFAULT '',
                plano_cad     TEXT    NOT NULL DEFAULT '',
                estado_obs    TEXT    NOT NULL DEFAULT '',
                FOREIGN KEY (sesion_id) REFERENCES sesiones(id) ON DELETE CASCADE
            );
            """
        )
        # Migrar columnas nuevas en tablas existentes
        existing_ses = {r[1] for r in conn.execute("PRAGMA table_info(sesiones)").fetchall()}
        for col, definition in [
            ("modelo",           "TEXT NOT NULL DEFAULT ''"),
            ("progreso",         "INTEGER NOT NULL DEFAULT 0"),
            ("log_texto",        "TEXT NOT NULL DEFAULT ''"),
            ("estado_texto",     "TEXT NOT NULL DEFAULT 'Iniciando...'"),
            ("ultima_actividad", "TEXT NOT NULL DEFAULT ''"),
            ("worker_pid",       "INTEGER NOT NULL DEFAULT 0"),
            ("evidencias_json",  "TEXT NOT NULL DEFAULT '[]'"),
        ]:
            if col not in existing_ses:
                conn.execute(f"ALTER TABLE sesiones ADD COLUMN {col} {definition}")
        conn.commit()


_init_db()

# ---------------------------------------------------------------------------
# Extraccion de texto
# ---------------------------------------------------------------------------

def _find_tesseract_cmd() -> str | None:
    candidates = [
        os.getenv("TESSERACT_CMD", "").strip(),
        shutil.which("tesseract") or "",
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _find_autocad_core_console() -> str | None:
    candidates = [
        os.getenv("ACCORECONSOLE_EXE", "").strip(),
        shutil.which("accoreconsole") or "",
        r"C:\Program Files\Autodesk\AutoCAD 2025\accoreconsole.exe",
        r"C:\Program Files\Autodesk\AutoCAD 2024\accoreconsole.exe",
        r"C:\Program Files\Autodesk\AutoCAD 2023\accoreconsole.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _find_winword_exe() -> str | None:
    candidates = [
        os.getenv("WINWORD_EXE", "").strip(),
        shutil.which("winword") or "",
        r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE",
        r"C:\Program Files (x86)\Microsoft Office\root\Office16\WINWORD.EXE",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _find_autocad_gui_exe() -> str | None:
    candidates = [
        os.getenv("AUTOCAD_EXE", "").strip(),
        shutil.which("acad") or "",
        r"C:\Program Files\Autodesk\AutoCAD 2025\acad.exe",
        r"C:\Program Files\Autodesk\AutoCAD 2024\acad.exe",
        r"C:\Program Files\Autodesk\AutoCAD 2023\acad.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _module_available(module_name: str) -> bool:
    try:
        __import__(module_name)
        return True
    except Exception:
        return False


def get_local_program_status() -> dict[str, Any]:
    word_path = _find_winword_exe()
    autocad_core_path = _find_autocad_core_console()
    autocad_gui_path = _find_autocad_gui_exe()
    tesseract_path = _find_tesseract_cmd()

    python_docx_ok = _module_available("docx")
    ezdxf_ok = _module_available("ezdxf")
    pymupdf_ok = _module_available("fitz")
    pytesseract_ok = _module_available("pytesseract")
    pythoncom_ok = _module_available("pythoncom")
    win32com_ok = _module_available("win32com.client")

    word_support = "completo" if (word_path or python_docx_ok) else "sin_soporte"
    plan_support = "completo" if (autocad_core_path or autocad_gui_path or ezdxf_ok or pymupdf_ok) else "sin_soporte"
    dwg_support = (
        "alto"
        if (autocad_core_path or autocad_gui_path)
        else ("basico" if (win32com_ok and pythoncom_ok) else "limitado")
    )

    return {
        "runtime": {
            "platform": platform.system(),
            "platform_release": platform.release(),
            "python_version": platform.python_version(),
        },
        "document_support": [
            {
                "document": "Word (.doc/.docx)",
                "support_level": word_support,
                "details": "Microsoft Word local + python-docx"
                if word_path
                else ("python-docx" if python_docx_ok else "sin lector local"),
            },
            {
                "document": "Plano PDF/DXF",
                "support_level": plan_support,
                "details": "PyMuPDF / ezdxf / AutoCAD local"
                if (pymupdf_ok or ezdxf_ok or autocad_core_path or autocad_gui_path)
                else "sin lector tecnico suficiente",
            },
            {
                "document": "DWG",
                "support_level": dwg_support,
                "details": "AutoCAD/Core Console"
                if (autocad_core_path or autocad_gui_path)
                else (
                    "solo cadenas binarias o COM parcial"
                    if (win32com_ok or pythoncom_ok)
                    else "sin AutoCAD detectado"
                ),
            },
        ],
        "programs": [
            {
                "key": "microsoft_word",
                "name": "Microsoft Word",
                "available": bool(word_path),
                "path": word_path or "",
                "purpose": "Lectura DOC/DOCX y exportacion paginada.",
            },
            {
                "key": "autocad_gui",
                "name": "AutoCAD",
                "available": bool(autocad_gui_path),
                "path": autocad_gui_path or "",
                "purpose": "Lectura tecnica de DWG por COM.",
            },
            {
                "key": "autocad_core_console",
                "name": "AutoCAD Core Console",
                "available": bool(autocad_core_path),
                "path": autocad_core_path or "",
                "purpose": "Conversion automatica DWG -> DXF.",
            },
            {
                "key": "tesseract",
                "name": "Tesseract OCR",
                "available": bool(tesseract_path),
                "path": tesseract_path or "",
                "purpose": "OCR para PDF o imagenes sin texto seleccionable.",
            },
        ],
        "libraries": [
            {"key": "python_docx", "name": "python-docx", "available": python_docx_ok},
            {"key": "ezdxf", "name": "ezdxf", "available": ezdxf_ok},
            {"key": "pymupdf", "name": "PyMuPDF", "available": pymupdf_ok},
            {"key": "pytesseract", "name": "pytesseract", "available": pytesseract_ok},
            {"key": "pythoncom", "name": "pythoncom", "available": pythoncom_ok},
            {"key": "win32com", "name": "win32com", "available": win32com_ok},
        ],
    }


def _clean_extracted_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\x00", " ")
    text = re.sub(r"[\t\x0b\x0c]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    cleaned_lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in cleaned_lines if line).strip()


def _clean_cad_text(text: str) -> str:
    text = text.replace("\\P", "\n")
    text = text.replace('\\"', '"')
    text = text.replace("%%C", "Ø")
    text = text.replace("%%D", "°")
    text = text.replace("%%P", "±")
    text = re.sub(r"\{\\[^;{}]+;", "", text)
    text = re.sub(r"\\[A-Za-z0-9]+;", "", text)
    text = text.replace("{", "").replace("}", "")
    text = text.replace("\\~", " ")
    return _clean_extracted_text(text)


def _extract_pdf_paginated_text(path: Path, max_pages: int = 40) -> str:
    try:
        import fitz  # type: ignore[import-untyped]

        doc = fitz.open(str(path))
        pages: list[str] = []
        for page_number, page in enumerate(doc[: min(len(doc), max_pages)], start=1):
            blocks = page.get_text("blocks") or []
            page_parts = []
            for block in blocks:
                if len(block) < 5:
                    continue
                text = _clean_extracted_text(str(block[4]))
                if text:
                    page_parts.append(text)
            page_text = "\n".join(page_parts).strip()
            if page_text:
                pages.append(f"=== PAGINA {page_number} ===\n{page_text}")
        return "\n\n".join(pages).strip()
    except Exception:
        return ""


def _export_word_to_format_via_office(path: Path, file_format: int, output_name: str) -> Path | None:
    if platform.system() != "Windows" or not _find_winword_exe():
        return None

    with tempfile.TemporaryDirectory(prefix="luna_word_export_") as tmp_dir:
        tmp = Path(tmp_dir)
        output_path = tmp / output_name
        script = tmp / "export_word.ps1"
        script_text = "\n".join(
            [
                '$ErrorActionPreference = "Stop"',
                f'$source = "{str(path.resolve()).replace("`", "``")}"',
                f'$target = "{str(output_path.resolve()).replace("`", "``")}"',
                "$word = $null",
                "$document = $null",
                "try {",
                "  $word = New-Object -ComObject Word.Application",
                "  $word.Visible = $false",
                "  $word.DisplayAlerts = 0",
                "  $document = $word.Documents.Open($source, $false, $true)",
                f"  $document.SaveAs([ref]$target, [ref]{file_format})",
                "}",
                "finally {",
                "  if ($document -ne $null) { $document.Close([ref]$false) }",
                "  if ($word -ne $null) { $word.Quit() }",
                "  [System.GC]::Collect()",
                "  [System.GC]::WaitForPendingFinalizers()",
                "}",
            ]
        )
        script.write_text(script_text, encoding="utf-8")
        try:
            subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(script),
                ],
                capture_output=True,
                text=True,
                timeout=120,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if output_path.exists() and output_path.stat().st_size > 0:
                persistent_path = Path(tempfile.gettempdir()) / f"luna_{output_name}"
                shutil.copy2(output_path, persistent_path)
                return persistent_path
        except Exception:
            pass
    return None


def _extract_word_paginated_via_office(path: Path) -> str:
    pdf_path = _export_word_to_format_via_office(path, 17, f"{path.stem}_word.pdf")
    if not pdf_path:
        return ""
    return _extract_pdf_paginated_text(pdf_path)


def _extract_word_via_office(path: Path) -> str:
    out_txt = _export_word_to_format_via_office(path, 7, f"{path.stem}_word.txt")
    if out_txt and out_txt.exists():
        try:
            text = out_txt.read_text(encoding="utf-16", errors="ignore")
            return _clean_extracted_text(text)
        except Exception:
            pass
    return ""


def _open_word_document(path: Path) -> tuple[Any, Any, bool]:
    if platform.system() != "Windows" or not _find_winword_exe():
        raise RuntimeError("Microsoft Word local no disponible")

    try:
        import win32com.client  # type: ignore[import-untyped]
    except Exception as exc:
        raise RuntimeError("COM de Word no disponible") from exc

    word_app = win32com.client.DispatchEx("Word.Application")
    document = None
    isolated_instance = True
    try:
        word_app.Visible = False
        word_app.DisplayAlerts = 0
        document = word_app.Documents.Open(str(path.resolve()), False, True)
    except Exception:
        try:
            word_app.Quit()
        except Exception:
            pass
        raise
    return word_app, document, isolated_instance


def _get_window_pid(hwnd: int) -> int:
    if not hwnd:
        return 0
    try:
        import win32process  # type: ignore[import-untyped]

        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return int(pid or 0)
    except Exception:
        return 0


def _terminate_pid(pid: int) -> None:
    if not pid:
        return
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except Exception:
        pass


def _close_word_document(word_app: Any, document: Any, isolated_instance: bool) -> None:
    pid = 0
    try:
        pid = _get_window_pid(int(getattr(getattr(word_app, "ActiveWindow", None), "Hwnd", 0) or getattr(word_app, "Hwnd", 0) or 0))
    except Exception:
        pid = 0
    try:
        if document is not None:
            document.Close(False)
    except Exception:
        pass
    if word_app is not None and isolated_instance:
        try:
            word_app.Quit()
        except Exception:
            pass
        _terminate_pid(pid)


def _extract_word_from_open_document(path: Path, document: Any) -> str:
    pdf_text = ""
    raw_text = ""

    with tempfile.TemporaryDirectory(prefix="luna_word_open_") as tmp_dir:
        tmp = Path(tmp_dir)
        pdf_path = tmp / f"{path.stem}_open.pdf"
        try:
            document.SaveAs(str(pdf_path), 17)
            pdf_text = _extract_pdf_paginated_text(pdf_path)
        except Exception:
            pdf_text = ""
        try:
            raw_text = _clean_extracted_text(str(document.Content.Text))
        except Exception:
            raw_text = ""

    if pdf_text.count("=== PAGINA") >= 2 and len(pdf_text) >= 1500:
        return pdf_text
    if raw_text:
        return raw_text
    return pdf_text


def _extract_dwg_binary_strings(path: Path) -> str:
    try:
        data = path.read_bytes()
    except Exception as exc:
        return f"[DWG: {path.name} — error al abrir binario: {exc}]"

    hits = re.findall(rb"[ -~]{5,}", data)
    cleaned = []
    seen = set()
    for hit in hits:
        text = hit.decode("latin1", errors="ignore").strip()
        text = re.sub(r"\s+", " ", text)
        if len(text) < 5 or len(text) > 220:
            continue
        if text in seen:
            continue
        # Priorizar cadenas con pinta de texto técnico/capas/rotulación.
        if re.search(r"[A-Za-zÁÉÍÓÚáéíóúÑñ]", text):
            seen.add(text)
            cleaned.append(text)
        if len(cleaned) >= 400:
            break

    if cleaned:
        return "\n".join(cleaned)
    return f"[DWG: {path.name} — binario sin cadenas textuales útiles]"


def _is_structural_detail_text(text: str) -> bool:
    normalized = _normalize_search_token(text)
    patterns = [
        r"\b(?:VP|VS|VT|VM|VE|VR|VG|V)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
        r"\b(?:CT|COL|C)-[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
        r"\bZC-[A-Z0-9\-]+\b",
        r"\bPE-[A-Z0-9\-]+\b",
        r"\bEJE\s+[A-Z0-9\-]+\b",
        r"\bCORTE\s+[A-Z0-9\-]+\b",
        r"\b\d{1,3}\s?X\s?\d{1,3}\b",
        r"\b\d{1,2}O\d(?:/\d)?",
        r"\bLOSA\b",
        r"\bMURO\b",
        r"\bENCOFRADO\b",
        r"\bACERO\b",
    ]
    return any(re.search(pattern, normalized) for pattern in patterns)


def _is_title_block_text(text: str) -> bool:
    normalized = _normalize_search_token(text)
    markers = [
        "REGION",
        "UBICACION",
        "PROYECTO",
        "PLANO",
        "PROVINCIA",
        "DISTRITO",
        "ESPECIALIDAD",
        "COORDINADOR DE PROYECTO",
        "ESCALA",
        "INDICADA",
        "PROFESIONAL A CARGO DE ESPECIALIDAD",
        "UNIDAD EJECUTORA",
        "CODIGO LOCAL",
        "CODIGO UNIFICADO",
        "COD. MODULAR",
        "FECHA",
        "RESPONSABLE",
        "NOMBRE",
        "CIP",
        "LAMINA",
        "CODIGO DE PLANO",
        "MUNICIPALIDAD",
        "INSTITUCION EDUCATIVA",
        "I.E. GLORIOSO",
    ]
    return any(marker in normalized for marker in markers)


def _select_primary_model_texts(model_texts: list[dict[str, Any]], limit: int = 220) -> list[str]:
    structural: list[str] = []
    supporting: list[str] = []
    seen = set()

    for item in model_texts:
        text = (item.get("text") or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        if _is_structural_detail_text(text):
            structural.append(text)
        elif not _is_title_block_text(text):
            supporting.append(text)

    return (structural + supporting)[:limit]


def _is_autocad_busy_error(exc: Exception) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    return (
        "rechazada por el destinatario" in text
        or "call was rejected by callee" in text
        or "-2147418111" in text
    )


def _autocad_retry(func: Any, attempts: int = 20, delay: float = 0.25) -> Any:
    last_error = None
    for _ in range(attempts):
        try:
            return func()
        except Exception as exc:
            if not _is_autocad_busy_error(exc):
                raise
            last_error = exc
            time.sleep(delay)
    if last_error is not None:
        raise last_error
    raise RuntimeError("Llamada COM de AutoCAD sin resultado")


def _autocad_set(obj: Any, attr: str, value: Any) -> None:
    _autocad_retry(lambda: setattr(obj, attr, value))


def _autocad_getvar(doc: Any, name: str) -> Any:
    return _autocad_retry(lambda: doc.GetVariable(name))


def _open_autocad_document(win32_client: Any, source_path: Path) -> tuple[Any, Any, bool, int]:
    app = None
    doc = None
    isolated_instance = False
    instance_pid = 0

    dispatch_ex = getattr(win32_client, "DispatchEx", None)
    if callable(dispatch_ex):
        try:
            app = _autocad_retry(lambda: dispatch_ex("AutoCAD.Application"))
            isolated_instance = True
        except Exception:
            app = None

    if app is None:
        app = _autocad_retry(lambda: win32_client.Dispatch("AutoCAD.Application"))

    _autocad_set(app, "Visible", False)

    open_variants = [
        (str(source_path), False),
        (str(source_path),),
    ]
    for args in open_variants:
        try:
            _autocad_retry(lambda args=args: app.Documents.Open(*args), attempts=30, delay=0.4)
            doc = _autocad_retry(lambda: app.ActiveDocument, attempts=30, delay=0.2)
            break
        except TypeError:
            continue
        except Exception:
            if len(args) == 1:
                raise

    if doc is None:
        raise RuntimeError(f"No se pudo abrir el DWG: {source_path.name}")

    try:
        instance_pid = _get_window_pid(int(getattr(app, "HWND", 0) or getattr(app, "Hwnd", 0) or 0))
    except Exception:
        instance_pid = 0

    return app, doc, isolated_instance, instance_pid


def _close_autocad_document(app: Any, doc: Any, isolated_instance: bool, instance_pid: int = 0) -> None:
    pid = instance_pid
    if not pid:
        try:
            pid = _get_window_pid(int(getattr(app, "HWND", 0) or getattr(app, "Hwnd", 0) or 0))
        except Exception:
            pid = 0
    try:
        if doc is not None:
            try:
                _autocad_set(doc, "Saved", True)
            except Exception:
                pass
            try:
                _autocad_retry(lambda: doc.Close(False), attempts=10, delay=0.2)
            except Exception:
                try:
                    _autocad_retry(lambda: doc.Close(), attempts=10, delay=0.2)
                except Exception:
                    pass
    finally:
        if app is not None and isolated_instance:
            try:
                quit_method = getattr(app, "Quit", None)
                if callable(quit_method):
                    _autocad_retry(lambda: quit_method(), attempts=10, delay=0.2)
            except Exception:
                pass
            _terminate_pid(pid)


def _capture_window_image(hwnd: int, output_path: Path) -> bool:
    if not hwnd:
        return False

    try:
        import ctypes
        import win32con  # type: ignore[import-untyped]
        import win32gui  # type: ignore[import-untyped]
        import win32ui  # type: ignore[import-untyped]
        from PIL import ImageGrab  # type: ignore[import-untyped]
    except Exception:
        return False

    output_path.parent.mkdir(parents=True, exist_ok=True)
    left = top = right = bottom = 0
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.6)
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width = max(right - left, 1)
        height = max(bottom - top, 1)

        hwnd_dc = win32gui.GetWindowDC(hwnd)
        src_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        mem_dc = src_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(src_dc, width, height)
        mem_dc.SelectObject(bitmap)
        result = ctypes.windll.user32.PrintWindow(hwnd, mem_dc.GetSafeHdc(), 2)
        if result == 1:
            bmpinfo = bitmap.GetInfo()
            bmpbytes = bitmap.GetBitmapBits(True)
            from PIL import Image  # type: ignore[import-untyped]

            image = Image.frombuffer(
                "RGB",
                (bmpinfo["bmWidth"], bmpinfo["bmHeight"]),
                bmpbytes,
                "raw",
                "BGRX",
                0,
                1,
            )
            image.save(output_path)
            return True
    except Exception:
        pass
    finally:
        try:
            mem_dc.DeleteDC()
        except Exception:
            pass
        try:
            src_dc.DeleteDC()
        except Exception:
            pass
        try:
            win32gui.ReleaseDC(hwnd, hwnd_dc)
        except Exception:
            pass
        try:
            win32gui.DeleteObject(bitmap.GetHandle())
        except Exception:
            pass

    try:
        if right > left and bottom > top:
            image = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)
            image.save(output_path)
            return True
    except Exception:
        pass
    return False


def _render_pdf_page_to_image(pdf_path: Path, output_path: Path, page_number: int = 0) -> bool:
    try:
        import fitz  # type: ignore[import-untyped]
    except Exception:
        return False

    try:
        doc = fitz.open(str(pdf_path))
        if len(doc) <= page_number:
            return False
        page = doc[page_number]
        pix = page.get_pixmap(matrix=fitz.Matrix(1.8, 1.8), alpha=False)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(output_path))
        return True
    except Exception:
        return False


def _capture_word_evidence(path: Path, output_path: Path) -> dict[str, str] | None:
    if platform.system() != "Windows" or not _find_winword_exe():
        return None

    try:
        import pythoncom  # type: ignore[import-untyped]
        import win32com.client  # type: ignore[import-untyped]
    except Exception:
        return None

    pythoncom.CoInitialize()
    word_app = None
    document = None
    try:
        word_app = win32com.client.DispatchEx("Word.Application")
        word_app.Visible = True
        document = word_app.Documents.Open(str(path.resolve()), False, True)
        try:
            word_app.ActiveWindow.View.Type = 3
            word_app.ActiveWindow.View.Zoom.Percentage = 85
        except Exception:
            pass
        time.sleep(1.5)
        hwnd = int(getattr(getattr(word_app, "ActiveWindow", None), "Hwnd", 0) or getattr(word_app, "Hwnd", 0) or 0)
        if _capture_window_image(hwnd, output_path):
            return {
                "label": f"Word - {path.name}",
                "path": str(output_path),
                "kind": "word",
                "source": path.name,
            }
    except Exception:
        pass
    finally:
        try:
            if document is not None:
                document.Close(False)
        except Exception:
            pass
        try:
            if word_app is not None:
                word_app.Quit()
        except Exception:
            pass
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass
    pdf_path = _export_word_to_format_via_office(path, 17, f"{path.stem}_evidence.pdf")
    if pdf_path and _render_pdf_page_to_image(pdf_path, output_path):
        return {
            "label": f"Word - {path.name}",
            "path": str(output_path),
            "kind": "word",
            "source": path.name,
        }
    return None


def _capture_word_evidence_from_open_document(word_app: Any, path: Path, output_path: Path) -> dict[str, str] | None:
    try:
        word_app.Visible = True
        try:
            word_app.ActiveWindow.View.Type = 3
            word_app.ActiveWindow.View.Zoom.Percentage = 85
        except Exception:
            pass
        time.sleep(1.2)
        hwnd = int(getattr(getattr(word_app, "ActiveWindow", None), "Hwnd", 0) or getattr(word_app, "Hwnd", 0) or 0)
        if _capture_window_image(hwnd, output_path):
            return {
                "label": f"Word - {path.name}",
                "path": str(output_path),
                "kind": "word",
                "source": path.name,
            }
    except Exception:
        pass
    pdf_path = _export_word_to_format_via_office(path, 17, f"{path.stem}_evidence.pdf")
    if pdf_path and _render_pdf_page_to_image(pdf_path, output_path):
        return {
            "label": f"Word - {path.name}",
            "path": str(output_path),
            "kind": "word",
            "source": path.name,
        }
    return None


def _capture_autocad_evidence(path: Path, output_dir: Path, requested_layouts: list[str] | None = None) -> list[dict[str, str]]:
    if platform.system() != "Windows":
        return []

    try:
        import pythoncom  # type: ignore[import-untyped]
        import win32com.client  # type: ignore[import-untyped]
    except Exception:
        return []

    pythoncom.CoInitialize()
    app = None
    doc = None
    isolated_instance = False
    instance_pid = 0
    try:
        app, doc, isolated_instance, instance_pid = _open_autocad_document(win32com.client, path.resolve())
        return _capture_autocad_evidence_from_open_document(app, doc, path, output_dir, requested_layouts=requested_layouts)
    except Exception:
        return []
    finally:
        _close_autocad_document(app, doc, isolated_instance, instance_pid)
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass
    return evidences


def _capture_autocad_evidence_from_open_document(
    app: Any,
    doc: Any,
    path: Path,
    output_dir: Path,
    requested_layouts: list[str] | None = None,
) -> list[dict[str, str]]:
    evidences: list[dict[str, str]] = []
    requested = {_normalize_search_token(name) for name in (requested_layouts or []) if name}
    try:
        _autocad_set(app, "Visible", True)
        hwnd = int(getattr(app, "HWND", 0) or getattr(app, "Hwnd", 0) or 0)

        try:
            _autocad_retry(lambda: doc.SetVariable("TILEMODE", 1))
            zoom_extents = getattr(app, "ZoomExtents", None)
            if callable(zoom_extents):
                _autocad_retry(lambda: zoom_extents())
            time.sleep(1.2)
            model_path = output_dir / "autocad_model.png"
            if _capture_window_image(hwnd, model_path):
                evidences.append(
                    {
                        "label": f"AutoCAD Model - {path.name}",
                        "path": str(model_path),
                        "kind": "autocad_model",
                        "source": path.name,
                    }
                )
        except Exception:
            pass

        try:
            layouts = _autocad_retry(lambda: doc.Layouts)
            layout_count = int(_autocad_retry(lambda: layouts.Count))
            for index in range(layout_count):
                layout = _autocad_retry(lambda index=index: layouts.Item(index))
                layout_name = _clean_extracted_text(str(_autocad_retry(lambda: layout.Name)))
                if not layout_name or layout_name.lower() == "model":
                    continue
                if requested and _normalize_search_token(layout_name) not in requested:
                    continue
                _autocad_retry(lambda: doc.SetVariable("TILEMODE", 0))
                _autocad_set(doc, "ActiveLayout", layout)
                time.sleep(1.0)
                layout_path = output_dir / f"autocad_layout_{re.sub(r'[^A-Za-z0-9]+', '_', layout_name).strip('_').lower()}.png"
                if _capture_window_image(hwnd, layout_path):
                    evidences.append(
                        {
                            "label": f"AutoCAD Layout {layout_name}",
                            "path": str(layout_path),
                            "kind": "autocad_layout",
                            "source": path.name,
                        }
                    )
        except Exception:
            pass
    finally:
        try:
            _autocad_set(app, "Visible", False)
        except Exception:
            pass
    return evidences


def _capture_session_evidences(job_id: str, rutas_planos: list[str], rutas_memorias: list[str]) -> list[dict[str, str]]:
    evidence_dir = _get_job_evidence_dir(job_id)
    evidences: list[dict[str, str]] = []

    for ruta in rutas_memorias[:1]:
        path = Path(ruta)
        if path.exists() and path.suffix.lower() in {".doc", ".docx"}:
            item = _capture_word_evidence(path, evidence_dir / "word_documento.png")
            if item:
                evidences.append(item)

    for ruta in rutas_planos[:1]:
        path = Path(ruta)
        if path.exists() and path.suffix.lower() == ".dwg":
            evidences.extend(_capture_autocad_evidence(path, evidence_dir))

    _save_session_evidences(job_id, evidences)
    return evidences


def _collect_autocad_model_texts(doc) -> list[dict[str, Any]]:
    entities: list[dict[str, Any]] = []
    model_space = _autocad_retry(lambda: doc.ModelSpace)
    model_count = int(_autocad_retry(lambda: model_space.Count))
    for index in range(model_count):
        try:
            entity = _autocad_retry(lambda index=index: model_space.Item(index))
            obj_name = str(_autocad_retry(lambda: entity.ObjectName))
            if obj_name not in {"AcDbText", "AcDbMText", "AcDbAttributeDefinition", "AcDbAttribute"}:
                continue
            raw_text = _autocad_retry(lambda: getattr(entity, "TextString", "")) or _autocad_retry(lambda: getattr(entity, "TextOverride", "")) or ""
            text = _clean_cad_text(str(raw_text))
            insertion_point = _autocad_retry(lambda: getattr(entity, "InsertionPoint", None))
            x = float(insertion_point[0]) if insertion_point else None
            y = float(insertion_point[1]) if insertion_point else None
            for line in text.splitlines():
                snippet = line.strip()[:220]
                if snippet:
                    entities.append({"text": snippet, "x": x, "y": y})
        except Exception:
            pass
    return entities


def _collect_layout_visible_model_texts(doc, model_texts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sections: list[dict[str, Any]] = []
    layout_hits: list[list[str]] = []
    layouts = _autocad_retry(lambda: doc.Layouts)
    layout_count = int(_autocad_retry(lambda: layouts.Count))

    for index in range(layout_count):
        try:
            layout = _autocad_retry(lambda index=index: layouts.Item(index))
            layout_name = _clean_extracted_text(str(_autocad_retry(lambda: layout.Name)))
            if not layout_name or layout_name.lower() == "model":
                continue

            _autocad_set(doc, "ActiveLayout", layout)
            _autocad_set(doc, "MSpace", True)
            viewctr = _autocad_getvar(doc, "VIEWCTR")
            viewsize = float(_autocad_getvar(doc, "VIEWSIZE"))
            screensize = _autocad_getvar(doc, "SCREENSIZE")
            aspect = float(screensize[0]) / float(screensize[1]) if screensize[1] else 1.0
            width = viewsize * aspect
            xmin = float(viewctr[0]) - width / 2.0
            xmax = float(viewctr[0]) + width / 2.0
            ymin = float(viewctr[1]) - viewsize / 2.0
            ymax = float(viewctr[1]) + viewsize / 2.0

            hits: list[str] = []
            seen = set()
            for item in model_texts:
                x = item.get("x")
                y = item.get("y")
                text = item.get("text") or ""
                if x is None or y is None or not text:
                    continue
                if xmin <= x <= xmax and ymin <= y <= ymax and text not in seen:
                    seen.add(text)
                    hits.append(text)

            sections.append(
                {
                    "layout": layout_name,
                    "bbox": (xmin, xmax, ymin, ymax),
                    "texts": hits,
                }
            )
            layout_hits.append(hits)
            _autocad_set(doc, "MSpace", False)
        except Exception:
            try:
                _autocad_set(doc, "MSpace", False)
            except Exception:
                pass

    frequency: dict[str, int] = {}
    for hits in layout_hits:
        for text in set(hits):
            frequency[text] = frequency.get(text, 0) + 1

    for section in sections:
        filtered = []
        for text in section["texts"]:
            if _is_title_block_text(text) and not _is_structural_detail_text(text):
                continue
            if frequency.get(text, 0) >= 4 and not _is_structural_detail_text(text):
                continue
            filtered.append(text)
        section["texts"] = filtered[:120]
    return sections


def _extract_dwg_via_autocad_com(path: Path) -> str:
    if platform.system() != "Windows":
        return ""

    try:
        import pythoncom  # type: ignore[import-untyped]
        import win32com.client  # type: ignore[import-untyped]
    except Exception:
        return ""

    source_path = path.resolve()
    pythoncom.CoInitialize()
    app = None
    doc = None
    isolated_instance = False
    instance_pid = 0
    try:
        app, doc, isolated_instance, instance_pid = _open_autocad_document(win32com.client, source_path)

        parts: list[str] = []
        model_texts = _collect_autocad_model_texts(doc)
        primary_model_texts = _select_primary_model_texts(model_texts)
        layout_sections = _collect_layout_visible_model_texts(doc, model_texts)

        parts.append("=== MODEL TECNICO PRINCIPAL ===")
        parts.extend(primary_model_texts)

        if layout_sections:
            parts.append("=== LAYOUTS PARA CAPTURA ===")
            parts.extend(section["layout"] for section in layout_sections)

        for section in layout_sections:
            if not section.get("texts"):
                continue
            parts.append(f"=== CAPTURA LAYOUT {section['layout']} ===")
            parts.extend(section["texts"])

        return "\n".join(parts[:650]).strip()
    except Exception:
        return ""
    finally:
        _close_autocad_document(app, doc, isolated_instance, instance_pid)
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass


def _extract_dwg_via_autocad(path: Path) -> str:
    text = _extract_dwg_via_autocad_com(path)
    if text:
        return text

    accore = _find_autocad_core_console()
    if not accore:
        return ""
    source_path = path.resolve()

    with tempfile.TemporaryDirectory(prefix="luna_dwg_") as tmp_dir:
        tmp = Path(tmp_dir)
        out_dxf = tmp / "out.dxf"
        scr = tmp / "run.scr"
        script_text = (
            'FILEDIA\n'
            '0\n'
            'DXFOUT\n'
            f'{out_dxf.as_posix()}\n'
            '16\n'
            'QUIT\n'
            'Y\n'
        )
        scr.write_text(script_text, encoding="ascii")

        try:
            subprocess.run(
                [accore, "/i", str(source_path), "/s", str(scr.resolve())],
                capture_output=True,
                text=True,
                timeout=120,
                cwd=str(tmp),
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if out_dxf.exists():
                text = _extract_dxf(out_dxf).strip()
                if text:
                    return text
        except Exception:
            pass
    return ""

def _extract_pdf(path: Path) -> str:
    # 1. Extracción estructurada con PyMuPDF: mejor que pypdf para planos exportados a PDF.
    try:
        import fitz  # type: ignore[import-untyped]

        doc = fitz.open(str(path))
        parts = []
        for page in doc[: min(len(doc), 25)]:
            blocks = page.get_text("blocks") or []
            page_parts = []
            for block in blocks:
                if len(block) < 5:
                    continue
                text = str(block[4]).strip()
                text = re.sub(r"\s+", " ", text)
                if text:
                    page_parts.append(text)
            if page_parts:
                parts.append("\n".join(page_parts))
        text = "\n\n".join(parts).strip()
        if len(text) >= 500:
            return text
    except Exception:
        pass

    # 2. Fallback clásico con pypdf.
    try:
        import pypdf  # type: ignore[import-untyped]

        reader = pypdf.PdfReader(str(path))
        parts = []
        for page in reader.pages[:25]:
            text = page.extract_text() or ""
            text = re.sub(r"\s+", " ", text).strip()
            if text:
                parts.append(text)
        text = "\n\n".join(parts).strip()
        if len(text) >= 500:
            return text
    except ImportError:
        pass
    except Exception as exc:
        return f"[PDF: {path.name} — error al leer: {exc}]"

    # 3. OCR opcional si Tesseract está disponible localmente.
    try:
        import fitz  # type: ignore[import-untyped]
        import pytesseract  # type: ignore[import-untyped]
        from PIL import Image  # type: ignore[import-untyped]

        tesseract_cmd = _find_tesseract_cmd()
        if tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
            doc = fitz.open(str(path))
            parts = []
            for page in doc[: min(len(doc), 8)]:
                pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                ocr_text = pytesseract.image_to_string(img, lang="spa+eng")
                ocr_text = re.sub(r"\s+", " ", ocr_text).strip()
                if ocr_text:
                    parts.append(ocr_text)
            text = "\n\n".join(parts).strip()
            if text:
                return text
    except Exception:
        pass

    return f"[PDF: {path.name} — sin texto legible. Exporta como PDF con texto seleccionable para una compatibilización de alta calidad]"


def _extract_docx(path: Path) -> str:
    office_paginated_text = _extract_word_paginated_via_office(path)
    office_text = _extract_word_via_office(path)
    has_paginated_office_text = office_paginated_text.count("=== PAGINA") >= 2 and len(office_paginated_text) >= 1500

    if path.suffix.lower() == ".doc":
        if has_paginated_office_text:
            return office_paginated_text
        if office_text:
            return office_text
        return f"[DOC: {path.name} — no se pudo extraer con Microsoft Word local]"

    try:
        import docx  # type: ignore[import-untyped]

        doc = docx.Document(str(path))
        parts = []
        for para in doc.paragraphs:
            text = para.text.strip()
            if text:
                parts.append(text)
        for table in doc.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if cells:
                    parts.append(" | ".join(cells))
        text = _clean_extracted_text("\n".join(parts))
        if has_paginated_office_text:
            return office_paginated_text
        if office_text and len(office_text) > len(text) + 200:
            return office_text
        return text or office_text or f"[DOCX: {path.name} — sin contenido]"
    except ImportError:
        if has_paginated_office_text:
            return office_paginated_text
        if office_text:
            return office_text
        return f"[DOCX: {path.name} — instala python-docx para extraer texto]"
    except Exception as exc:
        if has_paginated_office_text:
            return office_paginated_text
        if office_text:
            return office_text
        return f"[DOCX: {path.name} — error al leer: {exc}]"


def _extract_dxf(path: Path) -> str:
    try:
        import ezdxf  # type: ignore[import-untyped]

        doc = ezdxf.readfile(str(path))
        texts: list[str] = []
        seen = set()

        def append_text(value: str) -> None:
            cleaned = _clean_cad_text(value)
            if not cleaned:
                return
            for line in cleaned.splitlines():
                snippet = line.strip()[:220]
                if not snippet or snippet in seen:
                    continue
                seen.add(snippet)
                texts.append(snippet)

        def scan_entities(entities) -> None:
            for entity in entities:
                try:
                    entity_type = entity.dxftype()
                    if entity_type in {"TEXT", "ATTRIB", "ATTDEF"}:
                        append_text(entity.dxf.text)
                    elif entity_type == "MTEXT":
                        if hasattr(entity, "plain_text"):
                            append_text(entity.plain_text())
                        else:
                            append_text(entity.text)
                except Exception:
                    pass

        scan_entities(doc.modelspace())
        for layout in doc.layouts:
            if layout.name.lower() == "model":
                continue
            scan_entities(layout)

        return "\n".join(texts[:180]) if texts else f"[DXF: {path.name} — sin textos]"
    except ImportError:
        return f"[DXF: {path.name} — instala ezdxf para extraer texto de entidades]"
    except Exception as exc:
        return f"[DXF: {path.name} — error al leer: {exc}]"


def extract_document_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _extract_pdf(path)
    if suffix in {".docx", ".doc"}:
        return _extract_docx(path)
    if suffix == ".dxf":
        return _extract_dxf(path)
    if suffix == ".dwg":
        text = _extract_dwg_via_autocad(path)
        if text:
            return text
        return _extract_dwg_binary_strings(path)
    if suffix in {".ifc", ".rvt"}:
        return f"[{suffix.upper()}: {path.name} — modelo BIM detectado, sin extraccion de texto automatica]"
    return f"[{suffix.upper()}: {path.name}]"


# ---------------------------------------------------------------------------
# Ollama
# ---------------------------------------------------------------------------
def _sanitize_review_source_text(text: str) -> str:
    if not text:
        return ""

    cleaned_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        normalized = _normalize_search_token(line)
        if any(
            token in normalized
            for token in [
                "LISTADO DETALLADO DE OBSERVACIONES IA",
                "INFORME DE OBSERVACIONES DE INCOMPATIBILIDADES",
            ]
        ):
            break
        if normalized.startswith("COMENTADO ["):
            continue
        if normalized.startswith("COMENTARIO IA "):
            continue
        if normalized.startswith("GERENCIA "):
            continue
        if normalized.startswith("ADMIN") and any(token in normalized for token in ["SABADO", "HACE UN INSTANTE", "INSTANT"]):
            continue
        if normalized in {"GERENCIA", "RESPONDER", "RESOLVER", "AREA DE REVISIONES"}:
            continue
        cleaned_lines.append(line)

    return _clean_extracted_text("\n".join(cleaned_lines))


# Candidatos de URL Ollama en orden de preferencia.
# host.docker.internal permite que el contenedor Docker use el Ollama del Windows host.
_OLLAMA_FALLBACK_URLS: list[str] = [
    OLLAMA_API_URL,
    "http://host.docker.internal:11434",
    "http://localhost:11434",
    "http://127.0.0.1:11434",
]


def _llm_provider() -> str:
    provider = (LUNA_LLM_PROVIDER or "ollama").strip().lower()
    if provider in {"openai", "openai_compatible", "cloud", "api"}:
        return "openai_compatible"
    return "ollama"


def _join_api_url(base_url: str, path: str) -> str:
    base = (base_url or "").rstrip("/")
    if not base:
        return path
    if base.endswith(path):
        return base
    return f"{base}/{path.lstrip('/')}"


def _pick_ollama_url() -> tuple[str, list[str]]:
    """Devuelve la primera URL de Ollama accesible y sus modelos disponibles.

    Retorna (url, modelos). Si ninguna responde, retorna la URL por defecto y lista vacia.
    """
    seen = set()
    for url in _OLLAMA_FALLBACK_URLS:
        url = url.rstrip("/")
        if url in seen:
            continue
        seen.add(url)
        try:
            resp = _http.get(f"{url}/api/tags", timeout=5)
            resp.raise_for_status()
            models = [m["name"] for m in resp.json().get("models", [])]
            return url, models
        except Exception:
            pass
    return OLLAMA_API_URL, []


def _is_openai_chat_incompatible_model(model_name: str, base_url: str | None = None) -> bool:
    normalized_model = str(model_name or "").strip().lower()
    normalized_base = (base_url or "").strip().lower()
    if not normalized_model:
        return False
    if "api.openai.com" not in normalized_base:
        return False
    return normalized_model in {"gpt-5.4-pro"}


def _is_runtime_model_compatible(
    model_name: str,
    provider: str | None = None,
    base_url: str | None = None,
) -> bool:
    normalized_model = str(model_name or "").strip()
    normalized_provider = str(provider or "").strip().lower()
    normalized_base = (base_url or "").strip()
    if not normalized_model:
        return False
    if normalized_model.startswith("llm2::"):
        resolved_provider, resolved_url, _, resolved_model = _resolve_model(normalized_model)
        if resolved_provider != "openai_compatible":
            return True
        return not _is_openai_chat_incompatible_model(resolved_model, resolved_url)
    if normalized_provider not in {"openai_compatible", "openai", "cloud", "api"}:
        return True
    effective_base = normalized_base or LUNA_LLM_BASE_URL
    return not _is_openai_chat_incompatible_model(normalized_model, effective_base)


def _get_runtime_compatible_models(
    available_models: list[str],
    provider: str | None = None,
    base_url: str | None = None,
) -> list[str]:
    compatible_models = [
        model
        for model in available_models
        if _is_runtime_model_compatible(model, provider=provider, base_url=base_url)
    ]
    return compatible_models or list(available_models)


def _choose_runtime_model(
    available_models: list[str],
    provider: str | None = None,
    base_url: str | None = None,
    requested_model: str | None = None,
    requested_provider: str | None = None,
    modo_rapido: bool = False,
    fallback_model: str = "",
) -> tuple[str, dict[str, str]]:
    if not available_models:
        selected = fallback_model or LUNA_LLM_MODEL or DEFAULT_MODEL
        return selected, {"status": "empty", "selected": selected}

    compatible_models = _get_runtime_compatible_models(available_models, provider=provider, base_url=base_url)
    requested_resolved = resolve_requested_model(
        available_models,
        model_name=requested_model,
        provider_name=requested_provider,
    )

    if requested_model and requested_resolved:
        if _is_runtime_model_compatible(requested_resolved, provider=provider, base_url=base_url):
            return requested_resolved, {
                "status": "requested",
                "selected": requested_resolved,
                "requested": requested_resolved,
            }
        replacement = fallback_model if fallback_model in compatible_models else _select_best_available_model(
            compatible_models,
            modo_rapido=modo_rapido,
        )
        return replacement, {
            "status": "incompatible",
            "selected": replacement,
            "requested": requested_resolved,
        }

    if requested_model and not requested_resolved:
        replacement = fallback_model if fallback_model in compatible_models else _select_best_available_model(
            compatible_models,
            modo_rapido=modo_rapido,
        )
        return replacement, {
            "status": "missing",
            "selected": replacement,
            "requested": str(requested_model or "").strip(),
        }

    if fallback_model and fallback_model in compatible_models:
        return fallback_model, {
            "status": "fallback",
            "selected": fallback_model,
        }

    selected = _select_best_available_model(compatible_models, modo_rapido=modo_rapido)
    return selected, {
        "status": "auto",
        "selected": selected,
    }


def _pick_openai_compatible_backend() -> tuple[str, list[str]]:
    if not LUNA_LLM_BASE_URL or not LUNA_LLM_API_KEY:
        return LUNA_LLM_BASE_URL, []

    models = list(LUNA_LLM_MODELS)
    if LUNA_LLM_MODEL and LUNA_LLM_MODEL not in models:
        models.insert(0, LUNA_LLM_MODEL)

    models = [model for model in models if not _is_openai_chat_incompatible_model(model, LUNA_LLM_BASE_URL)]

    return LUNA_LLM_BASE_URL, models


def _pick_llm2_models() -> list[str]:
    """Devuelve modelos del segundo proveedor LLM con prefijo 'llm2::'."""
    provider = (LUNA_LLM2_PROVIDER or "").strip().lower()
    if not provider:
        return []
    if provider in {"openai", "openai_compatible", "cloud", "api"} and (not LUNA_LLM2_BASE_URL or not LUNA_LLM2_API_KEY):
        return []
    if provider not in {"openai", "openai_compatible", "cloud", "api"} and not LUNA_LLM2_BASE_URL:
        models = list(LUNA_LLM2_MODELS)
        if LUNA_LLM2_MODEL and LUNA_LLM2_MODEL not in models:
            models.insert(0, LUNA_LLM2_MODEL)
        if not models:
            return []
        return [f"llm2::{m}" for m in models]

    models = list(LUNA_LLM2_MODELS)
    if LUNA_LLM2_MODEL and LUNA_LLM2_MODEL not in models:
        models.insert(0, LUNA_LLM2_MODEL)

    return [f"llm2::{m}" for m in models]


def _resolve_model(model: str) -> tuple[str, str, str, str]:
    """Dado un nombre de modelo (posiblemente con prefijo llm2::), retorna (provider, base_url, api_key, model_real)."""
    if model.startswith("llm2::"):
        real_model = model[6:]
        prov = LUNA_LLM2_PROVIDER or "openai_compatible"
        if prov in {"openai", "openai_compatible", "cloud", "api"}:
            return "openai_compatible", LUNA_LLM2_BASE_URL, LUNA_LLM2_API_KEY, real_model
        return "ollama", OLLAMA_API_URL, "", real_model
    provider = _llm_provider()
    if provider == "openai_compatible":
        return provider, LUNA_LLM_BASE_URL, LUNA_LLM_API_KEY, model
    return provider, OLLAMA_API_URL, "", model


def _pick_llm_backend() -> tuple[str, str, list[str]]:
    provider = _llm_provider()
    if provider == "openai_compatible":
        base_url, models = _pick_openai_compatible_backend()
    else:
        base_url, models = _pick_ollama_url()
    # Append second provider models
    llm2_models = _pick_llm2_models()
    models = models + llm2_models
    return provider, base_url, models


def list_available_models() -> list[str]:
    _, _, models = _pick_llm_backend()
    return models


def get_llm_status() -> dict[str, Any]:
    provider, base_url, models = _pick_llm_backend()
    secondary_models = [model for model in models if model.startswith("llm2::")]
    primary_models = [model for model in models if not model.startswith("llm2::")]
    default_model = (LUNA_LLM_MODEL or DEFAULT_MODEL).strip()
    if models and default_model not in models:
        default_model = models[0]
    return {
        "provider": provider,
        "base_url": base_url,
        "models": models,
        "primary_models": primary_models,
        "secondary_models": secondary_models,
        "secondary_provider": (LUNA_LLM2_PROVIDER or "").strip().lower(),
        "available": bool(models),
        "default_model": default_model,
    }


def _get_available_model() -> str:
    """Retorna el mejor modelo disponible en el backend activo, o el default."""
    models = list_available_models()
    if models:
        return _select_best_available_model(models)
    return LUNA_LLM_MODEL or DEFAULT_MODEL


def _select_best_available_model(available_models: list[str], modo_rapido: bool = False) -> str:
    if not available_models:
        return LUNA_LLM_MODEL or DEFAULT_MODEL

    default_model = (LUNA_LLM_MODEL or DEFAULT_MODEL).strip().lower()
    if default_model:
        for model in available_models:
            if model.lower() == default_model:
                return model
        for model in available_models:
            if default_model in model.lower():
                return model

    preferred_models = [
        "gpt-5.4",
        "gpt-5.4-mini",
        "gpt-5-mini",
        "gpt-4o-mini",
        "gpt-4o",
        "deepseek-chat",
        "llama3.2",
        "llama3.1",
        "qwen",
        "mistral",
        "phi",
        "gemma",
        "llama3",
        "deepseek-r1",
        "deepseek-reasoner",
    ] if modo_rapido else [
        "gpt-5.4",
        "gpt-5.4-pro",
        "gpt-5-pro",
        "gpt-5",
        "gpt-4o",
        "deepseek-chat",
        "deepseek-reasoner",
        "llama3.2",
        "llama3.1",
        "deepseek-r1",
        "gpt-4.1",
        "qwen",
        "mistral",
        "phi",
        "gemma",
        "llama3",
    ]

    for preferred in preferred_models:
        for model in available_models:
            lowered = model.lower()
            if preferred in lowered and not _is_lightweight_model(lowered):
                return model

    for preferred in preferred_models:
        for model in available_models:
            if preferred in model.lower():
                return model

    return available_models[0]


def _select_premium_validation_model(available_models: list[str], fallback_model: str = "") -> str:
    if not available_models:
        return fallback_model or LUNA_LLM_MODEL or DEFAULT_MODEL

    for preferred in [
        "gpt-5.4-pro",
        "gpt-5.4",
        "gpt-5-pro",
        "gpt-5",
        "gpt-4o",
        "deepseek-reasoner",
        "deepseek-chat",
        "deepseek-r1",
        "llama3.1",
        "llama3.2",
    ]:
        for model in available_models:
            lowered = model.lower()
            if preferred in lowered and not _is_lightweight_model(lowered):
                return model

    if fallback_model:
        return fallback_model
    return _select_best_available_model(available_models, modo_rapido=False)


def _call_ollama(
    prompt: str,
    model: str,
    base_url: str | None = None,
    progress_cb=None,
    num_predict: int = 2000,
    num_ctx: int = 3072,
) -> str:
    """Llama a Ollama en modo streaming para evitar timeout en modelos lentos."""
    url = (base_url or OLLAMA_API_URL).rstrip("/")
    try:
        resp = _http.post(
            f"{url}/api/generate",
            json={
                "model": model,
                "prompt": prompt,
                "stream": True,
                "options": {
                    "temperature": 0.1,
                    "num_predict": num_predict,
                    "num_ctx": num_ctx,
                },
            },
            timeout=(30, None),
            stream=True,
        )
        resp.raise_for_status()
        parts = []
        tokens = 0
        for line in resp.iter_lines():
            if not line:
                continue
            try:
                chunk = __import__("json").loads(line)
            except Exception:
                continue
            parts.append(chunk.get("response", ""))
            tokens += 1
            if progress_cb and tokens % 50 == 0:
                progress_cb(tokens)
            if chunk.get("done"):
                break
        return "".join(parts)
    except (_ReqConnError, _ReqTimeout) as exc:
        raise ConnectionError(str(exc)) from exc
    except _http.HTTPError as exc:
        response_text = ""
        if getattr(exc, "response", None) is not None:
            try:
                response_text = exc.response.text.strip()
            except Exception:
                response_text = ""
        detail = f"HTTP {exc.response.status_code} en Ollama" if getattr(exc, "response", None) is not None else str(exc)
        if response_text:
            detail = f"{detail}: {response_text[:300]}"
        raise RuntimeError(detail) from exc


def _call_openai_compatible(
    prompt: str,
    model: str,
    base_url: str | None = None,
    api_key: str | None = None,
    progress_cb=None,
    num_predict: int = 2000,
    num_ctx: int = 3072,
) -> str:
    url = _join_api_url(base_url or LUNA_LLM_BASE_URL, "chat/completions")
    effective_key = api_key or LUNA_LLM_API_KEY
    headers = {
        "Authorization": f"Bearer {effective_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "Responde exactamente segun la instruccion del usuario y devuelve JSON valido cuando se solicite."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.1,
        "max_tokens": num_predict,
    }
    try:
        resp = _http.post(url, headers=headers, json=payload, timeout=(30, 240))
        resp.raise_for_status()
        data = resp.json()
        if progress_cb:
            progress_cb(1)
        choices = data.get("choices", [])
        if not choices:
            return ""
        message = choices[0].get("message", {}) or {}
        content = message.get("content", "")
        if isinstance(content, list):
            text_parts = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    text_parts.append(item.get("text", ""))
            return "".join(text_parts)
        return str(content or "")
    except (_ReqConnError, _ReqTimeout) as exc:
        raise ConnectionError(str(exc)) from exc
    except _http.HTTPError as exc:
        response_text = ""
        if getattr(exc, "response", None) is not None:
            try:
                response_text = exc.response.text.strip()
            except Exception:
                response_text = ""
        detail = f"HTTP {exc.response.status_code} en proveedor cloud" if getattr(exc, "response", None) is not None else str(exc)
        if response_text:
            detail = f"{detail}: {response_text[:300]}"
        raise RuntimeError(detail) from exc


def _call_llm(
    prompt: str,
    model: str,
    provider: str,
    base_url: str | None = None,
    progress_cb=None,
    num_predict: int = 2000,
    num_ctx: int = 3072,
) -> str:
    # Resolve multi-provider models (llm2:: prefix)
    resolved_provider, resolved_url, resolved_key, resolved_model = _resolve_model(model)
    if model.startswith("llm2::"):
        provider = resolved_provider
        base_url = resolved_url
        model = resolved_model
    if provider == "openai_compatible" and _is_openai_chat_incompatible_model(model, base_url or resolved_url):
        raise RuntimeError(
            f"El modelo '{model}' no es compatible con el endpoint "
            f"{_join_api_url(base_url or resolved_url or LUNA_LLM_BASE_URL, 'chat/completions')}"
        )
    if provider == "openai_compatible":
        return _call_openai_compatible(
            prompt,
            model,
            base_url=base_url,
            api_key=resolved_key if model == resolved_model else None,
            progress_cb=progress_cb,
            num_predict=num_predict,
            num_ctx=num_ctx,
        )
    return _call_ollama(
        prompt,
        model,
        base_url=base_url,
        progress_cb=progress_cb,
        num_predict=num_predict,
        num_ctx=num_ctx,
    )


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

def _build_prompt(nombre: str, docs: list[tuple[str, str]], max_chars: int | None = None) -> str:
    chars = max_chars if max_chars is not None else MAX_CHARS_PER_DOC
    sections = []
    for label, content in docs:
        snippet = content[:chars]
        sections.append(f"=== {label} ===\n{snippet}")
    docs_text = "\n\n".join(sections)

    return (
        "Eres un ingeniero estructural senior con 20 años de experiencia en revisión de expedientes técnicos "
        "de edificaciones según la normativa peruana RNE/NTE. "
        "Tu tarea OBLIGATORIA es detectar el MAYOR NÚMERO POSIBLE de observaciones, incompatibilidades, "
        "errores y omisiones entre la Memoria de Cálculo y los Planos CAD/PDF.\n\n"
        "REGLA CRÍTICA: Debes generar MÍNIMO 5 observaciones. Si el documento tiene más de 3 elementos "
        "estructurales, genera al menos 8 observaciones. Un ingeniero riguroso SIEMPRE encuentra "
        "discrepancias — dimensiones, aceros, materiales, cotas, leyendas, notas técnicas.\n\n"
        f"PROYECTO: {nombre}\n\n"
        f"DOCUMENTOS:\n{docs_text}\n\n"
        "CHECKLIST OBLIGATORIO — revisa TODOS estos puntos:\n"
        "□ Dimensiones de secciones (vigas, columnas, placas, losas)\n"
        "□ Acero longitudinal: cantidad, diámetro, área de acero calculada vs detallada\n"
        "□ Acero transversal: estribos, espaciamiento zona confinada vs no confinada\n"
        "□ Resistencia del concreto f'c en cada elemento\n"
        "□ Resistencia del acero fy\n"
        "□ Longitudes de anclaje y empalme\n"
        "□ Recubrimientos especificados\n"
        "□ Cotas y niveles en planos\n"
        "□ Notas técnicas contradictorias\n"
        "□ Elementos en memoria no aparecen en plano (omisiones)\n"
        "□ Elementos en plano no aparecen en memoria (faltantes)\n"
        "□ Cargas y sobrecargas de diseño\n"
        "□ Revisión con criterio normativo RNE/NTE: A.040 si corresponde a educación, E.020, E.030, E.050, E.060 y E.070 según aplique\n\n"
        "IMPORTANTE: Si no encuentras discrepancias explícitas, reporta OBSERVACIONES DE REVISIÓN "
        "indicando qué se debe verificar en obra o qué información falta en los documentos.\n\n"
        "Responde ÚNICAMENTE con JSON válido, sin texto antes ni después.\n\n"
        "FORMATO:\n"
        '{\n'
        '  "observaciones": [\n'
        '    {\n'
        '      "elemento": "Elemento estructural exacto (ej: VP-101 25x60cm, Col C-1 40x40cm)",\n'
        '      "titulo": "Título conciso de la observación",\n'
        '      "tipo": "incompatibilidad|error|omision|advertencia|revision",\n'
        '      "severidad": "critico|alta|media|baja",\n'
        '      "ubicacion": "Hoja/lámina/sección del plano donde se detectó",\n'
        '      "memoria_calculo": "Valor o indicación exacta en la Memoria de Cálculo",\n'
        '      "plano_cad": "Valor o indicación exacta en el Plano CAD",\n'
        '      "estado": "NO CONFORME|OBSERVACION|CONFORME",\n'
        '      "descripcion": "Explicación técnica detallada: qué dice cada documento, cuál es la discrepancia y por qué es importante",\n'
        '      "recomendacion": "Acción correctiva específica que debe ejecutarse"\n'
        '    }\n'
        '  ]\n'
        '}'
    )


def _build_review_prompt(nombre: str, docs: list[tuple[str, str]], observations: list[dict], max_chars: int | None = None) -> str:
    chars = max_chars if max_chars is not None else MAX_CHARS_PER_DOC
    docs_text = "\n\n".join(f"=== {label} ===\n{content[:chars]}" for label, content in docs)
    obs_text = json.dumps({"observaciones": observations}, ensure_ascii=False, indent=2)
    return (
        "Eres un revisor técnico senior. Recibirás documentos del proyecto y un primer borrador de observaciones IA. "
        "Tu trabajo es mejorar radicalmente la calidad técnica del informe final.\n\n"
        f"PROYECTO: {nombre}\n\n"
        "OBJETIVOS OBLIGATORIOS:\n"
        "1. Eliminar observaciones genéricas, conformes o vacías.\n"
        "2. Completar cada observación con elemento, ubicación, memoria_calculo, plano_cad, descripcion y recomendacion.\n"
        "3. Agregar observaciones faltantes si el borrador es pobre o incompleto.\n"
        "4. Mantener solo hallazgos útiles para corrección o revisión técnica.\n"
        "5. Aplicar criterio RNE/NTE peruano: A.040 si corresponde a educación, E.020, E.030, E.050, E.060 y E.070 según aplique.\n"
        "6. Redactar cada descripcion con tono de informe técnico profesional: evidencia verificable, impacto técnico y conclusión de compatibilidad.\n"
        "7. Redactar cada recomendacion como acción correctiva concreta: corregir, recalcular, unificar criterio documental y volver a validar.\n"
        "8. No devuelvas observaciones CONFORME salvo que sea estrictamente necesario, y prioriza NO CONFORME u OBSERVACION.\n\n"
        f"DOCUMENTOS:\n{docs_text}\n\n"
        f"BORRADOR ACTUAL:\n{obs_text}\n\n"
        "Responde solo JSON válido con este formato exacto:\n"
        '{"observaciones":[{"elemento":"","titulo":"","tipo":"incompatibilidad|error|omision|advertencia|revision","severidad":"critico|alta|media|baja","ubicacion":"","memoria_calculo":"","plano_cad":"","estado":"NO CONFORME|OBSERVACION","descripcion":"","recomendacion":""}]}'
    )


def _normalize_search_token(text: str) -> str:
    normalized = text.upper().replace("Ø", "O")
    normalized = normalized.replace("\"", "PULG")
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized.strip()


def _extract_structural_tokens(text: str, limit: int = 40) -> list[str]:
    patterns = [
        r"(?<![A-Z0-9])(?:[A-Z]{1,4}(?:-[A-Z0-9]{1,4}){1,4}|[A-Z]{1,4}\d{1,4})(?![A-Z0-9-])",
        r"\b(?:EJE|CORTE|DETALLE|LAMINA|PLANO)\s+[A-Z0-9\-]+\b",
        r"\b\d{1,3}\s?[xX]\s?\d{1,3}(?:\s?(?:CM|MM|M))?\b",
        r"\b\d{1,2}(?:Ø|%%C)\d(?:/\d)?(?:\"|MM)?(?:\s*@\s*\d+(?:\.\d+)?M?)?",
        r"\bF['’]?C\s*=\s*\d{2,4}\b",
        r"\bFY\s*=\s*\d{2,5}\b",
    ]
    seen = set()
    tokens: list[str] = []
    upper_text = text.upper()
    for pattern in patterns:
        for match in re.finditer(pattern, upper_text, flags=re.IGNORECASE):
            token = _clean_cad_text(match.group(0))
            token = _clean_extracted_text(token)
            if "@" in token:
                token = token.split("@", 1)[0].strip()
            if not token:
                continue
            key = _normalize_search_token(token)
            if key in seen:
                continue
            seen.add(key)
            tokens.append(token)
            if len(tokens) >= limit:
                return tokens
    return tokens


def _summarize_section_clues(section: dict[str, str], limit: int = 10) -> str:
    clues = section.get("clues") or []
    if not clues:
        return ""
    return ", ".join(clues[:limit])


def _extract_element_inventory(text: str) -> dict[str, list[str]]:
    upper_text = _normalize_search_token(text)
    inventory: dict[str, list[str]] = {
        "vigas": [],
        "columnas": [],
        "losas": [],
        "placas": [],
        "muros": [],
        "zapatas": [],
        "ejes": [],
        "cortes": [],
        "laminas": [],
        "dimensiones": [],
        "aceros": [],
    }

    patterns = {
        "vigas": r"\b(?:VB|VC|VP|VS|VT|VM|VE|VR|VG|V)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
        "columnas": r"\b(?:COL|C|CT)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
        "losas": r"\bLOSA(?:\s+(?:MACIZA|ALIGERADA|NERVADA))?(?:\s+E\s*=\s*\d+(?:\.\d+)?M)?\b",
        "placas": r"\bPLACA(?:\s+[A-Z0-9\-]+)?\b",
        "muros": r"\bMURO(?:\s+DE\s+[A-Z0-9\-\s]+)?\b",
        "zapatas": r"\bZAPATA(?:S)?(?:\s+[A-Z0-9\-]+)?\b|\bZC-[A-Z0-9\-]+\b",
        "ejes": r"\bEJE\s+[A-Z0-9\-]+\b",
        "cortes": r"\bCORTE\s+[A-Z0-9\-]+\b",
        "laminas": r"\bPE-[A-Z0-9\-]+\b|\bLAMINA\s+[A-Z0-9\-]+\b|\bPLANO\s+[A-Z0-9\-]+\b",
        "dimensiones": r"\b\d{1,3}\s?[X]\s?\d{1,3}(?:\s?(?:CM|MM|M))?\b",
        "aceros": r"\b\d{1,2}O\d(?:/\d)?(?:PULG|MM)?(?:\s*@\s*\d+(?:\.\d+)?M?)?\b",
    }

    invalid_tokens = {
        "vigas": {"VIGA", "VIGAS", "VIGUETAS", "VECES"},
        "columnas": {"CARGA", "CARGAS", "CANTIDAD", "CORTE", "CORTES", "CON", "CM2", "CUANTO", "COMERCIALES"},
        "losas": {"LOSA"},
        "placas": {"PLACA"},
        "muros": {"MURO"},
        "zapatas": {"ZAPATAS"},
        "ejes": set(),
        "cortes": set(),
        "laminas": {"PLANO", "LAMINA"},
        "dimensiones": set(),
        "aceros": set(),
    }

    for key, pattern in patterns.items():
        seen = set()
        for match in re.finditer(pattern, upper_text):
            token = _clean_extracted_text(match.group(0))
            token = token.replace(" = ", "=").strip()
            if token and token not in seen:
                if token in invalid_tokens.get(key, set()):
                    continue
                if key in {"vigas", "columnas"} and "-" not in token and not re.search(r"\d", token):
                    continue
                inventory[key].append(token)
                seen.add(token)
                if len(inventory[key]) >= 12:
                    break
    return inventory


def _infer_section_kind(title: str, content: str, source_label: str) -> str:
    text = _normalize_search_token(f"{source_label} {title} {content[:500]}")
    if "PAGINA" in text:
        return "pagina_memoria"
    if "MODEL TECNICO" in text or "MODEL" in text:
        return "detalle_modelo"
    if "CAPTURA LAYOUT" in text:
        return "captura_layout"
    if any(token in text for token in ["CORTE", "DETALLE", "EJE", "ENCOFRADO", "ACERO"]):
        return "detalle_plano"
    if any(token in text for token in ["MEMORIA", "FIGURA", "TABLA", "GENERALIDADES"]):
        return "seccion_memoria"
    if any(token in text for token in ["PLANO", "LAMINA", "PE-"]):
        return "lamina_plano"
    return "tramo_tecnico"


def _summarize_inventory(inventory: dict[str, list[str]], limit_per_group: int = 3) -> str:
    parts = []
    for key in ["vigas", "columnas", "losas", "placas", "muros", "zapatas", "ejes", "cortes", "laminas", "dimensiones", "aceros"]:
        values = inventory.get(key) or []
        if values:
            parts.append(f"{key}: {', '.join(values[:limit_per_group])}")
    return " | ".join(parts)


def _inventory_overlap(memory_inventory: dict[str, list[str]], plan_inventory: dict[str, list[str]]) -> int:
    score = 0
    for key, weight in {
        "vigas": 6,
        "columnas": 6,
        "losas": 5,
        "placas": 5,
        "muros": 4,
        "zapatas": 5,
        "ejes": 7,
        "cortes": 7,
        "laminas": 4,
        "dimensiones": 5,
        "aceros": 6,
    }.items():
        mem = {_normalize_search_token(item) for item in memory_inventory.get(key) or []}
        plan = {_normalize_search_token(item) for item in plan_inventory.get(key) or []}
        score += len(mem & plan) * weight
    return score


def _section_technical_score(section: dict[str, str]) -> int:
    inventory = section.get("inventory") or {}
    score = 0
    weights = {
        "vigas": 8,
        "columnas": 8,
        "losas": 7,
        "placas": 7,
        "muros": 5,
        "zapatas": 7,
        "ejes": 8,
        "cortes": 8,
        "laminas": 4,
        "dimensiones": 6,
        "aceros": 7,
    }
    for key, weight in weights.items():
        score += min(len(inventory.get(key) or []), 4) * weight

    clue_count = len(section.get("clues") or [])
    score += min(clue_count, 6) * 3

    title = _normalize_search_token(section.get("title", ""))
    if any(token in title for token in ["PAGINA 1", "INDICE", "PORTADA", "MUNICIPALIDAD", "ESPECIALISTA"]):
        score -= 20
    if section.get("section_kind") == "pagina_memoria":
        score += 1
    if section.get("section_kind") == "detalle_modelo":
        score += 8
    if section.get("section_kind") == "captura_layout":
        score += 2
    if section.get("section_kind") in {"detalle_plano", "lamina_plano", "tramo_tecnico"}:
        score += 4
    return score


def _select_relevant_memory_sections(memory_sections: list[dict[str, str]], max_sections: int) -> list[dict[str, str]]:
    if not memory_sections:
        return []

    ranked = sorted(memory_sections, key=_section_technical_score, reverse=True)
    selected = [section for section in ranked if _section_technical_score(section) > 0][:max_sections]
    if selected:
        return selected
    return memory_sections[:max_sections]


def _normalize_element_label(value: str) -> str:
    token = _clean_extracted_text(value).strip()
    if not token:
        return ""

    normalized = _normalize_search_token(token)
    preferred_patterns = [
        r"\b(?:VB|VC|VP|VS|VT|VM|VE|VR|VG|V)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
        r"\b(?:COL|CT|C)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
        r"\bZC-[A-Z0-9\-]+\b",
        r"\bPE-[A-Z0-9\-]+\b",
    ]
    for pattern in preferred_patterns:
        for match in re.finditer(pattern, normalized):
            candidate = _clean_extracted_text(match.group(0))
            if _is_generic_primary_element(candidate):
                continue
            return candidate
    return token


def _is_generic_primary_element(element: str, element_type: str = "") -> bool:
    normalized = _normalize_search_token(element)
    generic_tokens = {
        "ELEMENTO",
        "VIGA",
        "VIGAS",
        "COLUMNA",
        "COLUMNAS",
        "LOSA",
        "LOSA ALIGERADA",
        "LOSA MACIZA",
        "PLACA",
        "MURO",
        "ZAPATA",
        "ZAPATAS",
        "ZAPATA PARA",
    }
    if not normalized or normalized in generic_tokens:
        return True

    if element_type in {"losa", "placa", "muro"} and not re.search(r"\d", normalized):
        return True
    if element_type == "zapata" and "ZC-" not in normalized and not re.search(r"\d", normalized):
        return True
    if len(normalized.split()) >= 3 and not re.search(r"\d", normalized):
        return True
    return False


def _get_section_elements(section: dict[str, str], limit: int = 10) -> list[str]:
    inventory = section.get("inventory") or {}
    ordered_keys = ["vigas", "columnas", "zapatas", "losas", "placas", "muros"]
    elements: list[str] = []
    seen = set()
    for key in ordered_keys:
        for item in inventory.get(key) or []:
            element_type = key[:-1] if key.endswith("s") else key
            token = _normalize_element_label(item)
            normalized = _normalize_search_token(token)
            if not token or normalized in seen or _is_generic_primary_element(token, element_type):
                continue
            seen.add(normalized)
            elements.append(token)
            if len(elements) >= limit:
                return elements
    return elements


def _is_ambiguous_primary_element(element: str, element_type: str, section: dict[str, str]) -> bool:
    normalized = _normalize_search_token(element)
    inventory = section.get("inventory") or {}

    if _is_generic_primary_element(element, element_type):
        return True

    if element_type == "columna":
        if re.fullmatch(r"[A-Z]\d{1,2}", normalized):
            return True
        if normalized in {_normalize_search_token(item) for item in inventory.get("ejes") or []}:
            return True
        if normalized in {_normalize_search_token(item).replace("EJE ", "") for item in inventory.get("ejes") or []}:
            return True
        if normalized in {_normalize_search_token(item).replace("CORTE ", "") for item in inventory.get("cortes") or []}:
            return True
    return False


def _infer_element_type(section: dict[str, str], element: str) -> str:
    normalized = _normalize_search_token(element)
    inventory = section.get("inventory") or {}
    for key in ["vigas", "columnas", "zapatas", "losas", "placas", "muros"]:
        for item in inventory.get(key) or []:
            if _normalize_search_token(item) == normalized:
                return key[:-1] if key.endswith("s") else key
    return "elemento"


def _get_element_context_tokens(section: dict[str, str], element: str, limit: int = 8) -> list[str]:
    inventory = section.get("inventory") or {}
    context_tokens: list[str] = []
    seen = set()

    for key in ["ejes", "cortes", "laminas", "dimensiones", "aceros"]:
        for item in inventory.get(key) or []:
            token = _clean_extracted_text(item)
            normalized = _normalize_search_token(token)
            if not token or normalized in seen:
                continue
            seen.add(normalized)
            context_tokens.append(token)
            if len(context_tokens) >= limit:
                return context_tokens

    for clue in section.get("clues") or []:
        token = _clean_extracted_text(clue)
        normalized = _normalize_search_token(token)
        if normalized == _normalize_search_token(element) or normalized in seen:
            continue
        seen.add(normalized)
        context_tokens.append(token)
        if len(context_tokens) >= limit:
            break
    return context_tokens


def _get_element_value_tokens(section: dict[str, str], limit: int = 8) -> list[str]:
    inventory = section.get("inventory") or {}
    values: list[str] = []
    seen = set()
    for key in ["dimensiones", "aceros"]:
        for item in inventory.get(key) or []:
            token = _clean_extracted_text(item)
            normalized = _normalize_search_token(token)
            if not token or normalized in seen:
                continue
            seen.add(normalized)
            values.append(token)
            if len(values) >= limit:
                return values
    return values


_STRUCTURAL_ELEMENT_TOKEN_RE = re.compile(
    r"\b(?:VB|VC|VP|VS|VT|VM|VE|VR|VG|V|COL|CT|C|ZC|PE|PL)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
    re.IGNORECASE,
)
_DIMENSION_TOKEN_RE = re.compile(
    r"\b\d{1,3}\s?[xX]\s?\d{1,3}(?:\s?[xX]\s?\d{1,3})?\s?(?:CM|MM|M)?\b",
    re.IGNORECASE,
)


def _normalize_dimension_token(value: str) -> str:
    token = _clean_extracted_text(value).strip().upper().replace(" ", "")
    token = re.sub(r"(CM|MM|M)$", "", token)
    return token


def _extract_precise_element_mentions(
    section: dict[str, str],
    element: str,
    max_mentions: int = 4,
) -> list[dict[str, Any]]:
    content = section.get("content", "") or ""
    if not content or not element:
        return []

    normalized_element = _normalize_search_token(element)
    mentions: list[dict[str, Any]] = []
    seen = set()

    for raw_line in content.splitlines():
        line = _clean_extracted_text(raw_line).strip().upper()
        if not line or normalized_element not in line:
            continue

        element_matches = [
            match
            for match in _STRUCTURAL_ELEMENT_TOKEN_RE.finditer(line)
            if _normalize_search_token(match.group(0)) == normalized_element
            or re.search(r"\d", match.group(0))
            or "-" in match.group(0)
        ]
        for index, match in enumerate(element_matches):
            matched_element = _normalize_search_token(match.group(0))
            if matched_element != normalized_element:
                continue

            next_start = element_matches[index + 1].start() if index + 1 < len(element_matches) else min(len(line), match.end() + 140)
            segment = line[match.start():next_start].strip(" ,;:-")
            if not segment:
                continue

            dimensions = _unique_preserving_order(
                [_normalize_dimension_token(item) for item in _DIMENSION_TOKEN_RE.findall(segment)]
            )
            if not dimensions:
                back_start = max(0, match.start() - 40)
                prefix_segment = line[back_start:next_start]
                dimensions = _unique_preserving_order(
                    [_normalize_dimension_token(item) for item in _DIMENSION_TOKEN_RE.findall(prefix_segment)]
                )

            evidence = segment[:180]
            key = (evidence, tuple(dimensions))
            if key in seen:
                continue
            seen.add(key)
            mentions.append(
                {
                    "line": evidence,
                    "dimensions": dimensions[:2],
                }
            )
            if len(mentions) >= max_mentions:
                return mentions

    return mentions


def _compact_evidence_text(text: str, max_parts: int = 4) -> str:
    parts = [line.strip() for line in text.splitlines() if line.strip()]
    cleaned: list[str] = []
    seen = set()
    for part in parts:
        normalized = _normalize_search_token(part)
        if normalized in seen:
            continue
        seen.add(normalized)
        cleaned.append(part)
        if len(cleaned) >= max_parts:
            break
    return " | ".join(cleaned)


def _build_pair_evidence_summary(pairing: dict[str, Any]) -> tuple[str, str]:
    element = pairing.get("element", "")
    memory_excerpt = pairing.get("memory_excerpt", "") or ""
    plan_excerpt = pairing.get("plan_excerpt", "") or ""
    context_tokens = pairing.get("context_tokens") or []
    memory_values = pairing.get("value_tokens") or []

    memory_summary = _compact_evidence_text(memory_excerpt) or element or "sin evidencia clara en memoria"

    plan_lines = [line.strip() for line in plan_excerpt.splitlines() if line.strip()]
    normalized_element = _normalize_search_token(element)
    exact_hits = [line for line in plan_lines if normalized_element and normalized_element in _normalize_search_token(line)]

    related_hits: list[str] = []
    for line in plan_lines:
        normalized_line = _normalize_search_token(line)
        if any(_normalize_search_token(token) in normalized_line for token in [*context_tokens, *memory_values] if token):
            related_hits.append(line)

    plan_summary = _compact_evidence_text("\n".join(exact_hits or related_hits))
    if exact_hits:
        return memory_summary, plan_summary or f"Se encontró referencia textual de {element} en el plano"
    if plan_summary:
        return memory_summary, f"Hay evidencia relacionada en plano: {plan_summary}. No confirma por sí sola que sea el mismo elemento."
    return memory_summary, f"No se encontró evidencia textual suficiente de {element} en el plano"


def _build_pair_location_hint(element: str, selected_plan_sections: list[dict[str, str]], context_tokens: list[str]) -> str:
    layout_names = [name for name in (_extract_layout_name(section.get("title", "")) for section in selected_plan_sections) if name]
    if layout_names:
        return ", ".join(layout_names)

    for section in selected_plan_sections:
        title = (section.get("title") or "").strip()
        normalized = _normalize_search_token(title)
        if title and "MODEL TECNICO PRINCIPAL" not in normalized and not normalized.startswith("PLANO"):
            return title

    context = ", ".join(context_tokens[:3])
    if context:
        return f"Bloque tecnico: {context}"
    return f"Bloque tecnico: {element}"


def _normalize_objective_observation(obs: dict[str, Any], pairing: dict[str, Any]) -> dict[str, Any]:
    updated = dict(obs)
    element = _normalize_element_label((updated.get("elemento") or pairing.get("element") or "").strip())
    pairing_element = _normalize_element_label((pairing.get("element") or "").strip())
    pairing_element_type = (pairing.get("element_type") or "").strip().lower()
    ubicacion = (updated.get("ubicacion") or "").strip()
    memory_value = (updated.get("memoria_calculo") or "").strip()
    plan_value = (updated.get("plano_cad") or "").strip()
    description = (updated.get("resumen_ia") or "").strip()

    generic_element_labels = {"elemento", "viga", "columna", "losa", "muro", "placa", "zapata"}
    if pairing_element and (not element or element.lower() in generic_element_labels or element.lower() == pairing_element_type):
        updated["elemento"] = pairing_element
        element = pairing_element
    elif element:
        updated["elemento"] = element

    generic_locations = {"bloque tecnico", "segundo piso", "primer piso", "plano", "memoria"}
    if pairing.get("location_hint") and (not ubicacion or ubicacion.strip().lower() in generic_locations):
        updated["ubicacion"] = pairing.get("location_hint", "")

    if title := (updated.get("titulo_ia") or "").strip():
        generic_titles = {"comparación de elementos", "comparación de elemento", "falta de información", "comprobación de nomenclatura"}
        if title.lower() in generic_titles and element:
            updated["titulo_ia"] = f"Comprobación de {element}"
    elif element:
        updated["titulo_ia"] = f"Comprobación de {element}"

    if description and "comprobacion:" not in description.lower():
        prefix = f"Comprobacion: en memoria dice {memory_value or 'sin dato claro'}; en plano dice {plan_value or 'sin dato claro'}. "
        updated["resumen_ia"] = prefix + description
    elif not description:
        updated["resumen_ia"] = f"Comprobacion: en memoria dice {memory_value or 'sin dato claro'}; en plano dice {plan_value or 'sin dato claro'}."

    if not (updated.get("recomendacion_ia") or "").strip() and element:
        updated["recomendacion_ia"] = f"Verificar y corregir la consistencia del elemento {element} entre memoria, plano y detalle asociado."
    return updated


def _extract_layout_name(title: str) -> str:
    match = re.search(r"LAYOUT\s+([A-Z0-9\s\-]+)", title.upper())
    if match:
        return _clean_extracted_text(match.group(1))
    return ""


def _build_element_pairings(
    memory_sections: list[dict[str, str]],
    plan_sections: list[dict[str, str]],
    max_pairs: int = 8,
) -> list[dict[str, Any]]:
    pairings: list[dict[str, Any]] = []
    seen = set()

    for mem_section in memory_sections:
        for element in _get_section_elements(mem_section):
            normalized_element = _normalize_search_token(element)
            if normalized_element in seen:
                continue
            element_type = _infer_element_type(mem_section, element)
            if _is_ambiguous_primary_element(element, element_type, mem_section):
                continue
            context_tokens = _get_element_context_tokens(mem_section, element)
            value_tokens = _get_element_value_tokens(mem_section)

            ranked: list[tuple[int, dict[str, str]]] = []
            for plan_section in plan_sections:
                plan_inventory = plan_section.get("inventory") or {}
                normalized_content = _normalize_search_token(plan_section.get("content", ""))
                plan_tokens = {_normalize_search_token(item) for item in _get_section_elements(plan_section)}
                plan_context_tokens = {
                    _normalize_search_token(item)
                    for item in [
                        *plan_inventory.get("ejes", []),
                        *plan_inventory.get("cortes", []),
                        *plan_inventory.get("laminas", []),
                        *plan_inventory.get("dimensiones", []),
                        *plan_inventory.get("aceros", []),
                    ]
                }
                exact_element_hit = normalized_element in plan_tokens or (
                    normalized_element and normalized_element in normalized_content
                )
                context_hit_count = 0
                value_hit_count = 0
                score = 0
                if normalized_element in plan_tokens:
                    score += 24
                if normalized_element and normalized_element in normalized_content:
                    score += 18
                for token in context_tokens:
                    normalized_context = _normalize_search_token(token)
                    if normalized_context in plan_context_tokens:
                        context_hit_count += 1
                        score += 5
                    elif normalized_context in normalized_content:
                        context_hit_count += 1
                        score += 3
                for token in value_tokens:
                    normalized_value = _normalize_search_token(token)
                    if normalized_value and normalized_value in normalized_content:
                        value_hit_count += 1
                        score += 4
                score += _inventory_overlap(mem_section.get("inventory") or {}, plan_inventory)
                if plan_section.get("section_kind") == "detalle_modelo":
                    score += 4
                if not exact_element_hit and not (context_hit_count >= 2 and value_hit_count >= 1):
                    continue
                if score > 0:
                    ranked.append((score, plan_section))

            if not ranked:
                continue

            ranked.sort(key=lambda item: item[0], reverse=True)
            selected_plan_sections = [section for _, section in ranked[:2]]
            reference_tokens = [element, *context_tokens]
            memory_excerpt = _extract_relevant_lines(mem_section, reference_tokens, max_lines=10)
            plan_excerpt = "\n\n".join(_extract_relevant_lines(section, reference_tokens, max_lines=10) for section in selected_plan_sections)
            layout_names = [name for name in (_extract_layout_name(section.get("title", "")) for section in selected_plan_sections) if name]
            location_hint = _build_pair_location_hint(element, selected_plan_sections, context_tokens)

            pairings.append(
                {
                    "element": element,
                    "element_type": element_type,
                    "context_tokens": context_tokens,
                    "value_tokens": value_tokens,
                    "memory_section": mem_section,
                    "plan_sections": selected_plan_sections,
                    "memory_excerpt": memory_excerpt,
                    "plan_excerpt": plan_excerpt,
                    "layout_names": layout_names,
                    "location_hint": location_hint,
                    "has_exact_plan_match": normalized_element in _normalize_search_token(plan_excerpt),
                    "match_quality": "exact" if normalized_element in _normalize_search_token(plan_excerpt) else "contextual",
                }
            )
            seen.add(normalized_element)
            if len(pairings) >= max_pairs:
                return pairings
    return pairings


def _build_element_pair_prompt(nombre: str, pairing: dict[str, Any]) -> str:
    memory_section = pairing.get("memory_section") or {}
    plan_sections = pairing.get("plan_sections") or []
    plan_context = "\n\n".join(
        f"=== {section.get('title', 'PLANO')} ===\n"
        f"TIPO: {section.get('section_kind', 'tramo_tecnico')}\n"
        f"PISTAS: {_summarize_section_clues(section) or 'sin pistas estructurales claras'}\n"
        f"{_extract_relevant_lines(section, [pairing.get('element') or '', *(pairing.get('context_tokens') or []), *(pairing.get('value_tokens') or [])])[:1400]}"
        for section in plan_sections
    )
    memory_summary, plan_summary = _build_pair_evidence_summary(pairing)
    return (
        "Eres un ingeniero estructural revisor. Debes comparar un solo elemento entre memoria y plano y emitir hallazgos objetivos.\n\n"
        f"PROYECTO: {nombre}\n"
        f"ELEMENTO OBJETIVO: {pairing.get('element', '')}\n"
        f"TIPO DE ELEMENTO: {pairing.get('element_type', 'elemento')}\n"
        f"CONTEXTO DEL BLOQUE TECNICO: {', '.join(pairing.get('context_tokens') or []) or 'sin contexto adicional'}\n"
        f"VALORES TEXTUALES A VERIFICAR: {', '.join(pairing.get('value_tokens') or []) or 'sin valores directos'}\n"
        f"UBICACION / LAYOUT RELACIONADO: {pairing.get('location_hint', 'PLANO')}\n\n"
        f"COMPROBACION AUTOMATICA PREVIA - MEMORIA: {memory_summary}\n"
        f"COMPROBACION AUTOMATICA PREVIA - PLANO: {plan_summary}\n\n"
        f"MEMORIA - SECCION: {memory_section.get('title', 'MEMORIA')}\n"
        f"MEMORIA - EVIDENCIA EXACTA:\n{pairing.get('memory_excerpt', '')[:1600]}\n\n"
        f"PLANO - EVIDENCIA EXACTA:\n{plan_context[:2200]}\n\n"
        "INSTRUCCIONES:\n"
        "1. Revisa el elemento objetivo dentro de su mismo bloque tecnico: ejes, cortes, elevaciones, detalles y lamina asociada.\n"
        "2. Si el elemento existe en ambos documentos, compara dimensiones, acero, material, ejes, cortes, nomenclatura, notas y cualquier valor textual relevante.\n"
        "3. Usa ejes, cortes y laminas como contexto auxiliar; no los reportes como elemento principal salvo que justifiquen objetivamente la ubicacion del elemento.\n"
        "4. Si el elemento aparece solo en uno de los dos, reporta omision objetiva indicando exactamente dónde falta.\n"
        "5. Antes de concluir, realiza una comprobacion explicita: que texto o valor aparece en memoria y que texto o valor aparece en plano.\n"
        "6. En la descripcion escribe la comprobacion como contraste objetivo, por ejemplo: 'Comprobacion: en memoria dice X; en plano dice Y; por eso ...'.\n"
        "7. Usa también criterio normativo RNE/NTE peruano: A.040 si corresponde a educación, E.020, E.030, E.050, E.060 y E.070 según aplique.\n"
        "8. Si en el plano no aparece el nombre exacto del elemento y solo hay pistas parciales, no afirmes incompatibilidad alta: marca revision o devuelve cero hallazgos.\n"
        "9. Usa solo evidencia textual presente arriba. No inventes datos.\n"
        "10. La descripcion debe sonar como informe tecnico profesional: evidencia puntual, contraste entre fuentes, impacto tecnico y conclusion.\n"
        "11. La recomendacion debe indicar una accion verificable de ingenieria: corregir, unificar criterio, recalcular o reemitir el expediente.\n"
        "12. Devuelve maximo 2 observaciones, pero cada una debe ser concreta y verificable.\n\n"
        "RESPUESTA SOLO EN JSON:\n"
        '{"observaciones":[{"elemento":"","titulo":"","tipo":"incompatibilidad|error|omision|advertencia|revision","severidad":"critico|alta|media|baja","ubicacion":"","memoria_calculo":"","plano_cad":"","estado":"NO CONFORME|OBSERVACION","descripcion":"","recomendacion":""}]}'
    )


def _apply_pairing_context(observations: list[dict], pairing: dict[str, Any]) -> list[dict]:
    enriched: list[dict] = []
    memory_summary, plan_summary = _build_pair_evidence_summary(pairing)
    for obs in observations:
        updated = dict(obs)
        if not (updated.get("elemento") or "").strip():
            updated["elemento"] = pairing.get("element", "")
        if not (updated.get("ubicacion") or "").strip():
            updated["ubicacion"] = pairing.get("location_hint", "")
        if not (updated.get("memoria_calculo") or "").strip():
            updated["memoria_calculo"] = memory_summary[:500]
        if not (updated.get("plano_cad") or "").strip():
            updated["plano_cad"] = plan_summary[:500]
        updated["_has_exact_plan_match"] = bool(pairing.get("has_exact_plan_match"))
        updated["_match_quality"] = pairing.get("match_quality", "")
        enriched.append(_normalize_objective_observation(updated, pairing))
    return enriched


def _select_capture_layouts(pairings: list[dict[str, Any]], observations: list[dict]) -> list[str]:
    names = []
    seen = set()
    for pairing in pairings:
        for name in pairing.get("layout_names") or []:
            normalized = _normalize_search_token(name)
            if normalized not in seen:
                seen.add(normalized)
                names.append(name)
    for obs in observations:
        ubicacion = _normalize_search_token(obs.get("ubicacion") or "")
        for token in re.findall(r"E\s*\d{2}", ubicacion):
            normalized = _normalize_search_token(token)
            if normalized not in seen:
                seen.add(normalized)
                names.append(token.replace("  ", " ").strip())
    return names


def _extract_relevant_lines(section: dict[str, str], reference_tokens: list[str], max_lines: int = 18) -> str:
    lines = [line.strip() for line in section.get("content", "").splitlines() if line.strip()]
    if not lines:
        return ""

    normalized_refs = [_normalize_search_token(token) for token in reference_tokens if token.strip()]
    selected: list[str] = []
    seen = set()

    def push(line: str) -> None:
        if line not in seen and len(selected) < max_lines:
            seen.add(line)
            selected.append(line)

    for index, line in enumerate(lines):
        normalized_line = _normalize_search_token(line)
        if any(ref and ref in normalized_line for ref in normalized_refs):
            for near in lines[max(0, index - 1): min(len(lines), index + 2)]:
                push(near)
    if not selected:
        for line in lines[:max_lines]:
            push(line)
    return "\n".join(selected)


def _split_text_sections(text: str, source_label: str, target_chars: int = 2200) -> list[dict[str, str]]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return []

    sections: list[dict[str, str]] = []
    current_title = source_label
    current_lines: list[str] = []

    def flush() -> None:
        nonlocal current_lines, current_title
        content = "\n".join(current_lines).strip()
        if content:
            inventory = _extract_element_inventory(f"{current_title}\n{content}")
            sections.append({
                "title": current_title,
                "content": content,
                "clues": _extract_structural_tokens(f"{current_title}\n{content}"),
                "inventory": inventory,
                "inventory_summary": _summarize_inventory(inventory),
                "section_kind": _infer_section_kind(current_title, content, source_label),
            })
        current_lines = []

    heading_pattern = re.compile(
        r"^(cap[ií]tulo|secci[oó]n|detalle|planta|corte|elevaci[oó]n|figura|cuadro|tabla|viga|columna|losa|placa|cimentaci[oó]n|zapatas?|p[aá]gina)\b",
        re.IGNORECASE,
    )

    for line in lines:
        is_heading = heading_pattern.match(line) or (len(line) <= 80 and line.upper() == line and len(line.split()) <= 10)
        current_size = sum(len(item) + 1 for item in current_lines)
        if current_lines and (is_heading or current_size >= target_chars):
            flush()
            current_title = line[:120] if is_heading else source_label
            if not is_heading:
                current_lines.append(line)
        else:
            if is_heading:
                if not current_lines and re.search(r"p[aá]gina", current_title, re.IGNORECASE) and not re.search(r"p[aá]gina", line, re.IGNORECASE):
                    pass
                else:
                    current_title = line[:120]
            current_lines.append(line)
    flush()
    return sections or [{
        "title": source_label,
        "content": text[:target_chars * 2],
        "clues": _extract_structural_tokens(text[:target_chars * 2]),
        "inventory": _extract_element_inventory(text[:target_chars * 2]),
        "inventory_summary": _summarize_inventory(_extract_element_inventory(text[:target_chars * 2])),
        "section_kind": _infer_section_kind(source_label, text[:target_chars * 2], source_label),
    }]


def _build_document_windows(
    text: str,
    source_label: str,
    target_chars: int = 2400,
    overlap_lines: int = 3,
) -> list[dict[str, str]]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return []

    windows: list[dict[str, str]] = []
    start = 0
    window_index = 1
    while start < len(lines):
        current_lines: list[str] = []
        current_chars = 0
        idx = start
        while idx < len(lines):
            line = lines[idx]
            projected = current_chars + len(line) + 1
            if current_lines and projected > target_chars:
                break
            current_lines.append(line)
            current_chars = projected
            idx += 1

        if not current_lines:
            break

        first_line = current_lines[0]
        title_hint = first_line[:80] if len(first_line) <= 80 else ""
        title = f"{source_label} - Seccion {window_index}"
        if title_hint:
            title = f"{title} - {title_hint}"

        content = "\n".join(current_lines).strip()
        inventory = _extract_element_inventory(content)
        windows.append(
            {
                "title": title,
                "content": content,
                "clues": _extract_structural_tokens(content),
                "inventory": inventory,
                "inventory_summary": _summarize_inventory(inventory),
                "section_kind": _infer_section_kind(title, content, source_label),
            }
        )

        if idx >= len(lines):
            break
        next_start = max(start + 1, idx - overlap_lines)
        if next_start <= start:
            next_start = idx
        start = next_start
        window_index += 1

    return windows


def _has_explicit_page_markers(text: str) -> bool:
    return "=== PAGINA " in (text or "").upper()


def _keywords(text: str) -> set[str]:
    tokens = set(re.findall(r"[A-Za-zÁÉÍÓÚáéíóúÑñ0-9\-]{3,}", text.lower()))
    stop = {"para", "con", "las", "los", "del", "que", "una", "por", "segun", "memoria", "plano", "nivel"}
    return {tok for tok in tokens if tok not in stop}


def _select_plan_context(memory_section: dict[str, str], plan_sections: list[dict[str, str]], max_sections: int = 3) -> str:
    mem_text = memory_section.get("title", "") + " " + memory_section.get("content", "")
    mem_keys = _keywords(mem_text)
    mem_clues = memory_section.get("clues") or _extract_structural_tokens(mem_text)
    mem_clue_keys = {_normalize_search_token(token) for token in mem_clues}
    mem_inventory = memory_section.get("inventory") or _extract_element_inventory(mem_text)
    ranked: list[tuple[int, dict[str, str]]] = []
    for sec in plan_sections:
        plan_keys = _keywords(sec.get("title", "") + " " + sec.get("content", ""))
        plan_clues = sec.get("clues") or _extract_structural_tokens(sec.get("title", "") + " " + sec.get("content", ""))
        plan_clue_keys = {_normalize_search_token(token) for token in plan_clues}
        score = len(mem_keys & plan_keys) * 2
        score += len(mem_clue_keys & plan_clue_keys) * 5
        score += _inventory_overlap(mem_inventory, sec.get("inventory") or {})
        if _normalize_search_token(memory_section.get("title", "")) in _normalize_search_token(sec.get("title", "")):
            score += 3
        if sec.get("section_kind") == "detalle_modelo":
            score += 6
        if sec.get("section_kind") == "captura_layout":
            score -= 1
        ranked.append((score, sec))
    ranked.sort(key=lambda item: item[0], reverse=True)
    selected = [sec for score, sec in ranked[:max_sections] if sec]
    if not selected:
        selected = plan_sections[:max_sections]
    return "\n\n".join(
        (
            f"=== {sec.get('title', 'PLANO')} ===\n"
            f"TIPO: {sec.get('section_kind', 'tramo_tecnico')}\n"
            f"PISTAS: {_summarize_section_clues(sec) or 'sin pistas estructurales claras'}\n"
            f"ELEMENTOS DETECTADOS: {sec.get('inventory_summary') or 'sin inventario estructural claro'}\n"
            f"{_extract_relevant_lines(sec, mem_clues)[:2200]}"
        )
        for sec in selected
    )


def _build_chunk_prompt(nombre: str, memory_section: dict[str, str], plan_context: str) -> str:
    clue_text = _summarize_section_clues(memory_section) or "sin pistas estructurales claras"
    inventory_text = memory_section.get("inventory_summary") or "sin inventario estructural claro"
    return (
        "Eres un ingeniero estructural revisor. Debes comparar POR PARTES la memoria y el plano y devolver observaciones concretas, no genéricas.\n\n"
        f"PROYECTO: {nombre}\n\n"
        f"TRAMO / SECCIÓN DE MEMORIA A REVISAR: {memory_section.get('title', 'MEMORIA')}\n"
        f"TIPO DE TRAMO: {memory_section.get('section_kind', 'tramo_tecnico')}\n"
        f"PISTAS TECNICAS DETECTADAS EN MEMORIA: {clue_text}\n"
        f"ELEMENTOS DETECTADOS EN MEMORIA: {inventory_text}\n"
        f"MEMORIA:\n{memory_section.get('content', '')[:2600]}\n\n"
        f"PLANO / CONTEXTO RELACIONADO:\n{plan_context}\n\n"
        "INSTRUCCIONES:\n"
        "1. Primero identifica qué elementos estructurales aparecen en la memoria y cuáles aparecen en el plano.\n"
        "2. Compara solo elementos equivalentes o relacionados por eje, corte, lamina, detalle, dimensiones y acero.\n"
        "3. Prioriza incompatibilidades entre vigas, columnas, losas, placas, muros, zapatas, ejes y cortes.\n"
        "4. Busca diferencias en dimensiones, armado, materiales, ubicación, nomenclatura, notas y omisiones.\n"
        "5. Usa también criterio normativo RNE/NTE peruano: A.040 si corresponde a educación, E.020, E.030, E.050, E.060 y E.070 según aplique.\n"
        "6. Devuelve solo observaciones útiles. No incluyas puntos conformes ni texto de relleno.\n"
        "7. Si no hay incompatibilidad explícita, devuelve observaciones de revisión técnica realmente accionables.\n"
        "8. La descripcion debe mantener tono profesional de informe tecnico: evidencia verificable, impacto técnico y conclusión.\n"
        "9. La recomendacion debe definir la accion correctiva o la verificacion puntual que debe ejecutar el equipo tecnico.\n"
        "10. Devuelve máximo 4 observaciones para esta sección, pero que sean específicas.\n\n"
        "RESPUESTA SOLO EN JSON:\n"
        '{"observaciones":[{"elemento":"","titulo":"","tipo":"incompatibilidad|error|omision|advertencia|revision","severidad":"critico|alta|media|baja","ubicacion":"","memoria_calculo":"","plano_cad":"","estado":"NO CONFORME|OBSERVACION","descripcion":"","recomendacion":""}]}'
    )


def _is_weak_observation(obs: dict) -> bool:
    titulo = (obs.get("titulo_ia") or "").strip().lower()
    descripcion = (obs.get("resumen_ia") or "").strip()
    elemento = (obs.get("elemento") or "").strip()
    ubicacion = (obs.get("ubicacion") or "").strip()
    estado = (obs.get("estado") or obs.get("estado_obs") or "").upper().strip()
    if titulo in {"", "observacion", "analisis ia (texto libre)"}:
        return True
    if estado == "CONFORME":
        return True
    if len(descripcion) < 80:
        return True
    if not elemento or not ubicacion:
        return True
    return False


def _is_technical_observation(obs: dict) -> bool:
    title = str(obs.get("titulo_ia") or "").strip()
    summary = str(obs.get("resumen_ia") or "").strip()
    recommendation = str(obs.get("recomendacion_ia") or "").strip()
    element = str(obs.get("elemento") or "").strip()
    location = str(obs.get("ubicacion") or "").strip()

    combined = _normalize_search_token(" ".join([title, summary, recommendation, element, location]))
    if not combined:
        return False

    banned_phrases = {
        "TODO DICE",
        "FALTA DE CLARIDAD",
        "FALTA DE VERIFICACION",
        "SECCIONES TECNICAS",
        "UNIDADES AMBIGUAS",
    }
    if any(phrase in combined for phrase in banned_phrases):
        return False

    if title.upper().startswith("REVISION INTERNA DE"):
        return False

    structural_code = re.search(
        r"\b(?:VB|VC|VP|VS|VT|VM|VE|VR|VG|V|COL|CT|C|ZC|PE|PL)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
        _normalize_search_token(element),
    )
    numeric_evidence = re.search(
        r"\b\d+(?:[.,]\d+)?\s?(?:CM|MM|M|KG/M2|KG/M|KGF/M2|KGF/M|TONF|MPA)\b|\b\d{1,3}\s?X\s?\d{1,3}\b|\bETABS\b|\bRNE\b|\bNTE\b",
        combined,
    )
    editorial_markers = [
        "NUMERACION DE FIGURAS",
        "NUMERACION",
        "TITULO DE FIGURA",
        "CABECERA",
        "PORTADA",
        "ORTOGRAF",
        "REDACCION",
        "TIPOGRAF",
        "PRESENTACION",
        "BLOQUE DICE",
        "TODO DICE BLOQUE",
    ]
    technical_substance = [
        "DIMENSION",
        "SECCION",
        "UNIDAD",
        "CARGA",
        "ACERO",
        "ARMADO",
        "TRAZABILIDAD",
        "DISENO",
        "DETALLE",
        "VIGA",
        "COLUMNA",
        "PLACA",
        "MURO",
        "ZAPATA",
        "LOSA",
        "CIMENTACION",
        "ETABS",
        "EJE",
        "NIVEL",
        "CORTE",
        "RNE",
        "NTE",
    ]
    if any(marker in combined for marker in editorial_markers):
        if not structural_code or not any(token in combined for token in technical_substance):
            return False
    technical_keywords = [
        "ZAPATA",
        "ASENTAMIENTO",
        "CARGA",
        "MOMENTO",
        "CORTE",
        "COLUMNA",
        "VIGA",
        "LOSA",
        "PLACA",
        "MURO",
        "DIAGRAMA",
        "UNIDAD",
        "SECCION",
        "DIMENSION",
        "ARMADO",
        "ACERO",
        "ETABS",
        "TRAZABILIDAD",
        "CIMENTACION",
        "PERALTE",
        "NTE",
        "RNE",
    ]
    keyword_hits = sum(1 for keyword in technical_keywords if keyword in combined)

    if structural_code:
        return True
    if numeric_evidence and keyword_hits >= 1:
        return True
    if keyword_hits >= 2 and len(summary) >= 120:
        return True
    return False


def _needs_review_pass(observations: list[dict]) -> bool:
    if len(observations) < 5:
        return True
    weak = sum(1 for obs in observations if _is_weak_observation(obs))
    return weak >= max(2, len(observations) // 2)


def _is_lightweight_model(model_name: str) -> bool:
    name = (model_name or "").lower()
    return any(token in name for token in [":1b", ":2b", "phi", "gemma:2", "tiny", "mini"])


# ---------------------------------------------------------------------------
# Parseo de respuesta
# ---------------------------------------------------------------------------

def _parse_observations(raw: str) -> list[dict]:
    """Extrae lista de observaciones del texto retornado por Ollama."""
    text = raw.strip()

    fenced_blocks = re.findall(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    for block in fenced_blocks:
        candidate = block.strip()
        try:
            data = json.loads(candidate)
            if isinstance(data, list):
                return _normalize_obs_list(data)
            if isinstance(data, dict):
                for key in ("observaciones", "observations", "items", "results"):
                    if isinstance(data.get(key), list):
                        return _normalize_obs_list(data[key])
        except (json.JSONDecodeError, ValueError):
            pass

    # Intentar encontrar un bloque JSON en la respuesta
    for start_pos in [m.start() for m in re.finditer(r"[\[{]", text)]:
        for start_char, close_char in [("{", "}"), ("[", "]")]:
            if text[start_pos] != start_char:
                continue
            depth = 0
            end_idx = -1
            for i, ch in enumerate(text[start_pos:], start_pos):
                if ch == start_char:
                    depth += 1
                elif ch == close_char:
                    depth -= 1
                    if depth == 0:
                        end_idx = i + 1
                        break
            if end_idx <= start_pos:
                continue
            candidate = text[start_pos:end_idx]
            try:
                data = json.loads(candidate)
                if isinstance(data, list):
                    return _normalize_obs_list(data)
                if isinstance(data, dict):
                    for key in ("observaciones", "observations", "items", "results"):
                        if isinstance(data.get(key), list):
                            return _normalize_obs_list(data[key])
                    if any(k in data for k in ("titulo", "title", "titulo_ia")):
                        return _normalize_obs_list([data])
            except (json.JSONDecodeError, ValueError):
                pass

    # Fallback: observacion generica con el texto
    if text:
        return [
            {
                "titulo_ia": "Analisis IA (texto libre)",
                "tipo": "observacion",
                "severidad": "media",
                "ubicacion": "Documentos analizados",
                "resumen_ia": text[:600],
                "recomendacion_ia": "Revisa el analisis completo arriba.",
            }
        ]
    return []


def _normalize_obs_list(items: list) -> list[dict]:
    normalized = []
    for item in items:
        if not isinstance(item, dict):
            continue
        estado = repair_text(item.get("estado") or item.get("status") or "").upper().strip()
        descripcion = repair_text(
            item.get("descripcion") or item.get("description") or item.get("resumen_ia") or ""
        ).strip()
        recomendacion = repair_text(
            item.get("recomendacion")
            or item.get("recommendation")
            or item.get("recomendacion_ia")
            or ""
        ).strip()
        memoria = repair_text(item.get("memoria_calculo") or item.get("memoria") or "").strip()
        plano = repair_text(item.get("plano_cad") or item.get("plano") or "").strip()
        if not descripcion and (memoria or plano):
            descripcion = f"Memoria: {memoria or '—'} | Plano: {plano or '—'}"
        if not recomendacion:
            recomendacion = "Corregir y alinear la información entre memoria, planos y detalle constructivo."
        normalized.append(
            {
                "titulo_ia": repair_text(
                    item.get("titulo") or item.get("title") or item.get("titulo_ia") or "Observacion"
                ).strip(),
                "tipo": repair_text(item.get("tipo") or item.get("type") or "observacion").strip(),
                "severidad": repair_text(
                    item.get("severidad") or item.get("severity") or "media"
                ).lower().strip(),
                "ubicacion": repair_text(item.get("ubicacion") or item.get("location") or "").strip(),
                # Nuevos campos del formato técnico
                "elemento": repair_text(item.get("elemento") or item.get("element") or "").strip(),
                "memoria_calculo": memoria,
                "plano_cad": plano,
                "estado": estado,
                "resumen_ia": descripcion,
                "recomendacion_ia": recomendacion,
            }
        )
    return normalized


def _normalize_observation_type(value: str, has_exact_plan_match: bool) -> str:
    allowed = ["incompatibilidad", "error", "omision", "advertencia", "revision", "observacion"]
    parts = [part.strip().lower() for part in re.split(r"[|,/]+", value or "") if part.strip()]
    for part in parts:
        if part in allowed:
            if part == "incompatibilidad" and not has_exact_plan_match:
                return "revision"
            return part
    return "revision" if not has_exact_plan_match else "observacion"


def _normalize_observation_state(value: str, normalized_type: str) -> str:
    parts = [part.strip().upper() for part in re.split(r"[|,/]+", value or "") if part.strip()]
    if normalized_type in {"revision", "advertencia", "observacion"}:
        return "OBSERVACION"
    for part in parts:
        if part in {"NO CONFORME", "OBSERVACION", "OMISION"}:
            return part
    return "OBSERVACION" if normalized_type in {"revision", "advertencia", "observacion"} else "NO CONFORME"


def _ensure_sentence(text: str) -> str:
    cleaned = " ".join(repair_text(text or "").split()).strip()
    if not cleaned:
        return ""
    if cleaned[-1] not in ".:;!?":
        cleaned += "."
    return cleaned


def _is_generic_observation_title(title: str) -> bool:
    normalized = _normalize_search_token(title or "")
    if not normalized:
        return True
    generic_patterns = (
        "OBSERVACION",
        "REVISION DE",
        "REVISION TECNICA",
        "COMPARACION DE ELEMENTOS",
        "COMPARACIÓN DE ELEMENTOS",
        "HALLAZGO",
        "DETALLE",
    )
    return normalized in {"REVISION", "OBS", "OBSERVACION TECNICA"} or any(
        pattern in normalized for pattern in generic_patterns
    )


def _infer_observation_focus(obs: dict[str, Any]) -> str:
    normalized = _normalize_search_token(
        " ".join(
            [
                str(obs.get("titulo_ia") or ""),
                str(obs.get("resumen_ia") or ""),
                str(obs.get("memoria_calculo") or ""),
                str(obs.get("plano_cad") or ""),
                str(obs.get("ubicacion") or ""),
            ]
        )
    )
    normalized_type = str(obs.get("tipo") or "").lower().strip()
    if normalized_type == "omision" or any(token in normalized for token in ["NO APARECE", "AUSENTE", "FALTA", "OMISION"]):
        return "definicion documental"
    if any(token in normalized for token in ["ACERO", "ESTRIB", "Ø", "FY", "ARMADO"]):
        return "armado y acero"
    if any(token in normalized for token in ["EJE", "CORTE", "NIVEL", "UBICACION", "LAMINA"]):
        return "ubicacion y referencia"
    if any(token in normalized for token in ["SECCION", "DIMENSION", "PERALTE", "ANCHO", "25X", "30X"]):
        return "seccion y dimensiones"
    if any(token in normalized for token in ["CARGA", "MOMENTO", "CORTE", "SISMO", "RNE", "NTE"]):
        return "criterio de diseño"
    return "definicion tecnica"


def _professionalize_observation_title(obs: dict[str, Any]) -> str:
    current = _ensure_sentence(str(obs.get("titulo_ia") or "")).rstrip(".")
    if current and not _is_generic_observation_title(current):
        return current
    element = str(obs.get("elemento") or "elemento estructural").strip() or "elemento estructural"
    focus = _infer_observation_focus(obs)
    normalized_type = str(obs.get("tipo") or "observacion").lower().strip()
    if normalized_type == "omision":
        return f"Omisión de {focus} del elemento {element}"
    if normalized_type in {"incompatibilidad", "error"}:
        return f"Incompatibilidad de {focus} del elemento {element}"
    if normalized_type == "advertencia":
        return f"Advertencia sobre {focus} del elemento {element}"
    if normalized_type == "revision":
        return f"Verificación de {focus} del elemento {element}"
    return f"Observación técnica sobre {focus} del elemento {element}"


def _technical_scope_phrase(obs: dict[str, Any]) -> str:
    if str(obs.get("plano_cad") or "").strip():
        return "la compatibilidad entre memoria y plano"
    return "la consistencia interna del documento"


def _build_professional_analysis(obs: dict[str, Any]) -> str:
    element = str(obs.get("elemento") or "Elemento no identificado").strip() or "Elemento no identificado"
    location = str(obs.get("ubicacion") or "ubicacion no precisada").strip() or "ubicacion no precisada"
    memory = _ensure_sentence(str(obs.get("memoria_calculo") or "")).rstrip(".")
    plan = _ensure_sentence(str(obs.get("plano_cad") or "")).rstrip(".")
    current = _ensure_sentence(str(obs.get("resumen_ia") or ""))
    normalized_type = str(obs.get("tipo") or "observacion").lower().strip()

    sentences: list[str] = []
    if memory and plan:
        sentences.append(
            f"Comprobacion tecnica: para {element} en {location}, la memoria consigna {memory}; el plano consigna {plan}."
        )
    elif memory:
        sentences.append(
            f"Comprobacion tecnica: para {element} en {location}, el documento revisado consigna {memory}."
        )
    elif plan:
        sentences.append(
            f"Comprobacion tecnica: para {element} en {location}, la fuente grafica revisada consigna {plan}."
        )

    current_normalized = _normalize_search_token(current)
    if current and len(current) >= 80 and current_normalized not in {
        "DETALLE.",
        "CORREGIR.",
        "REVISAR.",
        "TEXTO GENERICO.",
        "TEXTO CON EVIDENCIA PARCIAL.",
    }:
        sentences.append(current)

    if normalized_type == "omision":
        sentences.append(
            f"La omision detectada compromete {_technical_scope_phrase(obs)} y deja al elemento sin trazabilidad documental suficiente para verificacion, metrados o ejecucion."
        )
    elif normalized_type in {"incompatibilidad", "error"}:
        sentences.append(
            f"La discrepancia compromete {_technical_scope_phrase(obs)} del elemento y puede trasladar errores al modelamiento, metrados, planos de obra o control de calidad si no se unifica el criterio del expediente."
        )
    else:
        sentences.append(
            f"El punto requiere cierre tecnico para asegurar {_technical_scope_phrase(obs)} y evitar interpretaciones distintas durante la revision del expediente o la ejecucion en campo."
        )

    unique_sentences: list[str] = []
    seen = set()
    for sentence in sentences:
        normalized = _normalize_search_token(sentence)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        unique_sentences.append(sentence)
    return " ".join(unique_sentences).strip()


def _build_professional_recommendation(obs: dict[str, Any]) -> str:
    element = str(obs.get("elemento") or "elemento estructural").strip() or "elemento estructural"
    focus = _infer_observation_focus(obs)
    current = _ensure_sentence(str(obs.get("recomendacion_ia") or ""))
    normalized_type = str(obs.get("tipo") or "observacion").lower().strip()
    has_plan = bool(str(obs.get("plano_cad") or "").strip())

    if normalized_type == "omision":
        base = (
            f"Incorporar en el expediente la definicion faltante de {focus} para {element}, dejarla trazable en la fuente revisada y validar su consistencia con el resto de especialidades antes del cierre."
        )
    elif normalized_type in {"incompatibilidad", "error"}:
        if has_plan:
            base = (
                f"Corregir y reemitir memoria y plano del elemento {element}, dejando consistente la {focus}, la nomenclatura, la referencia de ubicacion y el detalle de sustento en ambas fuentes; luego validar el ajuste contra el modelo estructural, metrados y criterios RNE aplicables."
            )
        else:
            base = (
                f"Unificar en el documento la {focus} del elemento {element}, actualizar todas las referencias internas asociadas y reemitir la version revisada con una sola definicion tecnica verificable."
            )
    else:
        base = (
            f"Verificar tecnicamente la {focus} del elemento {element}, cerrar el criterio documental con el especialista responsable y dejar evidencia de la validacion antes de aprobar o usar el expediente en obra."
        )

    if current and len(current) >= 40:
        normalized_current = _normalize_search_token(current)
        if normalized_current not in _normalize_search_token(base):
            return f"{current} {base}".strip()
    return base


def _prepare_final_observations(items: list[dict]) -> list[dict]:
    cleaned = []
    seen = set()
    for obs in items:
        titulo = _dedupe_prose_sentences(str(obs.get("titulo_ia") or "")).strip()
        ubicacion = _clean_observation_location_text(
            str(obs.get("ubicacion") or ""),
            page_reference=str(obs.get("pagina_referencia") or ""),
        )
        elemento = _normalize_element_label((obs.get("elemento") or "").strip())
        has_exact_plan_match = bool(obs.get("_has_exact_plan_match"))
        normalized_type = _normalize_observation_type(str(obs.get("tipo") or ""), has_exact_plan_match)
        estado = _normalize_observation_state(str(obs.get("estado") or obs.get("estado_obs") or ""), normalized_type)
        resumen = _dedupe_prose_sentences(str(obs.get("resumen_ia") or "")).strip()
        if titulo.lower() == "analisis ia (texto libre)":
            continue
        if estado == "CONFORME":
            continue
        if _is_generic_primary_element(elemento):
            continue
        obs["elemento"] = elemento
        obs["tipo"] = normalized_type
        obs["estado"] = estado
        obs["ubicacion"] = ubicacion
        obs["memoria_calculo"] = _clean_observation_value_text(str(obs.get("memoria_calculo") or ""))
        obs["plano_cad"] = _clean_observation_value_text(str(obs.get("plano_cad") or ""))
        obs["_comment_evidence_lines"] = _merge_evidence_lines(list(obs.get("_comment_evidence_lines") or []))
        obs["resumen_ia"] = resumen
        obs["recomendacion_ia"] = _dedupe_prose_sentences(str(obs.get("recomendacion_ia") or ""))
        obs["titulo_ia"] = _professionalize_observation_title(obs)
        if normalized_type == "revision" and (obs.get("severidad") or "").strip().lower() in {"alta", "critico"}:
            obs["severidad"] = "media"
        if not _is_technical_observation(obs):
            continue
        key = (titulo.lower(), ubicacion.lower(), elemento.lower())
        if key in seen:
            continue
        seen.add(key)
        obs["resumen_ia"] = _build_professional_analysis(obs)
        obs["recomendacion_ia"] = _build_professional_recommendation(obs)
        cleaned.append(obs)
    return cleaned


# ---------------------------------------------------------------------------
# Persistencia
# ---------------------------------------------------------------------------

def _save_results(job_id: str, observations: list[dict]) -> None:
    """Guarda observaciones en SQLite y actualiza el estado de la sesion."""
    with sqlite3.connect(DB_PATH) as conn:
        # Migrar columnas nuevas si la tabla ya existía sin ellas
        existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(observaciones)").fetchall()}
        for col, default in [
            ("elemento", "''"),
            ("memoria_calculo", "''"),
            ("plano_cad", "''"),
            ("estado_obs", "''"),
        ]:
            if col not in existing_cols:
                conn.execute(f"ALTER TABLE observaciones ADD COLUMN {col} TEXT NOT NULL DEFAULT {default}")

        for obs in observations:
            conn.execute(
                """
                INSERT INTO observaciones
                    (sesion_id, titulo, tipo, severidad, ubicacion, descripcion, recomendacion,
                     elemento, memoria_calculo, plano_cad, estado_obs)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    obs.get("titulo_ia") or "",
                    obs.get("tipo") or "observacion",
                    obs.get("severidad") or "media",
                    obs.get("ubicacion") or "",
                    obs.get("resumen_ia") or "",
                    obs.get("recomendacion_ia") or "",
                    obs.get("elemento") or "",
                    obs.get("memoria_calculo") or "",
                    obs.get("plano_cad") or "",
                    obs.get("estado") or "",
                ),
            )
        final_text = f"Completado - {len(observations)} observaciones"
        now_iso = datetime.now().isoformat()
        conn.execute(
            "UPDATE sesiones SET estado='completado', fecha_fin=?, total_obs=?, progreso=100, estado_texto=?, ultima_actividad=? WHERE id=?",
            (now_iso, len(observations), final_text, now_iso, job_id),
        )
        conn.commit()
    _persist_job_outputs(job_id, observations)


def _persist_job_outputs(job_id: str, observations: list[dict], error: str = "") -> None:
    job_dir = JOB_ARCHIVE_ROOT / job_id
    outputs_dir = job_dir / "outputs"
    outputs_dir.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(DB_PATH) as conn:
        session_row = conn.execute(
            "SELECT id, nombre, archivo_plano, archivo_memoria, ruta_plano, ruta_memoria, "
            "estado, fecha_inicio, fecha_fin, total_obs, modelo, progreso, "
            "COALESCE(estado_texto,''), COALESCE(log_texto,''), COALESCE(evidencias_json,'[]') "
            "FROM sesiones WHERE id=?",
            (job_id,),
        ).fetchone()

    session_payload = {
        "job_id": job_id,
        "error": error,
        "observations_count": len(observations),
        "observaciones": observations,
    }
    if session_row:
        session_payload["session"] = {
            "id": session_row[0],
            "nombre": session_row[1],
            "archivo_plano": session_row[2],
            "archivo_memoria": session_row[3],
            "ruta_plano": json.loads(session_row[4] or "[]"),
            "ruta_memoria": json.loads(session_row[5] or "[]"),
            "estado": session_row[6],
            "fecha_inicio": session_row[7],
            "fecha_fin": session_row[8],
            "total_obs": session_row[9],
            "modelo": session_row[10],
            "progreso": session_row[11],
            "estado_texto": session_row[12],
            "log_texto": session_row[13],
            "evidencias": json.loads(session_row[14] or "[]"),
        }

    (outputs_dir / "observaciones.json").write_text(
        json.dumps(observations, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (outputs_dir / "session_snapshot.json").write_text(
        json.dumps(session_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Pipeline principal
# ---------------------------------------------------------------------------

def _db_progress(job_id: str, pct: int, texto: str, log_msg: str = "") -> None:
    """Escribe progreso y log en SQLite para que el proceso principal pueda leerlo."""
    try:
        now_iso = datetime.now().isoformat()
        with sqlite3.connect(DB_PATH, timeout=5) as conn:
            if log_msg:
                conn.execute(
                    "UPDATE sesiones SET progreso=?, estado_texto=?, "
                    "log_texto = log_texto || ?, ultima_actividad=? WHERE id=?",
                    (pct, texto, log_msg + "\n", now_iso, job_id),
                )
            else:
                conn.execute(
                    "UPDATE sesiones SET progreso=?, estado_texto=?, ultima_actividad=? WHERE id=?",
                    (pct, texto, now_iso, job_id),
                )
    except Exception:
        pass


def _get_job_evidence_dir(job_id: str) -> Path:
    path = EVIDENCE_ROOT / job_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _save_session_evidences(job_id: str, evidences: list[dict[str, str]]) -> None:
    serialized = json.dumps(evidences, ensure_ascii=False)
    try:
        with sqlite3.connect(DB_PATH, timeout=5) as conn:
            try:
                conn.execute("ALTER TABLE sesiones ADD COLUMN evidencias_json TEXT NOT NULL DEFAULT '[]'")
            except Exception:
                pass
            conn.execute("UPDATE sesiones SET evidencias_json=? WHERE id=?", (serialized, job_id))
            conn.commit()
    except Exception:
        pass
    if job_id in jobs:
        jobs[job_id]["evidencias"] = evidences


def _close_open_document_sessions(open_sessions: list[dict[str, Any]]) -> None:
    for session in reversed(open_sessions):
        kind = session.get("kind")
        try:
            if kind == "autocad":
                _close_autocad_document(
                    session.get("app"),
                    session.get("document"),
                    bool(session.get("isolated_instance")),
                    int(session.get("instance_pid") or 0),
                )
                pythoncom = session.get("pythoncom")
                if pythoncom is not None:
                    pythoncom.CoUninitialize()
            elif kind == "word":
                _close_word_document(session.get("app"), session.get("document"), bool(session.get("isolated_instance")))
                pythoncom = session.get("pythoncom")
                if pythoncom is not None:
                    pythoncom.CoUninitialize()
        except Exception:
            pass


def _summarize_document_understanding(text: str, source_label: str) -> str:
    if not text.strip():
        return "sin contenido útil"

    if source_label.upper().startswith("MEMORIA"):
        raw_sections = _split_text_sections(text, source_label, target_chars=1800)
        if _has_explicit_page_markers(text):
            sections = raw_sections
        else:
            sections = _build_document_windows(text, source_label, target_chars=2400)
    else:
        sections = _split_text_sections(text, source_label, target_chars=1800)
    if source_label.upper().startswith("MEMORIA"):
        selected = _select_relevant_memory_sections(sections, 2)
    else:
        selected = sorted(sections, key=_section_technical_score, reverse=True)[:2]

    summaries = []
    for sec in selected:
        title = sec.get("title", source_label)
        inventory = sec.get("inventory_summary") or "sin inventario estructural claro"
        clues = _summarize_section_clues(sec) or "sin pistas estructurales claras"
        summaries.append(f"{title}: {inventory} | pistas: {clues}")
    return " || ".join(summaries[:2])


def _estimate_single_document_target_count(source_label: str, sections: list[dict[str, Any]]) -> int:
    unique_elements: set[str] = set()
    for section in sections:
        for element in _get_section_elements(section, limit=16):
            normalized = _normalize_search_token(element)
            if normalized:
                unique_elements.add(normalized)

    total = len(unique_elements)
    is_memory = source_label.upper().startswith("MEMORIA")
    if is_memory:
        if total >= 10:
            return 8
        if total >= 6:
            return 6
        return 4
    if total >= 10:
        return 8
    if total >= 6:
        return 5
    return 3


def _inject_single_document_context(
    items: list[dict[str, Any]],
    section: dict[str, str] | None,
    source_label: str,
) -> list[dict[str, Any]]:
    source_is_memory = source_label.upper().startswith("MEMORIA")
    generic_locations = {"bloque tecnico", "segundo piso", "primer piso", "plano", "memoria"}

    reference_hint = ""
    evidence_lines: list[str] = []
    if section:
        content_lines = [line.strip() for line in str(section.get("content") or "").splitlines() if line.strip()]
        reference_hint = _build_section_reference_hint(section, source_label)
        evidence_lines = [
            f"{reference_hint}: {line[:180]}"
            for line in content_lines[:3]
        ]

    for item in items:
        item["_has_exact_plan_match"] = True
        current_location = (item.get("ubicacion") or "").strip()
        if section and (not current_location or current_location.lower() in generic_locations):
            item["ubicacion"] = reference_hint or section.get("title", source_label)
        if source_is_memory:
            if not (item.get("memoria_calculo") or "").strip() and section:
                item["memoria_calculo"] = reference_hint or section.get("title", source_label)
            item["plano_cad"] = ""
            if evidence_lines and not (item.get("_comment_evidence_lines") or []):
                item["_comment_evidence_lines"] = evidence_lines[:3]
        else:
            if not (item.get("plano_cad") or "").strip() and section:
                item["plano_cad"] = section.get("title", source_label)
    return items


def _extract_page_numbers(text: str) -> list[int]:
    pages: list[int] = []
    seen = set()
    for match in re.finditer(r"\bPAGINA\s+(\d+)\b", _normalize_search_token(text or "")):
        page_number = int(match.group(1))
        if page_number in seen:
            continue
        seen.add(page_number)
        pages.append(page_number)
    return pages


def _build_section_reference_hint(section: dict[str, str], source_label: str) -> str:
    title = repair_text(section.get("title") or source_label).strip().strip("= ").strip()
    content = str(section.get("content") or "")
    page_numbers = _extract_page_numbers(f"{title}\n{content}")
    if page_numbers:
        if len(page_numbers) == 1:
            return f"Pagina {page_numbers[0]}"
        return f"Paginas {page_numbers[0]}-{page_numbers[-1]}"

    cleaned_title = title
    source_variants = [source_label.strip(), source_label.split(":", 1)[0].strip()]
    for variant in source_variants:
        if variant:
            cleaned_title = re.sub(rf"^{re.escape(variant)}\s*[-:/]*\s*", "", cleaned_title, flags=re.IGNORECASE)
    cleaned_title = re.sub(r"^(TRAMO|SECCION|SECCIÓN)\s+\d+\s*[-:/]*\s*", "", cleaned_title, flags=re.IGNORECASE)
    cleaned_title = cleaned_title.strip(" -:/")
    if cleaned_title and _normalize_search_token(cleaned_title) not in {
        _normalize_search_token(source_label),
        _normalize_search_token(source_label.split(":", 1)[0]),
        "MEMORIA",
        "PLANO",
    }:
        return cleaned_title
    source_kind = source_label.split(":", 1)[0].strip() or "Documento"
    return f"Seccion de {source_kind.lower()}"


def _dedupe_prose_sentences(text: str) -> str:
    cleaned = repair_text(text or "").replace("\r", " ").replace("\n", " ").strip()
    if not cleaned:
        return ""

    chunks = [part.strip() for part in re.split(r"(?<=[.!?])\s+", cleaned) if part.strip()]
    if not chunks:
        chunks = [cleaned]

    unique_chunks: list[str] = []
    seen = set()
    for chunk in chunks:
        normalized = _normalize_search_token(chunk)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        unique_chunks.append(chunk)
    return " ".join(unique_chunks).strip()


def _clean_observation_value_text(value: str) -> str:
    raw = repair_text(value or "").replace("\r", "\n")
    if not raw.strip():
        return ""

    parts: list[str] = []
    seen = set()
    for part in re.split(r"(?:\n+|\s*\|\s*|\s*;\s*)", raw):
        cleaned = " ".join(part.split()).strip(" -.,;:/")
        if not cleaned:
            continue
        normalized = _normalize_search_token(cleaned)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        parts.append(cleaned)
    return " | ".join(parts[:6])


def _page_reference_text(page_numbers: list[int]) -> str:
    if not page_numbers:
        return ""
    if len(page_numbers) == 1:
        return f"Pagina {page_numbers[0]}"
    return f"Paginas {page_numbers[0]}-{page_numbers[-1]}"


def _extract_reference_tokens(text: str) -> list[str]:
    normalized = _normalize_search_token(text or "")
    if not normalized:
        return []
    tokens: list[str] = []
    seen = set()
    for token in re.findall(r"\b(?:FIGURA|TABLA)\s+N(?:\W+)?\s*\d+\b", normalized):
        cleaned = " ".join(token.split())
        if cleaned not in seen:
            seen.add(cleaned)
            tokens.append(cleaned)
    return tokens


def _extract_trailing_index_page(line: str) -> int | None:
    normalized = _normalize_search_token(line or "")
    if not normalized:
        return None
    if not re.match(r"^(FIGURA|TABLA)\s+N(?:\W+)?\s*\d+", normalized):
        return None
    match = re.search(r"(\d{1,3})\s*$", normalized)
    if not match:
        return None
    page_number = int(match.group(1))
    return page_number if 0 < page_number <= 500 else None


def _infer_page_reference_from_text(
    observation: dict[str, Any],
    source_text: str,
    reading_evidence: dict[str, Any] | None = None,
) -> str:
    reference_tokens = _extract_reference_tokens(
        "\n".join(
            [
                str(observation.get("ubicacion") or ""),
                str(observation.get("titulo_ia") or observation.get("titulo") or ""),
                str(observation.get("memoria_calculo") or ""),
            ]
        )
    )
    markers = _build_review_markers(observation)
    section_markers = _build_review_section_markers(observation)
    exact_element_markers = [
        token
        for token in re.findall(
            r"\b(?:VP|VS|VT|VM|VE|VR|VG|V|COL|CT|C|ZC|PE|PL)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
            _normalize_search_token(str(observation.get("elemento") or "")),
        )
        if token
    ]

    candidate_pages: list[tuple[int, int]] = []
    seen_pages = set()

    def consider_line(raw_line: str) -> None:
        line = " ".join(repair_text(raw_line or "").split()).strip()
        if not line:
            return
        normalized = _normalize_search_token(line)
        if not normalized:
            return

        direct_pages = _extract_page_numbers(line)
        trailing_page = _extract_trailing_index_page(line)
        pages = direct_pages[:] if direct_pages else []
        if trailing_page and trailing_page not in pages:
            pages.append(trailing_page)
        if not pages:
            return

        score = 0
        score += sum(20 for token in reference_tokens if token and token in normalized)
        score += sum(12 for token in exact_element_markers if token and token in normalized)
        score += sum(5 for token in markers if token and token in normalized)
        score += sum(4 for token in section_markers if token and token in normalized)
        if trailing_page:
            score += 6
        if score <= 0:
            return

        for page in pages:
            if page in seen_pages:
                continue
            seen_pages.add(page)
            candidate_pages.append((score, page))

    for raw_line in (source_text or "").splitlines():
        consider_line(raw_line)

    for clip in list((reading_evidence or {}).get("snippets") or []):
        consider_line(str(clip.get("source") or ""))
        for fragment in str(clip.get("text") or "").split("|"):
            consider_line(fragment)

    if not candidate_pages:
        return ""

    candidate_pages.sort(key=lambda item: (-item[0], item[1]))
    top_score = candidate_pages[0][0]
    selected_pages = sorted({page for score, page in candidate_pages if score >= max(8, top_score - 4)})
    return _page_reference_text(selected_pages[:2])


def _clean_observation_location_text(
    value: str,
    *,
    page_reference: str = "",
    section_reference: str = "",
) -> str:
    raw = repair_text(value or "").replace("\r", "\n").strip()
    page_numbers = _extract_page_numbers("\n".join([raw, page_reference, section_reference]))
    page_text = _page_reference_text(page_numbers) or page_reference.strip()

    generic_tokens = {
        "MEMORIA",
        "PLANO",
        "DOCUMENTOS ANALIZADOS",
        "SECCION DE MEMORIA",
        "SECCION DE PLANO",
        "SECCION DE DOCUMENTO",
        "UBICACION NO PRECISADA",
        "SIN UBICACION",
    }
    noisy_tokens = {
        "FUENTE",
        "LIBRO DE DISENO OTAZZI",
        "LIBRO DE DISEÑO OTAZZI",
        "OTAZZI",
    }

    parts: list[str] = []
    seen = set()
    for fragment in re.split(r"(?:\n+|\s*/\s*|\s+\|\s+|\s*;\s*)", raw):
        cleaned = " ".join(fragment.split()).strip(" -.,;:/|")
        if not cleaned:
            continue
        if not re.search(r"[A-Za-z0-9]", cleaned):
            continue
        normalized = _normalize_search_token(cleaned)
        if not normalized or normalized in seen:
            continue
        if normalized in generic_tokens and page_text:
            continue
        if any(token in normalized for token in noisy_tokens):
            continue
        if normalized == _normalize_search_token(page_text):
            continue
        seen.add(normalized)
        parts.append(cleaned)

    section_clean = " ".join(repair_text(section_reference or "").split()).strip(" -.,;:/")
    section_normalized = _normalize_search_token(section_clean)
    if (
        section_clean
        and section_normalized
        and section_normalized not in seen
        and section_normalized not in generic_tokens
        and section_normalized != _normalize_search_token(page_text)
    ):
        parts.append(section_clean)

    if page_text:
        if parts:
            return f"{page_text} / {' / '.join(parts[:2])}"
        return page_text
    if parts:
        return " / ".join(parts[:3])
    if section_clean:
        return section_clean
    return "Ubicacion por verificar"


def _section_match_score(section: dict[str, Any], observation: dict[str, Any]) -> int:
    title = str(section.get("title") or "")
    content = str(section.get("content") or "")
    normalized_title = _normalize_search_token(title)
    normalized_content = _normalize_search_token(content)
    combined = f"{normalized_title}\n{normalized_content}"
    markers = _build_review_markers(observation)
    section_markers = _build_review_section_markers(observation)
    if not markers and not section_markers:
        return 0

    exact_element_markers = [
        token
        for token in re.findall(
            r"\b(?:VP|VS|VT|VM|VE|VR|VG|V|COL|CT|C|ZC|PE|PL)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
            _normalize_search_token(str(observation.get("elemento") or "")),
        )
        if token
    ]
    score = 0
    score += sum(20 for marker in exact_element_markers if marker in combined)
    score += sum(8 for marker in section_markers if marker and marker in normalized_title)
    score += sum(5 for marker in section_markers if marker and marker in combined)
    score += sum(6 for marker in markers if marker and marker in combined)
    if _extract_page_numbers(f"{title}\n{content}"):
        score += 3
    return score


def _match_observation_to_section(observation: dict[str, Any], sections: list[dict[str, Any]]) -> dict[str, Any] | None:
    best_section = None
    best_score = 0
    for section in sections:
        score = _section_match_score(section, observation)
        if score > best_score:
            best_score = score
            best_section = section
    return best_section if best_score >= 12 else None


def _build_evidence_lines_from_section(
    observation: dict[str, Any],
    section: dict[str, Any],
    source_label: str,
    *,
    max_lines: int = 3,
) -> list[str]:
    markers = _build_review_markers(observation)
    if not markers:
        return []

    exact_element_markers = [
        token
        for token in re.findall(
            r"\b(?:VP|VS|VT|VM|VE|VR|VG|V|COL|CT|C|ZC|PE|PL)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
            _normalize_search_token(str(observation.get("elemento") or "")),
        )
        if token
    ]
    lines = [line.strip() for line in str(section.get("content") or "").splitlines() if line.strip()]
    page_hint = _build_section_reference_hint(section, source_label)
    scored_lines: list[tuple[int, str]] = []
    for line in lines:
        if _paragraph_looks_like_index_entry(line):
            continue
        normalized = _normalize_search_token(line)
        if not normalized:
            continue
        score = sum(12 for marker in exact_element_markers if marker in normalized)
        score += sum(5 for marker in markers if marker and marker in normalized)
        if score <= 0:
            continue
        scored_lines.append((score, line))

    scored_lines.sort(key=lambda item: item[0], reverse=True)
    evidence_lines: list[str] = []
    seen = set()
    for _, line in scored_lines:
        compact = " ".join(repair_text(line).split()).strip()
        if not compact:
            continue
        normalized = _normalize_search_token(compact)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        if page_hint:
            evidence_lines.append(f"{page_hint}: {compact[:180]}")
        else:
            evidence_lines.append(compact[:180])
        if len(evidence_lines) >= max_lines:
            break
    return evidence_lines


def _merge_evidence_lines(*groups: list[str], limit: int = 6) -> list[str]:
    merged: list[str] = []
    seen = set()
    for group in groups:
        for item in group or []:
            cleaned = " ".join(repair_text(str(item or "")).split()).strip()
            if not cleaned:
                continue
            normalized = _normalize_search_token(cleaned)
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            merged.append(cleaned)
            if len(merged) >= limit:
                return merged
    return merged


def _enrich_single_document_observations(
    observations: list[dict[str, Any]],
    sections: list[dict[str, Any]],
    source_label: str,
    source_text: str = "",
    reading_evidence: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    enriched: list[dict[str, Any]] = []
    for observation in observations:
        item = dict(observation)
        matched_section = _match_observation_to_section(item, sections)
        section_hint = _build_section_reference_hint(matched_section, source_label) if matched_section else ""
        page_reference = _page_reference_text(
            _extract_page_numbers(
                "\n".join(
                    [
                        str(item.get("ubicacion") or ""),
                        str(item.get("memoria_calculo") or ""),
                        str(item.get("plano_cad") or ""),
                        "\n".join(str(value) for value in (item.get("_comment_evidence_lines") or [])),
                        section_hint,
                    ]
                )
            )
        )
        if not page_reference:
            page_reference = _infer_page_reference_from_text(item, source_text, reading_evidence)
        item["pagina_referencia"] = page_reference
        item["ubicacion"] = _clean_observation_location_text(
            str(item.get("ubicacion") or ""),
            page_reference=page_reference,
            section_reference=section_hint,
        )
        item["memoria_calculo"] = _clean_observation_value_text(str(item.get("memoria_calculo") or ""))
        item["plano_cad"] = _clean_observation_value_text(str(item.get("plano_cad") or ""))
        item["resumen_ia"] = _dedupe_prose_sentences(str(item.get("resumen_ia") or ""))
        item["recomendacion_ia"] = _dedupe_prose_sentences(str(item.get("recomendacion_ia") or ""))

        section_evidence = (
            _build_evidence_lines_from_section(item, matched_section, source_label)
            if matched_section is not None
            else []
        )
        item["_comment_evidence_lines"] = _merge_evidence_lines(
            list(item.get("_comment_evidence_lines") or []),
            section_evidence,
        )
        enriched.append(item)
    return enriched


def _load_reference_font(size: int, *, bold: bool = False):
    try:
        from PIL import ImageFont  # type: ignore[import-untyped]
    except Exception:
        return None

    candidates = [
        "arialbd.ttf" if bold else "arial.ttf",
        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
    ]
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size=size)
        except Exception:
            continue
    return ImageFont.load_default()


def _render_observation_reference_card(
    observation: dict[str, Any],
    output_path: Path,
    source_label: str,
) -> bool:
    try:
        from PIL import Image, ImageDraw  # type: ignore[import-untyped]
    except Exception:
        return False

    title_font = _load_reference_font(28, bold=True)
    body_font = _load_reference_font(20, bold=False)
    small_font = _load_reference_font(18, bold=False)
    if title_font is None or body_font is None or small_font is None:
        return False

    title = repair_text(observation.get("titulo_ia") or observation.get("titulo") or "Observacion tecnica").strip()
    element = repair_text(observation.get("elemento") or "Elemento no identificado").strip()
    location = repair_text(observation.get("ubicacion") or observation.get("pagina_referencia") or "Ubicacion por verificar").strip()
    evidence_lines = [repair_text(str(item)).strip() for item in list(observation.get("_comment_evidence_lines") or []) if str(item).strip()]
    if not evidence_lines:
        fallback_value = repair_text(observation.get("memoria_calculo") or observation.get("plano_cad") or "").strip()
        if fallback_value:
            evidence_lines = [fallback_value]

    card_lines = [
        f"Documento: {source_label}",
        f"Elemento: {element or 'No identificado'}",
        f"Referencia: {location or 'Ubicacion por verificar'}",
    ]
    if evidence_lines:
        card_lines.append("Sustento identificado:")
        card_lines.extend(f"- {line}" for line in evidence_lines[:3])

    wrap_width = 88
    wrapped_lines: list[tuple[str, Any]] = []
    for line in card_lines:
        font = body_font if not line.startswith("- ") else small_font
        wrapped = textwrap.wrap(line, width=wrap_width) or [line]
        for chunk in wrapped:
            wrapped_lines.append((chunk, font))

    width = 1480
    margin = 52
    line_height = 32
    height = max(420, 170 + (len(wrapped_lines) * line_height))

    image = Image.new("RGB", (width, height), color=(248, 250, 252))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((20, 20, width - 20, height - 20), radius=18, outline=(203, 213, 225), width=2, fill=(255, 255, 255))
    draw.rectangle((20, 20, width - 20, 92), fill=(31, 57, 100))
    draw.text((margin, 38), title[:92], fill=(255, 255, 255), font=title_font)

    y = 118
    for text_line, font in wrapped_lines:
        draw.text((margin, y), text_line, fill=(15, 23, 42), font=font)
        y += line_height

    output_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(output_path)
    return True


def _render_observation_page_reference(
    source_path: Path | None,
    page_number: int,
    output_path: Path,
) -> bool:
    if source_path is None or page_number <= 0 or not source_path.exists():
        return False

    suffix = source_path.suffix.lower()
    if suffix == ".pdf":
        return _render_pdf_page_to_image(source_path, output_path, page_number=page_number - 1)
    if suffix in {".doc", ".docx"}:
        pdf_path = _export_word_to_format_via_office(source_path, 17, f"{source_path.stem}_page_{page_number}.pdf")
        if pdf_path:
            return _render_pdf_page_to_image(pdf_path, output_path, page_number=page_number - 1)
    return False


def generate_observation_visual_evidences(
    source_path: Path | None,
    observations: list[dict[str, Any]],
    output_dir: Path,
    source_label: str,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    enriched: list[dict[str, Any]] = []
    evidences: list[dict[str, str]] = []

    for index, observation in enumerate(observations, start=1):
        item = dict(observation)
        page_numbers = _extract_page_numbers(
            "\n".join(
                [
                    str(item.get("pagina_referencia") or ""),
                    str(item.get("ubicacion") or ""),
                    "\n".join(str(value) for value in (item.get("_comment_evidence_lines") or [])),
                ]
            )
        )
        page_number = page_numbers[0] if page_numbers else 0
        file_name = f"obs_{index:02d}_pagina_{page_number or 'ref'}.png"
        output_path = output_dir / file_name
        rendered = _render_observation_page_reference(source_path, page_number, output_path)
        evidence_kind = "page_capture" if rendered else ""
        if not rendered:
            rendered = _render_observation_reference_card(item, output_path, source_label)
            if rendered:
                evidence_kind = "reference_card"
        if rendered and output_path.exists():
            label_page = f"Pagina {page_number}" if page_number > 0 else "Referencia visual"
            label = f"Observacion {index:02d} - {label_page}"
            item["_visual_evidence_path"] = str(output_path)
            item["_visual_evidence_label"] = label
            item["_visual_evidence_kind"] = evidence_kind or "reference_card"
            evidences.append(
                {
                    "label": label,
                    "path": str(output_path),
                    "evidence_kind": item["_visual_evidence_kind"],
                    "kind": "review_observation",
                    "source": source_path.name if source_path is not None else source_label,
                }
            )
        enriched.append(item)

    return enriched, evidences


def _build_single_document_review_prompt(nombre: str, source_label: str, section: dict[str, str]) -> str:
    source_kind = "memoria" if source_label.upper().startswith("MEMORIA") else "plano"
    source_title = section.get("title", source_label)
    source_content = (section.get("content") or "")[:2600]
    inventory_summary = section.get("inventory_summary") or "sin inventario tecnico claro"
    clues = _summarize_section_clues(section) or "sin pistas tecnicas claras"

    return (
        "Eres un ingeniero civil estructural senior, especialista en estructuras, revisando un solo documento. No debes compararlo contra otro archivo.\n\n"
        f"PROYECTO: {nombre}\n"
        f"TIPO DE DOCUMENTO: {source_kind}\n"
        f"SECCION: {source_title}\n"
        f"INVENTARIO TECNICO: {inventory_summary}\n"
        f"PISTAS RELEVANTES: {clues}\n\n"
        f"TEXTO DEL DOCUMENTO:\n{source_content}\n\n"
        "OBJETIVO:\n"
        "1. Detecta contradicciones internas del mismo documento.\n"
        "2. Prioriza solo compatibilizacion tecnica de elementos estructurales: nomenclatura, dimension, seccion, nivel, eje, carga, unidad, acero, detalle y trazabilidad de vigas, columnas, placas, muros, zapatas y losas.\n"
        "3. Usa como criterio tecnico el RNE/NTE aplicable al expediente peruano: A.040 si corresponde a edificacion educativa; E.020 cargas; E.030 diseño sismorresistente; E.050 suelos y cimentaciones; E.060 concreto armado; E.070 albañileria.\n"
        "4. Si falta informacion importante, repórtala como omision o revision.\n"
        "5. Usa solo evidencia textual presente arriba.\n"
        "6. Si la seccion contiene varios elementos estructurales, devuelve entre 3 y 6 hallazgos tecnicos no repetitivos, siempre que tengan sustento textual.\n"
        "7. No repitas la misma incompatibilidad con distinto titulo. Cada observacion debe atacar un problema tecnico distinto.\n"
        "8. No reportes ortografia, estilo, portada, cabeceras, numeracion de figuras, titulos, presentacion ni comentarios editoriales.\n"
        "9. El titulo debe ser especifico y tecnico; evita frases vagas como 'Falta de claridad' o 'Falta de verificacion'.\n"
        "10. La descripcion debe sonar como reporte tecnico profesional: evidencia puntual, impacto tecnico y conclusion verificable.\n"
        "11. La recomendacion debe indicar una correccion requerida o una verificacion puntual con lenguaje de informe de ingenieria.\n\n"
        "12. En 'ubicacion' debes citar la referencia mas clara posible: pagina, seccion, encabezado o fuente interna del mismo documento.\n"
        "13. En 'memoria_calculo' cita el valor o texto exacto relevante del documento.\n"
        "14. Si estas revisando MEMORIA, deja 'plano_cad' vacio.\n"
        "15. No atribuyas dimensiones, secciones, aceros o valores de un elemento a otro solo por estar en la misma pagina, seccion o tabla.\n"
        "16. Si una dimension pertenece a VC/VP/VS/VB u otro elemento vecino, no la uses para ZC, zapatas, placas o elementos distintos.\n"
        "17. Si no hay evidencia textual directa del mismo elemento con ese valor, no declares incompatibilidad; marca revision o no reportes el hallazgo.\n\n"
        "RESPUESTA SOLO EN JSON:\n"
        '{"observaciones":[{"elemento":"","titulo":"","tipo":"error|omision|advertencia|revision","severidad":"alta|media|baja","ubicacion":"","memoria_calculo":"","plano_cad":"","estado":"NO CONFORME|OBSERVACION","descripcion":"","recomendacion":""}]}'
    )


def _build_single_document_second_pass_prompt(
    nombre: str,
    source_label: str,
    sections: list[dict[str, str]],
    draft_observations: list[dict[str, Any]],
) -> str:
    source_kind = "memoria" if source_label.upper().startswith("MEMORIA") else "plano"
    section_blocks = []
    for section in sections[:5]:
        section_blocks.append(
            f"=== {section.get('title', source_label)} ===\n"
            f"INVENTARIO: {section.get('inventory_summary') or 'sin inventario tecnico claro'}\n"
            f"PISTAS: {_summarize_section_clues(section) or 'sin pistas claras'}\n"
            f"{(section.get('content') or '')[:1800]}"
        )
    draft_text = json.dumps({"observaciones": draft_observations}, ensure_ascii=False, indent=2)

    return (
        "Eres un auditor tecnico estricto, ingeniero civil estructural de alto nivel, revisando un solo documento. No compares contra otro archivo.\n\n"
        f"PROYECTO: {nombre}\n"
        f"TIPO DE DOCUMENTO: {source_kind}\n\n"
        "SECCIONES RELEVANTES DEL MISMO DOCUMENTO:\n"
        + "\n\n".join(section_blocks)
        + "\n\nBORRADOR ACTUAL DE HALLAZGOS:\n"
        + draft_text
        + "\n\nINSTRUCCIONES:\n"
        "1. Revisa consistencia interna del mismo documento.\n"
        "2. Prioriza hallazgos de compatibilizacion tecnica entre elementos estructurales: nomenclatura, dimension, seccion, eje, nivel, unidad, carga, acero, detalle y trazabilidad del mismo elemento en distintas partes de la memoria.\n"
        "3. Usa como checklist normativo el RNE/NTE aplicable al expediente peruano: A.040 si corresponde a edificacion educativa; E.020 cargas; E.030 diseño sismorresistente; E.050 suelos y cimentaciones; E.060 concreto armado; E.070 albañileria.\n"
        "4. Si el documento tiene varios elementos estructurales y el borrador es pobre, agrega hallazgos concretos solo si tienen sustento textual claro.\n"
        "5. No inventes valores ausentes.\n"
        "6. Si existe inventario tecnico suficiente, devuelve entre 6 y 12 hallazgos utiles y no repetitivos.\n"
        "7. No repitas la misma incompatibilidad con distinto titulo ni cambies solo la redaccion.\n"
        "8. No reportes ortografia, estilo, numeracion de figuras, cabeceras, portadas ni problemas editoriales.\n"
        "9. El titulo de cada hallazgo debe nombrar el problema tecnico real, no usar frases vacias.\n"
        "10. La descripcion debe parecer un reporte tecnico profesional: evidencia, impacto tecnico y conclusion verificable.\n"
        "11. La recomendacion debe indicar la accion concreta a ejecutar con lenguaje de informe de ingenieria.\n\n"
        "12. En 'ubicacion' debes citar pagina, seccion o encabezado concreto del mismo documento.\n"
        "13. En 'memoria_calculo' cita valores o frases exactas que sustenten la observacion.\n"
        "14. Si el documento revisado es MEMORIA, deja 'plano_cad' vacio.\n"
        "15. No mezcles elementos vecinos dentro de una misma tabla o figura: un valor de VC/VP/VS/VB no pertenece automaticamente a ZC ni a otro elemento distinto.\n"
        "16. Conserva solo incompatibilidades donde el mismo elemento este ligado directamente al valor observado dentro del texto fuente.\n\n"
        "RESPUESTA SOLO EN JSON:\n"
        '{"observaciones":[{"elemento":"","titulo":"","tipo":"error|omision|advertencia|revision","severidad":"alta|media|baja","ubicacion":"","memoria_calculo":"","plano_cad":"","estado":"NO CONFORME|OBSERVACION","descripcion":"","recomendacion":""}]}'
    )


def _build_single_document_fallback_observations(
    sections: list[dict[str, str]],
    source_label: str,
) -> list[dict[str, Any]]:
    observations: list[dict[str, Any]] = []
    seen = set()
    source_kind = "memoria" if source_label.upper().startswith("MEMORIA") else "plano"

    for section in sections:
        title = _build_section_reference_hint(section, source_label)
        values = _get_element_value_tokens(section, limit=3)
        for element in _get_section_elements(section, limit=4):
            normalized = _normalize_search_token(element)
            if normalized in seen:
                continue
            seen.add(normalized)
            dimension_hint = values[0] if values else "sin dimension claramente asociada"
            observations.append(
                {
                    "titulo_ia": f"Trazabilidad incompleta del elemento {element}",
                    "tipo": "revision",
                    "severidad": "media",
                    "ubicacion": title,
                    "elemento": element,
                    "memoria_calculo": dimension_hint,
                    "plano_cad": "",
                    "estado": "OBSERVACION",
                    "resumen_ia": (
                        f"En el mismo {source_kind} aparece {element} dentro de {title}, pero su desarrollo tecnico no queda completamente trazable "
                        f"en nomenclatura, dimension o detalle asociado a lo largo del documento."
                    ),
                    "recomendacion_ia": (
                        f"Unificar la definicion tecnica de {element} en {title} y verificar que mantenga la misma nomenclatura, dimension y detalle "
                        f"en todas las paginas pertinentes del documento."
                    ),
                    "_has_exact_plan_match": True,
                }
            )
            if len(observations) >= 4:
                return observations
    return observations


def _unique_preserving_order(items: list[str]) -> list[str]:
    result: list[str] = []
    seen = set()
    for item in items:
        normalized = _normalize_search_token(item)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(item)
    return result


def _build_memory_internal_consistency_observations(
    sections: list[dict[str, str]],
) -> list[dict[str, Any]]:
    observations: list[dict[str, Any]] = []
    seen_keys = set()
    element_records: dict[str, dict[str, Any]] = {}

    for section in sections:
        section_title = _build_section_reference_hint(section, "MEMORIA")
        elements = _get_section_elements(section, limit=8)

        for element in elements:
            normalized_element = _normalize_search_token(element)
            if not normalized_element:
                continue

            precise_mentions = _extract_precise_element_mentions(section, element, max_mentions=4)
            record = element_records.setdefault(
                normalized_element,
                {
                    "element": element,
                    "occurrences": [],
                },
            )
            if not precise_mentions:
                continue

            precise_dimensions = _unique_preserving_order(
                [dim for item in precise_mentions for dim in item.get("dimensions", []) if dim]
            )
            if not precise_dimensions:
                continue

            occurrence = {
                "section": section_title,
                "excerpt": " | ".join(item.get("line", "") for item in precise_mentions[:2]),
                "dimensions": precise_dimensions,
            }
            if occurrence["dimensions"] and not any(
                item["section"] == occurrence["section"] and item["excerpt"] == occurrence["excerpt"]
                for item in record["occurrences"]
            ):
                record["occurrences"].append(occurrence)

    for record in element_records.values():
        occurrences = record["occurrences"]
        if len(occurrences) < 2:
            continue
        dimensions = _unique_preserving_order(
            [item for occ in occurrences for item in occ.get("dimensions", [])]
        )

        if len(dimensions) > 1:
            evidence_lines: list[str] = []
            seen_evidence = set()
            for occ in occurrences:
                section_label = (occ.get("section") or "MEMORIA").strip()
                section_dims = _unique_preserving_order(occ.get("dimensions", []))
                if not section_dims:
                    continue
                evidence_line = f"En {section_label}: {record['element']} ({', '.join(section_dims[:3])})"
                normalized_line = _normalize_search_token(evidence_line)
                if normalized_line in seen_evidence:
                    continue
                seen_evidence.add(normalized_line)
                evidence_lines.append(evidence_line)

            if len(evidence_lines) < 2:
                continue

            dimensions_text = " y ".join(dimensions[:2]) if len(dimensions) == 2 else ", ".join(dimensions[:4])
            obs = {
                "titulo_ia": f"Incompatibilidad del elemento {record['element']}",
                "tipo": "error",
                "severidad": "alta",
                "ubicacion": " / ".join(occ["section"] for occ in occurrences[:3]),
                "elemento": record["element"],
                "memoria_calculo": " | ".join(dimensions[:4]),
                "plano_cad": "",
                "estado": "NO CONFORME",
                "resumen_ia": (
                    f"En la memoria estructural revisada, el elemento {record['element']} aparece con dimensiones distintas dentro del mismo documento ({dimensions_text}). "
                    "Esto evidencia una incompatibilidad interna de denominacion o seccion que debe resolverse antes de usar la memoria como sustento de diseno."
                ),
                "recomendacion_ia": (
                    f"Error de compatibilizacion interna. El elemento {record['element']} aparece definido con secciones diferentes dentro de la misma memoria ({dimensions_text}). "
                    "Se debe unificar la denominacion, seccion, nivel y detalle/plano de referencia del elemento en todo el documento."
                ),
                "_comment_evidence_lines": evidence_lines[:6],
                "_comment_closing_text": (
                    f"Luego, en el desarrollo del documento, {record['element']} debe mantener una sola seccion valida y trazable."
                ),
                "_has_exact_plan_match": True,
            }
            key = (obs["titulo_ia"].lower(), obs["ubicacion"].lower(), _normalize_search_token(obs["elemento"]))
            if key not in seen_keys:
                seen_keys.add(key)
                observations.append(obs)

    return observations[:8]


def _build_observation_report_sections(
    observation: dict[str, Any],
    source_label: str = "",
) -> dict[str, str]:
    title = repair_text(observation.get("titulo_ia") or observation.get("titulo") or "Observacion tecnica").strip()
    element = repair_text(observation.get("elemento") or observation.get("tipo") or "Elemento no identificado").strip()
    location = repair_text(observation.get("ubicacion") or "Ubicacion no precisada").strip()
    page_reference = repair_text(observation.get("pagina_referencia") or "").strip()
    if not page_reference:
        page_reference = _page_reference_text(_extract_page_numbers(location))
    if page_reference:
        location = re.sub(
            r"^\s*PAGINAS?\s+\d+(?:\s*-\s*\d+)?\s*(?:/\s*)?",
            "",
            location,
            flags=re.IGNORECASE,
        ).strip()
        location = repair_text(location).strip(" -:/") or "Ubicacion no precisada"
    status = repair_text(observation.get("estado") or observation.get("estado_obs") or "OBSERVACION").strip().upper()
    memory_text = repair_text(observation.get("memoria_calculo") or "").strip()
    plan_text = repair_text(observation.get("plano_cad") or "").strip()
    analysis = repair_text(
        observation.get("resumen_ia")
        or observation.get("detalle")
        or observation.get("descripcion")
        or ""
    ).strip()
    recommendation = repair_text(observation.get("recomendacion_ia") or observation.get("recomendacion") or "").strip()

    source_kind = (source_label or "").upper().strip()
    if source_kind.startswith("MEMORIA") and not memory_text:
        memory_text = "Evidencia detectada dentro de la memoria revisada."
    if source_kind.startswith("MEMORIA"):
        plan_text = ""
    elif source_kind.startswith("PLANO") and not plan_text:
        plan_text = "Evidencia detectada dentro del plano revisado."

    if not analysis:
        analysis = "No se pudo consolidar un analisis tecnico suficiente para este hallazgo."
    if not recommendation:
        recommendation = "Verificar el sustento tecnico y corregir el documento antes de emitir la version final."

    return {
        "title": title,
        "element": element,
        "location": location,
        "page_reference": page_reference,
        "status": status or "OBSERVACION",
        "memory": memory_text or "Sin dato explicito en memoria.",
        "plan": plan_text or "Sin dato explicito en plano o fuente complementaria.",
        "analysis": analysis,
        "recommendation": recommendation,
    }


def _observation_comment_score(observation: dict[str, Any]) -> int:
    severity_score = {"critico": 40, "alta": 30, "media": 20, "baja": 10}.get(
        str(observation.get("severidad") or "").lower(),
        0,
    )
    type_score = {"error": 20, "incompatibilidad": 18, "omision": 14, "advertencia": 8, "revision": 4}.get(
        str(observation.get("tipo") or "").lower(),
        0,
    )
    evidence_score = 0
    if "|" in str(observation.get("memoria_calculo") or ""):
        evidence_score += 8
    if re.search(r"\b\d{1,3}\s?X\s?\d{1,3}\b", _normalize_search_token(str(observation.get("memoria_calculo") or ""))):
        evidence_score += 6
    if re.search(r"\b(?:VP|VS|VT|VM|VE|VR|VG|V|COL|CT|C|ZC|PE)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b", _normalize_search_token(str(observation.get("elemento") or ""))):
        evidence_score += 10
    return severity_score + type_score + evidence_score


def _observation_has_strong_support(observation: dict[str, Any]) -> bool:
    element = _normalize_search_token(str(observation.get("elemento") or ""))
    summary = _normalize_search_token(str(observation.get("resumen_ia") or ""))
    location = _normalize_search_token(str(observation.get("ubicacion") or ""))
    if not element or _is_generic_primary_element(str(observation.get("elemento") or "")):
        return False
    if not re.search(r"\b(?:VP|VS|VT|VM|VE|VR|VG|V|COL|CT|C|ZC|PE)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b", element):
        return False
    if any(token in location for token in ["PORTADA", "UNIDAD EJECUTORA", "PROYECTO DE INVERSION", "RESUMEN DE CARGAS"]):
        return False
    if "DATOS NO COMPATIBLES" in summary or "ARMADO INCONSISTENTE" in summary:
        return True
    return _observation_comment_score(observation) >= 55


def _build_review_markers(observation: dict[str, Any]) -> list[str]:
    candidates = [
        observation.get("elemento") or "",
        observation.get("ubicacion") or "",
        observation.get("memoria_calculo") or "",
        observation.get("plano_cad") or "",
    ]
    markers: list[str] = []
    seen = set()

    for candidate in candidates:
        normalized = _normalize_search_token(str(candidate))
        if not normalized:
            continue
        for token in re.findall(
            r"\b(?:VP|VS|VT|VM|VE|VR|VG|V|COL|CT|C|ZC|PE)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b|\b\d{1,3}\s?X\s?\d{1,3}\b(?:\s?(?:CM|MM|M))?\b|\bEJE\s+[A-Z0-9\-]+\b|\bCORTE\s+[A-Z0-9\-]+\b",
            normalized,
        ):
            if token in {"VIGA", "CORTE"}:
                continue
            token = re.sub(r"\s?(CM|MM|M)$", "", token).strip()
            if token not in seen:
                seen.add(token)
                markers.append(token)

    return markers[:8]


def _build_review_section_markers(observation: dict[str, Any]) -> list[str]:
    raw_location = str(observation.get("ubicacion") or "").strip()
    if not raw_location:
        return []

    candidates = re.split(r"[|/,]+", raw_location)
    markers: list[str] = []
    seen = set()
    for candidate in candidates:
        normalized = _normalize_search_token(candidate)
        normalized = re.sub(r"^SECCI[ÓO]N[:\s-]*", "", normalized).strip()
        if not normalized or len(normalized) < 4:
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        markers.append(normalized)
    return markers[:4]


def _paragraph_is_heading_like(paragraph_text: str) -> bool:
    normalized = _normalize_search_token(paragraph_text)
    if not normalized:
        return False
    if len(normalized) > 80:
        return False
    if re.search(r"\b(VIGAS|COLUMNAS|LOSAS|ZAPATAS|PLACAS|MUROS|CIMENTACION|METRADO|DESCRIPCION)\b", normalized):
        return True
    words = normalized.split()
    return len(words) <= 10 and sum(ch.isalpha() for ch in normalized) >= 6


def _paragraph_has_supporting_evidence(paragraph_text: str, markers: list[str]) -> bool:
    normalized = _normalize_search_token(paragraph_text)
    if not normalized:
        return False
    strong_hits = 0
    for marker in markers:
        if marker and marker in normalized:
            strong_hits += 1
    return strong_hits >= 1


def _paragraph_looks_like_index_entry(paragraph_text: str) -> bool:
    raw = str(paragraph_text or "")
    normalized = _normalize_search_token(raw)
    if not normalized:
        return False
    if re.match(r"^(FIGURA|TABLA)\s+N", normalized):
        return True
    if "\t" in raw and re.search(r"\t\s*\d+\s*$", raw):
        return True
    if "INDICE" in normalized or "CONTENIDO" in normalized:
        return True
    return False


def _locate_comment_anchor(paragraphs: list[Any], observation: dict[str, Any]) -> int | None:
    markers = _build_review_markers(observation)
    section_markers = _build_review_section_markers(observation)
    if not markers:
        return None

    normalized_paragraphs = [_normalize_search_token(paragraph.text) for paragraph in paragraphs]
    exact_element_markers = [
        token
        for token in re.findall(
            r"\b(?:VP|VS|VT|VM|VE|VR|VG|V|COL|CT|C|ZC|PE)-?[A-Z0-9]{1,4}(?:-[A-Z0-9]{1,4})?\b",
            _normalize_search_token(str(observation.get("elemento") or "")),
        )
        if token
    ]
    dimension_markers = [
        token
        for token in markers
        if re.search(r"\b\d{1,3}\s?X\s?\d{1,3}\b", token)
    ]

    best_exact_idx = None
    best_exact_score = -1
    for idx, normalized in enumerate(normalized_paragraphs):
        if not normalized:
            continue
        if exact_element_markers and not any(marker in normalized for marker in exact_element_markers):
            continue
        nearby_start = max(0, idx - 2)
        nearby_end = min(len(paragraphs), idx + 3)
        nearby_text = " ".join(normalized_paragraphs[nearby_start:nearby_end])
        score = 40
        score += sum(12 for marker in exact_element_markers if marker and marker in normalized)
        score += sum(8 for marker in dimension_markers if marker and marker in normalized)
        score += sum(4 for marker in section_markers if marker and marker in normalized)
        score += sum(5 for marker in section_markers if marker and marker in nearby_text)
        if _paragraph_is_heading_like(paragraphs[idx].text):
            score -= 10
        if _paragraph_looks_like_index_entry(paragraphs[idx].text):
            score -= 25
        if len(normalized) > 220 and sum(ch.isdigit() for ch in normalized) > sum(ch.isalpha() for ch in normalized):
            score -= 8
        if score > best_exact_score:
            best_exact_score = score
            best_exact_idx = idx

    if best_exact_idx is not None:
        return best_exact_idx

    best_heading_idx = None
    best_heading_score = -1
    for idx, normalized in enumerate(normalized_paragraphs):
        if not normalized:
            continue
        section_score = sum(1 for marker in section_markers if marker and marker in normalized)
        if section_score <= 0:
            continue
        if not _paragraph_is_heading_like(paragraphs[idx].text):
            continue
        nearby_start = max(0, idx)
        nearby_end = min(len(paragraphs), idx + 12)
        nearby_text = " ".join(normalized_paragraphs[nearby_start:nearby_end])
        evidence_score = sum(1 for marker in markers if marker and marker in nearby_text)
        if evidence_score <= 0:
            continue
        score = (section_score * 10) + evidence_score
        if score > best_heading_score:
            best_heading_score = score
            best_heading_idx = idx

    if best_heading_idx is not None:
        return best_heading_idx

    best_idx = None
    best_score = -1
    for idx, normalized in enumerate(normalized_paragraphs):
        if not normalized:
            continue
        element_score = sum(1 for marker in markers if marker and marker in normalized)
        if element_score <= 0:
            continue
        if len(normalized) > 220 and sum(ch.isdigit() for ch in normalized) > sum(ch.isalpha() for ch in normalized):
            continue
        score = element_score * 10
        if any(marker in normalized for marker in section_markers):
            score += 5
        if score > best_score:
            best_score = score
            best_idx = idx

    return best_idx if best_score >= 10 else None


def _iter_document_paragraphs(document: Any):
    for paragraph in document.paragraphs:
        yield paragraph
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    yield paragraph


def _insert_paragraph_after(paragraph: Any, text: str = ""):
    from docx.oxml import OxmlElement  # type: ignore[import-untyped]
    from docx.text.paragraph import Paragraph  # type: ignore[import-untyped]

    new_p = OxmlElement("w:p")
    paragraph._p.addnext(new_p)
    new_paragraph = Paragraph(new_p, paragraph._parent)
    if text:
        new_paragraph.add_run(text)
    return new_paragraph


def _set_paragraph_red_frame(paragraph: Any) -> None:
    try:
        from docx.oxml import OxmlElement  # type: ignore[import-untyped]
    except Exception:
        return

    def wqn(tag: str) -> str:
        return f"{{http://schemas.openxmlformats.org/wordprocessingml/2006/main}}{tag}"

    p_pr = paragraph._p.get_or_add_pPr()
    existing = p_pr.find(wqn("pBdr"))
    if existing is not None:
        p_pr.remove(existing)
    border = OxmlElement("w:pBdr")
    for side in ("top", "left", "bottom", "right"):
        edge = OxmlElement(f"w:{side}")
        edge.set(wqn("val"), "single")
        edge.set(wqn("sz"), "12")
        edge.set(wqn("space"), "2")
        edge.set(wqn("color"), "C00000")
        border.append(edge)
    p_pr.append(border)

    existing_shd = p_pr.find(wqn("shd"))
    if existing_shd is not None:
        p_pr.remove(existing_shd)
    shd = OxmlElement("w:shd")
    shd.set(wqn("val"), "clear")
    shd.set(wqn("color"), "auto")
    shd.set(wqn("fill"), "FFF1F1")
    p_pr.append(shd)


def _build_word_comment_text(observation: dict[str, Any], index: int) -> str:
    sections = _build_observation_report_sections(observation)
    evidence_lines = observation.get("_comment_evidence_lines") or []
    closing_text = observation.get("_comment_closing_text") or ""

    lines = [
        f"Comentario IA {index}: {sections['title']}",
        "",
        f"Elemento analizado: {sections['element']}",
        f"Ubicacion: {sections['location']}",
        "",
        "Memoria de Calculo:",
        sections["memory"],
    ]
    if sections["plan"]:
        lines.extend(["", "Plano CAD / evidencia:", sections["plan"]])
    lines.extend(["", f"Estado: {sections['status']}.", "", "Analisis tecnico:", sections["analysis"]])
    if evidence_lines:
        lines.append("")
        lines.append("Sustento identificado:")
        lines.extend(f"- {str(item).strip()}" for item in evidence_lines if str(item).strip())
    if str(closing_text).strip():
        lines.extend(["", str(closing_text).strip()])
    lines.extend(["", "Correccion requerida:", sections["recommendation"]])
    return "\n".join(line for line in lines if line is not None)


def _strip_existing_comments_from_docx_bytes(docx_bytes: bytes) -> bytes | None:
    ns = {
        "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
        "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
    }

    def qn(prefix: str, tag: str) -> str:
        return f"{{{ns[prefix]}}}{tag}"

    def remove_nodes(parent: ET.Element, tags: set[str]) -> None:
        for child in list(parent):
            if child.tag in tags:
                parent.remove(child)
                continue
            remove_nodes(child, tags)

    try:
        with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zin:
            files = {name: zin.read(name) for name in zin.namelist()}

        document_root = ET.fromstring(files["word/document.xml"])
        remove_nodes(
            document_root,
            {
                qn("w", "commentRangeStart"),
                qn("w", "commentRangeEnd"),
                qn("w", "commentReference"),
            },
        )
        files["word/document.xml"] = ET.tostring(document_root, encoding="utf-8", xml_declaration=True)

        for name in list(files.keys()):
            lower_name = name.lower()
            if lower_name in {
                "word/comments.xml",
                "word/commentsids.xml",
                "word/commentsextended.xml",
                "word/people.xml",
            }:
                del files[name]

        rels_path = "word/_rels/document.xml.rels"
        if rels_path in files:
            rels_root = ET.fromstring(files[rels_path])
            for rel in list(rels_root):
                rel_type = rel.attrib.get("Type", "").lower()
                target = rel.attrib.get("Target", "").lower()
                if "comments" in rel_type or "comments" in target or "people.xml" in target:
                    rels_root.remove(rel)
            files[rels_path] = ET.tostring(rels_root, encoding="utf-8", xml_declaration=True)

        content_types_path = "[Content_Types].xml"
        if content_types_path in files:
            content_types_root = ET.fromstring(files[content_types_path])
            for node in list(content_types_root):
                part_name = node.attrib.get("PartName", "").lower()
                if part_name in {
                    "/word/comments.xml",
                    "/word/commentsids.xml",
                    "/word/commentsextended.xml",
                    "/word/people.xml",
                }:
                    content_types_root.remove(node)
            files[content_types_path] = ET.tostring(content_types_root, encoding="utf-8", xml_declaration=True)

        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zout:
            for name, content in files.items():
                zout.writestr(name, content)
        return output.getvalue()
    except Exception:
        return None


def _append_detailed_observation_list_to_document(document: Any, observations: list[dict[str, Any]], *, title_text: str) -> None:
    from docx.shared import Pt, RGBColor  # type: ignore[import-untyped]

    document.add_page_break()
    heading = document.add_heading(title_text, level=1)
    if heading.runs:
        heading.runs[0].font.size = Pt(15)

    intro = document.add_paragraph()
    intro_run = intro.add_run(
        "A continuacion, el reporte tecnico detallado de las incompatibilidades detectadas en la revision del documento."
    )
    intro_run.font.size = Pt(10)

    if not observations:
        paragraph = document.add_paragraph()
        paragraph.add_run("No se detectaron observaciones tecnicas concretas en esta revision.").font.size = Pt(10)
        return

    for index, observation in enumerate(observations, start=1):
        sections = _build_observation_report_sections(observation)
        item_title = document.add_paragraph()
        run = item_title.add_run(f"{index}. {sections['title']}")
        run.bold = True
        run.font.size = Pt(11)
        run.font.color.rgb = RGBColor(120, 0, 0)

        element_paragraph = document.add_paragraph()
        element_paragraph.add_run(f"Elemento analizado: {sections['element']}").bold = True
        for run in element_paragraph.runs:
            run.font.size = Pt(9)

        memory_paragraph = document.add_paragraph()
        memory_paragraph.add_run("Memoria de Calculo: ").bold = True
        memory_paragraph.add_run(sections["memory"])
        for run in memory_paragraph.runs:
            run.font.size = Pt(9)

        if sections["plan"]:
            plan_paragraph = document.add_paragraph()
            plan_paragraph.add_run("Plano CAD / evidencia: ").bold = True
            plan_paragraph.add_run(sections["plan"])
            for run in plan_paragraph.runs:
                run.font.size = Pt(9)

        status_paragraph = document.add_paragraph()
        status_paragraph.add_run("Estado: ").bold = True
        status_paragraph.add_run(f"{sections['status']}.")
        for run in status_paragraph.runs:
            run.font.size = Pt(9)

        analysis_paragraph = document.add_paragraph()
        analysis_paragraph.add_run("Analisis tecnico: ").bold = True
        analysis_paragraph.add_run(sections["analysis"])
        for run in analysis_paragraph.runs:
            run.font.size = Pt(9)

        evidence_lines = observation.get("_comment_evidence_lines") or []
        if evidence_lines:
            evidence_title = document.add_paragraph()
            evidence_title.add_run("Sustento identificado:").bold = True
            for run in evidence_title.runs:
                run.font.size = Pt(9)
            for line in evidence_lines[:6]:
                bullet = document.add_paragraph(style=None)
                bullet.paragraph_format.left_indent = Pt(12)
                bullet.add_run(f"- {str(line).strip()}")
                for run in bullet.runs:
                    run.font.size = Pt(9)

        recommendation_paragraph = document.add_paragraph()
        recommendation_paragraph.add_run("Correccion requerida: ").bold = True
        recommendation_paragraph.add_run(sections["recommendation"])
        for run in recommendation_paragraph.runs:
            run.font.size = Pt(9)


def _apply_word_comments_ooxml(
    docx_bytes: bytes,
    paragraph_notes: dict[int, list[dict[str, Any]]],
) -> bytes | None:
    if not paragraph_notes:
        return docx_bytes

    ns = {
        "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
        "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    }
    for prefix, uri in ns.items():
        ET.register_namespace(prefix if prefix != "ct" else "", uri)

    def qn(prefix: str, tag: str) -> str:
        return f"{{{ns[prefix]}}}{tag}"

    try:
        input_buffer = io.BytesIO(docx_bytes)
        with zipfile.ZipFile(input_buffer, "r") as zin:
            files = {name: zin.read(name) for name in zin.namelist()}

        document_root = ET.fromstring(files["word/document.xml"])
        paragraphs = list(document_root.findall(".//w:p", {"w": ns["w"]}))
        if not paragraphs:
            return docx_bytes

        comments_path = "word/comments.xml"
        if comments_path in files:
            comments_root = ET.fromstring(files[comments_path])
        else:
            comments_root = ET.Element(qn("w", "comments"))

        existing_ids = []
        for comment in comments_root.findall(qn("w", "comment")):
            try:
                existing_ids.append(int(comment.attrib.get(qn("w", "id"), "0")))
            except ValueError:
                pass
        next_comment_id = (max(existing_ids) + 1) if existing_ids else 0

        for paragraph_index in sorted(paragraph_notes.keys()):
            if paragraph_index >= len(paragraphs):
                continue
            paragraph = paragraphs[paragraph_index]
            note_lines: list[str] = []
            for note in paragraph_notes[paragraph_index]:
                note_lines.extend(_build_word_comment_text(note, note["index"]).split("\n"))
            comment_id = str(next_comment_id)
            next_comment_id += 1

            comment = ET.SubElement(
                comments_root,
                qn("w", "comment"),
                {
                    qn("w", "id"): comment_id,
                    qn("w", "author"): "GERENCIA",
                    qn("w", "initials"): "IA",
                },
            )
            for line in note_lines:
                p = ET.SubElement(comment, qn("w", "p"))
                r = ET.SubElement(p, qn("w", "r"))
                t = ET.SubElement(r, qn("w", "t"))
                t.text = line

            first_run_idx = next((idx for idx, child in enumerate(list(paragraph)) if child.tag == qn("w", "r")), None)
            if first_run_idx is None:
                new_run = ET.Element(qn("w", "r"))
                t = ET.SubElement(new_run, qn("w", "t"))
                t.text = paragraph.text or " "
                paragraph.append(new_run)
                first_run_idx = 0

            paragraph.insert(first_run_idx, ET.Element(qn("w", "commentRangeStart"), {qn("w", "id"): comment_id}))
            paragraph.append(ET.Element(qn("w", "commentRangeEnd"), {qn("w", "id"): comment_id}))
            ref_run = ET.SubElement(paragraph, qn("w", "r"))
            rpr = ET.SubElement(ref_run, qn("w", "rPr"))
            ET.SubElement(rpr, qn("w", "rStyle"), {qn("w", "val"): "CommentReference"})
            ET.SubElement(ref_run, qn("w", "commentReference"), {qn("w", "id"): comment_id})

        files["word/document.xml"] = ET.tostring(document_root, encoding="utf-8", xml_declaration=True)
        files[comments_path] = ET.tostring(comments_root, encoding="utf-8", xml_declaration=True)

        rels_path = "word/_rels/document.xml.rels"
        rels_root = ET.fromstring(files[rels_path])
        comment_rel_type = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
        has_comments_rel = any(rel.attrib.get("Type") == comment_rel_type for rel in rels_root.findall(qn("rel", "Relationship")))
        if not has_comments_rel:
            existing_rel_ids = [rel.attrib.get("Id", "rId0") for rel in rels_root.findall(qn("rel", "Relationship"))]
            next_rel_num = 1
            while f"rId{next_rel_num}" in existing_rel_ids:
                next_rel_num += 1
            ET.SubElement(
                rels_root,
                qn("rel", "Relationship"),
                {
                    "Id": f"rId{next_rel_num}",
                    "Type": comment_rel_type,
                    "Target": "comments.xml",
                },
            )
            files[rels_path] = ET.tostring(rels_root, encoding="utf-8", xml_declaration=True)

        content_types_path = "[Content_Types].xml"
        content_types_root = ET.fromstring(files[content_types_path])
        comments_content_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"
        has_override = any(
            node.attrib.get("PartName") == "/word/comments.xml"
            for node in content_types_root.findall(qn("ct", "Override"))
        )
        if not has_override:
            ET.SubElement(
                content_types_root,
                qn("ct", "Override"),
                {
                    "PartName": "/word/comments.xml",
                    "ContentType": comments_content_type,
                },
            )
            files[content_types_path] = ET.tostring(content_types_root, encoding="utf-8", xml_declaration=True)

        output_buffer = io.BytesIO()
        with zipfile.ZipFile(output_buffer, "w", zipfile.ZIP_DEFLATED) as zout:
            for name, content in files.items():
                zout.writestr(name, content)
        return output_buffer.getvalue()
    except Exception:
        return None


def _apply_word_comments_to_docx_bytes(docx_bytes: bytes, observations: list[dict[str, Any]]) -> bytes | None:
    if platform.system() != "Windows" or not _find_winword_exe():
        return None

    try:
        import pythoncom  # type: ignore[import-untyped]
        import win32com.client  # type: ignore[import-untyped]
        from win32com.client import constants as wd_constants  # type: ignore[import-untyped]
    except Exception:
        return None

    with tempfile.TemporaryDirectory(prefix="luna_word_comments_") as tmp_dir:
        temp_path = Path(tmp_dir) / "review.docx"
        temp_path.write_bytes(docx_bytes)

        pythoncom.CoInitialize()
        word_app = None
        document = None
        try:
            word_app = win32com.client.DispatchEx("Word.Application")
            word_app.Visible = False
            document = word_app.Documents.Open(str(temp_path), False, False)

            for index, observation in enumerate(observations, start=1):
                markers = _build_review_markers(observation)
                if not markers:
                    continue
                comment_text = _build_word_comment_text(observation, index)
                comment_added = False
                for marker in markers:
                    search_range = document.Content
                    found = search_range.Find.Execute(
                        FindText=marker,
                        Forward=True,
                        MatchCase=False,
                        MatchWholeWord=False,
                        Wrap=wd_constants.wdFindStop,
                    )
                    if found:
                        document.Comments.Add(Range=search_range, Text=comment_text)
                        comment_added = True
                        break
                if not comment_added and document.Paragraphs.Count >= 1:
                    fallback_range = document.Paragraphs(1).Range
                    document.Comments.Add(Range=fallback_range, Text=comment_text)

            document.Save()
            output = temp_path.read_bytes()
            return output
        except Exception:
            return None
        finally:
            try:
                if document is not None:
                    document.Close(False)
            except Exception:
                pass
            try:
                if word_app is not None:
                    word_app.Quit()
            except Exception:
                pass
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


def generate_marked_review_docx_bytes(source_path: Path, observations: list[dict[str, Any]]) -> bytes | None:
    try:
        from docx import Document  # type: ignore[import-untyped]
        from docx.enum.text import WD_COLOR_INDEX  # type: ignore[import-untyped]
        from docx.shared import Pt, RGBColor  # type: ignore[import-untyped]
    except ImportError:
        return None

    try:
        document = Document(str(source_path))
    except Exception:
        return None

    paragraph_notes: dict[int, list[dict[str, Any]]] = {}
    paragraphs = list(_iter_document_paragraphs(document))
    for obs_index, observation in enumerate(observations, start=1):
        anchor_index = _locate_comment_anchor(paragraphs, observation)
        if anchor_index is None:
            continue
        note = {
            "index": obs_index,
            "titulo": observation.get("titulo_ia") or "Revision tecnica",
            "elemento": observation.get("elemento") or "",
            "ubicacion": observation.get("ubicacion") or "",
            "estado": observation.get("estado") or observation.get("estado_obs") or "OBSERVACION",
            "memoria_calculo": observation.get("memoria_calculo") or "",
            "plano_cad": observation.get("plano_cad") or "",
            "detalle": observation.get("resumen_ia") or "Revisar esta pagina o seccion.",
            "recomendacion": observation.get("recomendacion_ia") or "Verificar manualmente.",
            "_comment_evidence_lines": observation.get("_comment_evidence_lines") or [],
            "_comment_closing_text": observation.get("_comment_closing_text") or "",
            "score": _observation_comment_score(observation),
        }
        current_notes = paragraph_notes.setdefault(anchor_index, [])
        current_notes.append(note)
        current_notes.sort(key=lambda item: item.get("score", 0), reverse=True)
        paragraph_notes[anchor_index] = current_notes[:3]

    for paragraph_index in sorted(paragraph_notes.keys()):
        paragraph = paragraphs[paragraph_index]
        _set_paragraph_red_frame(paragraph)
        for run in paragraph.runs:
            run.font.highlight_color = WD_COLOR_INDEX.YELLOW
            run.font.color.rgb = RGBColor(192, 0, 0)
        if paragraph.runs:
            paragraph.runs[0].font.bold = True

    pre_comment_buffer = io.BytesIO()
    document.save(pre_comment_buffer)
    base_bytes = _strip_existing_comments_from_docx_bytes(pre_comment_buffer.getvalue()) or pre_comment_buffer.getvalue()
    commented_bytes = _apply_word_comments_ooxml(base_bytes, paragraph_notes)
    if not commented_bytes:
        commented_bytes = _apply_word_comments_to_docx_bytes(base_bytes, observations)
    final_source = commented_bytes or base_bytes

    try:
        reviewed_document = Document(io.BytesIO(final_source))
    except Exception:
        reviewed_document = document

    _append_detailed_observation_list_to_document(
        reviewed_document,
        observations,
        title_text="Listado detallado de observaciones IA",
    )

    buffer = io.BytesIO()
    reviewed_document.save(buffer)
    return buffer.getvalue()


def review_single_document(
    path: Path,
    source_label: str,
    nombre: str | None = None,
    modelo: str | None = None,
    modo_rapido: bool = True,
) -> dict[str, Any]:
    if not path.exists():
        return {"error": "Archivo no disponible", "path": str(path)}

    extracted_text = _sanitize_review_source_text(extract_document_text(path))
    if not (extracted_text or "").strip():
        return {"error": "No se pudo extraer texto útil del archivo", "path": str(path)}

    provider, active_url, available_models = _pick_llm_backend()
    if not available_models:
        return {
            "error": "No se encontró un backend LLM disponible para ejecutar la revisión.",
            "path": str(path),
        }

    llm_error = ""
    selected_model, model_choice_meta = _choose_runtime_model(
        available_models,
        provider=provider,
        base_url=active_url,
        requested_model=modelo,
        modo_rapido=modo_rapido,
    )
    if model_choice_meta.get("status") == "incompatible":
        llm_error = (
            f"Modelo '{display_model_name(model_choice_meta.get('requested'))}' no compatible con el backend activo. "
            f"Se uso '{display_model_name(selected_model)}'."
        )
    elif model_choice_meta.get("status") == "missing":
        llm_error = (
            f"Modelo '{model_choice_meta.get('requested')}' no disponible. "
            f"Se uso '{display_model_name(selected_model)}'."
        )

    raw_sections = _split_text_sections(extracted_text, source_label, target_chars=1800 if modo_rapido else 2400)
    if source_label.upper().startswith("MEMORIA"):
        if _has_explicit_page_markers(extracted_text):
            sections = raw_sections
        else:
            sections = _build_document_windows(
                extracted_text,
                source_label,
                target_chars=2400 if modo_rapido else 3000,
            )
        selected_sections = _select_relevant_memory_sections(sections, 3 if modo_rapido else 4)
    else:
        sections = raw_sections
        selected_sections = sorted(sections, key=_section_technical_score, reverse=True)[: 2 if modo_rapido else 4]
    if not selected_sections:
        fallback_pool = sections if sections else raw_sections
        selected_sections = fallback_pool[:3] if fallback_pool else []

    observations: list[dict[str, Any]] = []
    is_memory = source_label.upper().startswith("MEMORIA")
    target_count = _estimate_single_document_target_count(source_label, selected_sections)
    if is_memory:
        consistency_source = sections if sections else raw_sections
        observations = _prepare_final_observations(
            [
                *observations,
                *_build_memory_internal_consistency_observations(consistency_source[: 18 if modo_rapido else 24]),
            ]
        )

    review_sections = selected_sections[: 2 if modo_rapido else 4]
    if review_sections and (len(observations) < target_count or not observations):
        review_prompt = _build_single_document_second_pass_prompt(
            nombre or path.stem,
            source_label,
            review_sections,
            observations,
        )
        try:
            review_raw = _call_llm(
                review_prompt,
                selected_model,
                provider,
                base_url=active_url,
                num_predict=1100 if modo_rapido else 1800,
                num_ctx=4096,
            )
            review_obs = _inject_single_document_context(
                _parse_observations(review_raw),
                review_sections[0] if review_sections else None,
                source_label,
            )
            observations = _prepare_final_observations([*observations, *review_obs])
        except Exception as exc:
            llm_error = str(exc)

    if not observations:
        observations = _prepare_final_observations(
            [
                *observations,
                *_build_single_document_fallback_observations(selected_sections, source_label),
            ]
        )

    preview_lines = [line.strip() for line in extracted_text.splitlines() if line.strip()]
    preview_text = "\n".join(preview_lines[:40])[:3500]
    marked_docx = None
    marked_docx_name = ""
    if path.suffix.lower() in {".docx", ".doc"}:
        marked_docx = generate_marked_review_docx_bytes(path, observations)
        if marked_docx:
            marked_docx_name = f"{path.stem}_revisado_ia.docx"

    return {
        "path": str(path),
        "name": path.name,
        "summary": _summarize_document_understanding(extracted_text, source_label),
        "preview": preview_text or "Sin texto útil visible en la revisión previa.",
        "chars": len(extracted_text or ""),
        "reviewed_at": datetime.now().isoformat(timespec="seconds"),
        "observations": observations,
        "model": selected_model,
        "marked_docx_bytes": marked_docx,
        "marked_docx_name": marked_docx_name,
        "warning": llm_error,
    }


def get_session_evidences(job_id: str) -> list[dict[str, str]]:
    try:
        with sqlite3.connect(DB_PATH) as conn:
            row = conn.execute(
                "SELECT COALESCE(evidencias_json, '[]') FROM sesiones WHERE id=?",
                (job_id,),
            ).fetchone()
    except Exception:
        row = None

    if row and row[0]:
        try:
            items = json.loads(row[0])
            if isinstance(items, list):
                return [item for item in items if isinstance(item, dict) and Path(item.get("path") or "").exists()]
        except Exception:
            pass

    evidence_dir = EVIDENCE_ROOT / job_id
    if not evidence_dir.exists():
        return []

    items = []
    for image_path in sorted(evidence_dir.glob("*.png")):
        items.append(
            {
                "label": image_path.stem.replace("_", " ").strip(),
                "path": str(image_path),
                "kind": "evidencia",
                "source": image_path.name,
            }
        )
    return items


def _load_job_manifest(job_id: str) -> dict[str, Any]:
    manifest_path = JOB_ARCHIVE_ROOT / job_id / "manifest.json"
    if not manifest_path.exists():
        return {}
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _load_review_json_payload(path_value: object) -> dict[str, Any]:
    path_text = str(path_value or "").strip()
    if not path_text:
        return {}
    path = Path(path_text)
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _load_selected_review_context(job_id: str) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    manifest = _load_job_manifest(job_id)
    selected_inputs = manifest.get("selected_review_inputs") or {}
    if not isinstance(selected_inputs, dict):
        selected_inputs = {}

    selected_memory_review = _load_review_json_payload(selected_inputs.get("word_review_json"))
    selected_plan_review = _load_review_json_payload(selected_inputs.get("cad_review_json"))
    contexts: list[dict[str, Any]] = []

    word_run_id = str(selected_inputs.get("word_run_id") or "").strip()
    cad_run_id = str(selected_inputs.get("cad_run_id") or "").strip()
    if selected_memory_review:
        label = "Memoria seleccionada"
        if word_run_id:
            label = f"{label} ({word_run_id[:8]})"
        contexts.append({"label": label, "payload": selected_memory_review})
    if selected_plan_review:
        label = "Planos seleccionados"
        if cad_run_id:
            label = f"{label} ({cad_run_id[:8]})"
        contexts.append({"label": label, "payload": selected_plan_review})
    return contexts, selected_memory_review, selected_plan_review


def ejecutar_pipeline(
    job_id: str,
    nombre: str,
    rutas_planos: list,
    rutas_memorias: list,
    modelo: str | None = None,
    modo_rapido: bool = False,
) -> None:
    """Pipeline de analisis IA.

    modo_rapido=True: menos texto, menos tokens, modelo m\u00e1s r\u00e1pido (~2-5 min).
    modo_rapido=False: mas contexto, m\u00e1s detalle (~10-30 min seg\u00fan modelo).
    """

    def log(msg: str) -> None:
        _db_progress(job_id, jobs.get(job_id, {}).get("progreso", 0),
                     jobs.get(job_id, {}).get("estado_texto", ""), msg)
        if job_id in jobs:
            jobs[job_id]["log"] = jobs[job_id].get("log", "") + msg + "\n"

    def progress(pct: int, texto: str) -> None:
        _db_progress(job_id, pct, texto)
        if job_id in jobs:
            jobs[job_id]["progreso"] = pct
            jobs[job_id]["estado_texto"] = texto

    jobs.setdefault(
        job_id,
        {"estado": "procesando", "progreso": 0, "log": "", "estado_texto": "Iniciando...", "observaciones": []},
    )
    # Guardar PID del worker para que el UI pueda verificar si sigue vivo
    try:
        import os as _os
        with sqlite3.connect(DB_PATH, timeout=5) as _pc:
            _pc.execute("UPDATE sesiones SET worker_pid=? WHERE id=?", (_os.getpid(), job_id))
    except Exception:
        pass
    _db_progress(job_id, 5, "Pipeline iniciado...")

    open_sessions: list[dict[str, Any]] = []
    try:
        # 1. Extraer texto de documentos ---------------------------------
        progress(10, "Extrayendo texto de documentos...")
        log("--- Inicio del pipeline LUNA IA ---")
        docs: list[tuple[str, str]] = []

        for ruta in rutas_planos:
            path = Path(ruta)
            if not path.exists():
                log(f"[!] Plano no encontrado: {path.name}")
                continue
            log(f"Leyendo plano: {path.name}")
            plan_text = ""
            if path.suffix.lower() == ".dwg" and platform.system() == "Windows":
                try:
                    import pythoncom  # type: ignore[import-untyped]
                    import win32com.client  # type: ignore[import-untyped]

                    pythoncom.CoInitialize()
                    app, document, isolated_instance, instance_pid = _open_autocad_document(win32com.client, path.resolve())
                    open_sessions.append(
                        {
                            "kind": "autocad",
                            "path": path,
                            "app": app,
                            "document": document,
                            "isolated_instance": isolated_instance,
                            "instance_pid": instance_pid,
                            "pythoncom": pythoncom,
                        }
                    )
                    model_texts = _collect_autocad_model_texts(document)
                    primary_model_texts = _select_primary_model_texts(model_texts)
                    layout_sections = _collect_layout_visible_model_texts(document, model_texts)
                    parts = ["=== MODEL TECNICO PRINCIPAL ===", *primary_model_texts]
                    if layout_sections:
                        parts.append("=== LAYOUTS PARA CAPTURA ===")
                        parts.extend(section["layout"] for section in layout_sections)
                    for section in layout_sections:
                        if section.get("texts"):
                            parts.append(f"=== CAPTURA LAYOUT {section['layout']} ===")
                            parts.extend(section["texts"])
                    plan_text = "\n".join(parts[:650]).strip()
                except Exception as exc:
                    log(f"[!] AutoCAD unificado falló para {path.name}: {exc}. Se usará extracción de respaldo.")
                    plan_text = extract_document_text(path)
            else:
                plan_text = extract_document_text(path)
            docs.append((f"PLANO: {path.name}", plan_text))

        for ruta in rutas_memorias:
            path = Path(ruta)
            if not path.exists():
                log(f"[!] Memoria no encontrada: {path.name}")
                continue
            log(f"Leyendo memoria: {path.name}")
            memory_text = ""
            if path.suffix.lower() in {".doc", ".docx"} and platform.system() == "Windows" and _find_winword_exe():
                try:
                    import pythoncom  # type: ignore[import-untyped]

                    pythoncom.CoInitialize()
                    word_app, document, isolated_instance = _open_word_document(path)
                    open_sessions.append(
                        {
                            "kind": "word",
                            "path": path,
                            "app": word_app,
                            "document": document,
                            "isolated_instance": isolated_instance,
                            "pythoncom": pythoncom,
                        }
                    )
                    memory_text = _extract_word_from_open_document(path, document)
                except Exception as exc:
                    log(f"[!] Word unificado falló para {path.name}: {exc}. Se usará extracción de respaldo.")
                    memory_text = extract_document_text(path)
            else:
                memory_text = extract_document_text(path)
            docs.append((f"MEMORIA: {path.name}", memory_text))

        if not docs:
            raise ValueError("No se encontraron documentos validos para analizar.")

        log(f"Documentos cargados: {len(docs)}")

        progress(16, "Entendiendo memoria y plano por separado...")
        for label, content in docs:
            log(f"Entendimiento {label}: {_summarize_document_understanding(content, label)}")

        # 2. Detectar backend LLM accesible y modelo -------------------
        progress(20, "Conectando con backend IA...")
        provider, active_url, available_models = _pick_llm_backend()
        log(f"Proveedor LLM configurado: {provider}")
        log(f"URL backend configurada: {active_url or OLLAMA_API_URL}")
        if not available_models:
            raise ConnectionError(
                "No se puede conectar al backend IA configurado. "
                "Verifica las variables LUNA_LLM_PROVIDER, LUNA_LLM_BASE_URL, LUNA_LLM_API_KEY y LUNA_LLM_MODEL; "
                "o, si usas modo local, confirma que Ollama esté corriendo."
            )
        if provider == "ollama" and active_url != OLLAMA_API_URL:
            log(f"[!] {OLLAMA_API_URL} no responde. Usando fallback: {active_url}")
        else:
            log(f"Backend IA activo en: {active_url}")

        # Usar modelo forzado por el usuario si se especificó
        model, model_choice_meta = _choose_runtime_model(
            available_models,
            provider=provider,
            base_url=active_url,
            requested_model=modelo,
            modo_rapido=modo_rapido,
        )
        if not modo_rapido and _is_lightweight_model(model):
            log(f"[!] Modelo manual '{model}' es demasiado liviano para modo normal. Se elegirá uno disponible de mayor calidad.")
            compatible_models = _get_runtime_compatible_models(available_models, provider=provider, base_url=active_url)
            model = _select_best_available_model(compatible_models, modo_rapido=False)
            model_choice_meta = {"status": "lightweight", "selected": model}

        if model_choice_meta.get("status") == "requested":
            log(f"Modelo seleccionado por usuario: {model}")
        elif model_choice_meta.get("status") == "incompatible":
            log(
                f"[!] Modelo '{display_model_name(model_choice_meta.get('requested'))}' no es compatible con "
                f"{_join_api_url(active_url or LUNA_LLM_BASE_URL, 'chat/completions')}. "
                f"Usando '{display_model_name(model)}'."
            )
        elif model_choice_meta.get("status") == "missing":
            log(f"[!] Modelo '{model_choice_meta.get('requested')}' no disponible. Usando '{display_model_name(model)}'.")
        else:
            log(f"Modelo auto-seleccionado: {model} (disponibles: {', '.join(available_models[:5])})")

        # Guardar modelo en SQLite
        try:
            with sqlite3.connect(DB_PATH) as _conn:
                _conn.execute("UPDATE sesiones SET modelo=? WHERE id=?", (model, job_id))
        except Exception:
            pass

        # 3. Construir prompt y llamar a Ollama ---------------------------
        max_chars = 3500 if modo_rapido else MAX_CHARS_PER_DOC
        num_predict = 2200 if modo_rapido else 2800
        num_ctx = 2048 if modo_rapido else 4096

        # En modo rapido preferir modelo rapido pero todavía capaz para generar observaciones útiles
        if modo_rapido and not modelo:
            for fast_m in ["gpt-5-mini", "gpt-4o-mini", "deepseek-chat", "gpt-4o", "llama3.2:latest", "llama3.2", "phi", "qwen", "gemma", "llama3.1", "llama3.2:1b", "llama3"]:
                for m in available_models:
                    if fast_m in m.lower():
                        model = m
                        break
                else:
                    continue
                break
            log(f"Modo rapido: usando modelo {model}, {max_chars} chars/doc, {num_predict} tokens max")

        progress(30, f"Analizando con {model}{'  ⚡' if modo_rapido else ''} por secciones...")
        log("Dividiendo memoria y plano en bloques comparables para análisis incremental...")

        memory_docs = [(label, content) for label, content in docs if label.startswith("MEMORIA:")]
        plan_docs = [(label, content) for label, content in docs if label.startswith("PLANO:")]
        memory_sections: list[dict[str, str]] = []
        plan_sections: list[dict[str, str]] = []
        for label, content in memory_docs:
            memory_sections.extend(_split_text_sections(content, label, target_chars=1800 if modo_rapido else 2400))
        for label, content in plan_docs:
            plan_sections.extend(_split_text_sections(content, label, target_chars=1600 if modo_rapido else 2200))

        if not memory_sections:
            memory_sections = [{"title": "MEMORIA", "content": "\n\n".join(content for _, content in docs)[:3000]}]
        if not plan_sections:
            plan_sections = [{"title": "PLANO", "content": "\n\n".join(content for _, content in docs)[:3000]}]

        supplemental_review_payloads, selected_memory_review, selected_plan_review = _load_selected_review_context(job_id)
        supplemental_prompt_appendix = build_compare_prompt_appendix(supplemental_review_payloads)
        seed_observations = build_fallback_compare_observations(selected_memory_review, selected_plan_review)

        def _with_supplemental_context(prompt_text: str) -> str:
            if not supplemental_prompt_appendix:
                return prompt_text
            return (
                f"{prompt_text}\n\n{supplemental_prompt_appendix}\n\n"
                "INSTRUCCION ADICIONAL: Contrasta la corrida actual con este contexto seleccionado. "
                "Si coincide, refuerza el hallazgo; si discrepa, explica la diferencia y prioriza la evidencia textual actual."
            )

        if supplemental_review_payloads:
            log(f"Contexto complementario cargado desde {len(supplemental_review_payloads)} corrida(s) seleccionada(s).")

        max_sections = 4 if modo_rapido else min(8, len(memory_sections))
        selected_memory_sections = _select_relevant_memory_sections(memory_sections, max_sections)
        observations: list[dict] = []
        element_pairings = _build_element_pairings(selected_memory_sections, plan_sections, max_pairs=6 if modo_rapido else 12)
        total_sections = max(len(element_pairings) or len(selected_memory_sections), 1)

        if element_pairings:
            for idx, pairing in enumerate(element_pairings, start=1):
                pct = 30 + int((idx - 1) * 40 / total_sections)
                progress(pct, f"Compatibilizando elemento {idx}/{total_sections}: {pairing.get('element', '')[:60]}")
                chunk_prompt = _with_supplemental_context(_build_element_pair_prompt(nombre, pairing))
                try:
                    raw_chunk = _call_llm(
                        chunk_prompt,
                        model,
                        provider,
                        base_url=active_url,
                        num_predict=max(900, num_predict // 3),
                        num_ctx=num_ctx,
                    )
                except ConnectionError as exc:
                    raise ConnectionError(str(exc)) from exc
                chunk_obs = _prepare_final_observations(_apply_pairing_context(_parse_observations(raw_chunk), pairing))
                log(f"Elemento {pairing.get('element', '')}: {len(chunk_obs)} observaciones extraídas.")
                observations.extend(chunk_obs)
        else:
            for idx, mem_section in enumerate(selected_memory_sections, start=1):
                pct = 30 + int((idx - 1) * 40 / total_sections)
                progress(pct, f"Comparando sección {idx}/{total_sections}: {mem_section.get('title', 'MEMORIA')[:60]}")
                plan_context = _select_plan_context(mem_section, plan_sections, max_sections=2 if modo_rapido else 3)
                chunk_prompt = _with_supplemental_context(_build_chunk_prompt(nombre, mem_section, plan_context))
                try:
                    raw_chunk = _call_llm(
                        chunk_prompt,
                        model,
                        provider,
                        base_url=active_url,
                        num_predict=max(1200, num_predict // 2),
                        num_ctx=num_ctx,
                    )
                except ConnectionError as exc:
                    raise ConnectionError(str(exc)) from exc
                chunk_obs = _prepare_final_observations(_parse_observations(raw_chunk))
                log(f"Sección {idx}/{total_sections}: {len(chunk_obs)} observaciones extraídas.")
                observations.extend(chunk_obs)

        # 4. Parsear / depurar observaciones --------------------------------
        progress(78, "Consolidando observaciones de todas las secciones...")
        observations = merge_compare_observations(seed_observations, observations)
        observations = _prepare_final_observations(observations)
        if seed_observations:
            log(f"Se integraron {len(seed_observations)} observaciones semilla desde corridas seleccionadas.")
        if _needs_review_pass(observations):
            progress(84, "Refinando observaciones con segunda revisión IA...")
            review_model = model
            if not modo_rapido:
                compatible_models = _get_runtime_compatible_models(available_models, provider=provider, base_url=active_url)
                review_model = _select_premium_validation_model(compatible_models, fallback_model=model)
            log(f"Segunda pasada de calidad con modelo: {review_model}")
            review_prompt = _with_supplemental_context(_build_review_prompt(nombre, docs, observations, max_chars=max_chars))
            refined_response = _call_llm(
                review_prompt,
                review_model,
                provider,
                base_url=active_url,
                num_predict=max(num_predict, 2600),
                num_ctx=max(num_ctx, 4096),
            )
            refined_observations = _prepare_final_observations(_parse_observations(refined_response))
            if len(refined_observations) >= len(observations):
                observations = refined_observations
        log(f"Observaciones extraidas: {len(observations)}")

        # 5. Capturas comparativas de verificación -----------------------
        progress(88, "Generando capturas comparativas de verificación...")
        evidences: list[dict[str, str]] = []
        evidence_dir = _get_job_evidence_dir(job_id)
        requested_layouts = _select_capture_layouts(element_pairings, observations)
        for session in open_sessions:
            if session.get("kind") == "autocad":
                evidences.extend(
                    _capture_autocad_evidence_from_open_document(
                        session.get("app"),
                        session.get("document"),
                        session.get("path"),
                        evidence_dir,
                        requested_layouts=requested_layouts,
                    )
                )
            elif session.get("kind") == "word":
                item = _capture_word_evidence_from_open_document(
                    session.get("app"),
                    session.get("path"),
                    evidence_dir / "word_documento.png",
                )
                if item:
                    evidences.append(item)
        _save_session_evidences(job_id, evidences)
        if evidences:
            log(f"Evidencias visuales generadas al final: {len(evidences)}")
        else:
            log("[!] No se pudieron generar capturas comparativas al final de la revisión.")

        # 6. Guardar en SQLite -------------------------------------------
        progress(92, "Guardando resultados...")
        _save_results(job_id, observations)

        # 7. Completado --------------------------------------------------
        jobs[job_id].update(
            {
                "estado": "completado",
                "progreso": 100,
                "estado_texto": f"Completado — {len(observations)} observaciones",
                "observaciones": observations,
            }
        )
        log(f"[OK] Pipeline completado con {len(observations)} observaciones.")

    except Exception as exc:
        log(f"[ERROR] {exc}")
        current_progress = jobs.get(job_id, {}).get("progreso", 0)
        current_text = jobs.get(job_id, {}).get("estado_texto", "Error en el analisis")
        if job_id in jobs:
            jobs[job_id].update(
                {
                    "estado": "error",
                    "error": str(exc),
                    "estado_texto": str(exc)[:180] or "Error en el analisis",
                    "progreso": current_progress,
                }
            )
        try:
            with sqlite3.connect(DB_PATH) as conn:
                conn.execute(
                    "UPDATE sesiones SET estado='error', fecha_fin=?, estado_texto=?, progreso=? WHERE id=?",
                    (datetime.now().isoformat(), str(exc)[:180] or current_text, current_progress, job_id),
                )
        except Exception:
            pass
        try:
            _persist_job_outputs(job_id, [], error=str(exc))
        except Exception:
            pass
    finally:
        _close_open_document_sessions(open_sessions)


# ---------------------------------------------------------------------------
# Generacion de informe Word — formato profesional de ingenieria
# ---------------------------------------------------------------------------

_SEVERITY_LABEL = {
    "critico": "CRITICO",
    "alta": "ALTA",
    "media": "MEDIA",
    "baja": "BAJA",
}

_SEVERITY_ORDER = {"critico": 0, "alta": 1, "media": 2, "baja": 3}


def generar_word_bytes(job_id: str) -> bytes | None:
    """Genera un informe Word (.docx) profesional con las observaciones del job_id."""
    try:
        from docx import Document  # type: ignore[import-untyped]
        from docx.enum.text import WD_ALIGN_PARAGRAPH  # type: ignore[import-untyped]
        from docx.shared import Pt, RGBColor, Cm  # type: ignore[import-untyped]
    except ImportError:
        return None

    try:
        with sqlite3.connect(DB_PATH) as conn:
            # Migrar columna modelo si no existe
            try:
                conn.execute("ALTER TABLE sesiones ADD COLUMN modelo TEXT NOT NULL DEFAULT ''")
            except Exception:
                pass
            row = conn.execute(
                "SELECT nombre, archivo_plano, archivo_memoria, fecha_inicio, total_obs, modelo "
                "FROM sesiones WHERE id=?",
                (job_id,),
            ).fetchone()
            if not row:
                return None
            obs_rows = conn.execute(
                """
                SELECT titulo, tipo, severidad, ubicacion, descripcion, recomendacion,
                       COALESCE(elemento,''), COALESCE(memoria_calculo,''),
                       COALESCE(plano_cad,''), COALESCE(estado_obs,'')
                FROM observaciones
                WHERE sesion_id = ?
                ORDER BY
                    CASE severidad
                        WHEN 'critico' THEN 0
                        WHEN 'alta'    THEN 1
                        WHEN 'media'   THEN 2
                        ELSE 3
                    END,
                    id ASC
                """,
                (job_id,),
            ).fetchall()
    except Exception:
        return None

    nombre, archivo_plano, archivo_memoria, fecha_inicio, total_obs, modelo = row
    observations = [
        {
            "titulo":           r[0],
            "tipo":             r[1],
            "severidad":        (r[2] or "media").lower(),
            "ubicacion":        r[3],
            "descripcion":      r[4],
            "recomendacion":    r[5],
            "elemento":         r[6],
            "memoria_calculo":  r[7],
            "plano_cad":        r[8],
            "estado_obs":       r[9],
        }
        for r in obs_rows
    ]
    observations = [
        obs for obs in observations
        if (obs.get("estado_obs") or "").upper().strip() != "CONFORME"
        and (obs.get("titulo") or "").strip().lower() != "analisis ia (texto libre)"
    ]
    evidences = get_session_evidences(job_id)
    from luna.report_runtime import generate_report_docx_bytes

    return generate_report_docx_bytes(
        project_name=nombre or "-",
        plan_name=archivo_plano or "-",
        memory_name=archivo_memoria or "-",
        analysis_started_at=fecha_inicio or "",
        model_name=modelo or "auto-seleccionado",
        observations=observations,
        evidences=evidences,
    )

    def set_cell_bg(cell, hex_color: str):
        """Relleno de celda en tabla Word."""
        from docx.oxml import parse_xml  # type: ignore[import-untyped]
        tc = cell._tc
        tcPr = tc.get_or_add_tcPr()
        shd = parse_xml(
            f'<w:shd xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            f'w:fill="{hex_color}" w:color="auto" w:val="clear"/>'
        )
        tcPr.append(shd)

    def write_cell(cell, text: str, *, bold: bool = False, size: int = 9,
                   color: tuple[int, int, int] | None = None, align=None) -> None:
        cell.paragraphs[0].clear()
        run = cell.paragraphs[0].add_run(text)
        run.bold = bold
        run.font.size = Pt(size)
        if color is not None:
            run.font.color.rgb = RGBColor(*color)
        if align is not None:
            cell.paragraphs[0].alignment = align

    def add_small_spacer() -> None:
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(3)

    def clean_text(value: str, fallback: str = "No especificado") -> str:
        txt = " ".join((value or "").split())
        return txt if txt else fallback

    def severity_fill(severity: str) -> str:
        return {
            "critico": "C00000",
            "alta": "FF0000",
            "media": "FF8500",
            "baja": "0070C0",
        }.get(severity, "4F4F4F")

    def severity_risk_text(severity: str) -> str:
        return {
            "critico": "Riesgo alto de incumplimiento estructural o afectación directa a la seguridad.",
            "alta": "Requiere corrección previa a la emisión final del expediente o ejecución en obra.",
            "media": "Debe revisarse y alinearse para evitar inconsistencias de construcción o metrados.",
            "baja": "Corresponde a un ajuste de coordinación o precisión documental.",
        }.get(severity, "Requiere revisión técnica adicional.")

    doc = Document()

    # Margenes
    for section in doc.sections:
        section.top_margin = Cm(2)
        section.bottom_margin = Cm(2)
        section.left_margin = Cm(2.5)
        section.right_margin = Cm(2.5)

    # ---- PORTADA -------------------------------------------------------
    portada = doc.add_paragraph()
    portada.alignment = WD_ALIGN_PARAGRAPH.CENTER
    portada.add_run("\n\n")

    title = doc.add_heading("INFORME DE COMPATIBILIZACIÓN", level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.runs[0].font.color.rgb = RGBColor(0x1F, 0x39, 0x64)

    subtitle = doc.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = subtitle.add_run("Análisis de Interferencias y Observaciones Técnicas")
    r.font.size = Pt(14)
    r.font.bold = True
    r.font.color.rgb = RGBColor(0x2F, 0x54, 0x96)

    add_small_spacer()

    # Cuadro de datos del proyecto
    tbl = doc.add_table(rows=6, cols=2)
    tbl.style = "Table Grid"
    datos = [
        ("PROYECTO", nombre or "—"),
        ("PLANO / CAD", archivo_plano or "—"),
        ("MEMORIA DESCRIPTIVA", archivo_memoria or "—"),
        ("FECHA DE ANÁLISIS", (fecha_inicio or "")[:16].replace("T", " ")),
        ("MODELO IA UTILIZADO", modelo or "auto-seleccionado"),
        ("TOTAL DE OBSERVACIONES", str(len(observations))),
    ]
    for i, (label, value) in enumerate(datos):
        row_cells = tbl.rows[i].cells
        set_cell_bg(row_cells[0], "DCE6F1")
        write_cell(row_cells[0], label, bold=True, size=9)
        write_cell(row_cells[1], clean_text(value, "—"), size=9)

    add_small_spacer()

    # ---- RESUMEN EJECUTIVO --------------------------------------------
    doc.add_heading("1. RESUMEN EJECUTIVO", level=1)

    counts = {"critico": 0, "alta": 0, "media": 0, "baja": 0}
    for obs in observations:
        sev = obs["severidad"] if obs["severidad"] in counts else "media"
        counts[sev] += 1

    summary_tbl = doc.add_table(rows=2, cols=5)
    summary_tbl.style = "Table Grid"
    headers = ["SEVERIDAD", "CRÍTICO", "ALTA", "MEDIA", "BAJA"]
    hex_colors = ["DCE6F1", "C00000", "FF0000", "FF8500", "0070C0"]
    txt_colors = ["000000", "FFFFFF", "FFFFFF", "FFFFFF", "FFFFFF"]
    values = ["TOTAL", str(counts["critico"]), str(counts["alta"]), str(counts["media"]), str(counts["baja"])]

    for j, (hdr, hx, tx) in enumerate(zip(headers, hex_colors, txt_colors)):
        cell = summary_tbl.rows[0].cells[j]
        set_cell_bg(cell, hx)
        write_cell(
            cell,
            hdr,
            bold=True,
            size=9,
            color=(int(tx[:2], 16), int(tx[2:4], 16), int(tx[4:], 16)),
            align=WD_ALIGN_PARAGRAPH.CENTER,
        )

    for j, (val, hx, tx) in enumerate(zip(values, hex_colors, txt_colors)):
        cell = summary_tbl.rows[1].cells[j]
        set_cell_bg(cell, hx if j > 0 else "FFFFFF")
        write_cell(
            cell,
            val,
            bold=True,
            size=11,
            color=(int(tx[:2], 16), int(tx[2:4], 16), int(tx[4:], 16)),
            align=WD_ALIGN_PARAGRAPH.CENTER,
        )

    resumen = doc.add_paragraph()
    resumen.add_run("Hallazgo principal: ").bold = True
    if not observations:
        resumen.add_run("No se registraron observaciones técnicas filtradas para esta sesión.")
    else:
        severas = counts["critico"] + counts["alta"]
        resumen.add_run(
            f"Se identificaron {len(observations)} observaciones técnicas, de las cuales {severas} "
            f"son de atención prioritaria (críticas o altas)."
        )

    alcance = doc.add_paragraph()
    alcance.add_run("Criterio de revisión: ").bold = True
    alcance.add_run(
        "compatibilización entre memoria descriptiva/memoria de cálculo y planos estructurales, "
        "revisando geometría, armado, materiales, estados, notas técnicas y consistencia documental."
    )

    add_small_spacer()

    # ---- MATRIZ CONSOLIDADA -------------------------------------------
    doc.add_heading("2. MATRIZ CONSOLIDADA DE OBSERVACIONES", level=1)
    matriz = doc.add_table(rows=1, cols=5)
    matriz.style = "Table Grid"
    for idx, (text, fill) in enumerate([
        ("N°", "2F5496"),
        ("SEVERIDAD", "2F5496"),
        ("ELEMENTO", "2F5496"),
        ("UBICACIÓN", "2F5496"),
        ("ESTADO", "2F5496"),
    ]):
        set_cell_bg(matriz.rows[0].cells[idx], fill)
        write_cell(matriz.rows[0].cells[idx], text, bold=True, size=9, color=(255, 255, 255), align=WD_ALIGN_PARAGRAPH.CENTER)

    for idx, obs in enumerate(observations, start=1):
        row = matriz.add_row().cells
        estado_label = clean_text((obs.get("estado_obs") or "OBSERVACION").upper(), "OBSERVACION")
        sev = (obs.get("severidad") or "media").lower()
        write_cell(row[0], str(idx), size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
        set_cell_bg(row[1], severity_fill(sev))
        write_cell(row[1], _SEVERITY_LABEL.get(sev, sev.upper()), bold=True, size=9, color=(255, 255, 255), align=WD_ALIGN_PARAGRAPH.CENTER)
        write_cell(row[2], clean_text(obs.get("elemento") or obs.get("tipo") or "—"), size=9)
        write_cell(row[3], clean_text(obs.get("ubicacion") or "—"), size=9)
        write_cell(row[4], estado_label, bold=True, size=9, align=WD_ALIGN_PARAGRAPH.CENTER)

    add_small_spacer()

    # ---- OBSERVACIONES TÉCNICAS --------------------------------------
    doc.add_heading(f"3. DETALLE DE OBSERVACIONES TÉCNICAS ({len(observations)})", level=1)
    doc.add_paragraph(
        "Las observaciones siguientes presentan el cruce técnico entre la memoria y los planos, "
        "identificando incompatibilidades, omisiones y puntos de revisión que deben corregirse "
        "antes de la aprobación final o ejecución en obra."
    )
    add_small_spacer()

    _HEX_SEV = {"critico": "C00000", "alta": "FF0000", "media": "FF8500", "baja": "0070C0"}
    _HEX_ESTADO = {
        "CONFORME":    ("70AD47", "FFFFFF"),   # verde
        "NO CONFORME": ("C00000", "FFFFFF"),   # rojo
        "OBSERVACION": ("FF8500", "FFFFFF"),   # naranja
        "OBSERVACIÓN": ("FF8500", "FFFFFF"),
    }

    for i, obs in enumerate(observations, start=1):
        severity = obs["severidad"]
        sev_label = _SEVERITY_LABEL.get(severity, severity.upper())
        hex_sev = _HEX_SEV.get(severity, "4F4F4F")
        sections = _build_observation_report_sections(
            {
                "titulo": obs.get("titulo") or "",
                "elemento": obs.get("elemento") or "",
                "ubicacion": obs.get("ubicacion") or "",
                "estado_obs": obs.get("estado_obs") or "",
                "memoria_calculo": obs.get("memoria_calculo") or "",
                "plano_cad": obs.get("plano_cad") or "",
                "descripcion": obs.get("descripcion") or "",
                "recomendacion": obs.get("recomendacion") or "",
                "tipo": obs.get("tipo") or "",
            }
        )
        elemento = sections["element"]
        titulo = sections["title"]
        estado_obs = sections["status"]
        memoria = sections["memory"]
        plano = sections["plan"]
        descripcion = sections["analysis"]
        recomendacion = sections["recommendation"]
        ubicacion = sections["location"]
        tipo = obs.get("tipo") or ""

        # -- Encabezado con número y severidad --
        hdr_tbl = doc.add_table(rows=1, cols=1)
        hdr_tbl.style = "Table Grid"
        hdr_cell = hdr_tbl.rows[0].cells[0]
        set_cell_bg(hdr_cell, hex_sev)
        write_cell(
            hdr_cell,
            f"  OBSERVACIÓN N° {i:02d}  [{sev_label}]  —  {clean_text(titulo, 'OBSERVACIÓN TÉCNICA').upper()}",
            bold=True,
            size=10,
            color=(255, 255, 255),
        )

        # -- Sub-encabezado con metadatos --
        info_tbl = doc.add_table(rows=2, cols=2)
        info_tbl.style = "Table Grid"
        for row in info_tbl.rows:
            for cell in row.cells:
                set_cell_bg(cell, "EBF3FB")
        write_cell(info_tbl.rows[0].cells[0], f"Elemento: {clean_text(elemento or tipo or '—')}", bold=True, size=9)
        write_cell(info_tbl.rows[0].cells[1], f"Ubicación: {clean_text(ubicacion or '—')}", bold=True, size=9)
        write_cell(info_tbl.rows[1].cells[0], f"Tipo: {clean_text(tipo or 'revision')}", bold=True, size=9)
        write_cell(info_tbl.rows[1].cells[1], f"Estado: {clean_text(estado_obs or 'OBSERVACION')}", bold=True, size=9)

        comp_p = doc.add_paragraph()
        run = comp_p.add_run("Memoria de Cálculo: ")
        run.bold = True
        run.font.size = Pt(9)
        comp_p.add_run(clean_text(memoria, "Sin dato explícito en memoria.")).font.size = Pt(9)

        plan_p = doc.add_paragraph()
        run = plan_p.add_run("Plano CAD / Evidencia: ")
        run.bold = True
        run.font.size = Pt(9)
        plan_p.add_run(clean_text(plano, "Sin dato explícito en plano.")).font.size = Pt(9)

        estado_p = doc.add_paragraph()
        run = estado_p.add_run("Estado: ")
        run.bold = True
        run.font.size = Pt(9)
        estado_run = estado_p.add_run(clean_text(estado_obs or "OBSERVACION"))
        estado_run.bold = True
        estado_run.font.size = Pt(9)

        analysis_p = doc.add_paragraph()
        run = analysis_p.add_run("Análisis técnico: ")
        run.bold = True
        run.font.size = Pt(9)
        analysis_p.add_run(clean_text(descripcion, "No se generó una descripción detallada.")).font.size = Pt(9)

        riesgo = doc.add_paragraph()
        rb = riesgo.add_run("Impacto / criterio técnico: ")
        rb.bold = True
        rb.font.size = Pt(9)
        riesgo.add_run(severity_risk_text(severity)).font.size = Pt(9)

        rec_p = doc.add_paragraph()
        rr = rec_p.add_run("Corrección requerida: ")
        rr.bold = True
        rr.font.size = Pt(9)
        rr.font.color.rgb = RGBColor(0x7F, 0x60, 0x00)
        rec_p.add_run(
            clean_text(recomendacion, "Alinear memoria y plano, corregir la documentación técnica y reemitir el expediente revisado.")
        ).font.size = Pt(9)

        add_small_spacer()

    # ---- CONCLUSIONES Y ACCIONES -------------------------------------
    if evidences:
        doc.add_heading("4. EVIDENCIA VISUAL AUTOMÁTICA", level=1)
        intro = doc.add_paragraph()
        intro.add_run("Las siguientes capturas fueron generadas automáticamente durante la revisión. ").bold = True
        intro.add_run("El model de AutoCAD se toma como fuente principal y los layouts se usan como apoyo visual.")
        add_small_spacer()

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
            add_small_spacer()

    doc.add_heading("5. CONCLUSIONES Y ACCIONES RECOMENDADAS", level=1)
    if observations:
        acciones = [
            f"Corregir con prioridad las {counts['critico'] + counts['alta']} observaciones críticas o altas antes de la aprobación final.",
            "Actualizar en paralelo memoria, planos y detalles constructivos para evitar inconsistencias entre especialidades.",
            "Emitir una nueva revisión del expediente con control de cambios y validación final por el especialista estructural.",
        ]
        for accion in acciones:
            p = doc.add_paragraph(style="List Bullet")
            p.add_run(accion).font.size = Pt(9)
    else:
        p = doc.add_paragraph()
        p.add_run("No se registraron observaciones para esta sesión. Se recomienda verificar la calidad del insumo documental antes de cerrar la revisión.").font.size = Pt(9)

    add_small_spacer()

    # ---- PIE -----------------------------------------------------------
    nota = doc.add_paragraph()
    nota.alignment = WD_ALIGN_PARAGRAPH.CENTER
    rnota = nota.add_run(
        f"Informe generado por LUNA IA  |  {fecha_inicio[:10] if fecha_inicio else ''}  |  Modelo: {modelo or 'auto'}"
    )
    rnota.font.size = Pt(8)
    rnota.font.color.rgb = RGBColor(0x80, 0x80, 0x80)
    rnota.italic = True

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf.read()

