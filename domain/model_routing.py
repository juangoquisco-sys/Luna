from __future__ import annotations

from dataclasses import dataclass

from domain.enums import (
    STAGE_COMPARE_REVIEW,
    STAGE_FINAL_REPORT,
    STAGE_MEMORY_EXTRACT,
    STAGE_MEMORY_REVIEW,
    STAGE_PLAN_EXTRACT,
    STAGE_PLAN_REVIEW,
    STAGE_QUALITY_GATE,
)


@dataclass(frozen=True)
class StageModelPolicy:
    provider: str
    model_name: str
    purpose: str


STAGE_MODEL_POLICY = {
    STAGE_MEMORY_EXTRACT: StageModelPolicy("system", "doc-parser", "extraccion estructurada de memoria"),
    STAGE_MEMORY_REVIEW: StageModelPolicy("deepseek", "deepseek-reasoner", "revision tecnica profunda de memoria"),
    STAGE_PLAN_EXTRACT: StageModelPolicy("system", "cad-parser", "extraccion estructurada de planos"),
    STAGE_PLAN_REVIEW: StageModelPolicy("deepseek", "deepseek-reasoner", "revision tecnica profunda de planos"),
    STAGE_COMPARE_REVIEW: StageModelPolicy("openai", "gpt-4o", "compatibilizacion visual cruzada de memoria y planos"),
    STAGE_QUALITY_GATE: StageModelPolicy("openai", "gpt-5.4-pro", "validacion final y control de calidad"),
    STAGE_FINAL_REPORT: StageModelPolicy("openai", "gpt-5.4-pro", "redaccion final del reporte profesional"),
}


def policy_for_stage(stage_name: str) -> StageModelPolicy:
    return STAGE_MODEL_POLICY[stage_name]


def build_model_policy_map() -> dict[str, dict[str, str]]:
    return {
        stage_name: {
            "provider": policy.provider,
            "model_name": policy.model_name,
            "purpose": policy.purpose,
        }
        for stage_name, policy in STAGE_MODEL_POLICY.items()
    }
