"""Unsigned Bitcoin transaction construction + intent binding.

Serialization of the unsigned (non-witness) transaction only;
signing is the MPC tier's job via the existing authorized signer
interface and is NOT implemented here. The prepared-transfer
facts bind every input outpoint (hash in nonce_or_sequence),
destination, amount, change and fee ceiling so a tampered
intent or substituted output is refused before signing.
"""
from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass

from .addresses import parse_address
from .utxo import Selection

RBF_SEQUENCE = 0xFFFFFFFD
FINAL_SEQUENCE = 0xFFFFFFFF


class TxError(ValueError):
    pass


@dataclass(frozen=True)
class TxOutput:
    address: str
    amount_sat: int
    script_pubkey: bytes
    is_change: bool = False


@dataclass(frozen=True)
class UnsignedTx:
    network: str
    inputs: tuple  # tuple[Utxo, ...]
    outputs: tuple[TxOutput, ...]
    fee_sat: int
    raw: bytes
    txid: str  # txid of the unsigned serialization (pre-signing id)

    @property
    def amount_sat(self) -> int:
        return sum(o.amount_sat for o in self.outputs if not o.is_change)

    @property
    def change_sat(self) -> int:
        return sum(o.amount_sat for o in self.outputs if o.is_change)

    @property
    def inputs_hash(self) -> str:
        joined = ",".join(sorted(u.outpoint for u in self.inputs))
        return hashlib.sha256(joined.encode()).hexdigest()


def _varint(n: int) -> bytes:
    if n < 0xFD:
        return bytes([n])
    if n <= 0xFFFF:
        return b"\xfd" + struct.pack("<H", n)
    if n <= 0xFFFFFFFF:
        return b"\xfe" + struct.pack("<I", n)
    return b"\xff" + struct.pack("<Q", n)


def build_unsigned_tx(network: str, selection: Selection,
                      destination: str, change_address: str,
                      *, rbf: bool = True) -> UnsignedTx:
    dest = parse_address(destination, network)
    outputs = [TxOutput(destination, selection.amount_sat, dest.script_pubkey)]
    if selection.change_sat:
        change = parse_address(change_address, network)
        if change.script_type != "p2wpkh":
            raise TxError("change address must be P2WPKH (ADR 0010)")
        outputs.append(TxOutput(change_address, selection.change_sat,
                                change.script_pubkey, is_change=True))
    total_in = sum(u.amount_sat for u in selection.inputs)
    total_out = sum(o.amount_sat for o in outputs)
    if total_in - total_out != selection.fee_sat or selection.fee_sat < 0:
        raise TxError("input/output/fee accounting mismatch")
    sequence = RBF_SEQUENCE if rbf else FINAL_SEQUENCE
    raw = struct.pack("<i", 2) + _varint(len(selection.inputs))
    for utxo in selection.inputs:
        if len(utxo.txid) != 64:
            raise TxError("input txid must be 64 hex chars")
        try:
            prev = bytes.fromhex(utxo.txid)
        except ValueError as exc:
            raise TxError("input txid not hex") from exc
        raw += prev[::-1] + struct.pack("<I", utxo.vout)
        raw += _varint(0) + struct.pack("<I", sequence)
    raw += _varint(len(outputs))
    for output in outputs:
        raw += struct.pack("<q", output.amount_sat)
        raw += _varint(len(output.script_pubkey)) + output.script_pubkey
    raw += struct.pack("<I", 0)  # locktime
    digest = hashlib.sha256(hashlib.sha256(raw).digest()).digest()
    return UnsignedTx(network, selection.inputs, tuple(outputs),
                      selection.fee_sat, raw, digest[::-1].hex())


def parse_unsigned_tx(raw: bytes) -> dict:
    """Strict structural parse; trailing/truncated bytes refused."""
    pos = 0

    def take(n):
        nonlocal pos
        if pos + n > len(raw):
            raise TxError("truncated transaction")
        chunk = raw[pos:pos + n]
        pos += n
        return chunk

    def varint():
        first = take(1)[0]
        if first < 0xFD:
            return first
        if first == 0xFD:
            return struct.unpack("<H", take(2))[0]
        if first == 0xFE:
            return struct.unpack("<I", take(4))[0]
        return struct.unpack("<Q", take(8))[0]

    version = struct.unpack("<i", take(4))[0]
    if version not in (1, 2):
        raise TxError("unsupported tx version")
    n_inputs = varint()
    if n_inputs == 0 or n_inputs > 10_000:
        raise TxError("input count out of range")
    inputs = []
    for _ in range(n_inputs):
        prev = take(32)[::-1].hex()
        vout = struct.unpack("<I", take(4))[0]
        script_len = varint()
        if script_len:
            raise TxError("unsigned tx must have empty scriptSig")
        sequence = struct.unpack("<I", take(4))[0]
        inputs.append((prev, vout, sequence))
    n_outputs = varint()
    if n_outputs == 0 or n_outputs > 10_000:
        raise TxError("output count out of range")
    outputs = []
    for _ in range(n_outputs):
        amount = struct.unpack("<q", take(8))[0]
        if amount < 0:
            raise TxError("negative output amount")
        script = take(varint())
        outputs.append((amount, script))
    locktime = struct.unpack("<I", take(4))[0]
    if pos != len(raw):
        raise TxError("trailing bytes after transaction")
    return {"version": version, "inputs": inputs,
            "outputs": outputs, "locktime": locktime}


def prepared_facts(tx: UnsignedTx, *, source_address: str,
                   asset_id: str) -> dict:
    """Facts for bound-intent verification (Phase 16 pattern)."""
    dest = next(o for o in tx.outputs if not o.is_change)
    return {
        "network": tx.network,
        "asset_id": asset_id,
        "fee_asset_id": asset_id,
        "source_address": source_address,
        "destination_address": dest.address,
        "amount": str(tx.amount_sat),
        "fee_bound": str(tx.fee_sat),
        "signing_payload_hash": hashlib.sha256(tx.raw).hexdigest(),
        "payload_hash": hashlib.sha256(
            tx.raw + tx.inputs_hash.encode()).hexdigest(),
        "nonce_or_sequence": tx.inputs_hash,
        "change_sat": str(tx.change_sat),
    }


def verify_intent_binding(tx: UnsignedTx, intent: dict, *,
                          source_address: str, asset_id: str) -> None:
    """Refuse any intent that does not match the built tx exactly,
    including change amount/address recorded in the intent."""
    facts = prepared_facts(tx, source_address=source_address,
                           asset_id=asset_id)
    for key in ("network", "asset_id", "fee_asset_id", "source_address",
                "destination_address", "amount", "signing_payload_hash",
                "payload_hash", "nonce_or_sequence"):
        if intent.get(key) != facts[key]:
            raise TxError(f"bound intent {key} does not match built tx")
    try:
        fee_max = int(intent.get("fee_max_amount", ""))
    except (TypeError, ValueError) as exc:
        raise TxError("bound intent fee ceiling not an integer") from exc
    if tx.fee_sat > fee_max:
        raise TxError("tx fee exceeds intent ceiling")
    change_outputs = [o for o in tx.outputs if o.is_change]
    expected_change = intent.get("change_address")
    if change_outputs:
        if expected_change != change_outputs[0].address:
            raise TxError("bound intent change address mismatch")
        if intent.get("change_amount") != str(tx.change_sat):
            raise TxError("bound intent change amount mismatch")
    elif expected_change:
        raise TxError("intent expects change but tx has none")
