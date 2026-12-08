"""Native Anthropic Messages API adapter. The gateway validates only `model`;
everything else in the client's JSON body (system, messages with content
blocks — text/image/document/tool_use/tool_result, cache_control, tools,
tool_choice, thinking, ...) is forwarded to Anthropic untouched. Unlike the
legacy /v1/chat/completions translation path, `max_tokens` is NOT defaulted
here — Anthropic requires it, so a client that omits it gets Anthropic's own
422, not a silently guessed value."""

import json
import time
from uuid import uuid4

from fastapi import HTTPException

from app import providers
from app.adapters import chat_common
from app.adapters.base import UsageInfo

_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"


def _headers(api_key: str) -> dict:
    return {
        "x-api-key": api_key,
        "anthropic-version": _ANTHROPIC_VERSION,
        "content-type": "application/json",
    }


def call(body: dict, api_key: str) -> dict:
    payload = {k: v for k, v in body.items() if k != "stream"}
    return providers.send_request(_URL, _headers(api_key), payload)


def stream(body: dict, api_key: str):
    payload = {**body, "stream": True}
    yield from providers.stream_request(_URL, _headers(api_key), payload)


def extract_usage(response: dict) -> UsageInfo:
    usage = response.get("usage") or {}
    raw = {
        k: usage[k]
        for k in ("cache_creation_input_tokens", "cache_read_input_tokens")
        if k in usage
    }
    return UsageInfo(
        prompt_tokens=int(usage.get("input_tokens", 0)),
        completion_tokens=int(usage.get("output_tokens", 0)),
        cost=None,  # the Messages API does not report a per-request charge
        raw=raw,
    )


def response_text_preview(response: dict) -> str:
    blocks = response.get("content") or []
    return "".join(
        b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
    )


class AnthropicStreamUsageAccumulator:
    """Anthropic's usage is split across two named SSE events: `message_start`
    carries input_tokens (+ cache fields) inside message.usage, and
    `message_delta` carries the running output_tokens. Feed every line; read
    `.usage()` once the stream ends."""

    def __init__(self) -> None:
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.raw: dict = {}

    def feed(self, line: str) -> None:
        if not line.startswith("data:"):
            return
        try:
            evt = json.loads(line[5:].strip())
        except json.JSONDecodeError:
            return
        evt_type = evt.get("type")
        if evt_type == "message_start":
            usage = (evt.get("message") or {}).get("usage") or {}
            self.prompt_tokens = int(usage.get("input_tokens", self.prompt_tokens))
            for k in ("cache_creation_input_tokens", "cache_read_input_tokens"):
                if k in usage:
                    self.raw[k] = usage[k]
        elif evt_type == "message_delta":
            usage = evt.get("usage") or {}
            if "output_tokens" in usage:
                self.completion_tokens = int(usage["output_tokens"])

    def usage(self) -> UsageInfo:
        return UsageInfo(self.prompt_tokens, self.completion_tokens, cost=None, raw=self.raw)


def prompt_preview(body: dict) -> str:
    """Human-readable stand-in for usage_logs.prompt_preview (only stored when
    LOG_BODIES=true) — never sent upstream, purely for the Requests log."""
    messages = body.get("messages") or []
    if not messages:
        return ""
    content = messages[-1].get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = [
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
        ]
        return " ".join(t for t in texts if t)
    return ""


# ---- Anthropic behind /v1/chat/completions ----
# A client that speaks Chat Completions (model "anthropic/<id>") is translated to the Messages API and back, with the
# whole conversation, the system prompt and images (a base64 data URL, or an http(s) link that Anthropic fetches itself).
# What cannot be carried (tools, JSON mode, audio, ...) is a 422 that names it. Use /v1/messages for those.
_CHAT_USED = {"model", "messages", "stream", "max_tokens", "max_completion_tokens", "temperature", "top_p", "stop"}
_CHAT_DEFAULT_MAX_TOKENS = 4096  # Anthropic requires max_tokens; the lowest limit across current models is 4096
_MEDIA_TYPES = {"png": "image/png", "jpeg": "image/jpeg", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
_CHAT_FINISH = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "refusal": "content_filter",
}


def _chat_unsupported(what: str):
    return chat_common.unsupported(what, "Anthropic")


def _chat_image_block(url: object) -> dict:
    parsed = chat_common.image_data_url(url, "Anthropic")
    if parsed is not None:
        subtype, data = parsed
        media = _MEDIA_TYPES.get(subtype)
        if media is None:
            raise _chat_unsupported(f"an image of type image/{subtype} (Anthropic takes png, jpeg, gif or webp)")
        return {"type": "image", "source": {"type": "base64", "media_type": media, "data": data}}
    link = url.get("url") if isinstance(url, dict) else url
    if isinstance(link, str) and link.startswith(("http://", "https://")):
        return {"type": "image", "source": {"type": "url", "url": link}}
    raise _chat_unsupported("this image (send a base64 data URL or an http(s) link)")


def _chat_blocks(content: object) -> list[dict]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if not isinstance(content, list):
        raise _chat_unsupported("this message content")
    blocks: list[dict] = []
    for part in content:
        kind = part.get("type") if isinstance(part, dict) else None
        if kind == "text":
            text = part.get("text")
            if isinstance(text, str) and text:
                blocks.append({"type": "text", "text": text})
        elif kind == "image_url":
            blocks.append(_chat_image_block(part.get("image_url")))
        else:
            raise _chat_unsupported(f"a '{kind}' content part")
    return blocks


def chat_to_messages(body: dict) -> dict:
    """The Messages API request for an OpenAI chat body. Raises a 422 for anything it cannot carry."""
    chat_common.check_fields(body, _CHAT_USED, "Anthropic")
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise HTTPException(422, "messages must be a non-empty list")

    system: list[str] = []
    out: list[dict] = []
    for m in messages:
        role = m.get("role") if isinstance(m, dict) else None
        if role in ("system", "developer"):
            system.extend(b["text"] for b in _chat_blocks(m.get("content")) if b["type"] == "text")
            continue
        if role not in ("user", "assistant"):
            raise _chat_unsupported(f"a '{role}' message")
        if m.get("tool_calls") or m.get("function_call"):
            raise _chat_unsupported("tool calls")
        blocks = _chat_blocks(m.get("content"))
        if not blocks:
            continue
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": blocks})
    if not out or out[0]["role"] != "user":
        raise HTTPException(422, "messages must contain a user message, and the conversation must start with one")

    request: dict = {
        "model": body.get("model"),
        "max_tokens": int(body.get("max_completion_tokens") or body.get("max_tokens") or _CHAT_DEFAULT_MAX_TOKENS),
        "messages": out,
    }
    if system:
        request["system"] = "\n\n".join(system)
    if body.get("temperature") is not None:
        request["temperature"] = float(body["temperature"])
    if body.get("top_p") is not None:
        request["top_p"] = float(body["top_p"])
    stop = body.get("stop")
    if stop:
        request["stop_sequences"] = [stop] if isinstance(stop, str) else [str(s) for s in stop]
    return request


def to_chat_completion(response: dict, model: str) -> dict:
    """The OpenAI `chat.completion` for a Messages API response."""
    text = response_text_preview(response)
    usage = response.get("usage") or {}
    prompt_tokens = int(usage.get("input_tokens", 0))
    completion_tokens = int(usage.get("output_tokens", 0))
    out_usage: dict = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }
    cached = int(usage.get("cache_read_input_tokens", 0) or 0)
    if cached:
        out_usage["prompt_tokens_details"] = {"cached_tokens": cached}
    return {
        "id": f"chatcmpl-{response.get('id') or uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": response.get("model") or model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": _CHAT_FINISH.get(str(response.get("stop_reason")), "stop"),
            }
        ],
        "usage": out_usage,
    }


def call_chat(body: dict, api_key: str) -> dict:
    return to_chat_completion(call(chat_to_messages(body), api_key), str(body.get("model")))


def stream_chat(body: dict, api_key: str):
    """The one reply re-emitted as Chat Completions SSE (Anthropic's own event stream is not translated here)."""
    yield from chat_common.sse_from_completion(call_chat(body, api_key), str(body.get("model")))
