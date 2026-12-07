"""UTXO coin selection (Phase 19): deterministic, integer satoshis.

Initial spend path is P2WPKH inputs only (ADR 0010). Fee rate is
integer sat/vB; vsize model is the standard P2WPKH estimate
(68 vB/input, 31 vB/P2WPKH output, 10 vB overhead). Dust
threshold 294 sat for P2WPKH outputs. Change below dust is
folded into the fee and recorded, never created as an output.
"""
from __future__ import annotations

from dataclasses import dataclass

DUST_SAT = 294
INPUT_VBYTES = 68
OUTPUT_VBYTES = 31
OVERHEAD_VBYTES = 10
MAX_MONEY_SAT = 21_000_000 * 100_000_000


class CoinSelectionError(ValueError):
    pass


@dataclass(frozen=True)
class Utxo:
    txid: str
    vout: int
    amount_sat: int
    address: str
    confirmations: int = 0

    @property
    def outpoint(self) -> str:
        return f"{self.txid}:{self.vout}"


@dataclass(frozen=True)
class Selection:
    inputs: tuple[Utxo, ...]
    amount_sat: int
    fee_sat: int
    change_sat: int
    vsize: int
    fee_rate_sat_vb: int


def estimate_vsize(n_inputs: int, n_outputs: int) -> int:
    return OVERHEAD_VBYTES + n_inputs * INPUT_VBYTES + n_outputs * OUTPUT_VBYTES


def select_coins(utxos, amount_sat: int, fee_rate_sat_vb: int,
                 *, min_confirmations: int = 1) -> Selection:
    if not isinstance(amount_sat, int) or isinstance(amount_sat, bool) \
            or amount_sat <= 0 or amount_sat > MAX_MONEY_SAT:
        raise CoinSelectionError("amount must be positive integer satoshis")
    if amount_sat < DUST_SAT:
        raise CoinSelectionError("amount below dust threshold")
    if not isinstance(fee_rate_sat_vb, int) or fee_rate_sat_vb <= 0:
        raise CoinSelectionError("fee rate must be positive integer sat/vB")
    eligible = [u for u in utxos if u.confirmations >= min_confirmations
                and u.amount_sat > 0]
    seen = set()
    for u in eligible:
        if u.outpoint in seen:
            raise CoinSelectionError(f"duplicate outpoint {u.outpoint}")
        seen.add(u.outpoint)
    # Deterministic: largest first, outpoint tie-break.
    eligible.sort(key=lambda u: (-u.amount_sat, u.txid, u.vout))
    chosen: list[Utxo] = []
    total = 0
    for utxo in eligible:
        chosen.append(utxo)
        total += utxo.amount_sat
        vsize_with_change = estimate_vsize(len(chosen), 2)
        fee_with_change = vsize_with_change * fee_rate_sat_vb
        change = total - amount_sat - fee_with_change
        if change >= DUST_SAT:
            return Selection(tuple(chosen), amount_sat, fee_with_change,
                             change, vsize_with_change, fee_rate_sat_vb)
        vsize_no_change = estimate_vsize(len(chosen), 1)
        fee_no_change = vsize_no_change * fee_rate_sat_vb
        if total - amount_sat >= fee_no_change:
            # Remainder (incl. would-be dust change) folds into fee.
            return Selection(tuple(chosen), amount_sat,
                             total - amount_sat, 0, vsize_no_change,
                             fee_rate_sat_vb)
    raise CoinSelectionError("insufficient confirmed UTXO balance")
