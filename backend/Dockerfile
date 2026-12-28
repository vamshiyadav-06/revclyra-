# Backend API image: FastAPI + uvicorn on Python 3.12. Used by docker-compose.prod.yml (see DEPLOYMENT.md).
# Build context is the repository root:
#   docker build -f backend/Dockerfile -t sap-brim-backend .
# Configuration comes from environment variables (docker compose passes the root .env); no .env file is
# copied into the image (.dockerignore).
FROM python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/opt/hf-cache

# Runtime libraries for the OCR (OpenCV / ONNX Runtime) and PyTorch wheels, plus LibreOffice Writer (headless,
# no GUI) for the PDF previews of generated Word documents (services/document_preview.py) with fonts metric-
# compatible with Calibri, Arial and Times so the preview keeps the Word layout. tini runs as PID 1 (ENTRYPOINT
# below) to reap the helper processes LibreOffice orphans (gpgconf, gpg, soffice.bin after a timeout kill);
# uvicorn as PID 1 never reaps them, so each conversion left about five zombies counting against pids_limit.
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends libglib2.0-0t64 libgomp1 libseccomp2 tini \
      libreoffice-writer-nogui fonts-crosextra-carlito fonts-liberation2 fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Reproducible install: backend/requirements.lock pins every package (Linux, Python 3.12) with hashes and
# uses the CPU-only PyTorch build (the CUDA build adds several GB; the backend never uses a GPU).
# Regenerate after changing backend/requirements.txt (see DEPLOYMENT.md, section 9 "Dependencies").
RUN pip install --upgrade "pip>=26.2"
COPY backend/requirements.lock backend/requirements.lock
# Security-patched builds not on PyPI (Pillow with the CVE-2026-137940 fix; recipe in backend/vendor/pillow/).
COPY backend/vendor/wheels/ backend/vendor/wheels/
RUN pip install --require-hashes --no-deps --only-binary :all: --find-links backend/vendor/wheels \
      --extra-index-url https://download.pytorch.org/whl/cpu -r backend/requirements.lock \
 && pip check

# Bake the models into the image so containers start without downloading them and the unprivileged user
# never has to write into site-packages:
# - the base embedding model and, unless it is minilm, the dense retrieval profile, each at its pinned
#   revision with only the manifest-listed files, every file SHA-256 verified (the build fails otherwise);
# - RapidOCR's ONNX models (image and scanned-PDF text), which it otherwise fetches into its package folder.
ARG EMBEDDING_MODEL=sentence-transformers/all-MiniLM-L6-v2
ARG RAG_DENSE_EMBEDDING_PROFILE=minilm
ARG HF_HUB_DISABLE_XET=0
COPY backend/app/services/embedding_model_loader.py backend/app/services/embedding_profiles.py /tmp/embedding/
COPY backend/app/services/model_manifests/ /tmp/embedding/model_manifests/
COPY backend/scripts/bake_embedding_models.py /tmp/embedding/
RUN HF_HUB_DISABLE_XET="$HF_HUB_DISABLE_XET" PYTHONPATH=/tmp/embedding python /tmp/embedding/bake_embedding_models.py "$EMBEDDING_MODEL" "$RAG_DENSE_EMBEDDING_PROFILE" \
 && python -c "from rapidocr import RapidOCR; RapidOCR()" \
 && rm -rf /tmp/embedding \
 && chmod -R a+rX,go-w "$HF_HOME"
# The baked models are the only Hugging Face downloads the backend needs; skip the hub check at start.
# Changing EMBEDDING_MODEL or RAG_DENSE_EMBEDDING_PROFILE therefore needs an image rebuild
# (`docker compose ... up -d --build`). Candidate activation remains an operator-controlled decision.
ENV HF_HUB_OFFLINE=1

COPY backend/ backend/

# Unprivileged user. APP_UID should own ./knowledge_base on the host (bind-mounted for admin uploads);
# 1000 is the first user on most Linux servers. Check with `id -u`.
ARG APP_UID=1000
RUN useradd --uid "$APP_UID" --user-group --home-dir /app --no-create-home --shell /usr/sbin/nologin app \
 && mkdir -p /app/knowledge_base/documents /app/generated_files /app/evaluation_results \
 && chown -R app:app /app/knowledge_base /app/generated_files /app/evaluation_results
USER app

EXPOSE 8000

# /health answers over plain HTTP even with ENVIRONMENT=production (it reveals nothing).
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=4).status == 200 else 1)"

# Apply database migrations, then serve. One worker: rate limits, login lockout and answers that keep
# generating after the browser leaves are tracked per process (see DEPLOYMENT.md before scaling out).
# Set RUN_MIGRATIONS_ON_START=false to run `python -m alembic -c backend/alembic.ini upgrade head` yourself.
# tini (PID 1) forwards SIGTERM to the command and reaps orphaned processes; the ingest-worker's command override
# runs under it too. uvicorn re-raises SIGTERM after its graceful shutdown, which ends it with 143 once it is not
# PID 1; -e 143 reports that clean stop as exit code 0, as before.
ENTRYPOINT ["/usr/bin/tini", "-e", "143", "--"]
CMD ["sh", "-c", "if [ \"${RUN_MIGRATIONS_ON_START:-true}\" = \"true\" ]; then python -m alembic -c backend/alembic.ini upgrade head; fi && exec python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --workers 1 --timeout-graceful-shutdown 30"]
