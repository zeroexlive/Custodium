"""Bitcoin address validation (Phase 19).

Encoding/validation only, implemented from BIP-173 (bech32),
BIP-350 (bech32m) and Base58Check specifications and verified
against their published test vectors in the Phase 19 tests.
No signing cryptography lives here. Initial spendable script
type is P2WPKH only (ADR 0010); other standard types validate
as destinations but are not custody spend paths yet.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

NETWORKS = {
    # slug: (bech32 hrp, p2pkh version, p2sh version, is_mainnet)
    "bitcoin": ("bc", 0x00, 0x05, True),
    "bitcoin-testnet": ("tb", 0x6F, 0xC4, False),
    "bitcoin-signet": ("tb", 0x6F, 0xC4, False),
    "bitcoin-regtest": ("bcrt", 0x6F, 0xC4, False),
}
BITCOIN_NETWORK_SLUGS = frozenset(NETWORKS)

_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_BECH32_CONST = 1
_BECH32M_CONST = 0x2BC830A3
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


class AddressError(ValueError):
    pass


@dataclass(frozen=True)
class ParsedAddress:
    network: str
    script_type: str  # p2pkh | p2sh | p2wpkh | p2wsh | p2tr
    script_pubkey: bytes
    program: bytes  # hash160 or witness program


def _polymod(values):
    chk = 1
    gen = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    for v in values:
        b = chk >> 25
        chk = ((chk & 0x1FFFFFF) << 5) ^ v
        for i in range(5):
            if (b >> i) & 1:
                chk ^= gen[i]
    return chk


def _hrp_expand(hrp):
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def bech32_decode(address: str):
    """Return (hrp, data_without_checksum, encoding_const)."""
    if len(address) < 8 or len(address) > 90:
        raise AddressError("bech32 length out of range")
    if address.lower() != address and address.upper() != address:
        raise AddressError("bech32 mixed case")
    addr = address.lower()
    pos = addr.rfind("1")
    if pos < 1 or pos + 7 > len(addr):
        raise AddressError("bech32 separator position")
    hrp = addr[:pos]
    if any(ord(c) < 33 or ord(c) > 126 for c in hrp):
        raise AddressError("bech32 hrp characters")
    try:
        data = [_CHARSET.index(c) for c in addr[pos + 1:]]
    except ValueError as exc:
        raise AddressError("bech32 data characters") from exc
    const = _polymod(_hrp_expand(hrp) + data)
    if const not in (_BECH32_CONST, _BECH32M_CONST):
        raise AddressError("bech32 checksum mismatch")
    return hrp, data[:-6], const


def _convertbits(data, frombits, tobits, pad=True):
    acc = bits = 0
    ret, maxv = [], (1 << tobits) - 1
    for value in data:
        if value < 0 or value >> frombits:
            return None
        acc = (acc << frombits) | value
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if pad:
        if bits:
            ret.append((acc << (tobits - bits)) & maxv)
    elif bits >= frombits or ((acc << (tobits - bits)) & maxv):
        return None
    return ret


def _b58check_decode(address: str) -> bytes:
    num = 0
    for ch in address:
        idx = _B58.find(ch)
        if idx < 0:
            raise AddressError("base58 character")
        num = num * 58 + idx
    leading = len(address) - len(address.lstrip("1"))
    body = num.to_bytes((num.bit_length() + 7) // 8, "big") if num else b""
    raw = b"\x00" * leading + body
    if len(raw) != 25:
        raise AddressError("base58check length")
    payload, checksum = raw[:-4], raw[-4:]
    digest = hashlib.sha256(hashlib.sha256(payload).digest()).digest()
    if digest[:4] != checksum:
        raise AddressError("base58check checksum mismatch")
    return payload


def parse_address(address: str, network: str) -> ParsedAddress:
    """Validate `address` for exactly `network`; mismatch refused."""
    if network not in NETWORKS:
        raise AddressError(f"unknown bitcoin network {network}")
    if not isinstance(address, str) or not address.strip():
        raise AddressError("empty address")
    address = address.strip()
    hrp_expected, p2pkh_ver, p2sh_ver, _ = NETWORKS[network]
    lowered = address.lower()
    if lowered.startswith(hrp_expected + "1") or "1" in address and lowered.split("1")[0] in (
        "bc", "tb", "bcrt",
    ):
        hrp, data, const = bech32_decode(address)
        if hrp != hrp_expected:
            raise AddressError(
                f"address hrp {hrp} does not match network {network}")
        if not data:
            raise AddressError("empty witness data")
        version = data[0]
        program_list = _convertbits(data[1:], 5, 8, pad=False)
        if program_list is None:
            raise AddressError("witness program padding")
        program = bytes(program_list)
        if version == 0:
            if const != _BECH32_CONST:
                raise AddressError("witness v0 must use bech32")
            if len(program) == 20:
                script_type = "p2wpkh"
            elif len(program) == 32:
                script_type = "p2wsh"
            else:
                raise AddressError("witness v0 program length")
        elif version == 1:
            if const != _BECH32M_CONST:
                raise AddressError("witness v1 must use bech32m")
            if len(program) != 32:
                raise AddressError("witness v1 program length")
            script_type = "p2tr"
        else:
            raise AddressError(f"unsupported witness version {version}")
        script = bytes([0x00 if version == 0 else 0x50 + version, len(program)]) + program
        return ParsedAddress(network, script_type, script, program)
    payload = _b58check_decode(address)
    version, program = payload[0], payload[1:]
    if len(program) != 20:
        raise AddressError("base58check program length")
    if version == p2pkh_ver:
        script = b"\x76\xa9\x14" + program + b"\x88\xac"
        return ParsedAddress(network, "p2pkh", script, program)
    if version == p2sh_ver:
        script = b"\xa9\x14" + program + b"\x87"
        return ParsedAddress(network, "p2sh", script, program)
    raise AddressError(
        f"address version {version:#04x} does not match network {network}")


def validate_address(address: str, network: str) -> ParsedAddress:
    return parse_address(address, network)
