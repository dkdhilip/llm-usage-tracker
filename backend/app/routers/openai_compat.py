"""OpenAI-compatible surface: `POST /v1/chat/completions` (JSON or SSE stream).

Lets any OpenAI SDK point at this gateway:

    from openai import OpenAI
    client = OpenAI(base_url="https://<host>/v1", api_key="vk_...")
    client.chat.completions.create(
        model="openrouter/meta-llama/llama-3.3-70b-instruct",
        messages=[{"role": "user", "content": "hi"}],
    )

Every provider keeps the whole request: a picture, the system prompt and the earlier turns all reach the provider.

- openai, openrouter and gemini (through its OpenAI-compatible endpoint): the client's JSON body is forwarded almost
  verbatim via app.adapters.openai_adapter, so tools, tool_choice, response_format, multi-turn messages and multimodal
  content parts are preserved.
- anthropic and bedrock: the body is translated to Anthropic's Messages API or Bedrock's Converse API and the reply
  translated back (app.adapters.anthropic_adapter, app.adapters.bedrock_adapter), with history, a system prompt and
  images. What a translation cannot carry (tools, JSON mode, audio, ...) is a 422 naming it, never a silent drop; use
  /v1/messages for the full Anthropic API.

Every request hits a real provider — there is no simulator. A key with no
configured provider (402), a paused key (403), a disallowed provider/model
(403), or an upstream failure (502) returns an error.
"""

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import Session

from app import content_capture, idempotency
from app.adapters import anthropic_adapter, bedrock_adapter, openai_adapter
from app.db import get_db
from app.gateway import (
    enforce_budget,
    enforce_guardrails,
    enforce_workspace_cap,
    enforce_workspace_quota,
    require_live_ready,
    resolve_target,
    run_native_completion,
    stream_native_passthrough,
)
from app.models import VirtualKey
from app.security import require_virtual_key

router = APIRouter(prefix="/v1", tags=["openai-compatible"])



def _chat_adapter(provider: str, model: str):
    """(validate, call, stream) for a provider. Every provider keeps the whole request: OpenAI, OpenRouter and Gemini
    (through its OpenAI-compatible endpoint) forward the body as sent; Anthropic and Bedrock translate it to their own
    API and refuse, with a 422, what the translation cannot carry."""
    if provider == "bedrock":
        return (
            bedrock_adapter.to_converse,
            lambda b, k: bedrock_adapter.call(model, b, k),
            lambda b, k: bedrock_adapter.stream(model, b, k),
        )
    if provider == "anthropic":
        return anthropic_adapter.chat_to_messages, anthropic_adapter.call_chat, anthropic_adapter.stream_chat
    return (
        lambda b: None,
        lambda b, k: openai_adapter.call_chat(provider, b, k),
        lambda b, k: openai_adapter.stream_chat(provider, b, k),
    )


@router.post("/chat/completions")
def chat_completions(
    body: dict,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    vk: VirtualKey = Depends(require_virtual_key),
    db: Session = Depends(get_db),
):
    model_str = body.get("model")
    if not isinstance(model_str, str) or not model_str:
        raise HTTPException(422, "model is required")
    # also runs authorize_provider + authorize_model
    provider, model = resolve_target(vk, model_str)
    stream = bool(body.get("stream"))

    native_body = {**body, "model": model}  # strip the "<provider>/" prefix before forwarding
    validate, call_fn, stream_fn = _chat_adapter(provider, model)
    validate(native_body)  # a 422 for anything the provider's API cannot carry, before any governance work
    if not stream:
        idem = idempotency.begin(
            db, vk, header=idempotency_key,
            endpoint="/v1/chat/completions", provider=provider, model=model,
            body_material=native_body,
        )
        enforce_workspace_quota(db, vk)
        enforce_budget(db, vk)
        enforce_workspace_cap(db, vk, provider)
        live_key = require_live_ready(db, vk, provider)  # 403 paused / 402 no key
        guard = enforce_guardrails(db, vk, "chat", native_body, provider, model)
        response = run_native_completion(
            db,
            vk,
            provider,
            model,
            call_fn=call_fn,
            extract_usage_fn=openai_adapter.extract_chat_usage,
            text_preview_fn=openai_adapter.chat_text_preview,
            prompt_preview=openai_adapter.prompt_preview(native_body),
            api_key=live_key,
            body=native_body,
            idem=idem,
            capture=content_capture.begin(db, vk, "chat", native_body),
            guard=guard,
        )
        return JSONResponse(response)

    enforce_workspace_quota(db, vk)
    enforce_budget(db, vk)
    enforce_workspace_cap(db, vk, provider)
    live_key = require_live_ready(db, vk, provider)  # 403 paused / 402 no key
    guard = enforce_guardrails(db, vk, "chat", native_body, provider, model)
    idem = idempotency.claim_streaming(
        db, vk, header=idempotency_key,
        endpoint="/v1/chat/completions:stream", provider=provider, model=model,
        body_material=native_body,
    )
    return StreamingResponse(
        stream_native_passthrough(
            vk.id,
            provider,
            model,
            openai_adapter.prompt_preview(native_body),
            stream_fn=stream_fn,
            accumulator_cls=openai_adapter.ChatStreamUsageAccumulator,
            api_key=live_key,
            body=native_body,
            idem_record_id=idem.record_id,
            capture=content_capture.begin(db, vk, "chat", native_body),
            guard=guard,
        ),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )
