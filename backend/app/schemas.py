from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

BudgetPeriod = Literal["day", "week", "month", "custom"]

# Every dollar amount a client can send (key budget, provider cap, model price) lands in a Numeric(12, 6) column:
# six decimals, at most 999,999.999999. Anything outside that used to reach the database and come back as a bare 500,
# and a positive amount below one millionth was silently stored as 0 (which, for a budget, blocks every call).
USD_MAX = 999_999
USD_MIN_POSITIVE = 0.000001


def _usd_precision(v: float) -> float:
    if 0 < v < USD_MIN_POSITIVE:
        raise ValueError(f"must be 0 or at least {USD_MIN_POSITIVE:.6f} (amounts are stored to six decimals)")
    return v


Usd = Annotated[float, Field(ge=0, le=USD_MAX, allow_inf_nan=False), AfterValidator(_usd_precision)]


# ---- keys ----
# {provider: [model, ...]} — restricts that provider to an explicit model
# allow-list on the key. A provider absent from this dict keeps its default
# "every model allowed" behavior.
AllowedModelsIn = dict[str, list[str]]


class KeyCreate(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    allowed_providers: list[str] = Field(min_length=1)
    allow_live: bool = False
    default_provider: str | None = None
    assigned_user_id: int | None = None  # a Team Member of this workspace, or null
    monthly_budget_usd: Usd | None = None
    budget_period: BudgetPeriod = "month"
    budget_start: date | None = None  # required when budget_period == "custom"
    budget_end: date | None = None  # inclusive end date
    expires_at: datetime | None = None  # null = never expires
    allowed_models: AllowedModelsIn | None = None
    # Per-key content logging: default OFF; also needs the workspace master switches (see VirtualKey)
    content_logging_enabled: bool = False
    image_logging_enabled: bool = False
    guardrail_rule_set_ids: list[int] | None = None  # content rule sets to attach (admin; see /api/guardrails)


class KeyUpdate(BaseModel):
    allow_live: bool | None = None
    default_provider: str | None = None
    assigned_user_id: int | None = None
    clear_assignment: bool = False
    monthly_budget_usd: Usd | None = None
    budget_period: BudgetPeriod | None = None
    budget_start: date | None = None
    budget_end: date | None = None
    clear_budget: bool = False
    expires_at: datetime | None = None
    clear_expiry: bool = False
    allowed_models: AllowedModelsIn | None = None
    clear_allowed_models: bool = False
    content_logging_enabled: bool | None = None
    image_logging_enabled: bool | None = None
    guardrail_rule_set_ids: list[int] | None = None  # replaces the attached rule sets; [] detaches all


class KeyCreated(BaseModel):
    id: int
    label: str
    key: str  # full raw key — returned exactly once
    key_prefix: str
    allowed_providers: list[str]
    allow_live: bool
    default_provider: str | None
    monthly_budget_usd: float | None
    budget_period: str
    budget_start: datetime | None
    budget_end: datetime | None
    expires_at: datetime | None
    created_at: datetime
    content_logging_enabled: bool = False
    image_logging_enabled: bool = False


class KeyOut(BaseModel):
    id: int
    label: str
    key_prefix: str
    assigned_username: str | None = None  # the Team Member it's assigned to (admin view)
    allowed_providers: list[str]
    allow_live: bool
    default_provider: str | None
    monthly_budget_usd: float | None
    budget_period: str
    budget_start: datetime | None
    budget_end: datetime | None
    expires_at: datetime | None
    spend_period: float
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    deleted_at: datetime | None = None  # set for a soft-deleted (revoked) key; shown in a separate view
    requests: int
    total_tokens: int
    cost: float
    unpriced_requests: int = 0  # of `requests`, how many have no cost (the model has no price yet)
    content_logging_enabled: bool = False
    image_logging_enabled: bool = False
    guardrail_rule_set_ids: list[int] = []  # content rules attached to this key (admin view)


# ---- providers ----
class ProviderStatus(BaseModel):
    provider: str
    env_var: str
    configured_via_env: bool
    breaker_open: bool
    breaker_failures: int


# ---- account (personal, workspace-agnostic) ----
class WorkspaceRef(BaseModel):
    id: int
    name: str
    role: str  # "admin" | "member"


class AccountOut(BaseModel):
    username: str
    workspace: WorkspaceRef | None
    live_cap_default_usd: float | None = None  # null => no default limit


class KeyInspect(BaseModel):
    label: str
    allow_live: bool
    providers: list[dict]  # {provider, ready}  ready = a workspace key exists for it


# ---- proxy ----
class ChatRequest(BaseModel):
    provider: str
    model: str
    prompt: str | None = None
    messages: list[dict] | None = None


class OpenAIChatRequest(BaseModel):
    """Subset of the OpenAI chat-completions request. Extra fields are accepted
    and ignored so the OpenAI SDK works unmodified."""

    model_config = ConfigDict(extra="allow")

    model: str
    messages: list[dict]
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None


class Usage(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class ChatResponse(BaseModel):
    request_id: str
    provider: str
    model: str
    response: str
    usage: Usage
    cost: float | None  # None => cost_source "unknown"
    # "provider" (real charge) | "workspace" (this workspace's own price override) |
    # "configured" (built-in/JSON price table) | "unknown"
    cost_source: str
    pricing: dict
    latency_ms: int


# ---- model pricing registry (workspace-owned price overrides) ----
class ModelPricingIn(BaseModel):
    provider: str
    model: str = Field(min_length=1, max_length=200)
    input_per_1m: Usd
    output_per_1m: Usd


class ModelPricingOut(BaseModel):
    id: int
    provider: str
    model: str
    input_per_1m: float
    output_per_1m: float
    created_at: datetime
    updated_at: datetime
