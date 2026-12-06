"""SDK contract tests: HMAC vectors, error taxonomy, safe retries,
webhook verification, and OpenAPI surface coverage."""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from custodium_sdk import (  # noqa: E402
    ConflictError,
    CustodiumClient,
    sign_request,
    verify_webhook,
)


def test_hmac_vectors_match_platform():
    # docs/api/hmac-test-vectors.md vector 1 and 2.
    body = b'{"wallet_id":"wal_example","amount":"1000"}'
    assert sign_request(
        "test-secret-for-vectors", "POST", "/api/v1/withdrawals",
        "1790000000", "vector-nonce-1", body,
    ) == "dd03ad097b410325af8b78f17ef17a0f580059f1fa14fb2bd2b70631c2d215e3"
    assert sign_request(
        "test-secret-for-vectors", "GET", "/api/v1/wallets?project_id=proj_example",
        "1790000100", "vector-nonce-2", b"",
    ) == "d4323beb307ca673c5ea7b4c88fff7854b8ddccc2d9fa69d4cdf9fe9d12d27f3"


def test_webhook_vector_and_replay_window():
    header = "t=1790000000,v1=bc211a39537d1a2ef87299dd139aee3507b2026c4346927c26431e9fb7604161"
    assert verify_webhook("whsec_example", header, b'{"id":"evt"}', now=1790000000)
    assert not verify_webhook("whsec_example", header, b'{"id":"evt"}', now=1790001000)
    assert not verify_webhook("whsec_example", header, b'{"id":"other"}', now=1790000000)


def _client(transport):
    return CustodiumClient(
        "https://api.example/api/v1", "ck_test", "secret",
        transport=transport, sleep=lambda _: None,
    )


def test_signed_request_and_amount_validation():
    seen = {}

    def transport(method, url, headers, body, timeout):
        seen.update(method=method, url=url, headers=headers, body=body)
        return 201, {}, json.dumps({"id": "wd1", "amount": "250000"}).encode()

    client = _client(transport)
    out = client.create_withdrawal(
        wallet_id="w1", network="ethereum", asset_id="a1",
        destination_address="0xabc", amount="250000", idempotency_key="k1",
    )
    assert out["id"] == "wd1"
    assert seen["url"].endswith("/api/v1/withdrawals")
    assert seen["headers"]["Idempotency-Key"] == "k1"
    expected = sign_request(
        "secret", "POST", "/api/v1/withdrawals",
        seen["headers"]["X-Timestamp"], seen["headers"]["X-Nonce"], seen["body"],
    )
    assert seen["headers"]["X-Signature"] == expected
    with pytest.raises(ValueError):
        client.create_withdrawal(
            wallet_id="w1", network="ethereum", asset_id="a1",
            destination_address="0xabc", amount="1.5",
        )


def test_error_taxonomy_and_idempotent_retry():
    calls = {"n": 0}

    def flaky(method, url, headers, body, timeout):
        calls["n"] += 1
        if calls["n"] < 3:
            return 503, {}, json.dumps({"detail": "busy", "correlation_id": "c1"}).encode()
        return 200, {}, json.dumps({"ok": True}).encode()

    assert _client(flaky).whoami() == {"ok": True}
    assert calls["n"] == 3

    def conflict(method, url, headers, body, timeout):
        return 409, {}, json.dumps(
            {"detail": "idempotency conflict", "correlation_id": "c2"}
        ).encode()

    with pytest.raises(ConflictError) as excinfo:
        _client(conflict).create_withdrawal(
            wallet_id="w1", network="ethereum", asset_id="a1",
            destination_address="0xabc", amount="10", idempotency_key="k",
        )
    assert excinfo.value.correlation_id == "c2"


def test_openapi_contract_covers_sdk_paths():
    contract = (
        pathlib.Path(__file__).resolve().parents[3]
        / "contracts" / "openapi" / "openapi.json"
    )
    schema = json.loads(contract.read_text())
    paths = schema["paths"]
    for path in (
        "/api/v1/machine/whoami", "/api/v1/networks", "/api/v1/assets",
        "/api/v1/wallets", "/api/v1/withdrawals",
        "/api/v1/transactions/lookup",
    ):
        assert path in paths, path
    assert schema["info"]["version"] == "1.0.0"
