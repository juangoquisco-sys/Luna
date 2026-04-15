FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /opt/luna

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl iputils-ping smbclient tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY luna ./luna
COPY app ./app
COPY app_api ./app_api
COPY domain ./domain
COPY workers ./workers
COPY infra ./infra
COPY knowledge ./knowledge
COPY training ./training
COPY docs ./docs
COPY scripts ./scripts
COPY pc_activity_agent.py network_ingest.py ./

RUN mkdir -p /opt/luna/data /opt/luna/storage

EXPOSE 8502
WORKDIR /opt/luna/app

CMD ["streamlit", "run", "main.py", "--server.port=8502", "--server.address=0.0.0.0", "--server.headless=true"]
