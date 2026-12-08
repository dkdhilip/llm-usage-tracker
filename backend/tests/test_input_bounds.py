"""Dollar amounts a client sends land in Numeric(12, 6) columns. Out-of-range values used to reach the database and
come back as a bare HTTP 500; they are now refused up front with a 422 naming the field."""
import pytest

BAD = [1e12, 1_000_000, 1e-7]


def _key(c, label, **over):
    return c.post("/api/keys", json={"label": label, "allowed_providers": ["openrouter"], **over})


@pytest.mark.parametrize("value", BAD)
def test_key_budget_out_of_range_is_a_422_on_create(admin_client, value):
    r = _key(admin_client, f"b-{value}", monthly_budget_usd=value)
    assert r.status_code == 422, r.text
    assert "monthly_budget_usd" in r.text


@pytest.mark.parametrize("value", BAD)
def test_key_budget_out_of_range_is_a_422_on_patch(admin_client, value):
    key = _key(admin_client, "patch-me").json()
    r = admin_client.patch(f"/api/keys/{key['id']}", json={"monthly_budget_usd": value})
    assert r.status_code == 422, r.text


def test_infinity_is_refused_not_a_500(admin_client):
    # JSON has no Infinity; Python's encoder writes the bare token, which a client could send
    r = admin_client.post(
        "/api/keys", content=b'{"label":"inf","allowed_providers":["openrouter"],"monthly_budget_usd":Infinity}',
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 422, r.text


@pytest.mark.parametrize("value", [0, 0.000001, 999_999])
def test_the_edges_of_the_valid_range_still_work(admin_client, value):
    r = _key(admin_client, f"ok-{value}", monthly_budget_usd=value)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("value", BAD)
def test_provider_cap_out_of_range_is_a_422(admin_client, value):
    r = admin_client.patch("/api/workspace/providers/openrouter/cap", json={"monthly_cap_usd": value})
    assert r.status_code == 422, r.text


def test_provider_cap_zero_and_null_still_work(admin_client):
    admin_client.put("/api/workspace/providers/openrouter/key", json={"api_key": "fake-openrouter-key-0123456789"})
    assert admin_client.patch("/api/workspace/providers/openrouter/cap", json={"monthly_cap_usd": 0}).status_code == 200
    assert admin_client.patch("/api/workspace/providers/openrouter/cap", json={"monthly_cap_usd": None}).status_code == 200


@pytest.mark.parametrize("field", ["input_per_1m", "output_per_1m"])
@pytest.mark.parametrize("value", BAD)
def test_model_price_out_of_range_is_a_422(admin_client, field, value):
    body = {"provider": "openrouter", "model": "x/y", "input_per_1m": 1, "output_per_1m": 1, field: value}
    r = admin_client.put("/api/workspace/pricing", json=body)
    assert r.status_code == 422, r.text


def test_model_price_zero_and_large_valid_work(admin_client):
    body = {"provider": "openrouter", "model": "x/y", "input_per_1m": 0, "output_per_1m": 999_999}
    assert admin_client.put("/api/workspace/pricing", json=body).status_code == 200
