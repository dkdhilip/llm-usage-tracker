"""Pieces shared by the adapters that translate an OpenAI Chat Completions request to another provider's own API
(Anthropic's Messages API, Bedrock's Converse API): refusing what cannot be carried, reading image data URLs, and
re-emitting one finished reply as Chat Completions SSE."""

import base64
import binascii
import json
import re

from fastapi import HTTPException

_DATA_URL = re.compile(r"^data:image/([a-z0-9.+-]+);base64,(.*)$", re.IGNORECASE | re.DOTALL)

# Fields that change nothing about the answer.
HARMLESS = {"stream_options", "user", "store", "metadata"}
# Fields a client often sends at their default value; the default is fine, anything else is not supported.
ONLY_DEFAULT = {"n": 1, "presence_penalty": 0, "frequency_penalty": 0}
# Fields that would change what the model does, so ignoring them would give a wrong answer.
TOOL_FIELDS = ("tools", "tool_choice", "functions", "function_call", "response_format")


def unsupported(what: str, provider: str) -> HTTPException:
    return HTTPException(
        422,
        detail={
            "message": f"{what} is not supported for {provider} through /v1/chat/completions",
            "type": "invalid_request_error",
            "code": "422",
        },
    )


def check_fields(body: dict, used: set[str], provider: str) -> None:
    """422 for any request field the translation neither uses nor can safely ignore: a field is never dropped silently."""
    for tool_field in TOOL_FIELDS:
        if body.get(tool_field) not in (None, [], {}):
            raise unsupported(f"'{tool_field}'", provider)
    for name, value in body.items():
        if name in used or name in HARMLESS or value is None:
            continue
        if name in ONLY_DEFAULT and value == ONLY_DEFAULT[name]:
            continue
        raise unsupported(f"'{name}'", provider)


def image_data_url(url: object, provider: str) -> tuple[str, str] | None:
    """(image subtype, base64 data) when `url` is a data:image/...;base64 URL, else None. A data URL whose payload is
    not valid base64 is a 422, so a broken image is reported instead of forwarded."""
    if isinstance(url, dict):
        url = url.get("url")
    match = _DATA_URL.match(url) if isinstance(url, str) else None
    if not match:
        return None
    data = match.group(2).strip()
    try:
        base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise unsupported("an image whose base64 data is not valid", provider) from None
    return match.group(1).lower(), data


def sse_from_completion(response: dict, model: str):
    """Chat Completions SSE lines for one finished `chat.completion`: the reply in one chunk, then the finish reason
    with usage, then [DONE]. Used where the provider's real stream is not (or not yet) translated."""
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
