"""/v1/chat/completions for Anthropic (translated to the Messages API) and Gemini (forwarded to its OpenAI-compatible
endpoint). Both used to flatten the conversation to one text string, which dropped any image."""

import itertools
import json

import httpx
import pytest
from fastapi import HTTPException

from app.adapters import anthropic_adapter

_n = itertools.count(1)
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def _live_key(admin_client, provider):
    admin_client.put(f"/api/workspace/providers/{provider}/key", json={"api_key": f"key-for-{provider}-1234"})
    k = admin_client.post(
        "/api/keys", json={"label": f"tr{next(_n)}", "allowed_providers": [provider], "allow_live": True}
    )
    assert k.status_code == 200 and k.json()["allow_live"] is True
    return k.json()


def _chat(admin_client, provider, model, messages, **extra):
    k = _live_key(admin_client, provider)
    return admin_client.post(
        "/v1/chat/completions",
        json={"model": f"{provider}/{model}", "messages": messages, **extra},
        headers={"Authorization": f"Bearer {k['key']}"},
    )


def _last_row(provider):
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import UsageLog

    with SessionLocal() as db:
        return db.scalar(select(UsageLog).where(UsageLog.provider == provider).order_by(UsageLog.id.desc()))


# ---------------------------------------------------------------------------------------------------------- Anthropic


def test_anthropic_gets_the_picture_the_system_prompt_and_the_turns_in_its_own_format(admin_client, mock_provider):
    r = _chat(
        admin_client, "anthropic", "claude-sonnet-5-5",
        [
            {"role": "system", "content": "Answer in one word."},
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "what color is this picture"},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{PNG}"}},
                ],
            },
        ],
        max_tokens=100,
        temperature=0.3,
        stop=["END"],
    )
    assert r.status_code == 200, r.text
    url, headers, sent = mock_provider[0]
    assert url == "https://api.anthropic.com/v1/messages"
    assert headers["x-api-key"] == "key-for-anthropic-1234"
    assert sent == {
        "model": "claude-sonnet-5-5",
        "max_tokens": 100,
        "system": "Answer in one word.",
        "temperature": 0.3,
        "stop_sequences": ["END"],
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "hello"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "hi"}]},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "what color is this picture"},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}},
                ],
            },
        ],
    }
    body = r.json()
    assert body["object"] == "chat.completion" and body["model"] == "claude-sonnet-5-5"
    assert body["choices"][0]["message"] == {"role": "assistant", "content": "reply to: what color is this picture"}
    assert body["usage"] == {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}
    row = _last_row("anthropic")  # the mock reports 5 in / 7 out; Sonnet 5.5 is $2 / $10 per 1M
    assert row.cost_source == "configured" and float(row.cost) == pytest.approx((5 * 2.0 + 7 * 10.0) / 1_000_000)


def test_anthropic_max_tokens_defaults_high_enough_to_describe_a_picture():
    sent = anthropic_adapter.chat_to_messages({"model": "m", "messages": [{"role": "user", "content": "hi"}]})
    assert sent["max_tokens"] == 4096
    assert anthropic_adapter.chat_to_messages(
        {"model": "m", "max_completion_tokens": 77, "messages": [{"role": "user", "content": "hi"}]}
    )["max_tokens"] == 77


def test_an_image_link_is_passed_for_anthropic_to_fetch_and_jpg_is_jpeg():
    link = {"type": "image_url", "image_url": {"url": "https://example.com/red.jpg"}}
    jpg = {"type": "image_url", "image_url": "data:image/jpg;base64,QUJD"}
    sent = anthropic_adapter.chat_to_messages({"model": "m", "messages": [{"role": "user", "content": [link, jpg]}]})
    assert sent["messages"][0]["content"] == [
        {"type": "image", "source": {"type": "url", "url": "https://example.com/red.jpg"}},
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}},
    ]


@pytest.mark.parametrize(
    ("extra", "named"),
    [
        ({"tools": [{"type": "function", "function": {"name": "f"}}]}, "tools"),
        ({"response_format": {"type": "json_object"}}, "response_format"),
        ({"seed": 3}, "seed"),
    ],
)
def test_anthropic_refuses_by_name_what_it_cannot_carry(admin_client, mock_provider, extra, named):
    r = _chat(admin_client, "anthropic", "claude-sonnet-5-5", [{"role": "user", "content": "hi"}], **extra)
    assert r.status_code == 422 and named in r.json()["detail"]["message"]
    assert mock_provider == [] and _last_row("anthropic") is None


@pytest.mark.parametrize(
    "message",
    [
        {"role": "tool", "content": "x"},
        {"role": "assistant", "content": "x", "tool_calls": [{"id": "1"}]},
        {"role": "user", "content": [{"type": "input_audio", "input_audio": {}}]},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/bmp;base64,QUJD"}}]},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,@@@"}}]},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "ftp://x/y.png"}}]},
    ],
)
def test_anthropic_refuses_a_message_it_cannot_carry(message):
    with pytest.raises(HTTPException) as e:
        anthropic_adapter.chat_to_messages({"model": "m", "messages": [{"role": "user", "content": "hi"}, message]})
    assert e.value.status_code == 422


def test_anthropic_reply_keeps_the_stop_reason_and_cache_tokens():
    out = anthropic_adapter.to_chat_completion(
        {
            "id": "msg_1",
            "model": "claude-sonnet-5-5",
            "content": [{"type": "text", "text": "cut "}, {"type": "text", "text": "off"}],
            "stop_reason": "max_tokens",
            "usage": {"input_tokens": 3, "output_tokens": 2, "cache_read_input_tokens": 1},
        },
        "claude-sonnet-5-5",
    )
    assert out["id"] == "chatcmpl-msg_1"
    assert out["choices"][0]["message"]["content"] == "cut off" and out["choices"][0]["finish_reason"] == "length"
    assert out["usage"]["prompt_tokens_details"] == {"cached_tokens": 1}


def test_anthropic_streaming_emits_chat_completions_chunks_with_usage(admin_client, mock_provider):
    r = _chat(admin_client, "anthropic", "claude-sonnet-5-5", [{"role": "user", "content": "hi"}], stream=True)
    assert r.status_code == 200, r.text
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ") and "[DONE]" not in line]
    assert events[0]["choices"][0]["delta"] == {"role": "assistant", "content": "reply to: hi"}
    assert events[-1]["choices"][0]["finish_reason"] == "stop"
    assert events[-1]["usage"] == {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}
    assert r.text.rstrip().endswith("data: [DONE]")
    row = _last_row("anthropic")
    assert (row.prompt_tokens, row.completion_tokens, row.status) == (5, 7, "success")


def test_an_anthropic_error_is_relayed_with_its_own_status_and_body(admin_client, monkeypatch):
    def refuse(url, headers, json_body, *, timeout=60.0):
        resp = httpx.Response(
            400,
            json={"type": "error", "error": {"type": "invalid_request_error", "message": "image is too large"}},
            request=httpx.Request("POST", url),
        )
        resp.raise_for_status()

    monkeypatch.setattr("app.providers.send_request", refuse)
    r = _chat(admin_client, "anthropic", "claude-sonnet-5-5", [{"role": "user", "content": "hi"}])
    assert r.status_code == 400 and "image is too large" in r.text
    assert _last_row("anthropic").status == "error"


# ------------------------------------------------------------------------------------------------------------ Gemini


def test_gemini_is_forwarded_to_its_openai_compatible_endpoint_untouched(admin_client, mock_provider):
    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]
    messages = [
        {"role": "system", "content": "Be brief."},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "what color is this picture"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{PNG}"}},
            ],
        },
    ]
    r = _chat(admin_client, "gemini", "gemini-3.8-flash", messages, tools=tools, temperature=0.4)
    assert r.status_code == 200, r.text
    url, headers, sent = mock_provider[0]
    assert url == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    assert headers["Authorization"] == "Bearer key-for-gemini-1234"
    # nothing is rewritten or dropped: the same messages, the tools, the settings, with the provider prefix stripped
    assert sent == {"model": "gemini-3.8-flash", "messages": messages, "tools": tools, "temperature": 0.4}
    row = _last_row("gemini")
    assert (row.prompt_tokens, row.completion_tokens, row.status) == (5, 7, "success")


def test_gemini_streaming_asks_for_usage_and_records_it(admin_client, mock_provider):
    r = _chat(admin_client, "gemini", "gemini-3.8-flash", [{"role": "user", "content": "hi"}], stream=True)
    assert r.status_code == 200, r.text
    _url, _headers, sent = mock_provider[0]
    assert sent["stream"] is True and sent["stream_options"] == {"include_usage": True}
    assert "hello" in r.text and "data: [DONE]" in r.text
    row = _last_row("gemini")
    assert (row.prompt_tokens, row.completion_tokens, row.status) == (5, 7, "success")


def test_a_gemini_error_is_relayed_with_its_own_status_and_body(admin_client, monkeypatch):
    def refuse(url, headers, json_body, *, timeout=60.0):
        resp = httpx.Response(
            429, json=[{"error": {"code": 429, "message": "quota exceeded"}}], request=httpx.Request("POST", url)
        )
        resp.raise_for_status()

    monkeypatch.setattr("app.providers.send_request", refuse)
    r = _chat(admin_client, "gemini", "gemini-3.8-flash", [{"role": "user", "content": "hi"}])
    assert r.status_code == 429 and "quota exceeded" in r.text
    assert _last_row("gemini").status == "error"
