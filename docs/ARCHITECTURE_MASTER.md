# LUNA Master Architecture

## Vision

LUNA must evolve from a mixed monolith into a technical review platform with:

- thin UI
- orchestration API
- stage workers
- operational database
- reading knowledge base
- learning database
- traceable artifacts

The goal is not just to "use AI", but to build a system that can outperform a single human reviewer in:

- consistency
- memory
- traceability
- speed
- repeatability

## Core principle

There must be a single source of truth for analysis execution:

- PostgreSQL: jobs, stages, blocks, events, artifacts metadata
- Redis: queue and short-lived execution coordination
- Storage: uploaded files and generated artifacts

Avoid using multiple independent sources for the same job state.

## Product layers

### 1. UI layer

Package: `app_ui/` or current `app/`

Responsibilities:

- login
- project navigation
- block navigation
- upload and download
- progress display
- operator feedback

The UI must never own the business logic of analysis execution.

### 2. API layer

Package: `app_api/`

Responsibilities:

- create projects and blocks
- register uploaded files
- create jobs
- create job stages
- expose progress and event streams
- expose artifacts
- register human feedback
- trigger training dataset generation

### 3. Worker layer

Package: `workers/`

Stage workers:

- memory_extract
- memory_review
- plan_extract
- plan_review
- compare_review
- quality_gate
- final_report

Each stage must be independently retryable.

### 4. Knowledge layer

Package: `knowledge/`

Responsibilities:

- ingest approved technical material
- chunk content
- generate embeddings
- retrieve relevant context by stage

This is the reading memory of the system.

### 5. Training layer

Package: `training/`

Responsibilities:

- collect approved human feedback
- build curated datasets
- evaluate prompts and model routing
- prepare future fine-tuning or specialized classifiers

This is the learning memory of the system.

## Stage pipeline

1. memory_extract
2. memory_review
3. plan_extract
4. plan_review
5. compare_review
6. quality_gate
7. final_report

### Execution rules

- `memory_extract` and `plan_extract` may run in parallel
- `memory_review` depends on `memory_extract`
- `plan_review` depends on `plan_extract`
- `compare_review` depends on both review stages
- `quality_gate` depends on compare stage
- `final_report` depends on quality gate

## Data model

### Operational database

- users
- session_tokens
- projects
- analysis_blocks
- analysis_files
- analysis_jobs
- analysis_job_stages
- analysis_artifacts
- analysis_events
- analysis_llm_runs

### Knowledge database

- knowledge_documents
- knowledge_chunks
- knowledge_feedback_links
- knowledge_tags
- knowledge_versions

Use PostgreSQL + pgvector in the first production-ready version.

### Learning database

- feedback_reviews
- feedback_labels
- training_examples
- training_datasets
- prompt_versions
- model_evaluations

## Storage model

All heavy files should be stored once and referenced by path or artifact id.

Suggested layout:

```text
storage/
  uploads/project_<id>/block_<id>/
  artifacts/job_<id>/<stage_name>/
  reports/
  evidences/
  knowledge_docs/
```

## Model policy

- DeepSeek Reasoner:
  - memory_review
  - plan_review
- GPT-5.4 Pro:
  - compare_review
  - quality_gate
  - final_report

## Migration order

1. move analysis jobs from SQLite to PostgreSQL
2. add Redis queue
3. convert single worker into stage orchestrator
4. split workers by stage
5. add knowledge ingestion and retrieval
6. add feedback and training datasets

## Non-negotiable rules

1. The UI must not own analysis execution state.
2. A stage may be retried independently.
3. Uploaded files must not be copied across services by HTTP.
4. Stage outputs must be explicit artifacts.
5. Human-approved corrections are the only source for learning datasets.

## Implemented foundation

Current repository structure for the migration:

- `app/main.py`
  - current Streamlit entrypoint
- `app/core/`
  - frontend-safe auth, projects, API clients and jobs clients
- `app/views/`
  - UI slices already separated from the old monolith
- `app_api/`
  - API v2 for projects, blocks, files, jobs, knowledge, feedback and training
- `domain/`
  - stage graph and model routing policy
- `workers/`
  - stage workers, one process per pipeline stage
- `infra/sql/001_analysis_platform.sql`
  - operational schema for blocks, jobs, stages, artifacts, knowledge and learning
- `docker-compose.yml`
  - base stack with app, current backend, PostgreSQL, Redis and API v2
- `docker-compose.platform.yml`
  - optional worker layer enabled with profile `platform-workers`
