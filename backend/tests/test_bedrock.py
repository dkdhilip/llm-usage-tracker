"""Amazon Bedrock as a provider: a Bedrock API key (bearer token), the Converse API, one region from settings, and a
price worked out from the model ID's shape (the same model is spelled several ways depending on how it is routed)."""

import itertools

import pytest

from app import pricing, providers
from app.config import settings

# the suite stubs providers.check_key for every test, so keep a reference to the real one
real_check_key = providers.check_key

_n = itertools.count(1)


# ---------------------------------------------------------------------------------------------------- the model ID


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("anthropic.claude-sonnet-5-5", (False, "claude-sonnet-5-5")),
        ("us.anthropic.claude-sonnet-5-5", (False, "claude-sonnet-5-5")),  # a geographic profile: same rate as in region
        ("global.anthropic.claude-sonnet-5-5", (True, "claude-sonnet-5-5")),
        ("anthropic.claude-sonnet-4-5-20250929-v1:0", (False, "claude-sonnet-4-5")),
        ("global.anthropic.claude-haiku-4-5-20251001-v1:0", (True, "claude-haiku-4-5")),
        ("anthropic.claude-opus-4-6-v1", (False, "claude-opus-4-6")),
        ("anthropic.claude-3-5-sonnet-20241022-v2:0", (False, "claude-3-5-sonnet")),
        ("amazon.nova-pro-v1:0", (False, "nova-pro")),
        ("eu.amazon.nova-2-lite-v1:0", (False, "nova-2-lite")),
        ("meta.llama4-scout-17b-instruct-v1:0", (False, "llama4-scout-17b-instruct")),
        ("openai.gpt-oss-120b-1:0", (False, "gpt-oss-120b")),
        (
            "arn:aws:bedrock:us-east-1:123456789012:inference-profile/global.anthropic.claude-opus-5-5",
            (True, "claude-opus-5-5"),
        ),
    ],
)
def test_the_family_is_read_from_every_spelling_of_the_id(model, expected):
    assert pricing.bedrock_family(model) == expected


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "", "arn:aws:bedrock:us-east-1:1:application-inference-profile/abc"])
def test_an_id_not_shaped_like_vendor_dot_model_has_no_family(model):
    assert pricing.bedrock_family(model) is None
    assert pricing.price_for("bedrock", model) is None


def test_a_global_profile_is_priced_below_the_regional_one():
    standard = pricing.price_for("bedrock", "us.anthropic.claude-sonnet-5-5")
    assert standard == {"input": 2.2, "output": 11.0}
    assert pricing.price_for("bedrock", "anthropic.claude-sonnet-5-5") == standard  # in region = geographic
    assert pricing.price_for("bedrock", "global.anthropic.claude-sonnet-5-5") == {"input": 2.0, "output": 10.0}


def test_a_global_profile_of_a_model_with_no_global_rate_stays_unpriced():
    assert pricing.price_for("bedrock", "anthropic.claude-3-haiku-20240307-v1:0") == {"input": 0.25, "output": 1.25}
    assert pricing.price_for("bedrock", "global.anthropic.claude-3-haiku-20240307-v1:0") is None
    assert pricing.estimate_cost("bedrock", "global.anthropic.claude-3-haiku-20240307-v1:0", 1000, 1000) is None


def test_a_model_that_is_not_listed_is_unknown_not_guessed():
    assert pricing.price_for("bedrock", "mistral.mistral-large-3-675b-instruct") is None


def test_cost_is_input_plus_output_at_the_bedrock_rate():
    cost = pricing.estimate_cost("bedrock", "global.anthropic.claude-sonnet-5-5", 1_000_000, 1_000_000)
    assert cost == pytest.approx(2.0 + 10.0)
    assert pricing.estimate_cost("bedrock", "amazon.nova-micro-v1:0", 1_000_000, 1_000_000) == pytest.approx(0.035 + 0.14)


def test_an_operators_exact_entry_wins_over_the_id_shape(monkeypatch):
    monkeypatch.setitem(pricing.CONFIGURED_PRICING, ("bedrock", "global.anthropic.claude-sonnet-5-5"), {"input": 1.0, "output": 2.0})
    assert pricing.price_for("bedrock", "global.anthropic.claude-sonnet-5-5") == {"input": 1.0, "output": 2.0}


def test_every_bedrock_rate_is_sane_and_the_global_one_is_never_above_the_standard_one():
    for family, (standard, global_) in pricing._BEDROCK_RATES.items():
        assert set(standard) == {"input", "output"}, family
        assert 0 < standard["input"] <= standard["output"], family
        if global_ is not None:
            assert set(global_) == {"input", "output"}, family
            assert global_["input"] <= standard["input"] and global_["output"] <= standard["output"], family


def test_the_playground_offers_bedrock_ids_that_are_all_priced():
    listed = [m for m in pricing.models_catalog() if m["provider"] == "bedrock"]
    assert {m["model"] for m in listed} == set(pricing.BEDROCK_CATALOG)
    for m in listed:
        assert m["input_per_1m"] > 0 and m["output_per_1m"] > 0 and m["status"] == "active"


# ---------------------------------------------------------------------------------------------------- the HTTP calls


def test_converse_url_uses_the_configured_region_and_encodes_the_model(monkeypatch):
    monkeypatch.setattr(settings, "BEDROCK_REGION", "eu-west-1")
    assert providers.bedrock_converse_url("eu.anthropic.claude-sonnet-4-5-20250929-v1:0") == (
        "https://bedrock-runtime.eu-west-1.amazonaws.com/model/eu.anthropic.claude-sonnet-4-5-20250929-v1%3A0/converse"
    )
    monkeypatch.setattr(settings, "BEDROCK_REGION", "")  # blank falls back to the default
    assert ".us-east-1." in providers.bedrock_converse_url("amazon.nova-pro-v1:0")


def test_call_provider_sends_a_converse_request_with_a_bearer_key_and_reads_the_reply(monkeypatch):
    seen = {}

    def fake_send(url, headers, json_body, *, timeout=60.0):
        seen.update(url=url, headers=headers, body=json_body)
        return {
            "output": {"message": {"role": "assistant", "content": [{"text": "Hello "}, {"text": "there"}]}},
            "stopReason": "end_turn",
            "usage": {"inputTokens": 11, "outputTokens": 4, "totalTokens": 15},
        }

    monkeypatch.setattr("app.providers.send_request", fake_send)
    monkeypatch.setattr(settings, "BEDROCK_REGION", "us-east-1")
    text, pt, ct, cost = providers.call_provider("bedrock", "amazon.nova-lite-v1:0", "hi", api_key="br-key-1234")

    assert (text, pt, ct, cost) == ("Hello there", 11, 4, None)
    assert seen["url"] == "https://bedrock-runtime.us-east-1.amazonaws.com/model/amazon.nova-lite-v1%3A0/converse"
    assert seen["headers"] == {"Authorization": "Bearer br-key-1234"}
    assert seen["body"]["messages"] == [{"role": "user", "content": [{"text": "hi"}]}]
    assert seen["body"]["inferenceConfig"]["maxTokens"] > 0
    assert "model" not in seen["body"]  # Converse takes the model in the URL


def test_a_reply_with_no_text_block_is_an_empty_string_not_a_crash(monkeypatch):
    monkeypatch.setattr(
        "app.providers.send_request",
        lambda *a, **k: {"output": {"message": {"content": [{"toolUse": {"name": "x"}}]}}, "usage": {}},
    )
    assert providers.call_provider("bedrock", "amazon.nova-lite-v1:0", "hi", api_key="k") == ("", 0, 0, None)


def test_key_check_calls_the_regional_model_list_with_the_key(monkeypatch):
    seen = {}

    class _Resp:
        status_code = 200

    class _Client:
        def get(self, url, headers, timeout):
            seen.update(url=url, headers=headers)
            return _Resp()

    monkeypatch.setattr(providers, "get_client", lambda: _Client())
    monkeypatch.setattr(settings, "BEDROCK_REGION", "us-west-2")
    assert real_check_key("bedrock", "br-key-1234") is True
    assert seen["url"] == "https://bedrock.us-west-2.amazonaws.com/foundation-models"
    assert seen["headers"] == {"Authorization": "Bearer br-key-1234"}


def test_bedrock_is_a_supported_provider_with_its_own_env_var():
    assert "bedrock" in providers.SUPPORTED and "bedrock" in pricing.PROVIDERS
    assert providers.ENV_VARS["bedrock"] == "BEDROCK_API_KEY"
    row = next(p for p in providers.status() if p["provider"] == "bedrock")
    assert row["configured"] is False and row["env_var"] == "BEDROCK_API_KEY"


# ---------------------------------------------------------------------------------------------------- through the gateway


def _live_bedrock_key(admin_client):
    r = admin_client.put("/api/workspace/providers/bedrock/key", json={"api_key": "br-workspace-key-9999"})
    assert r.status_code == 200 and r.json()["last4"] == "9999"
    k = admin_client.post(
        "/api/keys", json={"label": f"bedrock{next(_n)}", "allowed_providers": ["bedrock"], "allow_live": True}
    )
    assert k.status_code == 200 and k.json()["allow_live"] is True
    return k.json()


def test_a_workspace_attaches_a_bedrock_key_and_it_is_masked(admin_client):
    admin_client.put("/api/workspace/providers/bedrock/key", json={"api_key": "br-workspace-key-9999"})
    row = next(p for p in admin_client.get("/api/workspace/providers").json() if p["provider"] == "bedrock")
    assert row["configured"] is True and row["source"] == "workspace" and row["last4"] == "9999"


def test_a_bedrock_key_cannot_be_attached_when_the_server_has_one(admin_client, monkeypatch):
    monkeypatch.setattr(settings, "BEDROCK_API_KEY", "br-env-key-0000")
    r = admin_client.put("/api/workspace/providers/bedrock/key", json={"api_key": "br-workspace-key-9999"})
    assert r.status_code == 409


def test_chat_completions_routes_bedrock_and_prices_it_from_the_id(admin_client, mock_provider):
    k = _live_bedrock_key(admin_client)
    r = admin_client.post(
        "/v1/chat/completions",
        json={"model": "bedrock/global.anthropic.claude-sonnet-5-5", "messages": [{"role": "user", "content": "hi"}]},
        headers={"Authorization": f"Bearer {k['key']}"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["choices"][0]["message"]["content"] == "reply to: hi"
    # the mock reports 5 in / 7 out; at the global Sonnet 5.5 rate of $2 / $10 per 1M
    assert body["x_gateway"]["cost_source"] == "configured"
    assert body["x_gateway"]["cost"] == pytest.approx((5 * 2.0 + 7 * 10.0) / 1_000_000)
    # the provider and the model with its profile prefix are what reach the provider call (the workspace's key is used)
    provider, model, _prompt, api_key = mock_provider[0]
    assert (provider, model, api_key) == ("bedrock", "global.anthropic.claude-sonnet-5-5", "br-workspace-key-9999")

    items = admin_client.get("/api/requests").json()["items"]
    assert any(i["provider"] == "bedrock" and i["model"] == "global.anthropic.claude-sonnet-5-5" for i in items)


def test_streaming_a_bedrock_request_chunks_the_single_reply(admin_client, mock_provider):
    k = _live_bedrock_key(admin_client)
    r = admin_client.post(
        "/v1/chat/completions",
        json={
            "model": "bedrock/amazon.nova-lite-v1:0",
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        },
        headers={"Authorization": f"Bearer {k['key']}"},
    )
    assert r.status_code == 200
    # Bedrock's real stream is a binary event stream, so (like the legacy Anthropic path) the one reply is re-chunked
    assert '"content": "reply"' in r.text and '"content": " hi"' in r.text
    assert "data: [DONE]" in r.text


def test_an_unlisted_bedrock_model_is_recorded_with_unknown_cost(admin_client, mock_provider):
    k = _live_bedrock_key(admin_client)
    r = admin_client.post(
        "/v1/chat/completions",
        json={"model": "bedrock/mistral.mistral-large-3-675b-instruct", "messages": [{"role": "user", "content": "hi"}]},
        headers={"Authorization": f"Bearer {k['key']}"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["x_gateway"]["cost_source"] == "unknown" and r.json()["x_gateway"]["cost"] is None


def test_a_key_that_does_not_allow_bedrock_is_refused(admin_client, mock_provider):
    admin_client.put("/api/workspace/providers/openrouter/key", json={"api_key": "sk-or-v1-teamkey"})
    k = admin_client.post("/api/keys", json={"label": "no-bedrock", "allowed_providers": ["openrouter"]}).json()
    r = admin_client.post(
        "/v1/chat/completions",
        json={"model": "bedrock/amazon.nova-lite-v1:0", "messages": [{"role": "user", "content": "hi"}]},
        headers={"Authorization": f"Bearer {k['key']}"},
    )
    assert r.status_code == 403
    assert mock_provider == []


def test_the_monthly_cap_applies_to_bedrock_like_any_provider(admin_client, mock_provider):
    import datetime as dt

    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models import UsageLog, VirtualKey

    k = _live_bedrock_key(admin_client)
    admin_client.patch("/api/workspace/providers/bedrock/cap", json={"monthly_cap_usd": 1})
    with SessionLocal() as db:
        kid = db.scalar(select(VirtualKey.id).where(VirtualKey.key_prefix == k["key_prefix"]))
        db.add(
            UsageLog(
                key_id=kid, request_id="bedrock-cap-1", provider="bedrock", model="m", prompt_tokens=1,
                completion_tokens=1, total_tokens=2, cost=2, cost_source="configured", simulated=False, mode="live",
                latency_ms=1, status="success", ts=dt.datetime.now(dt.UTC),
            )
        )
        db.commit()
    r = admin_client.post(
        "/v1/chat/completions",
        json={"model": "bedrock/amazon.nova-lite-v1:0", "messages": [{"role": "user", "content": "hi"}]},
        headers={"Authorization": f"Bearer {k['key']}"},
    )
    assert r.status_code == 402 and r.json()["detail"]["type"] == "live_cap_exceeded"
    assert "bedrock" in r.json()["detail"]["message"]


def test_the_provider_cards_are_listed_with_openrouter_last(admin_client):
    order = [p["provider"] for p in admin_client.get("/api/workspace/providers").json()]
    assert order == ["openai", "anthropic", "gemini", "bedrock", "openrouter"]
