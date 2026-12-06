"""MPC signer service client + activation gate (post-roadmap).

The gate is the safety property: factories must keep returning the
fail-closed signers unless the operator explicitly enables the
signer AND configures its URL. The client contract is exercised
against an httpx MockTransport standing in for the Rust service.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import httpx
import pytest
from django.test import override_settings

from waas.modules.evm.signing import SigningUnavailable as EcdsaUnavailable
from waas.modules.evm.signing import UnavailableSigner
from waas.modules.mpcsigner.client import (
    RemoteEcdsaSigner,
    RemoteEd25519Signer,
    SignerServiceClient,
    SignerServiceError,
    key_id_for,
)
from waas.modules.mpcsigner.intent import build_intent, canonical_bytes, intent_hash
from waas.modules.operations.dispatch import (
    default_ecdsa_signer,
    default_ed25519_signer,
)
from waas.modules.solana.signing import (
    SigningUnavailable as Ed25519Unavailable,
)
from waas.modules.solana.signing import UnavailableEd25519Signer

WALLET = SimpleNamespace(id=uuid.UUID("12345678-1234-5678-1234-567812345678"))
ECDSA_KEY_ID = key_id_for(WALLET, "ecdsa")
ED25519_KEY_ID = key_id_for(WALLET, "ed25519")
assert ECDSA_KEY_ID != ED25519_KEY_ID  # one key id per curve

ECDSA_META = {
    "key_id": ECDSA_KEY_ID,
    "curve": "secp256k1",
    "t": 2,
    "n": 3,
    "public_key": "04" + "ab" * 64,
}
ED25519_META = {
    "key_id": ED25519_KEY_ID,
    "curve": "ed25519",
    "t": 2,
    "n": 3,
    "public_key": "cd" * 32,
}


def make_client(handler) -> SignerServiceClient:
    return SignerServiceClient(
        "http://signer.test", "token", transport=httpx.MockTransport(handler)
    )


class TestGate:
    def test_factories_fail_closed_by_default(self):
        assert isinstance(default_ecdsa_signer(), UnavailableSigner)
        assert isinstance(default_ed25519_signer(), UnavailableEd25519Signer)

    @override_settings(MPC_SIGNER_ENABLED=True, MPC_SIGNER_URL="")
    def test_enabled_without_url_still_fails_closed(self):
        assert isinstance(default_ecdsa_signer(), UnavailableSigner)
        assert isinstance(default_ed25519_signer(), UnavailableEd25519Signer)

    @override_settings(MPC_SIGNER_ENABLED=False, MPC_SIGNER_URL="http://x")
    def test_url_without_enable_still_fails_closed(self):
        assert isinstance(default_ecdsa_signer(), UnavailableSigner)

    @override_settings(
        MPC_SIGNER_ENABLED=True,
        MPC_SIGNER_URL="http://signer.test",
        MPC_SIGNER_TOKEN="t",
    )
    def test_both_conditions_open_the_gate(self):
        assert isinstance(default_ecdsa_signer(), RemoteEcdsaSigner)
        assert isinstance(default_ed25519_signer(), RemoteEd25519Signer)


class TestRemoteEcdsaSigner:
    def test_public_key_and_authorized_sign_digest(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen[request.url.path] = request
            if request.method == "GET":
                return httpx.Response(200, json=ECDSA_META)
            body = json.loads(request.content)
            seen["sign_body"] = body
            return httpx.Response(
                200, json={"r": "0x" + "11" * 32, "s": "0x" + "22" * 32}
            )

        signer = RemoteEcdsaSigner(make_client(handler))
        public_key = signer.wallet_public_key(WALLET)
        assert len(public_key) == 65 and public_key[0] == 0x04
        digest = b"\x07" * 32
        intent = build_intent(
            operation_id="op-1",
            tenant_id="org-1",
            project_id="proj-1",
            wallet_id=str(WALLET.id),
            key_id=ECDSA_KEY_ID,
            network="ethereum",
            asset_id="ethereum:native",
            operation="withdrawal",
            source_address="0x1111111111111111111111111111111111111111",
            destination_address="0x2222222222222222222222222222222222222222",
            amount="1000",
            fee_asset_id="ethereum:native",
            fee_max_amount="100",
            payload_hash="aa" * 32,
            signing_payload_hash=digest.hex(),
            policy_version="pol-1",
            nonce_or_sequence="7",
        )
        approvals = [{"authority_id": "auth-1", "signature_hex": "ab" * 64}]
        r, s = signer.sign_digest_authorized(
            WALLET, digest, intent=intent, approvals=approvals
        )
        assert r == int("11" * 32, 16)
        assert s == int("22" * 32, 16)
        # No fixed quorum: signers omitted for health-aware choice.
        assert "signers" not in seen["sign_body"]
        assert seen["sign_body"]["digest_hex"] == "07" * 32
        assert seen["sign_body"]["intent"] == intent
        assert seen["sign_body"]["approvals"] == approvals
        assert canonical_bytes(intent).startswith(b"custodium-intent-v1\0")
        assert len(intent_hash(intent)) == 64

    def test_blind_sign_digest_refused_locally(self):
        signer = RemoteEcdsaSigner(make_client(lambda r: httpx.Response(200, json={})))
        with pytest.raises(EcdsaUnavailable, match="blind digest"):
            signer.sign_digest(WALLET, b"\x00" * 32)

    def test_service_error_fails_closed_typed(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                403,
                json={"error": {"code": "authorization_failed", "message": "no quorum"}},
            )

        signer = RemoteEcdsaSigner(make_client(handler))
        with pytest.raises(SignerServiceError) as excinfo:
            signer.wallet_public_key(WALLET)
        assert excinfo.value.status == 403
        assert excinfo.value.code == "authorization_failed"

    def test_unreachable_service_fails_closed(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        signer = RemoteEcdsaSigner(make_client(handler))
        with pytest.raises(EcdsaUnavailable):
            signer.wallet_public_key(WALLET)


class TestRemoteEd25519Signer:
    def test_public_key_and_authorized_sign_message(self):
        import hashlib

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, json=ED25519_META)
            body = json.loads(request.content)
            assert "signers" not in body
            assert body["approvals"]
            return httpx.Response(200, json={"signature": "ef" * 64})

        signer = RemoteEd25519Signer(make_client(handler))
        assert signer.wallet_public_key(WALLET) == bytes.fromhex("cd" * 32)
        message = b"message"
        intent = build_intent(
            operation_id="op-1",
            tenant_id="org-1",
            project_id="proj-1",
            wallet_id=str(WALLET.id),
            key_id=ED25519_KEY_ID,
            network="solana",
            asset_id="solana:native",
            operation="withdrawal",
            source_address="source",
            destination_address="destination",
            amount="1000",
            fee_asset_id="solana:native",
            fee_max_amount="100",
            payload_hash="aa" * 32,
            signing_payload_hash=hashlib.sha256(message).hexdigest(),
            policy_version="pol-1",
            nonce_or_sequence="blockhash",
        )
        signature = signer.sign_message_authorized(
            WALLET,
            message,
            intent=intent,
            approvals=[{"authority_id": "auth-1", "signature_hex": "ab" * 64}],
        )
        assert signature == bytes.fromhex("ef" * 64)
        with pytest.raises(Ed25519Unavailable, match="blind message"):
            signer.sign_message(WALLET, message)

    def test_service_error_raises_ed25519_unavailable(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(502, json={"error": "nope"})

        signer = RemoteEd25519Signer(make_client(handler))
        with pytest.raises(Ed25519Unavailable):
            signer.wallet_public_key(WALLET)
