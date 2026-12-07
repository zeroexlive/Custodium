# ADR 0010 — Bitcoin/UTXO bounded context (Phase 19)

Status: Accepted for gated implementation (owner approved starting
the Phase 19 workstream 2026-12-06; **no mainnet approval**).
Production signing remains OFF.

## Decisions

- Bitcoin is a dedicated UTXO bounded context
  (`waas/modules/bitcoin`), not an EVM-style balance adapter.
- Networks registered disabled/planned: `bitcoin`,
  `bitcoin-testnet`, `bitcoin-signet`, `bitcoin-regtest`. Seeded
  BTC assets have deposits/withdrawals disabled. Mainnet dispatch
  is refused unconditionally in this phase; testnet execution
  additionally requires explicit asset enablement (absent) and
  still refuses signing/broadcast until independent review and
  funded testnet qualification close the release gates.
- Initial spendable script type: **P2WPKH only** (minimal reviewed
  surface). P2PKH/P2SH/P2WSH/P2TR addresses validate as
  destinations (BIP-173/BIP-350/Base58Check vectors); Taproot/
  Schnorr signing, HD derivation from MPC primitives, CPFP and
  batch payouts are explicitly unsupported until demonstrated
  compatibility + independent review.
- Custody signing, when enabled, uses the existing threshold
  ECDSA MPC tier through the authorized signer interface with
  Phase 14/16 bound intents binding all inputs (outpoint hash),
  outputs, change address/amount and fee ceiling. No local or
  single-key signer; Django never holds key material. Unsigned
  transaction construction is deterministic serialization only.
- UTXOs persist as outpoints with immutable wallet ownership,
  integer satoshis, confirmation count and
  available/reserved/spent/reorged status; reservation under row
  locks prevents concurrent double-spend of an outpoint.
- Coin selection is deterministic (largest-first, outpoint
  tie-break), confirmed-only by default, integer sat/vB fee rate,
  P2WPKH vsize model, 294-sat dust; sub-dust change folds to fee.
- RBF signalling (sequence 0xfffffffd) is the default policy;
  replacement transactions require a fresh bound intent. CPFP is
  not supported.
- Deposit indexing production design requires Bitcoin Core
  (regtest/testnet/signet) or a reviewed equivalent; the in-repo
  indexer is a labelled double modelling confirmations, dedup
  and reorg rollback. No live indexing is claimed.
- Release gates: `bitcoin` added to
  `governance/release-gates.json`; all gates BLOCKED (zero
  evidence). Phase 20 AML/KYT remains approval-gated; manual
  blacklist remains the baseline.

## Threat model (summary)

- Compromised app server substituting outputs/change/inputs →
  bound-intent verification against the built tx, signer-side
  approval quorum (Phase 14); tamper tests refuse pre-sign.
- Double-spend via concurrent selection → reserved status under
  `select_for_update`, unique outpoint constraint.
- Fee manipulation / dust / change theft → integer fee ceiling in
  intent, change address+amount bound, dust policy.
- Address/network confusion → HRP/version checked per network;
  mismatch refused. Arbitrary user PSBT/raw tx never accepted.
- Reorg deposit credit → confirmation threshold + reorg rollback
  state; no credit from the double.
- Mainnet activation by configuration drift → seeded disabled,
  launch gate + unconditional mainnet refusal in dispatch.
