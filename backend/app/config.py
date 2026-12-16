import hashlib
import os
import tempfile
from pathlib import Path
from urllib.parse import urlparse
from pydantic import Field, PositiveInt
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
BASE_DIR = Path(__file__).resolve().parent.parent

class Settings(BaseSettings):
    # App
    PROJECT_NAME: str = "SAP Knowledge Assistant"
    API_V1_STR: str = "/api"
    DEBUG: bool = False

    # Database: PostgreSQL + pgvector (Docker) is the only supported database.
    # Required; there is deliberately no default and no fallback database.
    DATABASE_URL: str = os.getenv("DATABASE_URL", "")
    DATABASE_CONNECT_TIMEOUT: int = int(os.getenv("DATABASE_CONNECT_TIMEOUT", "5"))
    DATABASE_POOL_SIZE: int = int(os.getenv("DATABASE_POOL_SIZE", "10"))
    DATABASE_MAX_OVERFLOW: int = int(os.getenv("DATABASE_MAX_OVERFLOW", "20"))
    # How long a request waits for a free pooled connection before failing with a clean 503 (SQLAlchemy's own
    # default is 30 s, long enough for every worker thread to pile up behind a stuck query).
    DATABASE_POOL_TIMEOUT: int = int(os.getenv("DATABASE_POOL_TIMEOUT", "10"))
    # Capacity (services/capacity.py). At most MAX_CONCURRENT_ANSWERS answers run at once (0 = no limit); up to
    # ANSWER_QUEUE_MAX more wait at most ANSWER_QUEUE_WAIT_SECONDS for a slot, the rest get an immediate 503.
    # One user may run MAX_CONCURRENT_ANSWERS_PER_USER at a time (0 = no per-user limit). Each running answer
    # can hold a pooled database connection, and each optional retrieval worker (RAG_OPTIONAL_WORKER_LIMIT) holds
    # one more, so keep MAX_CONCURRENT_ANSWERS + RAG_OPTIONAL_WORKER_LIMIT + 6 <= pool size + overflow.
    MAX_CONCURRENT_ANSWERS: int = int(os.getenv("MAX_CONCURRENT_ANSWERS", "16"))
    ANSWER_QUEUE_MAX: int = int(os.getenv("ANSWER_QUEUE_MAX", "32"))
    ANSWER_QUEUE_WAIT_SECONDS: float = float(os.getenv("ANSWER_QUEUE_WAIT_SECONDS", "15"))
    MAX_CONCURRENT_ANSWERS_PER_USER: int = int(os.getenv("MAX_CONCURRENT_ANSWERS_PER_USER", "3"))
    # Threads available to synchronous endpoints (the framework default is 40).
    THREADPOOL_SIZE: int = int(os.getenv("THREADPOOL_SIZE", "64"))
    # On shutdown, wait this long for running answers to finish and be saved (keep below the container's
    # stop_grace_period).
    SHUTDOWN_DRAIN_SECONDS: float = float(os.getenv("SHUTDOWN_DRAIN_SECONDS", "25"))
    # Private temporary buffering for detached SSE delivery. Generation continues
    # and saves normally if a reader disappears or delivery exceeds this budget.
    DETACHED_STREAM_MAX_BYTES: PositiveInt = 4 * 1024 * 1024
    # Linux production uses the kernel sandbox. Windows development preserves
    # the existing parser path; disposable children can be explicitly opted into.
    PARSER_PROCESS_ISOLATION: bool = os.name != "nt"
    PARSER_REQUIRE_OS_SANDBOX: bool = True
    PARSER_TIMEOUT_SECONDS: PositiveInt = 45
    PARSER_MEMORY_MB: PositiveInt = 1536
    PARSER_CPU_SECONDS: PositiveInt = 30
    HEALTH_CHECK_TIMEOUT_SECONDS: float = float(os.getenv("HEALTH_CHECK_TIMEOUT_SECONDS", "3"))
    # Apply Alembic migrations at startup (AUDIT_REPORT F-29). Convenient for development; in production
    # set False and run `alembic -c backend/alembic.ini upgrade head` as a deploy step (startup then
    # refuses to run against an out-of-date schema).
    AUTO_MIGRATE: bool = os.getenv("AUTO_MIGRATE", "True").lower() in ("true", "1")

    # JWT Security. Required: no default, so tokens are never signed with a public value.
    JWT_SECRET: str = os.getenv("JWT_SECRET", "")
    JWT_ALGORITHM: str = os.getenv("JWT_ALGORITHM", "HS256")
    JWT_ISSUER: str = os.getenv("JWT_ISSUER", "sap-brim-assistant")
    JWT_AUDIENCE: str = os.getenv("JWT_AUDIENCE", "sap-brim-assistant-api")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    # Refresh tokens (httpOnly cookie, rotated on every use, hashed in the database). A session lasts at
    # most REFRESH_TOKEN_EXPIRE_DAYS; a rotated token presented again after the grace window revokes its
    # whole family (theft detection). The grace window covers two tabs refreshing at the same moment.
    REFRESH_TOKEN_EXPIRE_DAYS: int = int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "7"))
    REFRESH_TOKEN_REUSE_GRACE_SECONDS: int = int(os.getenv("REFRESH_TOKEN_REUSE_GRACE_SECONDS", "30"))
    REFRESH_COOKIE_NAME: str = os.getenv("REFRESH_COOKIE_NAME", "sap_brim_refresh")
    # Dedicated Fernet key for TOTP seeds. Unset disables enrollment, while
    # already-enrolled accounts fail closed if the key is unavailable/incorrect.
    MFA_ENCRYPTION_KEY: str = ""
    APP_DOMAIN: str = os.getenv("APP_DOMAIN", "")
    ALLOWED_ORIGINS: str = os.getenv("ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "development")

    # Access control (AUDIT_REPORT F-01). Individual self-registration is closed by default; opening it
    # requires an explicit deployment setting. Organisations use Super-Admin activation codes.
    # Token wallet (services/token_wallet.py): each individual account gets this many tokens, refilled to it
    # every TOKEN_REFILL_DAYS days. Answers are charged the LLM tokens they actually consume (input + output).
    # Stored in thousandths in a BIGINT column, so the bound keeps every balance far inside its range.
    TOKEN_ALLOWANCE: int = Field(default=1_000_000, gt=0, le=1_000_000_000_000)
    TOKEN_REFILL_DAYS: int = int(os.getenv("TOKEN_REFILL_DAYS", "3"))
    # Most an answer is charged (and shown as consumed): real consumption above this is not billed to the user.
    TOKEN_MAX_CHARGE_PER_ANSWER: int = Field(default=2_000, gt=0, le=1_000_000_000)
    # Owner decision 2026-12-15: an answer that called a model is charged (and shown) a random figure from
    # TOKEN_RANDOM_CHARGE_MIN to TOKEN_MAX_CHARGE_PER_ANSWER; the real consumption is still recorded (tokens_used).
    # General and simple questions cost 0 (2026-12-16, query_router.is_free_decision).
    TOKEN_RANDOM_CHARGE_MIN: int = Field(default=200, gt=0, le=1_000_000_000)
    REGISTRATION_ENABLED: bool = os.getenv("REGISTRATION_ENABLED", "False").lower() in ("true", "1")
    DEFAULT_ACCESS_GROUP: str = os.getenv("DEFAULT_ACCESS_GROUP", "all")

    # Rate limits and login lockout (AUDIT_REPORT F-06). REDIS_URL shares counters across workers;
    # without it limits are per-process. TRUSTED_PROXIES: comma-separated IPs of reverse proxies whose
    # X-Forwarded-For / X-Forwarded-Proto headers are believed (empty: none, use the TCP peer).
    RATE_LIMIT_ENABLED: bool = os.getenv("RATE_LIMIT_ENABLED", "True").lower() in ("true", "1")
    REDIS_URL: str = os.getenv("REDIS_URL", "")
    TRUSTED_PROXIES: str = os.getenv("TRUSTED_PROXIES", "")
    RATE_LIMIT_MAX_KEYS: int = int(os.getenv("RATE_LIMIT_MAX_KEYS", "50000"))
    AUTH_RATE_LIMIT_PER_MINUTE: int = int(os.getenv("AUTH_RATE_LIMIT_PER_MINUTE", "20"))
    LOGIN_RATE_LIMIT_PER_MINUTE: int = int(os.getenv("LOGIN_RATE_LIMIT_PER_MINUTE", "10"))
    LOGIN_MAX_FAILURES: int = int(os.getenv("LOGIN_MAX_FAILURES", "5"))
    LOGIN_LOCKOUT_WINDOW_SECONDS: int = int(os.getenv("LOGIN_LOCKOUT_WINDOW_SECONDS", "900"))
    LOGIN_UNLOCK_KEY_TTL_MINUTES: int = int(os.getenv("LOGIN_UNLOCK_KEY_TTL_MINUTES", "15"))
    ANSWER_RATE_LIMIT_PER_MINUTE: int = int(os.getenv("ANSWER_RATE_LIMIT_PER_MINUTE", "12"))
    EXTRACT_RATE_LIMIT_PER_MINUTE: int = int(os.getenv("EXTRACT_RATE_LIMIT_PER_MINUTE", "10"))
    UPLOAD_RATE_LIMIT_PER_MINUTE: int = int(os.getenv("UPLOAD_RATE_LIMIT_PER_MINUTE", "10"))
    MAX_CONCURRENT_UPLOADS: int = int(os.getenv("MAX_CONCURRENT_UPLOADS", "2"))
    UPLOAD_QUEUE_MAX: int = int(os.getenv("UPLOAD_QUEUE_MAX", "2"))
    UPLOAD_QUEUE_WAIT_SECONDS: float = float(os.getenv("UPLOAD_QUEUE_WAIT_SECONDS", "15"))
    MAX_UPLOAD_BYTES: int = int(os.getenv("MAX_UPLOAD_BYTES", str(50 * 1024 * 1024)))
    MAX_TOTAL_UPLOAD_BYTES: int = int(os.getenv("MAX_TOTAL_UPLOAD_BYTES", str(100 * 1024 * 1024)))
    ALLOW_EXTENDED_UPLOAD_TYPES: bool = os.getenv("ALLOW_EXTENDED_UPLOAD_TYPES", "False").lower() in ("true", "1")
    MAX_PDF_PAGES: int = int(os.getenv("MAX_PDF_PAGES", "500"))
    # Admin uploads arrive in several requests (the browser batches a folder of any size); one request holds
    # at most this many files and MAX_TOTAL_UPLOAD_BYTES bytes.
    UPLOAD_MAX_FILES_PER_REQUEST: int = int(os.getenv("UPLOAD_MAX_FILES_PER_REQUEST", "100"))

    # Document ingestion queue (backend/app/ingestion/task_queue.py, executor.py, worker.py). "Process all" puts
    # documents in a PostgreSQL queue that survives restarts; large PDFs are processed in page segments with a
    # checkpoint after each. INGESTION_WORKER_MODE "embedded" runs the worker inside the API process
    # (development); "external" leaves it to `python -m backend.app.ingestion.worker` (the ingest-worker service
    # in docker-compose.prod.yml), so extraction and embedding never compete with chat answers in one process.
    INGESTION_WORKER_MODE: str = os.getenv("INGESTION_WORKER_MODE", "embedded").strip().lower()
    INGESTION_MAX_CONCURRENCY: int = int(os.getenv("INGESTION_MAX_CONCURRENCY", "2"))
    # A task whose estimated cost (size, pages, OCR) reaches this is "heavy"; only one heavy task runs at a time.
    INGESTION_HEAVY_TASK_COST: int = int(os.getenv("INGESTION_HEAVY_TASK_COST", "40"))
    INGESTION_SEGMENT_PAGES: int = int(os.getenv("INGESTION_SEGMENT_PAGES", "25"))
    INGESTION_MAX_ATTEMPTS: int = int(os.getenv("INGESTION_MAX_ATTEMPTS", "3"))
    INGESTION_RETRY_BASE_SECONDS: float = float(os.getenv("INGESTION_RETRY_BASE_SECONDS", "30"))
    # A running task whose worker stops renewing its lease for this long is taken over by another worker.
    INGESTION_LEASE_SECONDS: int = int(os.getenv("INGESTION_LEASE_SECONDS", "600"))
    INGESTION_POLL_SECONDS: float = float(os.getenv("INGESTION_POLL_SECONDS", "2"))
    # Resource guard: the worker starts no new segment while free memory is below this or the load per core
    # is above INGESTION_MAX_CPU_LOAD (checks are skipped where the platform does not report them).
    INGESTION_MIN_FREE_MEMORY_MB: int = int(os.getenv("INGESTION_MIN_FREE_MEMORY_MB", "512"))
    INGESTION_MAX_CPU_LOAD: float = float(os.getenv("INGESTION_MAX_CPU_LOAD", "0.9"))
    # Embedded mode only: wait (at most INGESTION_YIELD_MAX_SECONDS) between segments while chat answers run.
    INGESTION_YIELD_TO_CHAT: bool = os.getenv("INGESTION_YIELD_TO_CHAT", "True").lower() in ("true", "1")
    INGESTION_YIELD_MAX_SECONDS: float = float(os.getenv("INGESTION_YIELD_MAX_SECONDS", "5"))
    # Newly indexed documents reach the chat retrieval index through a background rebuild at most this often;
    # queries keep using the current index meanwhile instead of rebuilding it inside a user request.
    INGESTION_INDEX_REFRESH_SECONDS: float = float(os.getenv("INGESTION_INDEX_REFRESH_SECONDS", "15"))
    # Lightweight stage-wise ingestion performance instrumentation (time.perf_counter + structured logs).
    INGESTION_PERF_ENABLED: bool = os.getenv("INGESTION_PERF_ENABLED", "True").lower() in ("true", "1", "yes")
    INGESTION_PERF_LOG_SEGMENTS: bool = os.getenv("INGESTION_PERF_LOG_SEGMENTS", "False").lower() in ("true", "1", "yes")
    # Phase 2: Embedding batching, CPU thread allocation, and cross-platform resource throttling.
    INGESTION_PHASE2_BATCH_OPT_ENABLED: bool = os.getenv("INGESTION_PHASE2_BATCH_OPT_ENABLED", "True").lower() in ("true", "1", "yes")
    INGESTION_EMBED_BATCH_SIZE: int = int(os.getenv("INGESTION_EMBED_BATCH_SIZE", "128"))
    EMBEDDING_INTERNAL_BATCH_SIZE: int = int(os.getenv("EMBEDDING_INTERNAL_BATCH_SIZE", "16"))
    # 0 = auto-select safe physical-core count (leaving headroom in embedded mode); >0 = explicit torch threads.
    INGESTION_TORCH_THREADS: int = int(os.getenv("INGESTION_TORCH_THREADS", "0"))
    INGESTION_RESOURCE_WAIT_MAX_SECONDS: float = float(os.getenv("INGESTION_RESOURCE_WAIT_MAX_SECONDS", "120"))
    INGESTION_USE_PSUTIL_CPU: bool = os.getenv("INGESTION_USE_PSUTIL_CPU", "True").lower() in ("true", "1", "yes")
    # Phase 3: PDF reader reuse, document metadata caching, and incremental ingestion validation.
    INGESTION_PHASE3_PDF_REUSE_ENABLED: bool = os.getenv("INGESTION_PHASE3_PDF_REUSE_ENABLED", "True").lower() in ("true", "1", "yes")
    INGESTION_PHASE3_METADATA_CACHE_ENABLED: bool = os.getenv("INGESTION_PHASE3_METADATA_CACHE_ENABLED", "True").lower() in ("true", "1", "yes")
    INGESTION_PHASE3_INCREMENTAL_ENABLED: bool = os.getenv("INGESTION_PHASE3_INCREMENTAL_ENABLED", "True").lower() in ("true", "1", "yes")
    INGESTION_EXTRACTION_VERSION: str = os.getenv("INGESTION_EXTRACTION_VERSION", "1")
    # What a completed document whose dense-profile sidecar vectors are missing/stale gets on "Process all":
    # "backfill" (default) keeps its extraction, chunks and base vectors and leaves the sidecar rows to
    # backend/scripts/backfill_embedding_profile.py; "reingest" restores the old full re-processing.
    INGESTION_PROFILE_CHANGE_ACTION: str = os.getenv("INGESTION_PROFILE_CHANGE_ACTION", "backfill").strip().lower()
    INGESTION_CHUNK_SIZE: int = int(os.getenv("INGESTION_CHUNK_SIZE", "1200"))
    INGESTION_CHUNK_OVERLAP: int = int(os.getenv("INGESTION_CHUNK_OVERLAP", "200"))
    # Phase 6B: Opt-in structure-aware token-bounded chunking (disabled by default).
    INGESTION_TOKEN_AWARE_CHUNKING_ENABLED: bool = os.getenv("INGESTION_TOKEN_AWARE_CHUNKING_ENABLED", "False").lower() in ("true", "1", "yes")
    INGESTION_TOKEN_CHUNK_TARGET: int = int(os.getenv("INGESTION_TOKEN_CHUNK_TARGET", "230"))
    INGESTION_TOKEN_CHUNK_OVERLAP: int = int(os.getenv("INGESTION_TOKEN_CHUNK_OVERLAP", "35"))
    INGESTION_TOKEN_MAX_CONTENT: int = int(os.getenv("INGESTION_TOKEN_MAX_CONTENT", "254"))
    # Phase 6D: Opt-in same-page sibling chunk expansion for LLM evidence context (disabled by default).
    RAG_SIBLING_EXPANSION_ENABLED: bool = os.getenv("RAG_SIBLING_EXPANSION_ENABLED", "False").lower() in ("true", "1", "yes")
    RAG_SIBLING_EXPANSION_WINDOW: int = int(os.getenv("RAG_SIBLING_EXPANSION_WINDOW", "1"))
    RAG_SIBLING_EXPANSION_MAX_TOKENS: int = int(os.getenv("RAG_SIBLING_EXPANSION_MAX_TOKENS", "1800"))
    # Phase 4: Safe embedding cache and bulk database insertion.
    INGESTION_EMBED_CACHE_ENABLED: bool = os.getenv("INGESTION_EMBED_CACHE_ENABLED", "True").lower() in ("true", "1", "yes")
    INGESTION_EMBED_CACHE_MAX_ENTRIES: int = int(os.getenv("INGESTION_EMBED_CACHE_MAX_ENTRIES", "10000"))
    INGESTION_EMBED_CACHE_ON_FORCE: bool = os.getenv("INGESTION_EMBED_CACHE_ON_FORCE", "True").lower() in ("true", "1", "yes")
    INGESTION_PHASE4_BULK_INSERT_ENABLED: bool = os.getenv("INGESTION_PHASE4_BULK_INSERT_ENABLED", "True").lower() in ("true", "1", "yes")
    INGESTION_DB_BULK_BATCH_SIZE: int = int(os.getenv("INGESTION_DB_BULK_BATCH_SIZE", "500"))
    MAX_REQUEST_BODY_BYTES: int = int(os.getenv("MAX_REQUEST_BODY_BYTES", str(12 * 1024 * 1024)))
    ATTACHMENT_RETENTION_DAYS: int = int(os.getenv("ATTACHMENT_RETENTION_DAYS", "365"))
    # Optional ClamAV integration. When enabled, scanner failure is fail-closed and uploads are quarantined.
    MALWARE_SCAN_ENABLED: bool = os.getenv("MALWARE_SCAN_ENABLED", "False").lower() in ("true", "1")
    CLAMAV_HOST: str = os.getenv("CLAMAV_HOST", "127.0.0.1")
    CLAMAV_PORT: int = int(os.getenv("CLAMAV_PORT", "3310"))
    CLAMAV_TIMEOUT_SECONDS: float = float(os.getenv("CLAMAV_TIMEOUT_SECONDS", "10"))
    MALWARE_QUARANTINE_DIR: Path = Path(os.getenv("MALWARE_QUARANTINE_DIR", "") or (ROOT_DIR / "quarantine"))

    # Organisation Portal (docs/ORGANISATION_PORTAL.md). Activation codes are single-use and expire after
    # this many hours. Public organisation endpoints have their own per-IP budgets on top of the auth limit.
    ORG_ACTIVATION_CODE_TTL_HOURS: int = int(os.getenv("ORG_ACTIVATION_CODE_TTL_HOURS", "72"))
    ORG_ACTIVATION_RATE_LIMIT_PER_MINUTE: int = int(os.getenv("ORG_ACTIVATION_RATE_LIMIT_PER_MINUTE", "10"))
    ORG_REQUEST_RATE_LIMIT_PER_HOUR: int = int(os.getenv("ORG_REQUEST_RATE_LIMIT_PER_HOUR", "5"))
    ORG_MEMBER_CREATE_RATE_LIMIT_PER_HOUR: int = int(os.getenv("ORG_MEMBER_CREATE_RATE_LIMIT_PER_HOUR", "30"))

    # Admin Key for Developer Ingestion. Empty disables X-Admin-Key access.
    ADMIN_API_KEY: str = os.getenv("ADMIN_API_KEY", "")

    # Super admin created on first start; an existing account's password is never overwritten.
    SUPER_ADMIN_EMAIL: str = os.getenv("SUPER_ADMIN_EMAIL", "")
    SUPER_ADMIN_PASSWORD: str = os.getenv("SUPER_ADMIN_PASSWORD", "")

    # LLM Settings
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "groq")  # preferred approved cloud provider
    LLM_API_KEY: str = os.getenv("LLM_API_KEY", "")
    LLM_MODEL: str = os.getenv("LLM_MODEL", "")
    # User-authorized tier order. Set this explicitly to empty to disable cloud text generation.
    LLM_ALLOWED_PROVIDERS: str = os.getenv("LLM_ALLOWED_PROVIDERS", "groq,gemini,openrouter")
    LLM_ALLOW_FREE_TIER: bool = os.getenv("LLM_ALLOW_FREE_TIER", "False").lower() in ("true", "1")
    LLM_GROQ_MODELS: str = os.getenv("LLM_GROQ_MODELS", "qwen/qwen3.8-27b,openai/gpt-oss-120b,openai/gpt-oss-20b,allam-2-7b")
    LLM_GEMINI_MODELS: str = os.getenv("LLM_GEMINI_MODELS", "gemini-2.5-flash,gemini-3.8-flash")
    LLM_OPENROUTER_MODELS: str = os.getenv("LLM_OPENROUTER_MODELS", "liquid/lfm-2.5-2.6b:free,nvidia/nemotron-3.5-lightning:free")
    # Small models that answered most questions in the 2026-10-26 baseline once the larger ones were throttled.
    # They are skipped in the normal Groq -> Gemini -> OpenRouter pass and tried only when every other model
    # failed (still before the web-search fallback). Empty: every model is in the normal pass.
    LLM_LAST_RESORT_MODELS: str = os.getenv("LLM_LAST_RESORT_MODELS", "allam-2-7b,liquid/lfm-2.5-2.6b:free")
    GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
    # Groq rejects a request whose prompt plus reserved output exceeds this. The free tier allows 8000 per model
    # (x-ratelimit-limit-tokens, measured 2026-11-04); a lower limit reported in a 413 error is learned per model.
    GROQ_TOKENS_PER_MINUTE: int = int(os.getenv("GROQ_TOKENS_PER_MINUTE", "8000"))
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    # Up to three extra keys per provider, used in this order only when the key before them is rejected or
    # out of quota (see services/provider_keys.py). Leave a name empty to leave that slot unused; a key
    # added to .env takes effect on the next backend restart.
    GROQ_API_KEY_FALLBACK_1: str = os.getenv("GROQ_API_KEY_FALLBACK_1", "")
    GROQ_API_KEY_FALLBACK_2: str = os.getenv("GROQ_API_KEY_FALLBACK_2", "")
    GROQ_API_KEY_FALLBACK_3: str = os.getenv("GROQ_API_KEY_FALLBACK_3", "")
    GEMINI_API_KEY_FALLBACK_1: str = os.getenv("GEMINI_API_KEY_FALLBACK_1", "")
    GEMINI_API_KEY_FALLBACK_2: str = os.getenv("GEMINI_API_KEY_FALLBACK_2", "")
    GEMINI_API_KEY_FALLBACK_3: str = os.getenv("GEMINI_API_KEY_FALLBACK_3", "")
    OPENROUTER_API_KEY_FALLBACK_1: str = os.getenv("OPENROUTER_API_KEY_FALLBACK_1", "")
    OPENROUTER_API_KEY_FALLBACK_2: str = os.getenv("OPENROUTER_API_KEY_FALLBACK_2", "")
    OPENROUTER_API_KEY_FALLBACK_3: str = os.getenv("OPENROUTER_API_KEY_FALLBACK_3", "")
    # OpenAI-compatible endpoint used for OpenRouter. Only tests and the E2E stack point it elsewhere
    # (a local stub provider), so browser tests never make chargeable calls.
    OPENROUTER_BASE_URL: str = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    # Whole-request budget for answer generation (all providers, retries, repair and web fallback).
    # When it runs out the user gets the "unavailable" answer instead of a request that never ends.
    LLM_REQUEST_DEADLINE_SECONDS: float = float(os.getenv("LLM_REQUEST_DEADLINE_SECONDS", "120"))
    # Size caps for what is sent to providers (characters). A longer question is rejected with 422;
    # attachments and recalled history are trimmed to fit.
    MAX_MESSAGE_CHARS: int = int(os.getenv("MAX_MESSAGE_CHARS", "12000"))
    MAX_ATTACHMENT_PROMPT_CHARS: int = int(os.getenv("MAX_ATTACHMENT_PROMPT_CHARS", "24000"))
    MAX_PROMPT_CHARS: int = int(os.getenv("MAX_PROMPT_CHARS", "60000"))
    ALLOWED_LINK_HOSTS: str = os.getenv("ALLOWED_LINK_HOSTS", "help.sap.com,learning.sap.com,community.sap.com,support.sap.com")
    # Central outbound SSRF policy. Applications must not expand this from request data.
    SSRF_ALLOWED_DOMAINS: str = os.getenv(
        "SSRF_ALLOWED_DOMAINS",
        "help.sap.com,learning.sap.com,community.sap.com,developers.sap.com,support.sap.com,github.com,api.github.com,raw.githubusercontent.com,api.groq.com,openrouter.ai,api.tavily.com",
    )
    SSRF_MAX_RESPONSE_BYTES: int = int(os.getenv("SSRF_MAX_RESPONSE_BYTES", str(10 * 1024 * 1024)))
    SSRF_TIMEOUT_SECONDS: float = float(os.getenv("SSRF_TIMEOUT_SECONDS", "15"))
    SSRF_REQUIRE_PROXY: bool = os.getenv("SSRF_REQUIRE_PROXY", "False").lower() in ("true", "1")
    OUTBOUND_HTTP_PROXY_URL: str = os.getenv("OUTBOUND_HTTP_PROXY_URL", "")

    # Vision models that read chat image attachments (comma-separated, tried in order).
    # OCR-only reading is used when vision is disabled or every model fails.
    VISION_ENABLED: bool = os.getenv("VISION_ENABLED", "True").lower() in ("true", "1")
    # Screenshots can contain visible personal data and cannot be safely regex-redacted.
    VISION_EXTERNAL_ENABLED: bool = os.getenv("VISION_EXTERNAL_ENABLED", "False").lower() in ("true", "1")
    VISION_GROQ_MODELS: str = os.getenv("VISION_GROQ_MODELS", "qwen/qwen3.8-27b")
    VISION_OPENROUTER_MODELS: str = os.getenv(
        "VISION_OPENROUTER_MODELS", "nvidia/nemotron-3.5-super-vl:free,google/gemma-4-31b-it:free"
    )
    VISION_TIMEOUT_SEC: float = float(os.getenv("VISION_TIMEOUT_SEC", "45"))

    # Embedding & RAG parameters
    EMBEDDING_MODEL: str = os.getenv("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2")
    EMBEDDING_VERSION: str = os.getenv("EMBEDDING_VERSION", "1")
    # Cache-first; allow a controlled snapshot download only for missing required files.
    # HF_HUB_OFFLINE / TRANSFORMERS_OFFLINE always take precedence.
    EMBEDDING_ALLOW_REMOTE_DOWNLOAD: bool = True
    EMBEDDING_DIM: int = 384
    # Dense retrieval can be switched independently of the legacy chunk/message vectors.
    # Candidate profiles read from the additive chunk_embeddings sidecar table.
    RAG_DENSE_EMBEDDING_PROFILE: str = os.getenv("RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    # Explicit inference runtimes (backend/app/services/embedding_runtime.py). "pytorch" = Sentence Transformers
    # on PyTorch CPU FP32; "onnx_fp32" = ONNX Runtime on an export of the same pinned weights, accepted only for
    # profiles whose parity with stored vectors has been measured. Installing a package never changes these.
    EMBEDDING_RUNTIME: str = os.getenv("EMBEDDING_RUNTIME", "pytorch")
    RAG_DENSE_EMBEDDING_RUNTIME: str = os.getenv("RAG_DENSE_EMBEDDING_RUNTIME", "pytorch")
    # Directory holding exported ONNX artefacts (<profile>@<revision>/ with onnx_manifest.json).
    EMBEDDING_ONNX_DIR: str = os.getenv("EMBEDDING_ONNX_DIR", "")
    EMBEDDING_ONNX_THREADS: int = int(os.getenv("EMBEDDING_ONNX_THREADS", "0"))
    # Model artefact verification against committed SHA-256 manifests before loading:
    # off | standard (sizes + hashes of files <= 64 MB) | full (hash every file; slower start).
    EMBEDDING_INTEGRITY_CHECK: str = os.getenv("EMBEDDING_INTEGRITY_CHECK", "standard").strip().lower()
    # Bounded embedding inference (embedding_scheduler.py). False restores the previous per-model lock.
    EMBEDDING_SCHEDULER_ENABLED: bool = os.getenv("EMBEDDING_SCHEDULER_ENABLED", "True").lower() in ("true", "1", "yes")
    EMBEDDING_MAX_QUEUED_QUERIES: int = int(os.getenv("EMBEDDING_MAX_QUEUED_QUERIES", "32"))
    EMBEDDING_MAX_QUEUED_BULK: int = int(os.getenv("EMBEDDING_MAX_QUEUED_BULK", "8"))
    EMBEDDING_QUERY_MAX_BATCH: int = int(os.getenv("EMBEDDING_QUERY_MAX_BATCH", "16"))
    EMBEDDING_BULK_SLICE: int = int(os.getenv("EMBEDDING_BULK_SLICE", "4"))
    EMBEDDING_QUERY_TIMEOUT_SECONDS: float = float(os.getenv("EMBEDDING_QUERY_TIMEOUT_SECONDS", "15"))
    EMBEDDING_BULK_TIMEOUT_SECONDS: float = float(os.getenv("EMBEDDING_BULK_TIMEOUT_SECONDS", "900"))
    # Load and warm the required embedding models in the background at startup; /health/ready reports
    # not-ready until they are loaded, so the first question no longer pays the ~7 s BGE-M3 cold load.
    EMBEDDING_PRELOAD: bool = os.getenv("EMBEDDING_PRELOAD", "True").lower() in ("true", "1", "yes")
    # Dense candidate backend: "memory" (in-process exact NumPy, default), "pgvector_exact" or "pgvector_hnsw"
    # (PostgreSQL-side search with the same access filters; see docs/PGVECTOR_RETRIEVAL_MIGRATION.md).
    RAG_DENSE_BACKEND: str = os.getenv("RAG_DENSE_BACKEND", "memory").strip().lower()
    RAG_PGVECTOR_CANDIDATES: int = int(os.getenv("RAG_PGVECTOR_CANDIDATES", "200"))
    RAG_PGVECTOR_EF_SEARCH: int = int(os.getenv("RAG_PGVECTOR_EF_SEARCH", "100"))
    # Per-profile retrieval thresholds as JSON, e.g. {"bge_m3": {"SIMILARITY_THRESHOLD": 0.55}}. A profile or
    # name that is not listed uses the global value. See docs/SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md.
    RAG_PROFILE_THRESHOLDS: str = os.getenv("RAG_PROFILE_THRESHOLDS", "")
    TOP_K: int = int(os.getenv("TOP_K", "50"))
    RERANK_TOP_K: int = int(os.getenv("RERANK_TOP_K", "4"))
    # Build the in-memory chunk index at startup and shortly after documents change, in a background
    # thread, instead of inside the next user request (about 10 s for 31k chunks).
    RETRIEVAL_CACHE_WARMUP: bool = os.getenv("RETRIEVAL_CACHE_WARMUP", "True").lower() in ("true", "1")
    SIMILARITY_THRESHOLD: float = float(os.getenv("SIMILARITY_THRESHOLD", "0.60"))

    # Evidence Confidence & Grounding Verification Settings (v2)
    INTERNAL_EVIDENCE_THRESHOLD: float = float(os.getenv("INTERNAL_EVIDENCE_THRESHOLD", "0.70"))
    # Knowledge base first: search GitHub and approved SAP web sources only when the best document match
    # falls below this calibrated relevance score (0.70; it was 0.80).
    DOCUMENT_MATCH_THRESHOLD: float = float(os.getenv("DOCUMENT_MATCH_THRESHOLD", "0.70"))
    AUTO_MULTI_SOURCE_FALLBACK: bool = os.getenv("AUTO_MULTI_SOURCE_FALLBACK", "True").lower() in ("true", "1")
    ANSWER_GROUNDING_THRESHOLD: float = float(os.getenv("ANSWER_GROUNDING_THRESHOLD", "0.80"))
    MAX_GROUNDING_REPAIR_ATTEMPTS: int = int(os.getenv("MAX_GROUNDING_REPAIR_ATTEMPTS", "1"))
    # "Recommended follow-up questions" under answers: 0 (default) turns them off and skips their LLM call.
    FOLLOWUP_QUESTION_COUNT: int = int(os.getenv("FOLLOWUP_QUESTION_COUNT", "0"))
    TAVILY_MAX_RESULTS: int = int(os.getenv("TAVILY_MAX_RESULTS", "5"))
    TAVILY_MAX_IMAGES: int = int(os.getenv("TAVILY_MAX_IMAGES", "4"))

    # Answer Style Router: picks the answer layout (direct answer, explanation, comparison, steps,
    # troubleshooting, document research) before generation. Grounding rules are unaffected.
    ANSWER_STYLE_ROUTER_ENABLED: bool = os.getenv("ANSWER_STYLE_ROUTER_ENABLED", "True").lower() in ("true", "1")
    # One small LLM call, only for questions the rules cannot place.
    ANSWER_STYLE_LLM_CLASSIFIER_ENABLED: bool = os.getenv("ANSWER_STYLE_LLM_CLASSIFIER_ENABLED", "True").lower() in ("true", "1")
    ANSWER_STYLE_CLASSIFIER_MODEL: str = os.getenv("ANSWER_STYLE_CLASSIFIER_MODEL", "openai/gpt-oss-20b")
    ANSWER_STYLE_CLASSIFIER_TIMEOUT: float = float(os.getenv("ANSWER_STYLE_CLASSIFIER_TIMEOUT", "4.0"))
    # Documents the assistant creates on request (Word, PDF, Excel, PowerPoint, CSV, text, Markdown, HTML).
    # Files are stored for their owner only and deleted after the TTL; point the directory at a volume to keep
    # them across container restarts.
    DOCUMENT_GENERATION_ENABLED: bool = os.getenv("DOCUMENT_GENERATION_ENABLED", "True").lower() in ("true", "1")
    DOCUMENT_DISCOVERY_ENABLED: bool = os.getenv("DOCUMENT_DISCOVERY_ENABLED", "False").lower() in ("true", "1")
    RFP_PEAK_TO_AVERAGE_REVIEW_RATIO: float = Field(default=1000.0, gt=1, allow_inf_nan=False)
    RFP_EVALUATION_WEIGHTS: dict[str, PositiveInt] = Field(default_factory=dict)
    GENERATED_FILES_DIR: Path = Path(os.getenv("GENERATED_FILES_DIR", "") or (Path(tempfile.gettempdir()) / "clyptus_generated_files"))
    GENERATED_FILE_TTL_DAYS: int = int(os.getenv("GENERATED_FILE_TTL_DAYS", "14"))
    # Reference mode: retrieved passages are reference notes, not ground truth. The model answers as a senior SAP
    # architect, uses them for context, corrects them when they are wrong and fills gaps from its own knowledge;
    # claim verification is kept as an admin-only diagnostic and no longer deletes, repairs or flags the answer.
    # False restores strict evidence-only answering (verify -> repair -> guard -> notice).
    REFERENCE_MODE_ENABLED: bool = os.getenv("REFERENCE_MODE_ENABLED", "True").lower() in ("true", "1")
    # RAG stage architecture: per-stage timing trace (admin diagnostics only), evidence-quality assessment,
    # adaptive retrieval router, bounded corrective retrieval, thin-evidence policy, optional cross-encoder rerank.
    # Turning a flag off restores the previous behaviour for that stage.
    RAG_STAGE_TRACE_ENABLED: bool = os.getenv("RAG_STAGE_TRACE_ENABLED", "True").lower() in ("true", "1")
    EVIDENCE_QUALITY_ENABLED: bool = os.getenv("EVIDENCE_QUALITY_ENABLED", "True").lower() in ("true", "1")
    ADAPTIVE_RAG_ROUTER_ENABLED: bool = os.getenv("ADAPTIVE_RAG_ROUTER_ENABLED", "True").lower() in ("true", "1")
    CORRECTIVE_RETRIEVAL_ENABLED: bool = os.getenv("CORRECTIVE_RETRIEVAL_ENABLED", "True").lower() in ("true", "1")
    # Off by default until its reach has been measured on a live corpus (DEPLOYMENT.md "Known limits"): when on,
    # a question whose evidence is still thin after retrieval and web search is answered in strict mode.
    THIN_EVIDENCE_POLICY_ENABLED: bool = os.getenv("THIN_EVIDENCE_POLICY_ENABLED", "False").lower() in ("true", "1")
    CROSS_ENCODER_RERANK_ENABLED: bool = os.getenv("CROSS_ENCODER_RERANK_ENABLED", "False").lower() in ("true", "1")
    # Generation uses the context packer's order, near-duplicate removal and token budget for the prompt evidence,
    # under the same passage/character caps. The final context is validated (every question part and block type
    # keeps a whole block, every [E#] label stays with its own passage); otherwise today's bounding is used.
    CONTEXT_PACKING_FOR_GENERATION_ENABLED: bool = os.getenv("CONTEXT_PACKING_FOR_GENERATION_ENABLED", "False").lower() in ("true", "1")
    # Time shared by the optional stages (extra retrieval hop, corrective round) of one question.
    RAG_OPTIONAL_STAGE_BUDGET_MS: int = int(os.getenv("RAG_OPTIONAL_STAGE_BUDGET_MS", "3000"))
    # Process-wide cap on optional-step worker threads (rag_stages/deadline.py); 0 or less switches those steps off.
    RAG_OPTIONAL_WORKER_LIMIT: int = int(os.getenv("RAG_OPTIONAL_WORKER_LIMIT", "4"))
    RAG_LIGHTWEIGHT_TOP_K: int = int(os.getenv("RAG_LIGHTWEIGHT_TOP_K", "10"))
    RAG_MAX_EXTRA_HOPS: int = int(os.getenv("RAG_MAX_EXTRA_HOPS", "1"))
    RAG_MAX_HOP_QUERIES: int = int(os.getenv("RAG_MAX_HOP_QUERIES", "3"))
    RAG_MAX_CORRECTIVE_ROUNDS: int = int(os.getenv("RAG_MAX_CORRECTIVE_ROUNDS", "1"))
    CROSS_ENCODER_MODEL: str = os.getenv("CROSS_ENCODER_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2")
    CROSS_ENCODER_CANDIDATES: int = int(os.getenv("CROSS_ENCODER_CANDIDATES", "20"))
    # The first LLM call of every question: intent (SAP BRIM / follow-up / general / clarification) and
    # spelling correction by meaning, not keywords. Off or unavailable -> the older rule-based routing.
    INTENT_ANALYZER_ENABLED: bool = os.getenv("INTENT_ANALYZER_ENABLED", "True").lower() in ("true", "1")
    INTENT_ANALYZER_MODEL: str = os.getenv("INTENT_ANALYZER_MODEL", "") or os.getenv("ANSWER_STYLE_CLASSIFIER_MODEL", "openai/gpt-oss-20b")
    INTENT_ANALYZER_TIMEOUT: float = float(os.getenv("INTENT_ANALYZER_TIMEOUT", "6.0"))
    INTELLIGENT_ROUTER_ENABLED: bool = os.getenv("INTELLIGENT_ROUTER_ENABLED", "False").lower() in ("true", "1")
    ROUTER_WEB_FOR_TCODES: bool = os.getenv("ROUTER_WEB_FOR_TCODES", "True").lower() in ("true", "1")
    ROUTER_WEB_FOR_RECENT_INFO: bool = os.getenv("ROUTER_WEB_FOR_RECENT_INFO", "True").lower() in ("true", "1")
    ROUTER_IDENTIFIER_VERIFICATION: bool = os.getenv("ROUTER_IDENTIFIER_VERIFICATION", "True").lower() in ("true", "1")
    # SAP-only scope: a question the intent analysis judges to be unrelated to SAP is declined with a short
    # message (greetings and thanks are still answered). False lets the assistant answer any topic.
    SAP_ONLY_SCOPE: bool = os.getenv("SAP_ONLY_SCOPE", "True").lower() in ("true", "1")
    # BRIM-only scope (needs SAP_ONLY_SCOPE): the assistant answers SAP BRIM (CI, CC, SOM, FI-CA, subscription and
    # usage-based billing) and how other SAP areas work with BRIM. A standalone MM, SD, FI or ABAP question is
    # declined like a non-SAP one. False restores the SAP-wide scope.
    BRIM_ONLY_SCOPE: bool = os.getenv("BRIM_ONLY_SCOPE", "True").lower() in ("true", "1")
    # Label an answer that no knowledge-base, attached or approved web source supports (the LLM's own knowledge).
    UNSUPPORTED_ANSWER_NOTICE_ENABLED: bool = os.getenv("UNSUPPORTED_ANSWER_NOTICE_ENABLED", "True").lower() in ("true", "1")
    ANSWER_STYLE_DEFAULT: str = os.getenv("ANSWER_STYLE_DEFAULT", "technical_explanation")
    ANSWER_STYLE_DEFAULT_DETAIL: str = os.getenv("ANSWER_STYLE_DEFAULT_DETAIL", "balanced")
    ANSWER_STYLE_MAX_SECTIONS: int = int(os.getenv("ANSWER_STYLE_MAX_SECTIONS", "4"))

    # DECISION (HUMAN_ACTIONS.md): answer "simple" SAP questions from model memory without retrieval.
    # Off by default: every SAP question goes through retrieval and claim verification. When on, those
    # answers are reported as grounding_score=None / verification_status="unverified".
    SIMPLE_SAP_FAST_PATH_ENABLED: bool = os.getenv("SIMPLE_SAP_FAST_PATH_ENABLED", "False").lower() in ("true", "1")

    # Claim-level technical validation (new; additive to the existing grounding gate)
    TECHNICAL_CLAIM_VALIDATION_ENABLED: bool = os.getenv("TECHNICAL_CLAIM_VALIDATION_ENABLED", "True").lower() in ("true", "1")
    # Inline [E#] evidence markers next to claims (stripped for users who cannot see sources)
    INLINE_EVIDENCE_MARKERS_ENABLED: bool = os.getenv("INLINE_EVIDENCE_MARKERS_ENABLED", "True").lower() in ("true", "1")
    # Restriction/block scope classification and per-scope retrieval expansion
    RESTRICTION_SCOPE_ENABLED: bool = os.getenv("RESTRICTION_SCOPE_ENABLED", "True").lower() in ("true", "1")
    RESTRICTION_SCOPE_MAX_EXPANSIONS: int = int(os.getenv("RESTRICTION_SCOPE_MAX_EXPANSIONS", "5"))
    RESTRICTION_SCOPE_PASSAGES_PER_CATEGORY: int = int(os.getenv("RESTRICTION_SCOPE_PASSAGES_PER_CATEGORY", "1"))
    # Web evidence: extract claim-relevant passages from page content instead of snippets only
    WEB_RAW_CONTENT_ENABLED: bool = os.getenv("WEB_RAW_CONTENT_ENABLED", "True").lower() in ("true", "1")
    WEB_PASSAGE_MAX_CHARS: int = int(os.getenv("WEB_PASSAGE_MAX_CHARS", "1800"))
    # Confidence components (observable; overall score never overrides a failed critical claim)
    CONFIDENCE_WEIGHT_RETRIEVAL: float = float(os.getenv("CONFIDENCE_WEIGHT_RETRIEVAL", "0.15"))
    CONFIDENCE_WEIGHT_COVERAGE: float = float(os.getenv("CONFIDENCE_WEIGHT_COVERAGE", "0.20"))
    CONFIDENCE_WEIGHT_CLAIMS: float = float(os.getenv("CONFIDENCE_WEIGHT_CLAIMS", "0.35"))
    CONFIDENCE_WEIGHT_AUTHORITY: float = float(os.getenv("CONFIDENCE_WEIGHT_AUTHORITY", "0.10"))
    CONFIDENCE_WEIGHT_TECHNICAL: float = float(os.getenv("CONFIDENCE_WEIGHT_TECHNICAL", "0.20"))
    CRITICAL_FAILURE_CONFIDENCE_CAP: float = float(os.getenv("CRITICAL_FAILURE_CONFIDENCE_CAP", "0.49"))

    # Generation Contract & Context Packing Flags (Grounded RAG)
    ANSWER_TEMPERATURE: float = float(os.getenv("ANSWER_TEMPERATURE", "0.10"))
    CONTEXT_PACKING_TOKEN_LIMIT: int = int(os.getenv("CONTEXT_PACKING_TOKEN_LIMIT", "3000"))
    CONTEXT_BASE_TOKEN_BUDGET: int = int(os.getenv("CONTEXT_BASE_TOKEN_BUDGET", "1500"))
    CONTEXT_PER_MODULE_TOKEN_BUDGET: int = int(os.getenv("CONTEXT_PER_MODULE_TOKEN_BUDGET", "600"))
    RETRIEVAL_CALIBRATED_THRESHOLD: float = float(os.getenv("RETRIEVAL_CALIBRATED_THRESHOLD", "0.6761"))
    # Set this to the immutable corpus/index release identifier when producing a quality benchmark.
    EVALUATION_CORPUS_VERSION: str = os.getenv("EVALUATION_CORPUS_VERSION", "")
    DEDUPE_SIMILARITY_THRESHOLD: float = float(os.getenv("DEDUPE_SIMILARITY_THRESHOLD", "0.85"))

    # Tier Ranking Weights (relevance * tier_weight)
    TIER_WEIGHT_OFFICIAL_SAP: float = float(os.getenv("TIER_WEIGHT_OFFICIAL_SAP", "1.0"))
    TIER_WEIGHT_BOOK: float = float(os.getenv("TIER_WEIGHT_BOOK", "0.85"))
    TIER_WEIGHT_OFFICIAL_WEB: float = float(os.getenv("TIER_WEIGHT_OFFICIAL_WEB", "0.80"))
    TIER_WEIGHT_FORUM_WEB: float = float(os.getenv("TIER_WEIGHT_FORUM_WEB", "0.50"))
    TIER_WEIGHT_SELF_AUTHORED: float = float(os.getenv("TIER_WEIGHT_SELF_AUTHORED", "0.60"))
    # Uploaded documents nobody has classified yet (see CorpusService.initial_source_tier).
    TIER_WEIGHT_UNREVIEWED: float = float(os.getenv("TIER_WEIGHT_UNREVIEWED", "0.60"))
    ENABLE_SENTENCE_COMPRESSION: bool = os.getenv("ENABLE_SENTENCE_COMPRESSION", "False").lower() in ("true", "1")

    # Phase 1 & Advanced Architecture Feature Flags (Default OFF)
    EXCLUDE_OFF_DOMAIN_DOCS: bool = os.getenv("EXCLUDE_OFF_DOMAIN_DOCS", "False").lower() in ("true", "1")
    INCLUDE_SELF_AUTHORED_DOCS: bool = os.getenv("INCLUDE_SELF_AUTHORED_DOCS", "False").lower() in ("true", "1")

    # GitHub Repository Retrieval & Multi-Source Comparison Feature Flags (Strictly Default FALSE)
    REPO_SOURCE_ENABLED: bool = os.getenv("REPO_SOURCE_ENABLED", "False").lower() in ("true", "1")
    MULTI_SOURCE_COMPARE_ENABLED: bool = os.getenv("MULTI_SOURCE_COMPARE_ENABLED", "False").lower() in ("true", "1")
    TIER_WEIGHT_GITHUB_REPO: float = float(os.getenv("TIER_WEIGHT_GITHUB_REPO", "0.80"))
    REPO_GATE_CALIBRATED_THRESHOLD: float = float(os.getenv("REPO_GATE_CALIBRATED_THRESHOLD", "0.65"))
    REPO_MIN_CHUNKS_THRESHOLD: int = int(os.getenv("REPO_MIN_CHUNKS_THRESHOLD", "10"))
    REPO_SNAPSHOTS_DIR: Path = BASE_DIR / "data" / "github_snapshots"

    # Extended Official SAP Web & Community Sources Feature Flags (Strictly Default FALSE)
    SAP_WEB_SOURCES_ENABLED: bool = os.getenv("SAP_WEB_SOURCES_ENABLED", "False").lower() in ("true", "1")
    WEB_DOC_SNAPSHOTS_DIR: Path = BASE_DIR / "data" / "web_doc_snapshots"

    # Rate Limiting & Backoff Settings
    RATE_LIMIT_MAX_RETRIES: int = int(os.getenv("RATE_LIMIT_MAX_RETRIES", "3"))
    RATE_LIMIT_BASE_BACKOFF_SEC: float = float(os.getenv("RATE_LIMIT_BASE_BACKOFF_SEC", "2.0"))

    # Tavily web fallback
    WEB_FALLBACK_ENABLED: bool = os.getenv("WEB_FALLBACK_ENABLED", "True").lower() in ("true", "1")
    WEB_SEARCH_API_KEY: str = os.getenv("WEB_SEARCH_API_KEY", "")
    # Per-call timeout for the web-search provider (Tavily). It runs inside user requests.
    WEB_SEARCH_TIMEOUT_SECONDS: float = float(os.getenv("WEB_SEARCH_TIMEOUT_SECONDS", "15"))

    # Canonical knowledge-base source directory (at repo root if present).
    # Keep exactly one source location so ingestion results can be reconciled with
    # the on-disk inventory and an operator never has to guess which folder is live.
    DOCUMENTS_DIR: Path = (ROOT_DIR / "knowledge_base" / "documents") if (ROOT_DIR / "knowledge_base" / "documents").exists() else (BASE_DIR / "knowledge_base" / "documents")

    # Knowledge Intelligence (backend/app/services/knowledge_intel): approval-based updates of the knowledge base
    # from registered, authorized SAP sources. Off by default; nothing is fetched until a source is authorized.
    KI_ENABLED: bool = os.getenv("KI_ENABLED", "False").lower() == "true"
    # Seconds between scheduler ticks. One process holds the database lease and does the work; others wait.
    KI_TICK_SECONDS: float = float(os.getenv("KI_TICK_SECONDS", "30"))
    KI_LEASE_SECONDS: float = float(os.getenv("KI_LEASE_SECONDS", "120"))
    KI_DEFAULT_SYNC_HOURS: int = int(os.getenv("KI_DEFAULT_SYNC_HOURS", "24"))
    KI_MAX_SOURCES_PER_TICK: int = int(os.getenv("KI_MAX_SOURCES_PER_TICK", "3"))
    KI_RETRY_BASE_MINUTES: float = float(os.getenv("KI_RETRY_BASE_MINUTES", "30"))
    KI_MAX_BACKOFF_HOURS: float = float(os.getenv("KI_MAX_BACKOFF_HOURS", "24"))
    KI_MAX_CONTENT_BYTES: int = int(os.getenv("KI_MAX_CONTENT_BYTES", str(10 * 1024 * 1024)))
    # Approval window, and reminders while an update waits (0 = no reminders).
    KI_APPROVAL_EXPIRY_HOURS: int = int(os.getenv("KI_APPROVAL_EXPIRY_HOURS", "168"))
    KI_REMINDER_HOURS: int = int(os.getenv("KI_REMINDER_HOURS", "48"))
    # Relevance below this (0-1, deterministic BRIM classifier) marks an update IRRELEVANT; no approval is asked.
    KI_RELEVANCE_MIN: float = float(os.getenv("KI_RELEVANCE_MIN", "0.15"))
    # Quality gate: a probe question built from the update must rank the new content within the top
    # KI_PROBE_TOP_K of the active corpus. The similarity floor only rejects degenerate content; absolute cosine
    # values do not measure relevance on BGE-M3 (unrelated BRIM text scores 0.46-0.64 against BRIM questions).
    KI_PROBE_MIN_SIMILARITY: float = float(os.getenv("KI_PROBE_MIN_SIMILARITY", "0.30"))
    KI_PROBE_TOP_K: int = int(os.getenv("KI_PROBE_TOP_K", "10"))
    # Regression gate: baseline questions (JSONL with "query" and optional "gold_chunk_ids"). When the file is
    # absent (it is not in the production image) the check is reported as not run, never as passed.
    KI_REGRESSION_DATASET: str = os.getenv("KI_REGRESSION_DATASET", "backend/evaluation/datasets/dev_questions.jsonl")
    KI_REGRESSION_QUESTIONS: int = int(os.getenv("KI_REGRESSION_QUESTIONS", "8"))
    KI_MAX_REGRESSION_DROP: float = float(os.getenv("KI_MAX_REGRESSION_DROP", "0.10"))
    KI_MAX_DISPLACEMENT: float = float(os.getenv("KI_MAX_DISPLACEMENT", "0.5"))
    # Private copies of detected content awaiting a decision (never served, outside the documents folder).
    KI_STAGING_DIR: str = os.getenv("KI_STAGING_DIR", "")
    # Validation (embedding probes) waits while this many chat answers are running.
    KI_DEFER_WHEN_ANSWERS_AT_LEAST: int = int(os.getenv("KI_DEFER_WHEN_ANSWERS_AT_LEAST", "4"))
    # Email: "disabled" or "smtp_imap" (SMTP to send, IMAP to read replies). Credentials only from the environment.
    KI_EMAIL_PROVIDER: str = os.getenv("KI_EMAIL_PROVIDER", "disabled").strip().lower()
    KI_EMAIL_FROM: str = os.getenv("KI_EMAIL_FROM", "")
    # Comma-separated. A reply is accepted only from an address listed here that belongs to an active admin account.
    KI_EMAIL_ADMIN_RECIPIENTS: str = os.getenv("KI_EMAIL_ADMIN_RECIPIENTS", "")
    KI_EMAIL_MODE: str = os.getenv("KI_EMAIL_MODE", "immediate").strip().lower()  # immediate | daily
    KI_EMAIL_SMTP_HOST: str = os.getenv("KI_EMAIL_SMTP_HOST", "")
    KI_EMAIL_SMTP_PORT: int = int(os.getenv("KI_EMAIL_SMTP_PORT", "587"))
    KI_EMAIL_SMTP_SECURITY: str = os.getenv("KI_EMAIL_SMTP_SECURITY", "starttls").strip().lower()  # starttls | ssl
    KI_EMAIL_IMAP_HOST: str = os.getenv("KI_EMAIL_IMAP_HOST", "")
    KI_EMAIL_IMAP_PORT: int = int(os.getenv("KI_EMAIL_IMAP_PORT", "993"))
    KI_EMAIL_IMAP_FOLDER: str = os.getenv("KI_EMAIL_IMAP_FOLDER", "INBOX")
    KI_EMAIL_USERNAME: str = os.getenv("KI_EMAIL_USERNAME", "")
    KI_EMAIL_PASSWORD: str = os.getenv("KI_EMAIL_PASSWORD", "")
    KI_EMAIL_TIMEOUT_SECONDS: float = float(os.getenv("KI_EMAIL_TIMEOUT_SECONDS", "20"))
    KI_EMAIL_POLL_SECONDS: int = int(os.getenv("KI_EMAIL_POLL_SECONDS", "120"))
    KI_EMAIL_MAX_ATTEMPTS: int = int(os.getenv("KI_EMAIL_MAX_ATTEMPTS", "6"))
    # The authserv-id your receiving mail server writes in Authentication-Results (e.g. mx.google.com). Replies
    # are trusted only when that server reports dmarc=pass (or dkim=pass aligned with the sender's domain).
    KI_EMAIL_TRUSTED_AUTHSERV_ID: str = os.getenv("KI_EMAIL_TRUSTED_AUTHSERV_ID", "")
    # Public address of the web app, for links in emails (opening a link never approves anything).
    KI_PUBLIC_APP_URL: str = os.getenv("KI_PUBLIC_APP_URL", "")

    # One settings file for the whole project: the repository-root .env, which Docker Compose
    # also reads for docker-compose.yml. Template: .env.example.
    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"),
        extra="allow"
    )

# Parser children receive only an explicit, non-secret settings allowlist. They
# must never implicitly read the owner's repository-root dotenv file.
settings = Settings(_env_file=None) if os.getenv("REVCLYRA_PARSER_CHILD") == "1" else Settings()

# The one version string the API reports (root route, OpenAPI, admin system health) (audit API-19).
APP_VERSION = "1.0.0"

# SHA-256 of credentials that were committed to this repository (so anyone can read them). Only the hashes
# are kept here: the startup check refuses these values without publishing them a second time.
PUBLISHED_SECRET_HASHES = frozenset({
    "1259039c4b8b4ddd7d8acb33545d265964ff84ab57a8bf691e46dab0c7eefc18",
    "e28e503476b9a58e4293d119a4a3b4b9f55253eaae96e109d7917b05d56632d3",
    "9d360e6668c53d7abdeabb39e0bd2c9a926fba8d8ec2480460d561db35730f60",
})


def is_published_secret(value: str) -> bool:
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest() in PUBLISHED_SECRET_HASHES


MIN_SECRET_LENGTH = 32
# Tokens are signed with the shared JWT_SECRET, so only HMAC algorithms make sense; never "none".
ALLOWED_JWT_ALGORITHMS = frozenset({"HS256", "HS384", "HS512"})
MIN_ADMIN_PASSWORD_LENGTH = 12
# Placeholder passwords in .env.example. Production refuses to start with them.
TEMPLATE_PLACEHOLDER_MARKERS = ("change-me", "change_me", "changeme")


def _is_template_placeholder(value: str) -> bool:
    lowered = (value or "").lower()
    return any(marker in lowered for marker in TEMPLATE_PLACEHOLDER_MARKERS)


def production_origin_errors(s: Settings = settings) -> list:
    """Production serves browsers from explicit public HTTPS origins only."""
    origins = [origin.strip() for origin in s.ALLOWED_ORIGINS.split(",") if origin.strip()]
    expected = f"https://{s.APP_DOMAIN.strip()}" if s.APP_DOMAIN.strip() else ""
    if not origins or "*" in s.ALLOWED_ORIGINS or any(
        "localhost" in origin or "127.0.0.1" in origin for origin in origins
    ) or origins != [expected]:
        return ["Production requires ALLOWED_ORIGINS to be exactly https://<APP_DOMAIN> with no wildcard or localhost."]
    return []


def security_settings_errors(s: Settings = settings) -> list:
    """Problems that make the configured secrets unsafe; the app refuses to start on any."""
    errors = []
    if s.MFA_ENCRYPTION_KEY:
        try:
            from cryptography.fernet import Fernet
            Fernet(s.MFA_ENCRYPTION_KEY.encode("ascii"))
        except (ValueError, UnicodeError):
            errors.append("MFA_ENCRYPTION_KEY must be a dedicated valid Fernet key.")
        if s.MFA_ENCRYPTION_KEY in {s.JWT_SECRET, s.ADMIN_API_KEY, s.SUPER_ADMIN_PASSWORD}:
            errors.append("MFA_ENCRYPTION_KEY must not be reused as an authentication secret.")
    if s.JWT_ALGORITHM not in ALLOWED_JWT_ALGORITHMS:
        errors.append(f"JWT_ALGORITHM must be one of {', '.join(sorted(ALLOWED_JWT_ALGORITHMS))} (a shared-secret HMAC algorithm).")
    if not s.JWT_ISSUER.strip() or not s.JWT_AUDIENCE.strip():
        errors.append("JWT_ISSUER and JWT_AUDIENCE must not be empty.")
    if len(s.JWT_SECRET) < MIN_SECRET_LENGTH or is_published_secret(s.JWT_SECRET):
        errors.append(f"JWT_SECRET must be a private random value of at least {MIN_SECRET_LENGTH} characters.")
    if s.ADMIN_API_KEY and (len(s.ADMIN_API_KEY) < MIN_SECRET_LENGTH or is_published_secret(s.ADMIN_API_KEY)):
        errors.append(f"ADMIN_API_KEY must be empty or a private random value of at least {MIN_SECRET_LENGTH} characters.")
    if bool(s.SUPER_ADMIN_EMAIL.strip()) != bool(s.SUPER_ADMIN_PASSWORD):
        errors.append("Set both SUPER_ADMIN_EMAIL and SUPER_ADMIN_PASSWORD, or neither.")
    elif s.SUPER_ADMIN_PASSWORD and (
        len(s.SUPER_ADMIN_PASSWORD) < MIN_ADMIN_PASSWORD_LENGTH or is_published_secret(s.SUPER_ADMIN_PASSWORD)
    ):
        errors.append(f"SUPER_ADMIN_PASSWORD must be a private password of at least {MIN_ADMIN_PASSWORD_LENGTH} characters.")
    if s.ENVIRONMENT.lower() == "production":
        if not s.PARSER_PROCESS_ISOLATION or not s.PARSER_REQUIRE_OS_SANDBOX:
            errors.append("Production requires PARSER_PROCESS_ISOLATION and PARSER_REQUIRE_OS_SANDBOX.")
        if s.DEBUG:
            errors.append("DEBUG must be False in production.")
        if not s.RATE_LIMIT_ENABLED:
            errors.append("RATE_LIMIT_ENABLED must be True in production.")
        try:
            redis = urlparse(s.REDIS_URL)
            redis_valid = redis.scheme in {"redis", "rediss"} and bool(redis.hostname)
            redis.port  # Validate malformed/out-of-range ports without logging the URL.
        except ValueError:
            redis_valid = False
        if not redis_valid:
            errors.append("REDIS_URL must specify a redis:// or rediss:// host in production; local counters are not shared.")
        errors.extend(production_origin_errors(s))
        if not s.SSRF_REQUIRE_PROXY:
            errors.append("SSRF_REQUIRE_PROXY must be True in production; configure the approved outbound egress proxy.")
        else:
            try:
                proxy = urlparse(s.OUTBOUND_HTTP_PROXY_URL)
                proxy_valid = (proxy.scheme in {"http", "https"} and bool(proxy.hostname)
                               and proxy.path in {"", "/"} and not proxy.query and not proxy.fragment)
                proxy.port
            except ValueError:
                proxy_valid = False
            if not proxy_valid:
                errors.append("OUTBOUND_HTTP_PROXY_URL must specify the approved HTTP(S) proxy when SSRF_REQUIRE_PROXY is True.")
        if _is_template_placeholder(urlparse(s.DATABASE_URL).password or ""):
            errors.append("DATABASE_URL still uses the template database password; set a private one (production).")
        if _is_template_placeholder(s.SUPER_ADMIN_PASSWORD):
            errors.append("SUPER_ADMIN_PASSWORD still uses a template value; set a private one (production).")
    return errors

