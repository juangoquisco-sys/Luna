import io
import json
import sqlite3
import tempfile
import zipfile
from pathlib import Path
import sys
import unittest


PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))

import luna.web_app as wa

from luna.web_app import (
    _apply_pairing_context,
    _build_section_reference_hint,
    _build_document_windows,
    _build_observation_report_sections,
    _infer_page_reference_from_text,
    _is_technical_observation,
    _observation_has_strong_support,
    _build_review_section_markers,
    _build_pair_evidence_summary,
    _build_word_comment_text,
    _enrich_single_document_observations,
    _build_memory_internal_consistency_observations,
    _build_single_document_fallback_observations,
    _build_review_markers,
    _build_element_pairings,
    _clean_cad_text,
    _clean_extracted_text,
    _extract_element_inventory,
    _extract_structural_tokens,
    generate_marked_review_docx_bytes,
    _is_structural_detail_text,
    _locate_comment_anchor,
    _persist_job_outputs,
    _prepare_final_observations,
    _choose_runtime_model,
    _pick_openai_compatible_backend,
    _pick_llm2_models,
    _select_best_available_model,
    _select_premium_validation_model,
    _select_capture_layouts,
    _select_relevant_memory_sections,
    _split_text_sections,
    _select_plan_context,
    generate_observation_visual_evidences,
)


class TextCleaningTests(unittest.TestCase):
    def test_clean_extracted_text_normalizes_whitespace(self):
        raw = "Linea 1\r\n\r\n\tLinea   2\x00\n\nLinea 3"

        result = _clean_extracted_text(raw)

        self.assertEqual(result, "Linea 1\nLinea 2\nLinea 3")

    def test_clean_cad_text_decodes_autocad_formatting(self):
        raw = r"{\fArial|b1|i0|c0|p34;ESTRUCTURAS}\P22%%C3/8\"@0.20m\P\pxqc;MURO DE \PLADRILLO"

        result = _clean_cad_text(raw)

        self.assertIn("ESTRUCTURAS", result)
        self.assertIn("22Ø3/8\"@0.20m", result)
        self.assertIn("MURO DE", result)
        self.assertIn("LADRILLO", result)
        self.assertNotIn(r"\pxqc;", result)
        self.assertNotIn("%%C", result)

    def test_extract_structural_tokens_detects_codes_dimensions_and_steel(self):
        raw = "VIGA VT-E-03 25x60 cm con 22Ø3/8\" @0.20m en CORTE C1 y fy=4200"

        result = _extract_structural_tokens(raw)

        self.assertIn("VT-E-03", result)
        self.assertIn("25X60 CM", result)
        self.assertTrue(any(token.startswith("22Ø3/8\"") for token in result))
        self.assertIn("CORTE C1", result)
        self.assertIn("FY=4200", result)

    def test_is_structural_detail_text_skips_title_block_words(self):
        self.assertFalse(_is_structural_detail_text("CIP: 241862"))
        self.assertFalse(_is_structural_detail_text("COD. MODULAR:"))
        self.assertFalse(_is_structural_detail_text("PROFESIONAL A CARGO DE ESPECIALIDAD:"))
        self.assertTrue(_is_structural_detail_text("CT-E-03"))
        self.assertTrue(_is_structural_detail_text("VT-E-03"))

    def test_build_document_windows_groups_text_into_real_chunks(self):
        text = "\n".join(
            [
                "VIGAS",
                "VS-B-201 25x134",
                "Descripcion tecnica del elemento.",
                "Mas detalle de calculo.",
                "TECHO",
                "VS-B-201 25x45",
                "Otra explicacion tecnica del tramo.",
                "Mas datos de verificacion.",
            ]
        )

        result = _build_document_windows(text, "MEMORIA", target_chars=70, overlap_lines=1)

        self.assertGreaterEqual(len(result), 2)
        self.assertIn("VS-B-201", result[0]["content"])
        self.assertTrue(all(len(item["content"]) >= 20 for item in result))
        self.assertTrue(all(not item["title"].upper().startswith("MEMORIA - TRAMO") for item in result))

    def test_build_section_reference_hint_prefers_page_reference(self):
        section = {
            "title": "MEMORIA: calculo.docx - Seccion 4 - Detalles",
            "content": "=== PAGINA 19 ===\nVIGA V-B-202 25x45",
        }

        result = _build_section_reference_hint(section, "MEMORIA: calculo.docx")

        self.assertEqual(result, "Pagina 19")

    def test_extract_element_inventory_groups_engineering_elements(self):
        raw = (
            "VIGA VT-E-03 en EJE 15, CORTE C1, PE-E-02, "
            "LOSA MACIZA E=0.20M, MURO DE LADRILLO, ZAPATA ZC-E-02, 25x60 cm, 22Ø3/8\""
        )

        result = _extract_element_inventory(raw)

        self.assertIn("VT-E-03", result["vigas"])
        self.assertIn("EJE 15", result["ejes"])
        self.assertIn("CORTE C1", result["cortes"])
        self.assertIn("PE-E-02", result["laminas"])
        self.assertTrue(any(item.startswith("LOSA MACIZA") for item in result["losas"]))
        self.assertTrue(any(item.startswith("MURO DE") for item in result["muros"]))
        self.assertIn("ZAPATA ZC-E-02", result["zapatas"])
        self.assertIn("25X60 CM", result["dimensiones"])
        self.assertTrue(any(item.startswith("22O3/8") for item in result["aceros"]))

    def test_select_plan_context_prioritizes_matching_structural_clues(self):
        memory_section = {
            "title": "VIGA VT-E-03",
            "content": "Elemento VT-E-03 de 25x60 cm con 22Ø3/8\" en eje 15.",
            "clues": ["VT-E-03", "25X60 CM", "22Ø3/8\"", "EJE 15"],
        }
        plan_sections = [
            {
                "title": "LAMINA PE-E-02",
                "content": "Columna C-1 20x40 cm con 12Ø1/2\".",
                "clues": ["C-1", "20X40 CM", "12Ø1/2\""],
            },
            {
                "title": "CORTE EJE 15",
                "content": "VIGA VT-E-03\nSeccion 25x60 cm\n22Ø3/8\" @0.20m\nDetalle en corte.",
                "clues": ["VT-E-03", "25X60 CM", "22Ø3/8\"", "EJE 15"],
            },
        ]

        result = _select_plan_context(memory_section, plan_sections, max_sections=1)

        self.assertIn("CORTE EJE 15", result)
        self.assertIn("VT-E-03", result)
        self.assertIn("25x60 cm", result)

    def test_select_best_available_model_avoids_missing_default_and_lightweight_model(self):
        models = ["llama3.2:1b", "llama3.1:8b", "llama3.2:latest", "deepseek-r1:8b"]

        result = _select_best_available_model(models, modo_rapido=False)

        self.assertEqual(result, "llama3.2:latest")

    def test_select_best_available_model_uses_fast_but_capable_model_in_rapid_mode(self):
        models = ["llama3.2:1b", "llama3.1:8b", "llama3.2:latest"]

        result = _select_best_available_model(models, modo_rapido=True)

        self.assertEqual(result, "llama3.2:latest")

    def test_select_best_available_model_prefers_configured_primary_model_for_normal_review(self):
        models = ["gpt-5.4-pro", "gpt-5-pro", "deepseek-chat", "gpt-4o", "gpt-5.4"]

        result = _select_best_available_model(models, modo_rapido=False)

        self.assertEqual(result, "gpt-5.4-pro")

    def test_select_premium_validation_model_prefers_gpt54_pro(self):
        models = ["deepseek-chat", "llm2::gpt-5-pro", "llm2::gpt-5.4-pro", "gpt-4o"]

        result = _select_premium_validation_model(models, fallback_model="deepseek-chat")

        self.assertEqual(result, "llm2::gpt-5.4-pro")

    def test_pick_llm2_models_requires_key_for_openai_compatible_provider(self):
        original_values = (
            wa.LUNA_LLM2_PROVIDER,
            wa.LUNA_LLM2_BASE_URL,
            wa.LUNA_LLM2_API_KEY,
            wa.LUNA_LLM2_MODEL,
            list(wa.LUNA_LLM2_MODELS),
        )
        wa.LUNA_LLM2_PROVIDER = "openai_compatible"
        wa.LUNA_LLM2_BASE_URL = "https://api.deepseek.com/v1"
        wa.LUNA_LLM2_API_KEY = ""
        wa.LUNA_LLM2_MODEL = "deepseek-chat"
        wa.LUNA_LLM2_MODELS = ["deepseek-chat", "deepseek-reasoner"]
        try:
            result = _pick_llm2_models()
        finally:
            (
                wa.LUNA_LLM2_PROVIDER,
                wa.LUNA_LLM2_BASE_URL,
                wa.LUNA_LLM2_API_KEY,
                wa.LUNA_LLM2_MODEL,
                wa.LUNA_LLM2_MODELS,
            ) = original_values

        self.assertEqual(result, [])

    def test_pick_openai_compatible_backend_filters_unsupported_openai_chat_aliases(self):
        original_values = (
            wa.LUNA_LLM_BASE_URL,
            wa.LUNA_LLM_API_KEY,
            wa.LUNA_LLM_MODEL,
            list(wa.LUNA_LLM_MODELS),
        )
        wa.LUNA_LLM_BASE_URL = "https://api.openai.com/v1"
        wa.LUNA_LLM_API_KEY = "token-demo"
        wa.LUNA_LLM_MODEL = "gpt-5.4-pro"
        wa.LUNA_LLM_MODELS = ["gpt-5.4-pro", "gpt-4o"]
        try:
            _, models = _pick_openai_compatible_backend()
        finally:
            (
                wa.LUNA_LLM_BASE_URL,
                wa.LUNA_LLM_API_KEY,
                wa.LUNA_LLM_MODEL,
                wa.LUNA_LLM_MODELS,
            ) = original_values

        self.assertEqual(models, ["gpt-4o"])

    def test_choose_runtime_model_replaces_incompatible_manual_openai_model(self):
        model, meta = _choose_runtime_model(
            ["gpt-5.4-pro", "llm2::deepseek-reasoner"],
            provider="openai_compatible",
            base_url="https://api.openai.com/v1",
            requested_model="gpt-5.4-pro",
            modo_rapido=False,
        )

        self.assertEqual(model, "llm2::deepseek-reasoner")
        self.assertEqual(meta["status"], "incompatible")

    def test_choose_runtime_model_avoids_incompatible_openai_model_during_auto_selection(self):
        model, meta = _choose_runtime_model(
            ["gpt-5.4-pro", "llm2::deepseek-reasoner"],
            provider="openai_compatible",
            base_url="https://api.openai.com/v1",
            modo_rapido=False,
        )

        self.assertEqual(model, "llm2::deepseek-reasoner")
        self.assertEqual(meta["status"], "auto")

    def test_select_plan_context_prefers_model_over_layout_capture(self):
        memory_section = {
            "title": "VIGA VT-E-03",
            "content": "Elemento VT-E-03 de 25x60 cm con 22Ø3/8\" en eje 15.",
            "clues": ["VT-E-03", "25X60 CM", "22Ø3/8\"", "EJE 15"],
            "inventory": {
                "vigas": ["VT-E-03"],
                "columnas": [],
                "losas": [],
                "placas": [],
                "muros": [],
                "zapatas": [],
                "ejes": ["EJE 15"],
                "cortes": [],
                "laminas": [],
                "dimensiones": ["25X60 CM"],
                "aceros": ["22O3/8PULG"],
            },
        }
        plan_sections = [
            {
                "title": "=== CAPTURA LAYOUT E 03 ===",
                "content": "ENCOFRADO Y ACERO EN EJE 16, CORTE C Y D - BLOQUE E",
                "clues": ["EJE 16", "CORTE C"],
                "inventory": {
                    "vigas": [], "columnas": [], "losas": [], "placas": [], "muros": [], "zapatas": [],
                    "ejes": ["EJE 16"], "cortes": ["CORTE C"], "laminas": ["PE-E-03"], "dimensiones": [], "aceros": []
                },
                "section_kind": "captura_layout",
            },
            {
                "title": "=== MODEL TECNICO PRINCIPAL ===",
                "content": "VT-E-03\n25x60 cm\n22Ø3/8\" @0.20m\nEJE 15",
                "clues": ["VT-E-03", "25X60 CM", "22Ø3/8\"", "EJE 15"],
                "inventory": {
                    "vigas": ["VT-E-03"],
                    "columnas": [],
                    "losas": [],
                    "placas": [],
                    "muros": [],
                    "zapatas": [],
                    "ejes": ["EJE 15"],
                    "cortes": [],
                    "laminas": [],
                    "dimensiones": ["25X60 CM"],
                    "aceros": ["22O3/8PULG"],
                },
                "section_kind": "detalle_modelo",
            },
        ]

        result = _select_plan_context(memory_section, plan_sections, max_sections=1)

        self.assertIn("MODEL TECNICO PRINCIPAL", result)
        self.assertNotIn("CAPTURA LAYOUT E 03", result)

    def test_split_text_sections_breaks_paginated_text(self):
        raw = "=== PAGINA 1 ===\nMemoria bloque A\n\n=== PAGINA 2 ===\nVIGA VT-E-03 25x60 cm"

        result = _split_text_sections(raw, "MEMORIA", target_chars=500)

        self.assertEqual(len(result), 2)
        self.assertIn("PAGINA 1", result[0]["title"].upper())
        self.assertIn("PAGINA 2", result[1]["title"].upper())
        self.assertIn("VT-E-03", result[1]["clues"])
        self.assertEqual(result[0]["section_kind"], "pagina_memoria")
        self.assertEqual(result[1]["section_kind"], "pagina_memoria")
        self.assertIn("vigas:", result[1]["inventory_summary"])

    def test_select_relevant_memory_sections_skips_cover_like_pages(self):
        sections = [
            {
                "title": "=== PAGINA 1 ===",
                "content": "MUNICIPALIDAD DISTRITAL DE USICAYOS",
                "clues": [],
                "inventory": {key: [] for key in ["vigas","columnas","losas","placas","muros","zapatas","ejes","cortes","laminas","dimensiones","aceros"]},
                "section_kind": "pagina_memoria",
            },
            {
                "title": "=== PAGINA 18 ===",
                "content": "VIGA VT-E-03 25x50 cm en EJE 15 con 22Ø3/8\"",
                "clues": ["VT-E-03", "25X50 CM", "EJE 15"],
                "inventory": {
                    "vigas": ["VT-E-03"],
                    "columnas": [],
                    "losas": [],
                    "placas": [],
                    "muros": [],
                    "zapatas": [],
                    "ejes": ["EJE 15"],
                    "cortes": [],
                    "laminas": [],
                    "dimensiones": ["25X50 CM"],
                    "aceros": ["22O3/8PULG"],
                },
                "section_kind": "pagina_memoria",
            },
        ]

        result = _select_relevant_memory_sections(sections, 1)

        self.assertEqual(len(result), 1)
        self.assertIn("PAGINA 18", result[0]["title"])

    def test_build_element_pairings_prefers_exact_element_match(self):
        memory_sections = [
            {
                "title": "VIGAS",
                "content": "VIGA VT-E-03 25x60 cm en EJE 15 con 22Ø3/8\"",
                "clues": ["VT-E-03", "25X60 CM", "EJE 15"],
                "inventory": {
                    "vigas": ["VT-E-03"],
                    "columnas": [], "losas": [], "placas": [], "muros": [], "zapatas": [],
                    "ejes": ["EJE 15"], "cortes": [], "laminas": [], "dimensiones": ["25X60 CM"], "aceros": ["22O3/8PULG"]
                },
            }
        ]
        plan_sections = [
            {
                "title": "=== CAPTURA LAYOUT E 03 ===",
                "content": "VT-E-03\n25x60 cm\n22Ø3/8\" @0.20m\nEJE 15",
                "clues": ["VT-E-03", "25X60 CM", "EJE 15"],
                "inventory": {
                    "vigas": ["VT-E-03"],
                    "columnas": [], "losas": [], "placas": [], "muros": [], "zapatas": [],
                    "ejes": ["EJE 15"], "cortes": [], "laminas": ["PE-E-03"], "dimensiones": ["25X60 CM"], "aceros": ["22O3/8PULG"]
                },
                "section_kind": "captura_layout",
            }
        ]

        result = _build_element_pairings(memory_sections, plan_sections, max_pairs=2)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["element"], "VT-E-03")
        self.assertEqual(result[0]["element_type"], "viga")
        self.assertIn("EJE 15", result[0]["context_tokens"])
        self.assertIn("25x60", result[0]["plan_excerpt"].lower())
        self.assertIn("E 03", result[0]["layout_names"])

    def test_build_element_pairings_does_not_promote_axes_or_cuts_to_main_element(self):
        memory_sections = [
            {
                "title": "VIGAS BLOQUE E",
                "content": "VIGA VT-E-03 en EJE 15 y CORTE C1 con 25x60 cm",
                "clues": ["VT-E-03", "EJE 15", "CORTE C1", "25X60 CM"],
                "inventory": {
                    "vigas": ["VT-E-03"],
                    "columnas": [], "losas": [], "placas": [], "muros": [], "zapatas": [],
                    "ejes": ["EJE 15"], "cortes": ["CORTE C1"], "laminas": ["PE-E-03"],
                    "dimensiones": ["25X60 CM"], "aceros": []
                },
            }
        ]
        plan_sections = [
            {
                "title": "=== CAPTURA LAYOUT E 03 ===",
                "content": "VT-E-03\nDETALLE EN EJE 15\nCORTE C1\n25x60 cm",
                "clues": ["VT-E-03", "EJE 15", "CORTE C1", "25X60 CM"],
                "inventory": {
                    "vigas": ["VT-E-03"],
                    "columnas": [], "losas": [], "placas": [], "muros": [], "zapatas": [],
                    "ejes": ["EJE 15"], "cortes": ["CORTE C1"], "laminas": ["PE-E-03"],
                    "dimensiones": ["25X60 CM"], "aceros": []
                },
                "section_kind": "captura_layout",
            }
        ]

        result = _build_element_pairings(memory_sections, plan_sections, max_pairs=4)

        self.assertEqual([pair["element"] for pair in result], ["VT-E-03"])
        self.assertIn("EJE 15", result[0]["context_tokens"])
        self.assertIn("CORTE C1", result[0]["context_tokens"])

    def test_build_element_pairings_skips_ambiguous_column_axis_tokens(self):
        memory_sections = [
            {
                "title": "METRADO DE CARGAS",
                "content": "METRADO DE CARGAS EN MUROS EN EL EJE 16 ENTRE EL EJE C1 y I1",
                "clues": ["EJE 16", "EJE C1", "I1"],
                "inventory": {
                    "vigas": [],
                    "columnas": ["C1"],
                    "losas": [], "placas": [], "muros": ["MURO"], "zapatas": [],
                    "ejes": ["EJE 16", "EJE C1", "EJE I1"],
                    "cortes": [], "laminas": [], "dimensiones": [], "aceros": []
                },
            }
        ]
        plan_sections = [
            {
                "title": "=== LAYOUT E 05 ===",
                "content": "ENCOFRADO Y ACERO EN EJE C1, CORTES F, G, H",
                "clues": ["EJE C1"],
                "inventory": {
                    "vigas": [], "columnas": ["C1"], "losas": [], "placas": [], "muros": [], "zapatas": [],
                    "ejes": ["EJE C1"], "cortes": ["CORTE F"], "laminas": ["PE-E-05"], "dimensiones": [], "aceros": []
                },
                "section_kind": "captura_layout",
            }
        ]

        result = _build_element_pairings(memory_sections, plan_sections, max_pairs=4)

        self.assertNotIn("C1", [pair["element"] for pair in result])

    def test_select_capture_layouts_uses_pairings_and_observations(self):
        pairings = [{"layout_names": ["E 03", "E 04"]}]
        observations = [{"ubicacion": "Layout E 06"}]

        result = _select_capture_layouts(pairings, observations)

        self.assertIn("E 03", result)
        self.assertIn("E 04", result)
        self.assertIn("E 06", result)

    def test_build_pair_evidence_summary_marks_missing_exact_plan_text(self):
        pairing = {
            "element": "VP-E-101",
            "context_tokens": ["EJE 15", "CORTE C1"],
            "value_tokens": ["25X60"],
            "memory_excerpt": "VP-E-101\n25x60\nEJE 15",
            "plan_excerpt": "ENCOFRADO Y ACERO EN EJE 15 Y 17\nCORTE C1\n25x60",
        }

        memory_summary, plan_summary = _build_pair_evidence_summary(pairing)

        self.assertIn("VP-E-101", memory_summary)
        self.assertIn("Hay evidencia relacionada en plano", plan_summary)
        self.assertIn("25x60", plan_summary.lower())

    def test_apply_pairing_context_injects_objective_comprobacion(self):
        pairing = {
            "element": "VP-E-101",
            "memory_excerpt": "VP-E-101\n25x60",
            "plan_excerpt": "EJE 15\n25x50",
            "context_tokens": ["EJE 15"],
            "value_tokens": ["25X60"],
            "location_hint": "E 02",
        }
        observations = [{
            "titulo_ia": "Comparación de elementos",
            "tipo": "incompatibilidad",
            "severidad": "alta",
            "ubicacion": "",
            "elemento": "",
            "memoria_calculo": "",
            "plano_cad": "",
            "resumen_ia": "Existe diferencia de dimensiones.",
            "recomendacion_ia": "",
        }]

        result = _apply_pairing_context(observations, pairing)

        self.assertEqual(result[0]["elemento"], "VP-E-101")
        self.assertEqual(result[0]["ubicacion"], "E 02")
        self.assertIn("Comprobacion:", result[0]["resumen_ia"])
        self.assertIn("en memoria dice", result[0]["resumen_ia"])
        self.assertIn("en plano dice", result[0]["resumen_ia"])

    def test_prepare_final_observations_filters_generic_elements_and_downgrades_weak_matches(self):
        observations = [
            {
                "titulo_ia": "Revision de losa",
                "tipo": "incompatibilidad|error|omision|advertencia|revision",
                "severidad": "alta",
                "ubicacion": "Bloque tecnico",
                "elemento": "LOSA ALIGERADA",
                "estado": "NO CONFORME|OBSERVACION",
                "resumen_ia": "Texto generico",
            },
            {
                "titulo_ia": "Revision de viga",
                "tipo": "incompatibilidad|error|omision|advertencia|revision",
                "severidad": "alta",
                "ubicacion": "E 03",
                "elemento": "Viga V-D-202",
                "estado": "NO CONFORME|OBSERVACION",
                "resumen_ia": "Texto con evidencia parcial",
                "_has_exact_plan_match": False,
            },
        ]

        result = _prepare_final_observations(observations)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["elemento"], "V-D-202")
        self.assertEqual(result[0]["tipo"], "revision")
        self.assertEqual(result[0]["estado"], "OBSERVACION")
        self.assertEqual(result[0]["severidad"], "media")

    def test_prepare_final_observations_professionalizes_short_texts(self):
        observations = [
            {
                "titulo_ia": "Comparación de elementos",
                "tipo": "error",
                "severidad": "alta",
                "ubicacion": "Eje 2 - Corte B",
                "elemento": "V-D-202",
                "estado": "NO CONFORME",
                "memoria_calculo": "V-D-202 25x60 cm",
                "plano_cad": "V-D-202 25x50 cm",
                "resumen_ia": "Detalle",
                "recomendacion_ia": "Corregir",
                "_has_exact_plan_match": True,
            }
        ]

        result = _prepare_final_observations(observations)

        self.assertEqual(len(result), 1)
        self.assertIn("V-D-202", result[0]["titulo_ia"])
        self.assertIn("Comprobacion tecnica", result[0]["resumen_ia"])
        self.assertIn("la memoria consigna", result[0]["resumen_ia"])
        self.assertIn("el plano consigna", result[0]["resumen_ia"])
        self.assertIn("control de calidad", result[0]["resumen_ia"])
        self.assertIn("reemitir memoria y plano", result[0]["recomendacion_ia"].lower())
        self.assertIn("rne", result[0]["recomendacion_ia"].lower())

    def test_enrich_single_document_observations_adds_clean_page_reference(self):
        observations = [
            {
                "titulo_ia": "Incompatibilidad del elemento VS-D-101",
                "tipo": "error",
                "severidad": "alta",
                "ubicacion": "|||||| / Seccion de memoria / Seccion de memoria",
                "elemento": "VS-D-101",
                "estado": "NO CONFORME",
                "memoria_calculo": "25X60 | 15X60",
                "resumen_ia": "Texto repetido. Texto repetido.",
                "recomendacion_ia": "Corregir. Corregir.",
            }
        ]
        sections = [
            {
                "title": "=== PAGINA 25 ===",
                "content": "=== PAGINA 25 ===\nVS-D-101 con seccion 25X60.\nEn otra referencia del mismo elemento figura 15X60.",
            }
        ]

        result = _enrich_single_document_observations(observations, sections, "MEMORIA")

        self.assertEqual(result[0]["pagina_referencia"], "Pagina 25")
        self.assertTrue(result[0]["ubicacion"].startswith("Pagina 25"))
        self.assertNotIn("||||||", result[0]["ubicacion"])
        self.assertEqual(result[0]["resumen_ia"], "Texto repetido.")
        self.assertEqual(result[0]["recomendacion_ia"], "Corregir.")
        self.assertTrue(any("Pagina 25:" in line for line in result[0]["_comment_evidence_lines"]))

    def test_infer_page_reference_from_index_lines(self):
        observation = {
            "titulo_ia": "Inconsistencia en dimensiones de viga VP-B-201",
            "elemento": "VP-B-201",
            "ubicacion": "Figura N° 34 Detalle de acero en vigas",
            "memoria_calculo": "25x60 cm",
        }
        source_text = (
            "INDICE GENERAL\n"
            "Figura N° 33 Resistencia A Cortante Y Torsión Ubicación de la Viga VP-B-201 28\n"
            "Figura N° 34 Detalle de acero en vigas 29\n"
            "Figura N° 35 Ubicación de las placas y columna 30\n"
        )

        result = _infer_page_reference_from_text(observation, source_text, {})

        self.assertEqual(result, "Pagina 29")

    def test_generate_observation_visual_evidences_creates_reference_card(self):
        observation = {
            "titulo_ia": "Incompatibilidad del elemento VS-D-101",
            "elemento": "VS-D-101",
            "ubicacion": "Pagina 25 / VIGAS",
            "_comment_evidence_lines": ["Pagina 25: VS-D-101 con seccion 25X60 y 15X60"],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            output_dir = Path(tmp_dir) / "cards"

            enriched, evidences = generate_observation_visual_evidences(
                None,
                [observation],
                output_dir,
                "MEMORIA",
            )

            self.assertEqual(len(enriched), 1)
            self.assertEqual(len(evidences), 1)
            visual_path = Path(enriched[0]["_visual_evidence_path"])
            self.assertTrue(visual_path.exists())
            self.assertEqual(visual_path.suffix.lower(), ".png")
            self.assertEqual(enriched[0]["_visual_evidence_kind"], "reference_card")

    def test_build_review_markers_extracts_structural_tokens(self):
        observation = {
            "elemento": "Viga V-D-202",
            "ubicacion": "Eje 15",
            "memoria_calculo": "Seccion 25x45 cm en corte C1",
        }

        result = _build_review_markers(observation)

        self.assertIn("V-D-202", result)
        self.assertIn("EJE 15", result)
        self.assertIn("25X45", result)

    def test_build_review_section_markers_splits_locations(self):
        observation = {"ubicacion": "Sección: VIGAS / Segundo Piso"}

        result = _build_review_section_markers(observation)

        self.assertIn("VIGAS", result)
        self.assertIn("SEGUNDO PISO", result)

    def test_locate_comment_anchor_prefers_exact_element_line(self):
        try:
            from docx import Document  # type: ignore[import-untyped]
        except ImportError:
            self.skipTest("python-docx no disponible")

        doc = Document()
        doc.add_paragraph("VIGAS")
        doc.add_paragraph("Tabla con valores")
        doc.add_paragraph("VS-B-201 25x134")
        paragraphs = list(wa._iter_document_paragraphs(doc))
        observation = {
            "elemento": "VS-B-201",
            "ubicacion": "VIGAS",
            "memoria_calculo": "25x134",
        }

        result = _locate_comment_anchor(paragraphs, observation)

        self.assertEqual(result, 2)

    def test_locate_comment_anchor_avoids_index_figure_entries(self):
        try:
            from docx import Document  # type: ignore[import-untyped]
        except ImportError:
            self.skipTest("python-docx no disponible")

        doc = Document()
        doc.add_paragraph("Figura N° 25 Ubicación de la viga (VS-B-201) de sección 25x134cm\t25")
        doc.add_paragraph("Segundo Piso")
        doc.add_paragraph("VIGAS")
        doc.add_paragraph("VP-B-201(25x50), VS-B-201(25x134)")
        paragraphs = list(wa._iter_document_paragraphs(doc))
        observation = {
            "elemento": "VS-B-201",
            "ubicacion": "VIGAS",
            "memoria_calculo": "25x134",
        }

        result = _locate_comment_anchor(paragraphs, observation)

        self.assertEqual(result, 3)

    def test_observation_has_strong_support_requires_real_structural_element(self):
        weak = {
            "elemento": "Dimensiones",
            "ubicacion": "RESUMEN DE CARGAS",
            "resumen_ia": "Compatibilizacion interna de datos de elementos.",
            "tipo": "revision",
            "severidad": "media",
        }
        strong = {
            "elemento": "VS-B-201",
            "ubicacion": "VIGAS",
            "resumen_ia": "Elemento con datos no compatibles dentro de la memoria.",
            "tipo": "error",
            "severidad": "alta",
            "memoria_calculo": "25X134 | 25X120",
        }

        self.assertFalse(_observation_has_strong_support(weak))
        self.assertTrue(_observation_has_strong_support(strong))

    def test_generate_marked_review_docx_bytes_returns_docx_for_review(self):
        try:
            from docx import Document  # type: ignore[import-untyped]
        except ImportError:
            self.skipTest("python-docx no disponible")

        with tempfile.TemporaryDirectory() as tmp_dir:
            source = Path(tmp_dir) / "memoria.docx"
            doc = Document()
            doc.add_paragraph("VIGA V-D-202 de 25x45 cm en EJE 15.")
            doc.save(source)

            result = generate_marked_review_docx_bytes(
                source,
                [
                    {
                        "titulo_ia": "Elemento con datos no compatibles dentro de la memoria",
                        "elemento": "V-D-202",
                        "ubicacion": "VIGAS",
                        "memoria_calculo": "25x45 | 25x50",
                        "tipo": "error",
                        "severidad": "alta",
                        "resumen_ia": "El elemento V-D-202 aparece con dimensiones no compatibles dentro de la memoria.",
                        "recomendacion_ia": "Confirmar en memoria.",
                    }
                ],
            )

            self.assertIsNotNone(result)
            self.assertGreater(len(result), 1000)
            with zipfile.ZipFile(io.BytesIO(result)) as reviewed:
                self.assertIn("word/comments.xml", reviewed.namelist())
                document_xml = reviewed.read("word/document.xml").decode("utf-8", errors="ignore")
                comments_xml = reviewed.read("word/comments.xml").decode("utf-8", errors="ignore")
                self.assertIn("commentReference", document_xml)
                self.assertIn("Correccion requerida:", comments_xml)

    def test_build_single_document_fallback_observations_uses_specific_elements(self):
        sections = [
            {
                "title": "VIGAS NIVEL 1",
                "inventory": {
                    "vigas": ["VP-B-101", "VS-B-101"],
                    "columnas": [],
                    "zapatas": [],
                    "losas": [],
                    "placas": [],
                    "muros": [],
                    "ejes": [],
                    "cortes": [],
                    "laminas": [],
                    "dimensiones": ["25X70"],
                    "aceros": [],
                },
            }
        ]

        result = _build_single_document_fallback_observations(sections, "MEMORIA")

        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["elemento"], "VP-B-101")
        self.assertEqual(result[0]["tipo"], "revision")

    def test_build_memory_internal_consistency_observations_flags_ambiguous_mapping(self):
        sections = [
            {
                "title": "VIGAS - Segundo Piso",
                "inventory": {
                    "vigas": ["VP-B-101", "VS-B-101", "VS-B-102"],
                    "columnas": [],
                    "zapatas": [],
                    "losas": [],
                    "placas": [],
                    "muros": [],
                    "ejes": [],
                    "cortes": [],
                    "laminas": [],
                    "dimensiones": ["25X70", "25X50", "25X40"],
                    "aceros": [],
                },
                "content": "VP-B-101, VS-B-101, VS-B-102 con dimensiones 25x70, 25x50 y 25x40",
            }
        ]

        result = _build_memory_internal_consistency_observations(sections)

        self.assertEqual(result, [])

    def test_is_technical_observation_rejects_generic_comment(self):
        obs = {
            "titulo_ia": "Falta de claridad",
            "elemento": "Unidades ambiguas",
            "ubicacion": "Bloque D",
            "resumen_ia": "Todo dice bloque d.",
            "recomendacion_ia": "Revisar.",
        }

        self.assertFalse(_is_technical_observation(obs))

    def test_prepare_final_observations_drops_generic_nontechnical_items(self):
        items = [
            {
                "titulo_ia": "Falta de claridad",
                "tipo": "error",
                "severidad": "media",
                "ubicacion": "Bloque D",
                "elemento": "Unidades ambiguas",
                "estado": "OBSERVACION",
                "resumen_ia": "Todo dice bloque d.",
                "recomendacion_ia": "Revisar.",
            },
            {
                "titulo_ia": "Incompatibilidad del elemento VS-B-201",
                "tipo": "error",
                "severidad": "alta",
                "ubicacion": "VIGAS",
                "elemento": "VS-B-201",
                "estado": "NO CONFORME",
                "memoria_calculo": "25X134 | 25X45",
                "resumen_ia": "El elemento VS-B-201 aparece con dos dimensiones distintas dentro de la memoria: 25X134 y 25X45.",
                "recomendacion_ia": "Unificar la seccion valida del elemento en todo el documento.",
            },
        ]

        result = _prepare_final_observations(items)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["elemento"], "VS-B-201")

    def test_build_memory_internal_consistency_observations_describes_dimension_conflict(self):
        sections = [
            {
                "title": "VIGAS - Segundo Piso",
                "inventory": {
                    "vigas": ["VS-B-201"],
                    "columnas": [],
                    "zapatas": [],
                    "losas": [],
                    "placas": [],
                    "muros": [],
                    "ejes": [],
                    "cortes": [],
                    "laminas": [],
                    "dimensiones": ["25X134"],
                    "aceros": [],
                },
                "content": "En segundo piso se desarrolla la viga VS-B-201 con seccion 25x134.",
            },
            {
                "title": "VIGAS - Techo",
                "inventory": {
                    "vigas": ["VS-B-201"],
                    "columnas": [],
                    "zapatas": [],
                    "losas": [],
                    "placas": [],
                    "muros": [],
                    "ejes": [],
                    "cortes": [],
                    "laminas": [],
                    "dimensiones": ["25X45"],
                    "aceros": [],
                },
                "content": "En techo figura la viga VS-B-201 con seccion 25x45.",
            },
        ]

        result = _build_memory_internal_consistency_observations(sections)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["titulo_ia"], "Incompatibilidad del elemento VS-B-201")
        self.assertIn("25X134", result[0]["resumen_ia"])
        self.assertIn("25X45", result[0]["resumen_ia"])
        self.assertIn("unificar", result[0]["recomendacion_ia"].lower())
        self.assertEqual(
            result[0]["_comment_evidence_lines"],
            [
                "En VIGAS - Segundo Piso: VS-B-201 (25X134)",
                "En VIGAS - Techo: VS-B-201 (25X45)",
            ],
        )

    def test_build_memory_internal_consistency_observations_uses_page_locations_when_available(self):
        sections = [
            {
                "title": "=== PAGINA 12 ===",
                "inventory": {
                    "vigas": ["V-B-202"],
                    "columnas": [],
                    "zapatas": [],
                    "losas": [],
                    "placas": [],
                    "muros": [],
                    "ejes": [],
                    "cortes": [],
                    "laminas": [],
                    "dimensiones": ["25X45"],
                    "aceros": [],
                },
                "content": "=== PAGINA 12 ===\nEn segundo piso figura la viga V-B-202 con seccion 25x45.",
            },
            {
                "title": "=== PAGINA 19 ===",
                "inventory": {
                    "vigas": ["V-B-202"],
                    "columnas": [],
                    "zapatas": [],
                    "losas": [],
                    "placas": [],
                    "muros": [],
                    "ejes": [],
                    "cortes": [],
                    "laminas": [],
                    "dimensiones": ["25X40"],
                    "aceros": [],
                },
                "content": "=== PAGINA 19 ===\nEn techo figura la viga V-B-202 con seccion 25x40.",
            },
        ]

        result = _build_memory_internal_consistency_observations(sections)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["ubicacion"], "Pagina 12 / Pagina 19")

    def test_build_word_comment_text_uses_technical_comment_style(self):
        observation = {
            "titulo_ia": "Incompatibilidad del elemento VS-B-201",
            "resumen_ia": "En la memoria estructural revisada, el elemento VS-B-201 aparece con dimensiones distintas dentro del mismo documento.",
            "_comment_evidence_lines": [
                "En VIGAS - Segundo Piso: VS-B-201 (25X134)",
                "En VIGAS - Techo: VS-B-201 (25X45)",
            ],
            "_comment_closing_text": "Luego, en el desarrollo del documento, VS-B-201 debe mantener una sola seccion valida y trazable.",
            "recomendacion_ia": "Error de compatibilizacion interna. Se debe unificar la denominacion, seccion, nivel y detalle/plano de referencia del elemento.",
        }

        result = _build_word_comment_text(observation, 1)

        self.assertIn("Comentario IA 1: Incompatibilidad del elemento VS-B-201", result)
        self.assertIn("Estado: OBSERVACION", result)
        self.assertIn("- En VIGAS - Segundo Piso: VS-B-201 (25X134)", result)
        self.assertIn("Correccion requerida:", result)
        self.assertIn("Se debe unificar la denominacion", result)

    def test_build_observation_report_sections_returns_report_style_fields(self):
        observation = {
            "titulo_ia": "Incompatibilidad del elemento VS-B-201",
            "elemento": "VS-B-201",
            "ubicacion": "VIGAS",
            "estado": "NO CONFORME",
            "memoria_calculo": "VS-B-201 (25X134)",
            "plano_cad": "VS-B-201 (25X45)",
            "resumen_ia": "El elemento presenta dos secciones distintas.",
            "recomendacion_ia": "Unificar la sección válida.",
        }

        result = _build_observation_report_sections(observation)

        self.assertEqual(result["title"], "Incompatibilidad del elemento VS-B-201")
        self.assertEqual(result["element"], "VS-B-201")
        self.assertEqual(result["status"], "NO CONFORME")
        self.assertEqual(result["memory"], "VS-B-201 (25X134)")
        self.assertEqual(result["plan"], "VS-B-201 (25X45)")


class JobArchiveTests(unittest.TestCase):
    def test_persist_job_outputs_writes_observations_and_session_snapshot(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            tmp_root = Path(tmp_dir)
            original_db_path = wa.DB_PATH
            original_job_archive_root = wa.JOB_ARCHIVE_ROOT
            try:
                wa.DB_PATH = tmp_root / "data" / "luna_ia.db"
                wa.JOB_ARCHIVE_ROOT = tmp_root / "data" / "jobs"
                wa._init_db()

                with sqlite3.connect(wa.DB_PATH) as conn:
                    conn.execute(
                        """INSERT INTO sesiones
                        (id, nombre, archivo_plano, archivo_memoria, ruta_plano, ruta_memoria, estado, fecha_inicio, fecha_fin, total_obs, modelo, progreso, estado_texto, log_texto, evidencias_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            "job123",
                            "Proyecto Demo",
                            "plano.dwg",
                            "memoria.docx",
                            json.dumps(["c:/archivos/plano.dwg"]),
                            json.dumps(["c:/archivos/memoria.docx"]),
                            "completado",
                            "2026-04-11T10:00:00",
                            "2026-04-11T10:15:00",
                            1,
                            "llama3.2:latest",
                            100,
                            "Completado",
                            "Pipeline OK",
                            json.dumps([{"kind": "autocad", "path": "evidencia.png"}]),
                        ),
                    )
                    conn.commit()

                observations = [
                    {
                        "titulo_ia": "Observacion 1",
                        "tipo": "incompatibilidad",
                        "severidad": "alta",
                        "ubicacion": "E 02",
                        "elemento": "VP-E-101",
                        "memoria_calculo": "25x60",
                        "plano_cad": "25x50",
                        "estado": "NO CONFORME",
                        "resumen_ia": "Comprobacion: en memoria dice 25x60; en plano dice 25x50.",
                        "recomendacion_ia": "Corregir.",
                    }
                ]

                _persist_job_outputs("job123", observations)

                outputs_dir = wa.JOB_ARCHIVE_ROOT / "job123" / "outputs"
                self.assertTrue((outputs_dir / "observaciones.json").exists())
                self.assertTrue((outputs_dir / "session_snapshot.json").exists())

                saved_observations = json.loads((outputs_dir / "observaciones.json").read_text(encoding="utf-8"))
                saved_snapshot = json.loads((outputs_dir / "session_snapshot.json").read_text(encoding="utf-8"))

                self.assertEqual(saved_observations[0]["elemento"], "VP-E-101")
                self.assertEqual(saved_snapshot["session"]["nombre"], "Proyecto Demo")
                self.assertEqual(saved_snapshot["session"]["modelo"], "llama3.2:latest")
                self.assertEqual(saved_snapshot["observations_count"], 1)
            finally:
                wa.DB_PATH = original_db_path
                wa.JOB_ARCHIVE_ROOT = original_job_archive_root


class SelectedReviewContextTests(unittest.TestCase):
    def test_load_selected_review_context_reads_manifest_json_paths(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            tmp_root = Path(tmp_dir)
            original_job_archive_root = wa.JOB_ARCHIVE_ROOT
            try:
                wa.JOB_ARCHIVE_ROOT = tmp_root / "data" / "jobs"
                job_dir = wa.JOB_ARCHIVE_ROOT / "job-selected"
                job_dir.mkdir(parents=True, exist_ok=True)

                selected_memory_json = tmp_root / "selected_memory_review.json"
                selected_plan_json = tmp_root / "selected_plan_review.json"
                selected_memory_json.write_text(
                    json.dumps({"summary": "Memoria previa", "observations": [{"elemento": "C-101"}]}, ensure_ascii=False),
                    encoding="utf-8",
                )
                selected_plan_json.write_text(
                    json.dumps({"summary": "Plano previo", "observations": [{"elemento": "C-101"}]}, ensure_ascii=False),
                    encoding="utf-8",
                )
                (job_dir / "manifest.json").write_text(
                    json.dumps(
                        {
                            "selected_review_inputs": {
                                "word_review_json": str(selected_memory_json),
                                "cad_review_json": str(selected_plan_json),
                                "word_run_id": "run-word-123456",
                                "cad_run_id": "run-cad-654321",
                            }
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )

                contexts, memory_review, plan_review = wa._load_selected_review_context("job-selected")

                self.assertEqual(len(contexts), 2)
                self.assertEqual(memory_review["summary"], "Memoria previa")
                self.assertEqual(plan_review["summary"], "Plano previo")
                self.assertTrue(contexts[0]["label"].startswith("Memoria seleccionada"))
                self.assertTrue(contexts[1]["label"].startswith("Planos seleccionados"))
            finally:
                wa.JOB_ARCHIVE_ROOT = original_job_archive_root


if __name__ == "__main__":
    unittest.main()
