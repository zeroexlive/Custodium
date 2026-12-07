"""Phase 19 Bitcoin/UTXO tests (synthetic only, disabled by default).

Address vectors are the published BIP-173/BIP-350 examples.
"""
import pytest
from django.core.management import call_command

from waas.chains.base.contract import capability_for
from waas.modules.assets.models import Asset
from waas.modules.bitcoin.addresses import AddressError, parse_address
from waas.modules.bitcoin.indexing import IndexerDouble
from waas.modules.bitcoin.services import BitcoinDisabled, execute_withdrawal
from waas.modules.bitcoin.tx import (
    TxError,
    build_unsigned_tx,
    parse_unsigned_tx,
    prepared_facts,
    verify_intent_binding,
)
from waas.modules.bitcoin.utxo import CoinSelectionError, Utxo, select_coins
from waas.modules.networks.models import BlockchainNetwork
from waas.modules.operations import dispatch

DEST = "tb1qw508d6qejxtdg4y5r3zarvary0c5xw7kxpjzsx"
CHANGE = "tb1qrp33g0q5c5txsp9arysrx4k6zdkfs4nce4xj0gdcccefvpysxf3q0sl5k7"


def test_bip173_350_vectors():
    p = parse_address("BC1QW508D6QEJXTDG4Y5R3ZARVARY0C5XW7KV8F3T4", "bitcoin")
    assert p.script_type == "p2wpkh"
    assert p.script_pubkey.hex() == \
        "0014751e76e8199196d454941c45d1b3a323f1433bd6"
    p = parse_address(CHANGE, "bitcoin-testnet")
    assert p.script_type == "p2wsh"
    assert p.script_pubkey.hex() == (
        "00201863143c14c5166804bd19203356da136c985678cd4d27a1b8c6329604903262")
    p = parse_address(
        "bc1p0xlxvlhemja6c4dqv22uapctqupfhlxm9h8z3k2e72q4k9hcz7vqzk5jj0",
        "bitcoin")
    assert p.script_type == "p2tr"
    assert parse_address("1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa",
                         "bitcoin").script_type == "p2pkh"
    assert parse_address("3J98t1WpEZ73CNmQviecrnyiWrnqRhWNLy",
                         "bitcoin").script_type == "p2sh"
    assert parse_address("mipcBbFg9gMiCh81Kj8tqqdgoZub1ZJRfn",
                         "bitcoin-testnet").script_type == "p2pkh"
    assert parse_address("bcrt1qw508d6qejxtdg4y5r3zarvary0c5xw7kygt080",
                         "bitcoin-regtest").script_type == "p2wpkh"


def test_network_mismatch_and_bad_checksum_refused():
    with pytest.raises(AddressError):
        parse_address(DEST, "bitcoin")  # testnet addr on mainnet
    with pytest.raises(AddressError):
        parse_address("bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t5", "bitcoin")
    with pytest.raises(AddressError):  # bech32m checksum on v0
        parse_address("bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kemeawh", "bitcoin")
    with pytest.raises(AddressError):
        parse_address("1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa", "bitcoin-testnet")


def _utxos():
    return [
        Utxo("aa" * 32, 0, 100_000, DEST, confirmations=6),
        Utxo("bb" * 32, 1, 50_000, DEST, confirmations=6),
        Utxo("cc" * 32, 0, 10_000, DEST, confirmations=0),
    ]


def test_coin_selection_deterministic_fee_change_dust():
    sel = select_coins(_utxos(), 60_000, 2)
    assert [u.txid for u in sel.inputs] == ["aa" * 32]
    assert sel.vsize == 10 + 68 + 62
    assert sel.fee_sat == sel.vsize * 2
    assert sel.change_sat == 100_000 - 60_000 - sel.fee_sat
    # unconfirmed excluded; insufficient refused
    with pytest.raises(CoinSelectionError):
        select_coins(_utxos(), 200_000, 2)
    with pytest.raises(CoinSelectionError):
        select_coins(_utxos(), 100, 2)  # dust amount
    with pytest.raises(CoinSelectionError):
        select_coins(_utxos() + _utxos()[:1], 60_000, 2)  # duplicate


def test_unsigned_tx_roundtrip_and_intent_binding():
    sel = select_coins(_utxos(), 60_000, 2)
    # change must be P2WPKH; use DEST as change for the plan
    tx = build_unsigned_tx("bitcoin-testnet", sel, DEST, DEST)
    parsed = parse_unsigned_tx(tx.raw)
    assert parsed["inputs"][0][0] == "aa" * 32
    assert [o[0] for o in parsed["outputs"]] == [60_000, sel.change_sat]
    facts = prepared_facts(tx, source_address=DEST,
                           asset_id="bitcoin-testnet:native")
    intent = {**facts, "fee_max_amount": str(tx.fee_sat),
              "change_address": DEST,
              "change_amount": str(tx.change_sat)}
    verify_intent_binding(tx, intent, source_address=DEST,
                          asset_id="bitcoin-testnet:native")
    for tamper in ({"amount": "60001"}, {"destination_address": CHANGE},
                   {"fee_max_amount": "1"}, {"change_amount": "1"},
                   {"nonce_or_sequence": "00" * 32}):
        with pytest.raises(TxError):
            verify_intent_binding(tx, {**intent, **tamper},
                                  source_address=DEST,
                                  asset_id="bitcoin-testnet:native")
    with pytest.raises(TxError):
        parse_unsigned_tx(tx.raw + b"\x00")


def test_indexer_double_confirmations_reorg_dedup():
    idx = IndexerDouble()
    idx.watch(DEST)
    idx.observe_block(0, [("dd" * 32, [(0, DEST, 50_000)])])
    idx.observe_block(1, [("dd" * 32, [(0, DEST, 50_000)])])  # duplicate
    assert len(idx.outputs) == 1
    assert idx.confirmations(f"{'dd' * 32}:0") == 2
    removed = idx.reorg(0)
    assert removed == []
    removed = idx.reorg(-1)
    assert len(removed) == 1 and idx.outputs == {}


@pytest.mark.django_db
def test_registry_seeded_disabled_and_dispatch_refuses():
    call_command("seed_networks_assets")
    for slug in ("bitcoin", "bitcoin-testnet", "bitcoin-signet",
                 "bitcoin-regtest"):
        network = BlockchainNetwork.objects.get(slug=slug)
        asset = Asset.objects.get(network=network, symbol="BTC")
        assert network.operational_status == "planned"
        assert asset.deposit_enabled is False
        assert asset.withdrawal_enabled is False
        assert dispatch.family_of(network) == "bitcoin"
    assert capability_for("bitcoin").family == "bitcoin"
    mainnet = BlockchainNetwork.objects.get(slug="bitcoin")
    asset = Asset.objects.get(network=mainnet, symbol="BTC")
    with pytest.raises((BitcoinDisabled, ValueError)):
        execute_withdrawal(wallet=None, network=mainnet, asset=asset,
                           to_address=DEST, amount=10_000,
                           idempotency_key="p19-mainnet")
    testnet = BlockchainNetwork.objects.get(slug="bitcoin-testnet")
    tasset = Asset.objects.get(network=testnet, symbol="BTC")
    with pytest.raises(BitcoinDisabled):
        execute_withdrawal(wallet=None, network=testnet, asset=tasset,
                           to_address=DEST, amount=10_000,
                           idempotency_key="p19-testnet")
