"""A picture sent through /v1/chat/completions must reach every provider, not just be described from its caption.

This is the check that found Bedrock (and Anthropic and Gemini) answering "what colour is this picture" without ever
being shown the picture: a request path that flattened the messages into one text string kept only the text parts."""

import itertools

import pytest

_n = itertools.count(1)
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
IMAGE_MESSAGE = {
    "role": "user",
    "content": [
        {"type": "text", "text": "what color is this picture"},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{PNG}"}},
    ],
}
MODELS = {
    "openai": "openai/gpt-6-luna",
    "openrouter": "openrouter/openai/gpt-6-luna",
    "gemini": "gemini/gemini-3.8-flash",
    "anthropic": "anthropic/claude-sonnet-5-5",
    "bedrock": "bedrock/amazon.nova-pro-v1:0",
}


def _live_key(admin_client, provider):
    r = admin_client.put(f"/api/workspace/providers/{provider}/key", json={"api_key": f"key-for-{provider}-1234"})
    assert r.status_code == 200, r.text
    k = admin_client.post(
        "/api/keys", json={"label": f"img{next(_n)}", "allowed_providers": [provider], "allow_live": True}
    )
    assert k.status_code == 200 and k.json()["allow_live"] is True
    return k.json()


def _chat(admin_client, provider, messages, **extra):
    k = _live_key(admin_client, provider)
    return admin_client.post(
        "/v1/chat/completions",
        json={"model": MODELS[provider], "messages": messages, **extra},
        headers={"Authorization": f"Bearer {k['key']}"},
    )


def _upstream_images(call):
    """The image(s) in whatever request the provider was sent, in each provider's own wire shape."""
    url, _headers, body = call
    found = []
    for m in body.get("messages", []):
        content = m.get("content")
        for part in content if isinstance(content, list) else []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "image_url":  # OpenAI-shaped (openai, openrouter, gemini's compatible endpoint)
                found.append(part["image_url"]["url"])
            elif part.get("type") == "image":  # Anthropic Messages
                found.append(part["source"]["data"])
            elif "image" in part:  # Bedrock Converse
                found.append(part["image"]["source"]["bytes"])
    return found


@pytest.mark.parametrize("provider", list(MODELS))
def test_the_picture_reaches_the_provider(admin_client, mock_provider, provider):
    r = _chat(admin_client, provider, [IMAGE_MESSAGE])
    assert r.status_code == 200, r.text
    assert len(mock_provider) == 1, mock_provider
    images = _upstream_images(mock_provider[0])
    assert len(images) == 1 and PNG in images[0], f"{provider}: the image never reached the provider: {mock_provider[0]}"


@pytest.mark.parametrize("provider", list(MODELS))
def test_a_system_prompt_and_earlier_turns_reach_the_provider(admin_client, mock_provider, provider):
    messages = [
        {"role": "system", "content": "Answer in one word."},
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "first answer"},
        {"role": "user", "content": "second question"},
    ]
    r = _chat(admin_client, provider, messages)
    assert r.status_code == 200, r.text
    sent = repr(mock_provider[0])
    for text in ("Answer in one word.", "first question", "first answer", "second question"):
        assert text in sent, f"{provider}: {text!r} was not sent"
