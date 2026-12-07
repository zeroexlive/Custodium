"""Deposit indexing double (Phase 19).

In-memory model of the production indexer contract: watch
addresses, observe blocks, count confirmations, deduplicate,
and roll back on reorg. This is a test double / design
reference — no live node is contacted and no deposit is
credited from it. Production indexing requires Bitcoin Core
(or reviewed equivalent) per ADR 0010.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ObservedOutput:
    txid: str
    vout: int
    address: str
    amount_sat: int
    height: int
    spent: bool = False

    @property
    def outpoint(self) -> str:
        return f"{self.txid}:{self.vout}"


@dataclass
class IndexerDouble:
    watched: set = field(default_factory=set)
    tip_height: int = -1
    outputs: dict = field(default_factory=dict)  # outpoint -> ObservedOutput
    _blocks: dict = field(default_factory=dict)  # height -> [outpoints]

    def watch(self, address: str) -> None:
        self.watched.add(address)

    def observe_block(self, height: int, txs) -> list:
        """txs: iterable of (txid, [(vout, address, amount_sat), ...]).
        Returns newly observed outputs. Duplicates are ignored."""
        if height != self.tip_height + 1:
            raise ValueError("blocks must extend the tip; reorg first")
        new = []
        block_outpoints = []
        for txid, outs in txs:
            for vout, address, amount in outs:
                if address not in self.watched:
                    continue
                outpoint = f"{txid}:{vout}"
                if outpoint in self.outputs:
                    continue  # duplicate event
                observed = ObservedOutput(txid, vout, address, amount, height)
                self.outputs[outpoint] = observed
                block_outpoints.append(outpoint)
                new.append(observed)
        self._blocks[height] = block_outpoints
        self.tip_height = height
        return new

    def reorg(self, to_height: int) -> list:
        """Roll back blocks above to_height; returns removed outputs."""
        removed = []
        while self.tip_height > to_height:
            for outpoint in self._blocks.pop(self.tip_height, []):
                removed.append(self.outputs.pop(outpoint))
            self.tip_height -= 1
        return removed

    def confirmations(self, outpoint: str) -> int:
        observed = self.outputs.get(outpoint)
        if observed is None:
            return 0
        return self.tip_height - observed.height + 1

    def confirmed_outputs(self, min_confirmations: int) -> list:
        return [o for o in self.outputs.values()
                if self.confirmations(o.outpoint) >= min_confirmations]
