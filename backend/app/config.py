from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Built-in development defaults. Fine locally; refused when ENVIRONMENT is a
# deployed one (see _validate_deployment).
_DEV_SECRET_KEY = "dev-secret"
_DEPLOYED_ENVS = {"production", "prod", "staging"}


class Settings(BaseSettings):
    """Runtime configuration. All values have sensible defaults so the app boots
    with zero env vars for local development."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Deployment context. "development" (default) keeps the dev-default secrets
    # usable; a deployed value (production/staging) makes them a hard startup error.
    ENVIRONMENT: str = "development"

    # Signed session-cookie lifetime.
    SESSION_TTL_HOURS: int = 168

    # ---- signup + workspaces + per-tenant abuse caps ----
    ALLOW_SIGNUP: bool = True
    MAX_USERS: int = 300  # reject signup past this many accounts (whole instance)
    SIGNUPS_PER_IP_PER_HOUR: int = 5
    JOINS_PER_IP_PER_HOUR: int = 10
    MAX_WORKSPACES: int = 200
    MAX_MEMBERS_PER_WORKSPACE: int = 25
    MAX_KEYS_PER_WORKSPACE: int = 25
    MAX_OPEN_INVITES_PER_WORKSPACE: int = 50
    INVITE_TTL_DAYS: int = 14
    MAX_USAGE_ROWS_PER_WORKSPACE: int = 20000  # proxy stops recording past this
    PLAYGROUND_REQUESTS_PER_HOUR: int = 120  # per workspace
    MAX_MODEL_PRICING_PER_WORKSPACE: int = 100  # workspace-owned price-override entries

    # ---- live mode: a workspace attaches its own provider key(s) + a monthly cap per provider ----
    ALLOW_LIVE_KEYS: bool = True
    # Default monthly live-spend cap for a provider whose key has no explicit cap. Unset (the default) means no limit:
    # a provider is capped only when an admin sets a cap for it (or an operator sets this).
    LIVE_CAP_DEFAULT_USD: float | None = None

    # ---- provider-credential encryption ----
    # A urlsafe-base64 32-byte Fernet key. REQUIRED when ENVIRONMENT is deployed
    # (production/prod/staging) — the app refuses to start without it. Empty is
    # allowed only in development/test, where it is derived from SECRET_KEY.
    ENCRYPTION_KEY: str = ""

    # Postgres. Render/Neon hand out `postgres://` or `postgresql://`; `sqlalchemy_url`
    # rewrites the scheme to the psycopg3 driver.
    DATABASE_URL: str = "postgresql+psycopg://llm:llm@localhost:5432/llmtracker"

    # Redis, for atomic/distributed rate limiting (app/ratelimit.py). Empty => every
    # rate-limit check uses the in-process fallback directly (correct for today's
    # single-instance deployment; see ratelimit.py's module docstring for the
    # fail-open-with-local-fallback design once this is set and later unreachable).
    REDIS_URL: str = ""

    # HMAC pepper for virtual-key hashing + session-cookie signing. Never stored
    # alongside the hash.
    SECRET_KEY: str = "dev-secret"

    # Comma-separated origins for local dev (Vite on :5173). Empty in prod (same origin).
    CORS_ORIGINS: str = ""

    # ---- developer-integration guide (GET /api/integration, app/integration.py) ----
    # The single place the gateway URLs shown to developers come from. Give the gateway ROOT (no
    # /v1): the OpenAI SDK needs root + /v1, while the Anthropic and Gemini SDKs append their own
    # path and need the root itself — app.integration derives each form. A trailing /v1 here is
    # tolerated and stripped. Override per deployment without a code change.
    GATEWAY_PUBLIC_URL: str = "https://llm-usage-tracker-97q0.onrender.com"
    GATEWAY_LOCAL_URL: str = "http://127.0.0.1:8000"

    # ---- provider credentials (server-side; a workspace key can also be attached in-app) ----
    OPENAI_API_KEY: str = ""
    ANTHROPIC_API_KEY: str = ""
    OPENROUTER_API_KEY: str = ""
    GEMINI_API_KEY: str = ""  # Google AI Studio key; used via the OpenAI-compatible endpoint
    # Amazon Bedrock API key (the bearer-token kind, from the Bedrock console). Bedrock is regional, so every
    # call goes to BEDROCK_REGION; the region is one setting for the whole instance, not per workspace.
    BEDROCK_API_KEY: str = ""
    BEDROCK_REGION: str = "us-east-1"

    # Seconds to cache a provider liveness check.
    PROVIDER_CHECK_TTL: int = 300

    # Store truncated prompt/response text on usage_logs for the Requests log view.
    # Off by default — request bodies can contain sensitive data.
    LOG_BODIES: bool = False

    # ---- idempotency (app/idempotency.py) ----
    # How long a stored Idempotency-Key result is honored before it expires and
    # an identical request is treated as fresh (matches the common provider TTL).
    IDEMPOTENCY_TTL_HOURS: int = 24
    # Max stored (encrypted) replay body. A larger response (big base64 image,
    # audio) is recorded terminal-but-not-replayable rather than bloating the DB.
    IDEMPOTENCY_MAX_REPLAY_BYTES: int = 262_144  # 256 KiB
    # A claim stuck in_progress longer than this (e.g. a crashed leader) may be
    # reclaimed. Tied to the max provider call timeout (60s in app/providers.py)
    # plus margin — deliberately NOT an arbitrarily short value, so a slow-but-
    # live request is never stolen out from under itself.
    IDEMPOTENCY_INFLIGHT_TIMEOUT_SECONDS: int = 120

    # ---- content logging (app/content_capture.py) ----
    # Per-workspace and OPT-IN (workspaces.content_logging_enabled, default off): prompts and responses are
    # stored Fernet-encrypted in `usage_content`, readable only by that workspace's admins, and expire after
    # CONTENT_RETENTION_DAYS. The retention is capped at 30 days by validation — it cannot be configured longer.
    # Independent of the legacy global LOG_BODIES flag above.
    CONTENT_RETENTION_DAYS: int = Field(default=30, ge=1, le=30)

    # --- Guardrails (content rules on virtual keys; see docs/guardrails.md). OFF unless GUARDRAILS_ENABLED=true:
    # with it off nothing is evaluated, nothing is written, and the gateway behaves exactly as before.
    GUARDRAILS_ENABLED: bool = False
    # Blocked usage rows and guardrail hits are deleted after this many days. A SEPARATE setting from content
    # logging's retention on purpose (that one can be set shorter); it can never exceed 30.
    GUARDRAIL_RETENTION_DAYS: int = Field(default=30, ge=1, le=30)
    # Evidence (a blocked usage row + its hits) is recorded at most this many times per workspace per hour. Only the
    # RECORDING is throttled: a matching request is always blocked/flagged, whatever this is set to (0 = no evidence).
    GUARDRAIL_RECORDING_CEILING_PER_HOUR: int = Field(default=1000, ge=0, le=100_000)
    # Total evaluation time per request. Hard maximum 100 ms: it can be lowered, never raised. When it runs out the
    # request goes through, marked "unchecked", and any block already found still blocks.
    GUARDRAIL_EVAL_BUDGET_MS: int = Field(default=100, ge=1, le=100)
    GUARDRAIL_REGEX_TIMEOUT_MS: int = Field(default=10, ge=1, le=100)  # per rule, per scan
    GUARDRAIL_SCAN_CAP_CHARS: int = Field(default=1_000_000, ge=1_000, le=1_000_000)
    # Limits (enforced when rules are saved, and again at evaluation).
    GUARDRAIL_MAX_PATTERN_CHARS: int = Field(default=200, ge=1, le=200)
    GUARDRAIL_MAX_RULES_PER_SET: int = Field(default=50, ge=1, le=50)
    GUARDRAIL_MAX_SETS_PER_KEY: int = Field(default=5, ge=1, le=5)
    GUARDRAIL_MAX_RULES_PER_KEY: int = Field(default=100, ge=1, le=100)
    GUARDRAIL_MAX_SETS_PER_WORKSPACE: int = Field(default=20, ge=1, le=20)
    GUARDRAIL_MAX_HITS_PER_REQUEST: int = Field(default=20, ge=1, le=20)
    # Size limits per stored side (request / response), measured on the redacted UTF-8 text before encryption;
    # anything beyond is cut and flagged as truncated. A single text field is cut at CONTENT_MAX_FIELD_CHARS.
    CONTENT_MAX_BYTES: int = Field(default=32_768, ge=1_024, le=262_144)
    CONTENT_MAX_FIELD_CHARS: int = Field(default=8_000, ge=100, le=100_000)
    # Capture is skipped (never deleting unexpired content) once a workspace holds this many live rows.
    CONTENT_MAX_ROWS_PER_WORKSPACE: int = Field(default=2_000, ge=1)

    # ---- image logging (app/content_images.py) ----
    # A SECOND opt-in (workspaces.image_logging_enabled, default off; text logging never enables it). Images are
    # stored Fernet-encrypted as BYTEA in the same Postgres, expire with their text record, and are only ever
    # taken from bytes already embedded in the request/response (never fetched from a URL). Caps are on bytes as
    # STORED (encrypted, ~1.37x the image); capture is skipped, never failed, when a cap is reached.
    CONTENT_IMAGE_MAX_BYTES: int = Field(default=2_000_000, ge=10_000, le=10_000_000)  # one image, decoded
    CONTENT_IMAGE_MAX_PER_REQUEST: int = Field(default=4, ge=1, le=16)
    CONTENT_IMAGE_MAX_REQUEST_BYTES: int = Field(default=6_000_000, ge=10_000, le=40_000_000)
    CONTENT_IMAGE_MAX_BYTES_PER_WORKSPACE: int = Field(default=50_000_000, ge=1_000_000)
    CONTENT_IMAGE_MAX_BYTES_TOTAL: int = Field(default=150_000_000, ge=1_000_000)  # all workspaces: protects the DB
    # Expired content is hidden on every read at once; this is how often (at most) a signed-in or virtual-key
    # request also triggers one batch of PHYSICAL deletion, so storage is reclaimed even when logging is off or
    # traffic is low. (A startup sweep and capture/admin-page sweeps exist as well.)
    CONTENT_SWEEP_INTERVAL_SECONDS: int = Field(default=3600, ge=60, le=86_400)

    VERSION: str = "0.19.0"

    # ---- deployment identity (drift monitoring) ----
    # Set automatically by Render at runtime, for every runtime including Docker
    # (RENDER_GIT_COMMIT / RENDER_GIT_BRANCH — see GET /version). Empty off-Render
    # (local, docker-compose): /version then reports commit/branch as null rather
    # than fabricating a local SHA. Distinct from VERSION — VERSION is the
    # hand-maintained release string; this is the exact deployed commit identity.
    RENDER_GIT_COMMIT: str = ""
    RENDER_GIT_BRANCH: str = ""

    @model_validator(mode="after")
    def _validate_deployment(self) -> "Settings":
        """Fail closed on unsafe config in a deployed ENVIRONMENT."""
        if self.ENVIRONMENT.strip().lower() not in _DEPLOYED_ENVS:
            return self
        errors = []
        if self.SECRET_KEY == _DEV_SECRET_KEY:
            errors.append("SECRET_KEY is still the built-in development default")
        if not self.ENCRYPTION_KEY.strip():
            # No silent derivation from SECRET_KEY in a deployed env: rotating
            # SECRET_KEY would then orphan every stored provider credential.
            errors.append(
                "ENCRYPTION_KEY is required (a Fernet key: urlsafe-base64, 32 bytes) — "
                "it must not be derived from SECRET_KEY outside development"
            )
        if errors:
            raise ValueError(
                f"ENVIRONMENT={self.ENVIRONMENT!r}: " + "; ".join(errors)
            )
        return self

    @property
    def sqlalchemy_url(self) -> str:
        url = self.DATABASE_URL
        if url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql://", 1)
        if url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+psycopg://", 1)
        return url

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    def provider_api_key(self, provider: str) -> str:
        return {
            "openai": self.OPENAI_API_KEY,
            "anthropic": self.ANTHROPIC_API_KEY,
            "openrouter": self.OPENROUTER_API_KEY,
            "gemini": self.GEMINI_API_KEY,
            "bedrock": self.BEDROCK_API_KEY,
        }.get(provider, "")


settings = Settings()
