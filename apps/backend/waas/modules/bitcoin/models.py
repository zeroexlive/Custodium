"""Persistent UTXO ownership + outbound tx records (Phase 19).

Disabled by default: seeded Bitcoin networks/assets are planned
with deposits/withdrawals off, mainnet dispatch is refused by
the launch gate, and production signing stays off. Amounts are
integer satoshis.
"""
from __future__ import annotations

from django.db import models

from waas.modules.assets.models import Asset
from waas.modules.networks.models import BlockchainNetwork
from waas.modules.wallets.models import Wallet


class BitcoinUtxo(models.Model):
    class Status(models.TextChoices):
        AVAILABLE = "available"
        RESERVED = "reserved"
        SPENT = "spent"
        REORGED = "reorged"

    wallet = models.ForeignKey(
        Wallet, on_delete=models.PROTECT, related_name="bitcoin_utxos")
    network = models.ForeignKey(
        BlockchainNetwork, on_delete=models.PROTECT,
        related_name="bitcoin_utxos")
    txid = models.CharField(max_length=64)
    vout = models.PositiveIntegerField()
    amount_sat = models.BigIntegerField()
    address = models.CharField(max_length=128)
    script_pubkey_hex = models.CharField(max_length=256)
    confirmations = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.AVAILABLE)
    reserved_for = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["network", "txid", "vout"],
                name="uniq_bitcoin_outpoint_per_network"),
            models.CheckConstraint(
                condition=models.Q(amount_sat__gt=0),
                name="bitcoin_utxo_amount_positive"),
        ]


class BitcoinTransaction(models.Model):
    class Status(models.TextChoices):
        CREATED = "created"
        RESERVED = "reserved"
        SIGNED = "signed"
        BROADCAST = "broadcast"
        CONFIRMED = "confirmed"
        FAILED = "failed"
        DROPPED = "dropped"  # broadcast outcome unknown; reservation held

    idempotency_key = models.CharField(max_length=200, unique=True)
    wallet = models.ForeignKey(
        Wallet, on_delete=models.PROTECT,
        related_name="bitcoin_transactions")
    network = models.ForeignKey(
        BlockchainNetwork, on_delete=models.PROTECT,
        related_name="bitcoin_transactions")
    asset = models.ForeignKey(
        Asset, on_delete=models.PROTECT,
        related_name="bitcoin_transactions")
    to_address = models.CharField(max_length=128)
    change_address = models.CharField(max_length=128, blank=True)
    amount_sat = models.BigIntegerField()
    fee_sat = models.BigIntegerField(default=0)
    change_sat = models.BigIntegerField(default=0)
    unsigned_tx_hex = models.TextField(blank=True)
    txid = models.CharField(max_length=64, blank=True, db_index=True)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.CREATED)
    failure_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_sat__gt=0),
                name="bitcoin_tx_amount_positive"),
        ]
