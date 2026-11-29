import hashlib
import hmac
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from fastapi.testclient import TestClient
from google.cloud.firestore import Client

from dlx_cloud.app import Services, create_app
from dlx_cloud.auth import TokenStore
from dlx_cloud.cli import main
from dlx_cloud.config import CloudSettings
from dlx_cloud.errors import CloudError
from dlx_tray.core.models import AnalysisTier

from .conftest import DEFAULT_REQUEST, PEPPER, Harness, headers


def test_health_and_bearer_errors(harness: Harness, http: TestClient) -> None:
    assert http.get("/healthz").json() == {"status": "ok"}
    token, key = harness.issue()
    expected = hmac.digest(PEPPER.encode(), token.encode(), hashlib.sha256).hex()
    assert key == expected
    assert http.get("/v1/me", headers=headers(token)).json() == {
        "label": "User",
        "allow_deep_tier": False,
        "daily_chars_remaining": 900_000,
        "monthly_chars_remaining": 1_800_000,
    }
    revoked, _ = harness.issue(active=False)
    expired, _ = harness.issue(expires_at=harness.clock.now)
    malformed, malformed_key = harness.issue()
    harness.db.data["api_tokens"][malformed_key]["expires_at"] = "2026-11-28T00:00:00"
    unauthorized = [
        ({}, "invalid_token"),
        ({"Authorization": "Basic invalid"}, "invalid_token"),
        (headers("bad-secret"), "invalid_token"),
        (headers(f"dlxt_{'a' * 43}"), "invalid_token"),
        (headers(revoked), "token_revoked"),
        (headers(expired), "invalid_token"),
        (headers(malformed), "invalid_token"),
    ]
    for auth, code in unauthorized:
        response = http.get("/v1/me", headers=auth)
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert response.json()["code"] == code
    assert all(token not in repr(fields) for fields in harness.db.data.values())


def test_negative_auth_cache_suppresses_repeated_firestore_reads(
    monkeypatch: pytest.MonkeyPatch, harness: Harness
) -> None:
    monkeypatch.setattr("dlx_cloud.auth.NEGATIVE_CACHE_CAPACITY", 2)
    store = harness.services.tokens
    unknown_a = f"dlxt_{'a' * 43}"
    unknown_b = f"dlxt_{'b' * 43}"
    revoked, revoked_key = harness.issue(active=False)
    key_a = hmac.digest(PEPPER.encode(), unknown_a.encode(), hashlib.sha256).hex()

    for _ in range(3):
        with pytest.raises(CloudError) as err_a:
            store.authenticate("Bearer", unknown_a)
        assert err_a.value.code == "invalid_token"
        with pytest.raises(CloudError) as err_revoked:
            store.authenticate("Bearer", revoked)
        assert err_revoked.value.code == "token_revoked"

    assert harness.db.reads["api_tokens", key_a] == 1
    assert harness.db.reads["api_tokens", revoked_key] == 1

    # Evict the oldest negative entry (unknown_a) when capacity (2) is exceeded.
    with pytest.raises(CloudError):
        store.authenticate("Bearer", unknown_b)
    with pytest.raises(CloudError):
        store.authenticate("Bearer", unknown_a)
    assert harness.db.reads["api_tokens", key_a] == 2

    # Expiry after NEGATIVE_CACHE_SECONDS (15s) triggers a fresh read.
    harness.clock.elapsed = 15
    with pytest.raises(CloudError):
        store.authenticate("Bearer", unknown_a)
    assert harness.db.reads["api_tokens", key_a] == 3


def test_per_token_sliding_window_rate_limit(
    monkeypatch: pytest.MonkeyPatch, harness: Harness
) -> None:
    monkeypatch.setattr("dlx_cloud.auth.RATE_LIMIT_CAPACITY", 1)
    client_db = cast(Client, harness.db)
    tokens = TokenStore(
        client_db,
        PEPPER,
        requests_per_minute=2,
        now=harness.clock.utc_now,
        monotonic=harness.clock.monotonic,
    )
    services = Services(tokens, harness.services.cache, harness.services.gemini)
    first, _ = harness.issue()
    second, _ = harness.issue()
    with TestClient(create_app(harness.settings, services)) as http:
        assert http.get("/v1/me", headers=headers(first)).status_code == 200
        harness.clock.elapsed = 10.0
        assert http.get("/v1/me", headers=headers(first)).status_code == 200
        harness.clock.elapsed = 10.2
        limited = http.get("/v1/me", headers=headers(first))
        assert limited.status_code == 429
        assert limited.json()["code"] == "rate_limited"
        assert limited.headers["Retry-After"] == "50"

        # Once 60s elapse since the first call, one slot reopens.
        harness.clock.elapsed = 60.0
        assert http.get("/v1/me", headers=headers(first)).status_code == 200

        # Bounded window capacity evicts the oldest token's deque cleanly.
        assert http.get("/v1/me", headers=headers(second)).status_code == 200


def test_auth_cache_deadline_and_token_expiry(harness: Harness) -> None:
    store = harness.services.tokens
    token, key = harness.issue(expires_at=harness.clock.now + timedelta(seconds=1))
    assert store.authenticate("bearer", token) == key
    assert store.authenticate("Bearer", token) == key
    assert harness.db.reads["api_tokens", key] == 1
    harness.clock.now += timedelta(seconds=1)
    with pytest.raises(CloudError, match="expired"):
        store.authenticate("Bearer", token)

    token, key = harness.issue()
    assert store.authenticate("Bearer", token) == key
    harness.db.data["api_tokens"][key]["active"] = False
    harness.clock.elapsed = 59
    assert store.authenticate("Bearer", token) == key
    harness.clock.elapsed = 60
    with pytest.raises(CloudError, match="revoked"):
        store.authenticate("Bearer", token)
    assert harness.db.reads["api_tokens", key] == 2


def test_quota_rollovers_and_contention(harness: Harness) -> None:
    store = harness.services.tokens
    _, key = harness.issue(daily_char_limit=3, monthly_char_limit=5)
    tier = AnalysisTier.STANDARD

    def reserve() -> bool:
        try:
            store.reserve(key, tier, 1)
        except CloudError as error:
            assert error.code == "quota_exceeded"
            return False
        return True

    harness.db.aborts = 1
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(lambda _: reserve(), range(10))) == 3
    assert store.inspect(key)[1] == (3, 3)
    harness.clock.now += timedelta(days=1)
    assert store.reserve(key, tier, 2).monthly_chars_remaining == 0
    with pytest.raises(CloudError, match="quota"):
        store.reserve(key, tier, 1)
    assert store.inspect(key)[1] == (2, 5)
    harness.clock.now = datetime(2026, 12, 1, tzinfo=UTC)
    assert store.reserve(key, tier, 1).monthly_chars_remaining == 4
    assert store.inspect(key)[1] == (1, 1)


def test_neon_quota_rounds_up_to_integer_units(harness: Harness) -> None:
    store = harness.services.tokens
    _, key = harness.issue(allow_deep_tier=True, daily_char_limit=8, monthly_char_limit=20)
    remaining = store.reserve(key, AnalysisTier.DEEP, 3)
    assert type(remaining.daily_chars_remaining) is int
    assert type(remaining.monthly_chars_remaining) is int
    assert (remaining.daily_chars_remaining, remaining.monthly_chars_remaining) == (0, 12)
    assert store.inspect(key)[1] == (8, 8)
    assert all(type(units) is int for units in store.inspect(key)[1])
    with pytest.raises(CloudError, match="quota"):
        store.reserve(key, AnalysisTier.DEEP, 1)
    assert store.inspect(key)[1] == (8, 8)


@pytest.mark.parametrize("units", [True, 1.0, -1])
def test_quota_reservation_rejects_non_counts(harness: Harness, units: object) -> None:
    store = harness.services.tokens
    _, key = harness.issue()
    with pytest.raises(ValueError, match="nonnegative integer"):
        store.reserve(key, AnalysisTier.STANDARD, cast(int, units))
    assert store.inspect(key)[1] == (0, 0)


def test_revoked_token_rechecked_and_transaction_exhaustion(
    harness: Harness, http: TestClient
) -> None:
    token, key = harness.issue()
    harness.db.aborts = 5
    response = http.post("/v1/translate", json=DEFAULT_REQUEST, headers=headers(token))
    assert response.status_code == 503
    assert response.json()["code"] == "upstream_unavailable"
    assert not harness.sdk.calls
    assert harness.services.tokens.inspect(key)[1] == (0, 0)

    harness.db.data["api_tokens"][key]["active"] = False
    response = http.post("/v1/translate", json=DEFAULT_REQUEST, headers=headers(token))
    assert response.json()["code"] == "token_revoked"
    assert not harness.sdk.calls


def test_cli_token_lifecycle(monkeypatch: pytest.MonkeyPatch, capsys, harness: Harness) -> None:
    monkeypatch.setenv("DLX_CLOUD_TOKEN_PEPPER", PEPPER)
    monkeypatch.setattr(CloudSettings, "firestore", lambda _: harness.db)

    harness.clock.now = datetime.now(UTC)
    assert main(["create", "Reader", "--allow-deep-tier", "--daily-limit", "12"]) == 0
    issued = json.loads(capsys.readouterr().out)
    token, key = issued["token"], issued["token_hash"]
    assert harness.services.tokens.authenticate("Bearer", token) == key
    harness.services.tokens.reserve(key, AnalysisTier.DEEP, 3)

    assert main(["list"]) == 0
    listed = capsys.readouterr().out
    assert json.loads(listed)[0]["token_hash"] == key
    assert token not in listed

    assert main(["rotate", key]) == 0
    replacement = json.loads(capsys.readouterr().out)
    new = replacement["token_hash"]
    assert replacement["token"] != token
    assert harness.services.tokens.authenticate("Bearer", replacement["token"]) == new
    assert main(["usage", new]) == 0
    usage = capsys.readouterr().out
    assert json.loads(usage)["daily_chars_used"] == 8
    assert json.loads(usage)["daily_char_limit"] == 12
    assert replacement["token"] not in usage
    assert main(["revoke", new]) == 0
    assert main(["rotate", new]) == 1
    assert "failed" in capsys.readouterr().err
    assert harness.db.closes == 6
    assert not harness.db.data["api_tokens"][key]["active"]
    assert not harness.db.data["api_tokens"][new]["active"]
    documents = repr(harness.db.data)
    assert token not in documents and replacement["token"] not in documents


def test_cli_refuses_invalid_arguments(
    monkeypatch: pytest.MonkeyPatch, harness: Harness, capsys
) -> None:
    monkeypatch.delenv("DLX_CLOUD_TOKEN_PEPPER", raising=False)
    assert main(["list"]) == 1
    monkeypatch.setenv("DLX_CLOUD_TOKEN_PEPPER", PEPPER)
    monkeypatch.setattr(CloudSettings, "firestore", lambda _: harness.db)

    with pytest.raises(SystemExit) as error:
        main(["usage", "dlxt_secret_argument"])
    assert error.value.code == 2
    assert "dlxt_secret_argument" not in capsys.readouterr().err
    assert main(["create", "Reader", "--expires-at", "2020-01-01T00:00:00Z"]) == 1
    assert main(["create", "Reader", "--daily-limit", "-1"]) == 1
    assert not harness.db.data["api_tokens"]


def test_auth_cache_is_bounded(monkeypatch: pytest.MonkeyPatch, harness: Harness) -> None:
    monkeypatch.setattr("dlx_cloud.auth.AUTH_CACHE_CAPACITY", 1)
    store = harness.services.tokens
    first, key = harness.issue()
    second, _ = harness.issue()
    for token in (first, second, first):
        store.authenticate("Bearer", token)
    assert harness.db.reads["api_tokens", key] == 2


def test_token_store_requires_pepper_and_positive_rate(harness: Harness) -> None:
    with pytest.raises(ValueError, match="PEPPER"):
        TokenStore(cast(Client, harness.db), "short")
    with pytest.raises(ValueError, match="requests_per_minute"):
        TokenStore(cast(Client, harness.db), PEPPER, requests_per_minute=0)
