const BASE = import.meta.env.VITE_API_BASE_URL ?? "";

// CSRF: the server sets a readable `csrf_token` cookie next to the (HttpOnly)
// session cookie; every unsafe request must echo it back in X-CSRF-Token. Safe
// methods need nothing. See backend/app/csrf.py.
const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

export function csrfToken(): string | null {
  const m = document.cookie.match(/(?:^|;\s*)csrf_token=([^;]*)/);
  return m ? decodeURIComponent(m[1]) : null;
}

// Expired sessions. A 401 from the cookie-authenticated /api surface means the session is gone (it expired, or the
// account was removed elsewhere): the app is told so it can drop to signed-out and show the login page. It is NOT
// raised for /api/auth/login|signup (a 401 there only means "wrong username or password"), nor for the /v1
// virtual-key API the Playground calls through this same function (a 401 there is a bad or revoked virtual key, not
// a session). Other 403s (not an admin, no workspace, key paused) are real answers and never sign the user out.
let sessionExpiredHandler: (() => void) | null = null;

export function setSessionExpiredHandler(fn: (() => void) | null): void {
  sessionExpiredHandler = fn;
}

const AUTH_ENTRY_PATHS = new Set(["/api/auth/login", "/api/auth/signup"]);

function isSessionRequest(path: string): boolean {
  const p = path.split("?")[0];
  return p.startsWith("/api/") && !AUTH_ENTRY_PATHS.has(p);
}

// The server's CSRF rejection (backend/app/csrf.py): a 403 whose detail starts with "CSRF token".
function isCsrfRejection(status: number, detail: unknown): boolean {
  return status === 403 && typeof detail === "string" && detail.startsWith("CSRF token");
}

/** The server answered with an error status. `status` lets a caller tell "signed out" (401) from "broken" (5xx). */
export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** The request never got an answer (offline, DNS, the server is down). Not the same as being signed out. */
export class NetworkError extends Error {
  constructor() {
    super("Can't reach the server. Check your connection and try again.");
    this.name = "NetworkError";
  }
}

/** True when a failure means "the server is unreachable or broken", not "you are signed out" or "bad request". */
export function isConnectionProblem(e: unknown): boolean {
  return e instanceof NetworkError || (e instanceof ApiError && e.status >= 500);
}

async function req<T>(path: string, init: RequestInit = {}, retriedAfterCsrf = false): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const token = SAFE_METHODS.has(method) ? null : csrfToken();
  let res: Response;
  try {
    res = await fetch(BASE + path, {
      ...init,
      credentials: "include", // carry the session cookie
      headers: {
        "Content-Type": "application/json",
        ...(token ? { "X-CSRF-Token": token } : {}),
        ...(init.headers ?? {}),
      },
    });
  } catch {
    throw new NetworkError();
  }
  if (!res.ok) {
    let detail: unknown = res.statusText;
    try {
      detail = (await res.json())?.detail ?? detail;
    } catch {
      /* body was not JSON */
    }
    if (isSessionRequest(path)) {
      if (res.status === 401) {
        sessionExpiredHandler?.();
      } else if (isCsrfRejection(res.status, detail) && !retriedAfterCsrf) {
        // The csrf_token cookie is missing or stale while the session may still be valid (a session older than the
        // CSRF rollout, a cleared cookie). GET /api/auth/me re-issues it. The server refused this request before
        // running it, so retrying once is safe. If /me says signed out, it is the session that expired.
        const me = await req<{ authenticated: boolean }>("/api/auth/me");
        if (me.authenticated) return req<T>(path, init, true);
        sessionExpiredHandler?.();
      }
    }
    throw new ApiError(friendlyDetail(detail), res.status);
  }
  return (await res.json()) as T;
}

/** A readable message for an error body. FastAPI sends request-validation failures as a LIST of
 *  {type, loc, msg, ...}; showing that raw (as it used to be) put JSON in front of the user. */
export function friendlyDetail(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (
    Array.isArray(detail) &&
    detail.length > 0 &&
    detail.every((d) => d && typeof d === "object" && "msg" in (d as object))
  ) {
    const msgs = (detail as { loc?: unknown[]; type?: string; msg: string }[]).map((d) => {
      const field = String(Array.isArray(d.loc) ? (d.loc[d.loc.length - 1] ?? "") : "");
      const type = String(d.type ?? "");
      if (field === "username" && (type === "string_pattern_mismatch" || type.startsWith("string_too_"))) {
        return "Username can only use letters, digits, . _ - (3-32 characters, no spaces, and no @: it is not an email address).";
      }
      if (field === "password" && type === "string_too_short") return "Password must be at least 8 characters.";
      if (!field) return d.msg;
      return `${field.charAt(0).toUpperCase()}${field.slice(1).replace(/_/g, " ")}: ${d.msg}`;
    });
    return [...new Set(msgs)].join(" ");
  }
  return JSON.stringify(detail);
}

// ---- types ----
export const PROVIDERS = ["openai", "anthropic", "gemini", "bedrock", "openrouter"] as const;
export type Provider = (typeof PROVIDERS)[number];
export type WorkspaceRole = "admin" | "member";

export interface ModelInfo {
  provider: string;
  model: string;
  input_per_1m: number;
  output_per_1m: number;
}

export interface ProviderEnvStatus {
  provider: string;
  env_var: string;
  configured_via_env: boolean;
  breaker_open: boolean;
  breaker_failures: number;
}

export interface WorkspaceRef {
  id: number;
  name: string;
  role: WorkspaceRole;
}

export interface AuthUser {
  id: number;
  username: string;
  workspace: WorkspaceRef | null;
}

export interface Account {
  username: string;
  workspace: WorkspaceRef | null;
  live_cap_default_usd: number | null; // null => no default limit
}

export interface WorkspaceProvider {
  provider: string;
  configured: boolean;
  source: "env" | "workspace" | "none";
  last4: string | null;
  region?: string | null; // Amazon Bedrock only: the AWS region the gateway calls
  monthly_cap_usd: number | null; // null => the default applies (no limit unless the server sets one)
  spend_this_month: number;
}

export interface WorkspaceMember {
  user_id: number;
  username: string;
  role: WorkspaceRole;
  assigned_keys: number;
  requests: number;
  cost: number;
}

export interface WorkspaceInvite {
  id: number;
  code: string;
  label: string | null;
  created_at?: string;
  expires_at: string;
}

export interface ContentLoggingState {
  enabled: boolean;
  retention_days: number;
  updated_at: string | null;
  // admins only: how many (non-revoked) keys have their own switch on
  keys_total?: number;
  keys_logging?: number;
  keys_logging_images?: number;
}

export interface ImageLoggingState {
  enabled: boolean;
  updated_at: string | null;
  // admins only
  used_bytes?: number;
  cap_bytes?: number;
  max_image_bytes?: number;
  max_per_request?: number;
  global_full?: boolean;
}

export interface WorkspaceDetail {
  id: number;
  name: string;
  role: WorkspaceRole;
  content_logging?: ContentLoggingState;
  image_logging?: ImageLoggingState;
  members?: WorkspaceMember[];
  invites?: WorkspaceInvite[];
  providers?: WorkspaceProvider[];
}

export type BudgetPeriod = "day" | "week" | "month" | "custom";

// "workspace" = this workspace's own model_pricing override (see ModelPricingRow)
export type CostSource = "provider" | "workspace" | "configured" | "unknown";

export interface ModelPricingRow {
  id: number;
  provider: string;
  model: string;
  input_per_1m: number;
  output_per_1m: number;
  created_at: string;
  updated_at: string;
}

export type IntegrationTarget = "hosted" | "local";
export type IntegrationProviderId = "openai" | "anthropic" | "gemini" | "bedrock";

export interface IntegrationProvider {
  provider: IntegrationProviderId;
  label: string;
  sdk: string;
  intro?: string; // lead-in shown above the steps (OpenAI and Amazon Bedrock)
  install: string;
  gateway_url: string;
  base_url: string;
  endpoint: string;
  env_vars: { name: string; value: string; comment: string }[];
  env_file: string;
  code: string;
  alt_title?: string; // a second, explicit-configuration snippet (OpenAI and Amazon Bedrock)
  alt_code?: string;
  model_example: string;
  notes: string[];
  requirements: string[];
}

export interface IntegrationGuideData {
  target: IntegrationTarget;
  gateway_url: string;
  targets: Record<IntegrationTarget, string>;
  general_notes: string[];
  providers: IntegrationProvider[];
}

export interface KeyRow {
  unpriced_requests?: number; // of `requests`, how many have no cost (the model has no price yet)
  // Per-key content logging (default off). A key is only captured when the workspace master switch is on too.
  content_logging_enabled?: boolean;
  image_logging_enabled?: boolean;
  guardrail_rule_set_ids?: number[]; // content rule sets attached to this key (admin view)
  id: number;
  label: string;
  key_prefix: string;
  assigned_username: string | null;
  allowed_providers: string[];
  allow_live: boolean;
  default_provider: string | null;
  monthly_budget_usd: number | null;
  budget_period: BudgetPeriod;
  budget_start: string | null;
  budget_end: string | null;
  expires_at: string | null; // null = never expires
  spend_period: number;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  deleted_at?: string | null; // set once a revoked key is deleted; it then lives in the "Deleted keys" view
  requests: number;
  total_tokens: number;
  cost: number;
}

export interface KeyCreated {
  id: number;
  label: string;
  key: string;
  key_prefix: string;
  allowed_providers: string[];
  allow_live: boolean;
  default_provider: string | null;
  monthly_budget_usd: number | null;
  budget_period: BudgetPeriod;
  budget_start: string | null;
  budget_end: string | null;
  expires_at: string | null;
  created_at: string;
  content_logging_enabled?: boolean;
  image_logging_enabled?: boolean;
}

export interface RequestRow {
  id: number;
  ts: string;
  request_id: string;
  key_id: number;
  key_label: string;
  key_prefix: string;
  provider: string;
  model: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost: number | null;
  cost_source: CostSource;
  latency_ms: number;
  status: string; // "success" | "error", or "blocked" (stopped before any provider call: no tokens, no cost)
  /** null for an ordinary request; set once a content rule applies */
  guardrail?: "flagged" | "blocked" | "unchecked" | null;
  /** the rules that matched (unexpired matches only) */
  guardrail_rules?: { rule_name: string; action: GuardrailAction }[];
  prompt_preview: string | null;
  response_preview: string | null;
  has_content?: boolean;
}

export type ContentStatus = "available" | "expired" | "not_captured" | "unreadable";

export interface StoredContent {
  v: number;
  kind: string;
  request: Record<string, unknown> & {
    messages?: { role: string; text: string }[];
    system?: string;
    input?: string | string[];
    prompt?: string;
  };
  response: { text: string; summary: string };
  images_skipped?: { role: "input" | "output"; reason: string }[];
}

export interface StoredImage {
  id: number;
  role: "input" | "output";
  position: number;
  mime: string;
  bytes: number;
}

export interface RequestContent {
  usage_id: number;
  retention_days: number;
  content_status: ContentStatus;
  content: StoredContent | null;
  images?: StoredImage[];
  kind?: string;
  created_at?: string;
  expires_at?: string;
  request_truncated?: boolean;
  response_truncated?: boolean;
}

export interface KeyInspect {
  label: string;
  allow_live: boolean;
  providers: { provider: string; ready: boolean }[]; // ready = a workspace key exists
}

export interface UsageSummary {
  total_requests: number;
  total_tokens: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_cost: number;
  cost_actual: number;
  cost_estimated: number;
  latency_p50_ms: number;
  latency_p95_ms: number;
  error_rate: number;
  errors: number;
  blocked_requests?: number; // stopped before any provider call; never included in the counts above
  tokens_per_sec: number;
  active_keys: number;
  unpriced_requests?: number; // requests with no cost at all (the model has no price yet)
}

export interface TimeseriesPoint {
  day: string;
  provider: string;
  requests: number;
  total_tokens: number;
  cost: number;
  unpriced_requests?: number;
}

export interface ByKeyRow {
  unpriced_requests?: number; // of `requests`, how many have no cost (the model has no price yet)
  key_id: number;
  label: string;
  key_prefix: string;
  requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost: number;
  last_used_at: string | null;
}

export interface ByModelRow {
  provider: string;
  model: string;
  requests: number;
  total_tokens: number;
  cost: number;
}

export interface ChatResult {
  request_id: string;
  provider: string;
  model: string;
  response: string;
  usage: { prompt_tokens: number; completion_tokens: number; total_tokens: number };
  cost: number | null;
  cost_source: CostSource;
  pricing: { input_per_1m: number | null; output_per_1m: number | null; source: string };
  latency_ms: number;
}

// ---- guardrails (content rules) ----
export type GuardrailKind = "phrase" | "regex" | "preset";
export type GuardrailAction = "flag" | "block";

export interface GuardrailRule {
  id: number;
  name: string;
  kind: GuardrailKind;
  pattern: string | null;
  preset_id: string | null;
  action: GuardrailAction;
  whole_word: boolean;
  enabled: boolean;
  position: number;
}

export interface GuardrailRuleSet {
  id: number;
  name: string;
  description: string | null;
  enabled: boolean;
  rules: GuardrailRule[];
  key_ids: number[];
}

export interface GuardrailLimits {
  pattern_chars: number;
  rules_per_set: number;
  sets_per_key: number;
  rules_per_key: number;
  sets_per_workspace: number;
}

export interface GuardrailRuleSets {
  enabled: boolean; // GUARDRAILS_ENABLED: while false, rules are saved but nothing is enforced
  limits: GuardrailLimits;
  items: GuardrailRuleSet[];
}

export interface GuardrailPreset {
  id: string;
  label: string;
  description: string;
}

export interface GuardrailRuleInput {
  name: string;
  kind: GuardrailKind;
  pattern?: string | null;
  preset_id?: string | null;
  action: GuardrailAction;
  whole_word?: boolean;
  enabled?: boolean;
}

export interface GuardrailStatus {
  enabled: boolean;
  last_24h: { blocked: number; flagged: number; unchecked: number };
  recording: { ceiling_per_hour: number; throttled_at: string | null };
  evidence_gaps: { ts: string; count?: number; reasons?: string[] }[];
  retention_days: number;
}

export interface GuardrailActivity {
  id: number;
  ts: string;
  actor_user_id: number | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  detail: Record<string, unknown>;
}

export interface GuardrailHitGroup {
  key_id: number;
  key_label: string;
  key_prefix: string;
  rule_id: number | null;
  rule_name: string;
  rule_set_name: string;
  rule_kind: GuardrailKind;
  action: GuardrailAction;
  total: number;
  unread: number;
  last_seen: string;
  last_hit_id: number;
}

export interface GuardrailHit {
  id: number;
  ts: string;
  usage_id: number;
  request_id: string;
  key_id: number;
  key_label: string;
  provider: string;
  model: string;
  request_status: string;
  rule_id: number | null;
  rule_name: string;
  rule_set_name: string;
  rule_kind: GuardrailKind;
  action: GuardrailAction;
  source_role: string | null;
  occurrences: number;
  snippet: string | null;
  /** the words that matched, as written (word/phrase rules only); the snippet has [matched] in their place */
  matched_text?: string | null;
  snippet_available: boolean;
  reviewed: boolean;
}

export interface GuardrailTestResult {
  matched: boolean;
  occurrences: number;
  snippet: string | null;
  matched_text?: string | null;
  unchecked: boolean;
}

export const api = {
  health: () => req<{ status: string; version: string }>("/healthz"),
  models: () => req<ModelInfo[]>("/api/models"),

  // ---- auth ----
  me: () => req<{ authenticated: boolean; user: AuthUser | null }>("/api/auth/me"),
  login: (username: string, password: string) =>
    req<{ authenticated: boolean; user: AuthUser }>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),
  signup: (username: string, password: string) =>
    req<{ authenticated: boolean; user: AuthUser }>("/api/auth/signup", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),
  logout: () => req<{ authenticated: boolean }>("/api/auth/logout", { method: "POST" }),

  // ---- account (personal) ----
  getAccount: () => req<Account>("/api/account"),
  deleteAccount: () => req<{ deleted: boolean }>("/api/account", { method: "DELETE" }),

  // ---- workspace ----
  getWorkspace: () => req<WorkspaceDetail>("/api/workspace"),
  createWorkspace: (name: string) =>
    req<WorkspaceDetail>("/api/workspace", {
      method: "POST",
      body: JSON.stringify({ name }),
    }),
  renameWorkspace: (name: string) =>
    req<WorkspaceDetail>("/api/workspace", {
      method: "PATCH",
      body: JSON.stringify({ name }),
    }),
  setContentLogging: (enabled: boolean) =>
    req<WorkspaceDetail>("/api/workspace/content-logging", {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    }),
  deleteStoredContent: () => req<{ deleted: number }>("/api/workspace/content", { method: "DELETE" }),
  deleteWorkspace: () => req<{ deleted: boolean }>("/api/workspace", { method: "DELETE" }),
  leaveWorkspace: () => req<{ left: boolean }>("/api/workspace/leave", { method: "POST" }),
  joinWorkspace: (code: string) =>
    req<WorkspaceDetail>("/api/workspace/join", {
      method: "POST",
      body: JSON.stringify({ code }),
    }),
  createInvite: (label?: string) =>
    req<WorkspaceInvite>("/api/workspace/invites", {
      method: "POST",
      body: JSON.stringify({ label: label?.trim() || null }),
    }),
  revokeInvite: (id: number) =>
    req<{ revoked: boolean }>(`/api/workspace/invites/${id}`, { method: "DELETE" }),
  removeMember: (userId: number) =>
    req<{ removed: boolean }>(`/api/workspace/members/${userId}`, { method: "DELETE" }),
  workspaceProviders: () => req<WorkspaceProvider[]>("/api/workspace/providers"),
  setWorkspaceProviderKey: (provider: string, apiKey: string) =>
    req<{ provider: string; last4: string; valid: boolean }>(
      `/api/workspace/providers/${provider}/key`,
      { method: "PUT", body: JSON.stringify({ api_key: apiKey }) },
    ),
  clearWorkspaceProviderKey: (provider: string) =>
    req<{ provider: string }>(`/api/workspace/providers/${provider}/key`, {
      method: "DELETE",
    }),
  setWorkspaceProviderCap: (provider: string, monthlyCapUsd: number | null) =>
    req<WorkspaceProvider[]>(`/api/workspace/providers/${provider}/cap`, {
      method: "PATCH",
      body: JSON.stringify({ monthly_cap_usd: monthlyCapUsd }),
    }),

  // ---- model pricing registry (workspace-owned price overrides) ----
  listModelPricing: () => req<ModelPricingRow[]>("/api/workspace/pricing"),
  upsertModelPricing: (input: {
    provider: string;
    model: string;
    input_per_1m: number;
    output_per_1m: number;
  }) =>
    req<ModelPricingRow>("/api/workspace/pricing", {
      method: "PUT",
      body: JSON.stringify(input),
    }),
  deleteModelPricing: (id: number) =>
    req<{ deleted: boolean }>(`/api/workspace/pricing/${id}`, { method: "DELETE" }),

  // ---- providers (instance-wide env status; admin) ----
  providers: () => req<ProviderEnvStatus[]>("/api/providers"),

  // ---- developer-integration guide (copy-ready per-provider setup; never contains a key) ----
  integrationGuide: (target: IntegrationTarget) =>
    req<IntegrationGuideData>(`/api/integration?target=${target}`),

  usageSummary: (qs: string) => req<UsageSummary>(`/api/usage/summary${qs}`),
  usageTimeseries: (qs: string) => req<TimeseriesPoint[]>(`/api/usage/timeseries${qs}`),
  usageByKey: (qs: string) => req<ByKeyRow[]>(`/api/usage/by-key${qs}`),
  usageByModel: (qs: string) => req<ByModelRow[]>(`/api/usage/by-model${qs}`),

  listRequests: (qs: string) =>
    req<{
      items: RequestRow[];
      next_cursor: number | null;
      bodies_logged: boolean;
      content_logging_enabled?: boolean;
    }>(`/api/requests${qs}`),
  setImageLogging: (enabled: boolean) =>
    req<WorkspaceDetail>("/api/workspace/image-logging", {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    }),
  requestImageUrl: (usageId: number, imageId: number) =>
    `/api/requests/${usageId}/images/${imageId}`,
  requestContent: (id: number) => req<RequestContent>(`/api/requests/${id}/content`),

  listKeys: () => req<KeyRow[]>("/api/keys"),
  createKey: (input: {
    label: string;
    allowed_providers: string[];
    allow_live: boolean;
    default_provider?: string | null;
    assigned_user_id?: number | null;
    monthly_budget_usd?: number | null;
    budget_period?: BudgetPeriod;
    budget_start?: string | null;
    budget_end?: string | null;
    content_logging_enabled?: boolean;
    image_logging_enabled?: boolean;
    guardrail_rule_set_ids?: number[];
  }) =>
    req<KeyCreated>("/api/keys", {
      method: "POST",
      body: JSON.stringify(input),
    }),
  updateKey: (
    id: number,
    patch: {
      allow_live?: boolean;
      default_provider?: string | null;
      assigned_user_id?: number | null;
      clear_assignment?: boolean;
      monthly_budget_usd?: number | null;
      budget_period?: BudgetPeriod;
      budget_start?: string | null;
      budget_end?: string | null;
      clear_budget?: boolean;
      content_logging_enabled?: boolean;
      image_logging_enabled?: boolean;
      guardrail_rule_set_ids?: number[];
    },
  ) =>
    req<Record<string, unknown>>(`/api/keys/${id}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  revokeKey: (id: number) =>
    req<{ id: number; revoked_at: string }>(`/api/keys/${id}`, {
      method: "DELETE",
    }),
  /** Soft-delete a revoked key (usage history is kept). */
  deleteKey: (id: number) =>
    req<{ id: number; revoked_at: string; deleted_at: string }>(`/api/keys/${id}/delete`, {
      method: "POST",
    }),

  guardrails: {
    ruleSets: () => req<GuardrailRuleSets>("/api/guardrails/rule-sets"),
    presets: () => req<GuardrailPreset[]>("/api/guardrails/presets"),
    status: () => req<GuardrailStatus>("/api/guardrails/status"),
    activity: () => req<{ items: GuardrailActivity[]; next_cursor: number | null }>("/api/guardrails/activity?limit=20"),
    createSet: (body: { name: string; description?: string | null }) =>
      req<GuardrailRuleSet>("/api/guardrails/rule-sets", { method: "POST", body: JSON.stringify(body) }),
    updateSet: (id: number, body: { name?: string; description?: string | null; enabled?: boolean }) =>
      req<GuardrailRuleSet>(`/api/guardrails/rule-sets/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
    deleteSet: (id: number) => req<{ id: number }>(`/api/guardrails/rule-sets/${id}`, { method: "DELETE" }),
    createRule: (setId: number, body: GuardrailRuleInput) =>
      req<GuardrailRule>(`/api/guardrails/rule-sets/${setId}/rules`, { method: "POST", body: JSON.stringify(body) }),
    updateRule: (id: number, body: Partial<GuardrailRuleInput>) =>
      req<GuardrailRule>(`/api/guardrails/rules/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
    deleteRule: (id: number) => req<{ id: number }>(`/api/guardrails/rules/${id}`, { method: "DELETE" }),
    setKeyRuleSets: (keyId: number, ruleSetIds: number[]) =>
      req<{ key_id: number; rule_set_ids: number[] }>(`/api/guardrails/keys/${keyId}/rule-sets`, {
        method: "PUT",
        body: JSON.stringify({ rule_set_ids: ruleSetIds }),
      }),
    unreadCount: () => req<{ count: number; latest_hit_id: number }>("/api/guardrails/unread-count"),
    hitGroups: (unreadOnly = false) =>
      req<{ items: GuardrailHitGroup[]; unread_total: number }>(`/api/guardrails/hits?limit=50${unreadOnly ? "&unread_only=true" : ""}`),
    hitItems: (usageId: number) => req<{ items: GuardrailHit[]; retention_days: number }>(`/api/guardrails/hits/items?usage_id=${usageId}&limit=50`),
    reviewHits: (body: { up_to_id: number; key_id?: number; rule_id?: number | null; action?: GuardrailAction }) =>
      req<{ reviewed: number }>("/api/guardrails/hits/review", { method: "POST", body: JSON.stringify(body) }),
    test: (body: { kind: GuardrailKind; pattern?: string | null; preset_id?: string | null; whole_word?: boolean; text: string }) =>
      req<GuardrailTestResult>("/api/guardrails/test", { method: "POST", body: JSON.stringify(body) }),
  },

  inspectKey: (key: string) =>
    req<KeyInspect>("/v1/proxy/inspect", {
      headers: { Authorization: `Bearer ${key}` },
    }),
  proxyChat: (
    payload: { provider: string; model: string; prompt: string },
    key: string,
  ) =>
    req<ChatResult>("/v1/proxy/chat", {
      method: "POST",
      body: JSON.stringify(payload),
      headers: { Authorization: `Bearer ${key}` },
    }),
};
