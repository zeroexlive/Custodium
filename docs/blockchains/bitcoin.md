# Bitcoin (Phase 19, gated/disabled)

Status: Implemented + Tested locally (synthetic only). Not
Security Reviewed / Production Approved. Production signing OFF.
No mainnet approval; mainnet dispatch refused unconditionally.

- Networks: `bitcoin`, `bitcoin-testnet`, `bitcoin-signet`,
  `bitcoin-regtest` — all planned, BTC deposits/withdrawals
  disabled in seed.
- Address validation: bech32 (BIP-173), bech32m (BIP-350),
  Base58Check; per-network HRP/version enforcement.
- Spend path design: P2WPKH inputs only, deterministic coin
  selection, integer sat/vB, dust 294 sat, RBF signalling,
  unsigned-tx construction with bound-intent verification of
  inputs/outputs/change/fee. Signing via existing MPC authorized
  interface only — not enabled.
- UTXO persistence + reservation; deposit indexer is a labelled
  double (confirmations/dedup/reorg). Live Core regtest/testnet
  evidence: **not run** (no node/funded wallets provided).
- Unsupported: Taproot/Schnorr signing, CPFP, batch payouts,
  live indexing, mainnet activation. See ADR 0010 and
  `docs/security/phase-19-evidence-matrix.md`.
