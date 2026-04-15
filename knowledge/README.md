# LUNA Knowledge Layer

This layer stores technical reading memory for the analysis engine.

Suggested responsibilities:

- ingest approved technical documents
- split content into chunks
- persist embeddings
- retrieve context by stage
- connect approved historical observations with current reviews

Recommended first backend:

- PostgreSQL + pgvector
