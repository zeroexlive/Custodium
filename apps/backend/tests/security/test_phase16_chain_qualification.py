"""Phase 16: authorized sign-site consumption, fee bounds,
adapter contract, mainnet launch gate, testnet harness honesty."""
from __future__ import annotations

import hashlib
import time

import pytest
from django.core.management import call_command

from waas.chains.base.contract import (
    CAPABILITIES,
    capability_for,
    classify_broadcast_error,
)
from waas.modules.mpcsigner.authorized import (
    AuthorizationContext,
    AuthorizationError,
    PreparedTransfer,
    sign_digest,
    verify_context,
)
from waas.modules.networks.models import BlockchainNetwork
from waas.modules.operations import dispatch
from waas.modules.solana.service import solana_fee_bound
from waas.modules.solana.transactions import set_compute_unit_limit


def prepared(**overrides) -> PreparedTransfer:
    base = dict(
        network="ethereum-sepolia", asset_id="ethereum-sepolia:native",
        fee_asset_id="ethereum-sepolia:native",
        source_address="0x1111111111111111111111111111111111111111",
        destination_address="0x2222222222222222222222222222222222222222",
        amount=1000, fee_bound=500, signing_payload_hash="ab" * 32,
        payload_hash="cd" * 32, nonce_or_sequence="7",
    )
    base.update(overrides)
    return PreparedTransfer(**base)


def context(prep: PreparedTransfer, **intent_overrides) -> AuthorizationContext:
    intent = {
        "network": prep.network, "asset_id": prep.asset_id,
        "fee_asset_id": prep.fee_asset_id,
        "source_address": prep.source_address,
        "destination_address": prep.destination_address,
        "amount": str(prep.amount), "fee_max_amount": str(prep.fee_bound),
        "signing_payload_hash": prep.signing_payload_hash,
        "payload_hash": prep.payload_hash,
        "nonce_or_sequence": prep.nonce_or_sequence,
        "expires_at": int(time.time()) + 300,
    }
    intent.update(intent_overrides)
    return AuthorizationContext(
        intent=intent,
        approvals=[{"authority_id": "a1", "signature": "ff"}],
    )


def test_intent_matches_prepared_transfer() -> None:
    prep = prepared()
    verify_context(context(prep), prep)


@pytest.mark.parametrize("field,value", [
    ("amount", "999"), ("destination_address", "0x3333333333333333333333333333333333333333"),
    ("network", "bsc-testnet"), ("nonce_or_sequence", "8"),
    ("signing_payload_hash", "ef" * 32), ("fee_max_amount", "499"),
    ("expires_at", 1),
])
def test_tampered_intent_refused(field, value) -> None:
    prep = prepared()
    with pytest.raises(AuthorizationError):
        verify_context(context(prep, **{field: value}), prep)


class RecordingSigner:
    def __init__(self):
        self.calls = []

    def sign_digest(self, wallet, digest):
        self.calls.append("blind")
        return (1, 2)

    def sign_digest_authorized(self, wallet, digest, *, intent, approvals):
        self.calls.append("authorized")
        assert intent["signing_payload_hash"] == digest.hex()
        return (3, 4)


def test_authorized_path_used_and_blind_never_downgraded() -> None:
    prep = prepared(signing_payload_hash=hashlib.sha256(b"x").hexdigest())
    signer = RecordingSigner()
    digest = bytes.fromhex(prep.signing_payload_hash)
    assert sign_digest(signer, None, digest, prep,
                       authorization=context(prep)) == (3, 4)
    assert signer.calls == ["authorized"]

    class BlindOnly:
        def sign_digest(self, wallet, digest):
            raise AssertionError("blind signing must not be used")

    with pytest.raises(AuthorizationError):
        sign_digest(BlindOnly(), None, digest, prep,
                    authorization=context(prep))


def test_authorize_callback_receives_prepared_facts() -> None:
    prep = prepared()
    seen = {}

    def authorize(facts):
        seen.update(facts)
        return context(prep)

    signer = RecordingSigner()
    sign_digest(signer, None, bytes.fromhex(prep.signing_payload_hash),
                prep, authorize=authorize)
    assert seen["fee_bound"] == "500"
    assert seen["nonce_or_sequence"] == "7"


def test_solana_fee_bound_includes_rent_and_priority() -> None:
    assert solana_fee_bound(priority_price=0, destination_ata_exists=True,
                            is_token=False) == 5_000
    bound = solana_fee_bound(priority_price=500_000,
                             destination_ata_exists=False, is_token=True)
    assert bound == 5_000 + 100_000 + 2_039_280
    instruction = set_compute_unit_limit(units=200_000)
    assert instruction.data[0] == 2


def test_adapter_contract_covers_five_chains() -> None:
    # Phase 19 added bitcoin (disabled) to the contract registry.
    assert [c.network for c in CAPABILITIES] == [
        "ethereum", "bsc", "tron", "solana", "bitcoin", "ton"]
    assert capability_for("ton-testnet").family == "ton"
    assert capability_for("bsc").testnet_network == "bsc-testnet"
    assert capability_for("bitcoin-testnet").family == "bitcoin"
    with pytest.raises(ValueError):
        capability_for("dogecoin")
    assert classify_broadcast_error(TimeoutError()) == "ambiguous"


@pytest.mark.django_db
def test_mainnet_launch_gate_refuses_disabled_asset() -> None:
    call_command("seed_networks_assets")
    network = BlockchainNetwork.objects.get(slug="ethereum")
    asset = network.assets.get(symbol="ETH")
    assert asset.withdrawal_enabled is False
    with pytest.raises(ValueError, match="mainnet transfer refused"):
        dispatch.execute_transfer(
            wallet=None, network=network, asset=asset,
            to_address="0x2222222222222222222222222222222222222222",
            amount=1, idempotency_key="phase16-gate",
        )
