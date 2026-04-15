# LUNA Phase 2 Runtime

## Objetivo

Fase 2 introduce una ejecucion por etapas reales usando:

- PostgreSQL como base maestra de jobs, stages y artifacts
- Redis como cola de despacho
- Orchestrator para encolar etapas listas
- Workers dedicados por etapa
- Compatibilidad con el flujo legado mediante `LUNA_PIPELINE_MODE`

## Modos de ejecucion

- `LUNA_PIPELINE_MODE=legacy`
  - mantiene el `background_worker` monolitico actual
  - sigue sincronizando el job a PostgreSQL

- `LUNA_PIPELINE_MODE=platform`
  - el analisis se despacha por Redis
  - el orchestrator distribuye etapas listas
  - los workers procesan memoria, planos y compatibilizacion por separado

## Servicios

Base:

- `luna_db`
- `luna_redis`
- `luna_next_api`
- `luna_api`
- `luna_app`

Workers por etapa:

- `luna_orchestrator`
- `luna_worker_memory_extract`
- `luna_worker_memory_review`
- `luna_worker_plan_extract`
- `luna_worker_plan_review`
- `luna_worker_compare`
- `luna_worker_quality`
- `luna_worker_finalize`

## Arranque sugerido

1. Base principal:

```powershell
docker compose up -d luna_db luna_redis luna_next_api luna_api luna_app
```

2. Workers de plataforma:

```powershell
docker compose -f docker-compose.yml -f docker-compose.platform.yml --profile platform-workers up -d
```

3. Activar modo plataforma:

```powershell
$env:LUNA_PIPELINE_MODE="platform"
```

En Docker, este valor puede fijarse en `.env` o como variable de entorno del servicio.

## Flujo operativo

1. Se crea el job
2. Se registran stages en PostgreSQL
3. El dispatcher encola `memory_extract` y `plan_extract`
4. Los workers completan cada etapa
5. Al terminar una etapa, se encolan las dependientes
6. `final_report` consolida el resultado del pipeline

## Estado actual

Esta Fase 2 ya deja lista la orquestacion, la cola y el contrato de artifacts.
La siguiente extraccion natural es mover la logica pesada del worker monolitico hacia handlers especializados por etapa.
