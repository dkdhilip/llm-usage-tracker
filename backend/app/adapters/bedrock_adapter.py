"""Amazon Bedrock behind the OpenAI Chat Completions surface.

A client speaks Chat Completions (`/v1/chat/completions`, model `bedrock/<id>`); this adapter translates the request
to Bedrock's Converse API and the reply back, so the response the client gets is an ordinary `chat.completion`.
Unlike the flattened prompt string the legacy path uses, the whole conversation goes through: roles, a system prompt,
multi-turn history and images (as base64 data URLs, which is what Converse accepts).

Nothing is silently dropped. A request that uses something this translation cannot carry (tools, a remote image URL,
audio, ...) is refused with a 422 that names it, rather than answered as if it had not been sent."""

import base64
import binascii
import json
import re
import time
from uuid import uuid4

from fastapi import HTTPException

from app import providers
from app.adapters.base import UsageInfo

# Bedrock's Converse image formats; "jpg" is the common spelling of "jpeg".
_IMAGE_FORMATS = {"png": "png", "jpeg": "jpeg", "jpg": "jpeg", "gif": "gif", "webp": "webp"}
_DATA_URL = re.compile(r"^data:image/([a-z0-9.+-]+);base64,(.*)$", re.IGNORECASE | re.DOTALL)

# Body fields this translation understands, and ones that change nothing about the answer.
_USED = {"model", "messages", "stream", "max_tokens", "max_completion_tokens", "temperature", "top_p", "stop"}
_HARMLESS = {"stream_options", "user", "store", "metadata"}
# Fields a client often sends at their default value; the default is fine, anything else is not supported.
_ONLY_DEFAULT = {"n": 1, "presence_penalty": 0, "frequency_penalty": 0}

_FINISH = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "content_filtered": "content_filter",
    "guardrail_intervened": "content_filter",
    "tool_use": "tool_calls",
}


def _unsupported(what: str) -> HTTPException:
    return HTTPException(
        422,
        detail={
            "message": f"{what} is not supported for Bedrock through /v1/chat/completions",
            "type": "invalid_request_error",
            "code": "422",
        },
    )


def _image_block(url: object) -> dict:
    if isinstance(url, dict):
        url = url.get("url")
    match = _DATA_URL.match(url) if isinstance(url, str) else None
    if not match:
        # Converse takes the image bytes (or an S3 location), never a link, and this gateway does not fetch URLs for you
        raise _unsupported("an image given as a web link (send it as a base64 data URL, data:image/png;base64,...)")
    fmt = _IMAGE_FORMATS.get(match.group(1).lower())
    if fmt is None:
        raise _unsupported(f"an image of type image/{match.group(1)} (Bedrock takes png, jpeg, gif or webp)")
    data = match.group(2).strip()
    try:
        base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise _unsupported("an image whose base64 data is not valid") from None
    return {"image": {"format": fmt, "source": {"bytes": data}}}


def _content_blocks(content: object) -> list[dict]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{"text": content}] if content else []
    if not isinstance(content, list):
        raise _unsupported("this message content")
    blocks: list[dict] = []
    for part in content:
        kind = part.get("type") if isinstance(part, dict) else None
        if kind == "text":
            text = part.get("text")
            if isinstance(text, str) and text:
                blocks.append({"text": text})
        elif kind == "image_url":
            blocks.append(_image_block(part.get("image_url")))
        else:
            raise _unsupported(f"a '{kind}' content part")
    return blocks


def to_converse(body: dict) -> dict:
    """The Converse request for an OpenAI chat body. Raises a 422 for anything it cannot carry."""
    for tool_field in ("tools", "tool_choice", "functions", "function_call", "response_format"):
        if body.get(tool_field) not in (None, [], {}):
            raise _unsupported(f"'{tool_field}'")
    for name, value in body.items():
        if name in _USED or name in _HARMLESS or value is None:
            continue
        if name in _ONLY_DEFAULT and value == _ONLY_DEFAULT[name]:
            continue
        raise _unsupported(f"'{name}'")

    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise HTTPException(422, "messages must be a non-empty list")

    system: list[dict] = []
    converse: list[dict] = []
    for m in messages:
        role = m.get("role") if isinstance(m, dict) else None
        if role in ("system", "developer"):
            system.extend(_content_blocks(m.get("content")))
            continue
        if role not in ("user", "assistant"):
            raise _unsupported(f"a '{role}' message")
        if m.get("tool_calls") or m.get("function_call"):
            raise _unsupported("tool calls")
        blocks = _content_blocks(m.get("content"))
        if not blocks:
            continue
        if converse and converse[-1]["role"] == role:
            converse[-1]["content"].extend(blocks)  # Converse wants the roles to alternate
        else:
            converse.append({"role": role, "content": blocks})
    if not converse or converse[0]["role"] != "user":
        raise HTTPException(422, "messages must contain a user message, and the conversation must start with one")

    request: dict = {"messages": converse}
    if system:
        request["system"] = system
    config: dict = {}
    max_tokens = body.get("max_completion_tokens") or body.get("max_tokens")
    if max_tokens is not None:
        config["maxTokens"] = int(max_tokens)
    if body.get("temperature") is not None:
        config["temperature"] = float(body["temperature"])
    if body.get("top_p") is not None:
        config["topP"] = float(body["top_p"])
    stop = body.get("stop")
    if stop:
        config["stopSequences"] = [stop] if isinstance(stop, str) else [str(s) for s in stop]
    if config:
        request["inferenceConfig"] = config
    return request


def _headers(api_key: str) -> dict:
    return {"Authorization": f"Bearer {api_key}", "content-type": "application/json"}


def to_chat_completion(converse: dict, model: str) -> dict:
    """The OpenAI `chat.completion` for a Converse response."""
    blocks = ((converse.get("output") or {}).get("message") or {}).get("content") or []
    text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict))
    usage = converse.get("usage") or {}
    prompt_tokens = int(usage.get("inputTokens", 0))
    completion_tokens = int(usage.get("outputTokens", 0))
    out_usage: dict = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": int(usage.get("totalTokens", prompt_tokens + completion_tokens)),
    }
    cached = int(usage.get("cacheReadInputTokens", 0) or 0)
    if cached:
        out_usage["prompt_tokens_details"] = {"cached_tokens": cached}
    return {
        "id": f"chatcmpl-{uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": _FINISH.get(str(converse.get("stopReason")), "stop"),
            }
        ],
        "usage": out_usage,
    }


def call(model: str, body: dict, api_key: str) -> dict:
    data = providers.send_request(providers.bedrock_converse_url(model), _headers(api_key), to_converse(body))
    return to_chat_completion(data, model)


def stream(model: str, body: dict, api_key: str):
    """Bedrock's real stream is a binary event stream, so the one reply is re-emitted as Chat Completions SSE lines."""
    response = call(model, body, api_key)
    choice = response["choices"][0]

    def chunk(delta: dict, finish: str | None = None, usage: dict | None = None) -> str:
        obj = {
            "id": response["id"],
            "object": "chat.completion.chunk",
            "created": response["created"],
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        if usage is not None:
            obj["usage"] = usage
        return "data: " + json.dumps(obj)

    yield chunk({"role": "assistant", "content": choice["message"]["content"]})
    yield ""
    yield chunk({}, choice["finish_reason"], response["usage"])
    yield ""
    yield "data: [DONE]"


def extract_usage(response: dict) -> UsageInfo:
    usage = response.get("usage") or {}
    raw = {k: usage[k] for k in ("prompt_tokens_details",) if k in usage}
    return UsageInfo(
        prompt_tokens=int(usage.get("prompt_tokens", 0)),
        completion_tokens=int(usage.get("completion_tokens", 0)),
        cost=None,  # Converse reports tokens, never a charge
        raw=raw,
    )
