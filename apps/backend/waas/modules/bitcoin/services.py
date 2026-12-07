"""Bitcoin withdrawal planning/dispatch (Phase 19, disabled).

Planning (coin selection + unsigned tx + intent facts) works on
synthetic/testnet data. Execution refuses unless the network is
a test network AND the asset is explicitly withdrawal-enabled
AND active — seeded state satisfies none of these, and mainnet
is refused unconditionally in this phase (no mainnet approval).
Signing, when eventually enabled, goes through the existing
authorized MPC signer interface; there is no local signer.
"""
from __future__ import annotations

from django.db import transaction

from .addresses import BITCOIN_NETWORK_SLUGS, parse_address
from .models import BitcoinTransaction, BitcoinUtxo
from .tx import build_unsigned_tx, prepared_facts, verify_intent_binding
from .utxo import Utxo, select_coins


class BitcoinDisabled(RuntimeError):
    pass


def plan_withdrawal(*, wallet, network, asset, to_address, amount_sat,
                    fee_rate_sat_vb, change_address, source_address):
    """Reserve UTXOs and build the unsigned tx. No signing/broadcast."""
    if network.slug not in BITCOIN_NETWORK_SLUGS:
        raise BitcoinDisabled(f"not a bitcoin network: {network.slug}")
    parse_address(to_address, network.slug)
    with transaction.atomic():
        rows = list(
            BitcoinUtxo.objects.select_for_update()
            .filter(wallet=wallet, network=network,
                    status=BitcoinUtxo.Status.AVAILABLE)
            .order_by("id"))
        utxos = [Utxo(r.txid, r.vout, int(r.amount_sat), r.address,
                      r.confirmations) for r in rows]
        selection = select_coins(utxos, amount_sat, fee_rate_sat_vb)
        tx = build_unsigned_tx(network.slug, selection, to_address,
                               change_address)
        chosen = {u.outpoint for u in selection.inputs}
        for row in rows:
            if f"{row.txid}:{row.vout}" in chosen:
                row.status = BitcoinUtxo.Status.RESERVED
                row.save(update_fields=["status", "updated_at"])
    asset_id = f"{network.slug}:native"
    facts = prepared_facts(tx, source_address=source_address,
                           asset_id=asset_id)
    return tx, facts


def execute_withdrawal(*, wallet, network, asset, to_address, amount,
                       idempotency_key, provider=None, signer=None,
                       authorization=None, authorize=None, **_kw):
    """Dispatch entry point: fail closed while disabled."""
    if network.slug == "bitcoin" or not network.is_testnet:
        raise BitcoinDisabled(
            "bitcoin mainnet refused: no mainnet approval (Phase 19)")
    if not asset.withdrawal_enabled or asset.operational_status != "active" \
            or network.operational_status != "active":
        raise BitcoinDisabled(
            "bitcoin withdrawals disabled by default (Phase 19)")
    raise BitcoinDisabled(
        "bitcoin signing/broadcast not enabled: independent review "
        "and funded testnet qualification outstanding")


def confirm_transaction(*, tx, provider=None):
    return tx


__all__ = ["BitcoinDisabled", "BitcoinTransaction", "execute_withdrawal",
           "confirm_transaction", "plan_withdrawal",
           "verify_intent_binding"]
