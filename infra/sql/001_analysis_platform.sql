CREATE TABLE IF NOT EXISTS analysis_blocks (
    id BIGSERIAL PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES proyectos(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    active_job_id UUID NULL,
    created_by TEXT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    updated_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_analysis_blocks_project_id
    ON analysis_blocks(project_id);

CREATE UNIQUE INDEX IF NOT EXISTS ux_analysis_blocks_project_name
    ON analysis_blocks(project_id, lower(name));

CREATE TABLE IF NOT EXISTS analysis_files (
    id BIGSERIAL PRIMARY KEY,
    block_id BIGINT NOT NULL REFERENCES analysis_blocks(id) ON DELETE CASCADE,
    file_kind TEXT NOT NULL,
    original_name TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    mime_type TEXT NULL,
    checksum TEXT NULL,
    size_bytes BIGINT NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_analysis_files_block_id
    ON analysis_files(block_id);

CREATE TABLE IF NOT EXISTS analysis_jobs (
    id UUID PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES proyectos(id) ON DELETE CASCADE,
    block_id BIGINT NOT NULL REFERENCES analysis_blocks(id) ON DELETE CASCADE,
    requested_by TEXT NULL,
    job_type TEXT NOT NULL DEFAULT 'full_review',
    status TEXT NOT NULL DEFAULT 'pending',
    current_stage TEXT NULL,
    progress_total INTEGER NOT NULL DEFAULT 0,
    error_text TEXT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    started_at TIMESTAMP NULL,
    finished_at TIMESTAMP NULL
);

CREATE INDEX IF NOT EXISTS ix_analysis_jobs_project_id
    ON analysis_jobs(project_id);

CREATE INDEX IF NOT EXISTS ix_analysis_jobs_block_id
    ON analysis_jobs(block_id);

CREATE TABLE IF NOT EXISTS analysis_job_stages (
    id BIGSERIAL PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES analysis_jobs(id) ON DELETE CASCADE,
    stage_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    progress INTEGER NOT NULL DEFAULT 0,
    progress_start INTEGER NOT NULL DEFAULT 0,
    progress_end INTEGER NOT NULL DEFAULT 100,
    queue_name TEXT NULL,
    worker_name TEXT NULL,
    retry_count INTEGER NOT NULL DEFAULT 0,
    input_artifact_id BIGINT NULL,
    output_artifact_id BIGINT NULL,
    log_text TEXT NULL,
    started_at TIMESTAMP NULL,
    finished_at TIMESTAMP NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_analysis_job_stages_job_stage
    ON analysis_job_stages(job_id, stage_name);

CREATE TABLE IF NOT EXISTS analysis_artifacts (
    id BIGSERIAL PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES analysis_jobs(id) ON DELETE CASCADE,
    block_id BIGINT NOT NULL REFERENCES analysis_blocks(id) ON DELETE CASCADE,
    stage_name TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    path TEXT NOT NULL,
    mime_type TEXT NULL,
    checksum TEXT NULL,
    size_bytes BIGINT NOT NULL DEFAULT 0,
    meta_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_analysis_artifacts_job_id
    ON analysis_artifacts(job_id);

CREATE TABLE IF NOT EXISTS analysis_events (
    id BIGSERIAL PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES analysis_jobs(id) ON DELETE CASCADE,
    stage_name TEXT NULL,
    level TEXT NOT NULL DEFAULT 'info',
    message TEXT NOT NULL,
    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_analysis_events_job_id
    ON analysis_events(job_id);

CREATE TABLE IF NOT EXISTS analysis_llm_runs (
    id BIGSERIAL PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES analysis_jobs(id) ON DELETE CASCADE,
    stage_name TEXT NOT NULL,
    provider TEXT NOT NULL,
    model_name TEXT NOT NULL,
    prompt_version TEXT NULL,
    input_tokens INTEGER NULL,
    output_tokens INTEGER NULL,
    latency_ms INTEGER NULL,
    status TEXT NOT NULL DEFAULT 'completed',
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS knowledge_documents (
    id BIGSERIAL PRIMARY KEY,
    project_id INTEGER NULL REFERENCES proyectos(id) ON DELETE SET NULL,
    block_id BIGINT NULL REFERENCES analysis_blocks(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_path TEXT NOT NULL,
    approved BOOLEAN NOT NULL DEFAULT FALSE,
    version_label TEXT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS knowledge_versions (
    id BIGSERIAL PRIMARY KEY,
    document_id BIGINT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
    version_label TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS knowledge_tags (
    id BIGSERIAL PRIMARY KEY,
    document_id BIGINT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
    tag_name TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id BIGSERIAL PRIMARY KEY,
    document_id BIGINT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    page_ref TEXT NULL,
    section_ref TEXT NULL,
    content TEXT NOT NULL,
    tokens_estimate INTEGER NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS knowledge_embeddings (
    id BIGSERIAL PRIMARY KEY,
    chunk_id BIGINT NOT NULL REFERENCES knowledge_chunks(id) ON DELETE CASCADE,
    embedding_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    embedding_dimensions INTEGER NULL,
    model_name TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS feedback_reviews (
    id BIGSERIAL PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES analysis_jobs(id) ON DELETE CASCADE,
    stage_name TEXT NOT NULL,
    reviewer_user TEXT NOT NULL,
    accepted BOOLEAN NOT NULL DEFAULT FALSE,
    score NUMERIC(5,2) NULL,
    notes TEXT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS feedback_labels (
    id BIGSERIAL PRIMARY KEY,
    feedback_review_id BIGINT NOT NULL REFERENCES feedback_reviews(id) ON DELETE CASCADE,
    label_key TEXT NOT NULL,
    label_value TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS knowledge_feedback_links (
    id BIGSERIAL PRIMARY KEY,
    feedback_review_id BIGINT NOT NULL REFERENCES feedback_reviews(id) ON DELETE CASCADE,
    knowledge_document_id BIGINT NULL REFERENCES knowledge_documents(id) ON DELETE SET NULL,
    knowledge_chunk_id BIGINT NULL REFERENCES knowledge_chunks(id) ON DELETE SET NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS training_examples (
    id BIGSERIAL PRIMARY KEY,
    source_job_id UUID NOT NULL REFERENCES analysis_jobs(id) ON DELETE CASCADE,
    stage_name TEXT NOT NULL,
    input_text TEXT NOT NULL,
    retrieved_context TEXT NULL,
    model_output TEXT NULL,
    corrected_output TEXT NULL,
    label_quality TEXT NOT NULL DEFAULT 'unreviewed',
    approved_for_training BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS training_datasets (
    id BIGSERIAL PRIMARY KEY,
    dataset_name TEXT NOT NULL,
    dataset_scope TEXT NOT NULL DEFAULT 'stage',
    stage_name TEXT NULL,
    examples_count INTEGER NOT NULL DEFAULT 0,
    exported_path TEXT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS prompt_versions (
    id BIGSERIAL PRIMARY KEY,
    stage_name TEXT NOT NULL,
    provider TEXT NOT NULL,
    model_name TEXT NOT NULL,
    version_label TEXT NOT NULL,
    prompt_body TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS model_evaluations (
    id BIGSERIAL PRIMARY KEY,
    stage_name TEXT NOT NULL,
    provider TEXT NOT NULL,
    model_name TEXT NOT NULL,
    prompt_version TEXT NULL,
    dataset_id BIGINT NULL REFERENCES training_datasets(id) ON DELETE SET NULL,
    score NUMERIC(6,3) NULL,
    latency_ms INTEGER NULL,
    notes TEXT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);
