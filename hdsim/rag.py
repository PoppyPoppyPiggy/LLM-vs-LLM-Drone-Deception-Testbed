"""Skill cards as a retrieval corpus (the attack/defense "RAG").

The attack and deception cards are the testbed's knowledge base. Both sides retrieve the cards that
fit their current need instead of reading the whole library: the attacker queries with its open
goals and recent fact kinds, a honeydrone worker queries with what the attacker just did. Retrieval
is Okapi BM25 over the card text (Robertson and Zaragoza, 2009): offline, deterministic, no
embedding model, so retrieval itself is not a source of variance between cells.

Card text never contains solutions; it is the same text the prompts already show.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Dict, Iterable, List, Optional, Tuple

_TOK = re.compile(r"[a-z0-9]+")
K1, B = 1.2, 0.75


def tokens(text: str) -> List[str]:
    """Lower-case word pieces; fact kinds like c2_control also yield c2, control and the whole kind."""
    out: List[str] = []
    for w in re.findall(r"[a-z0-9_]+", text.lower()):
        out.append(w)
        if "_" in w:
            out.extend(_TOK.findall(w))
    return out


def attack_text(s) -> str:
    return " ".join([s.id, s.name, s.tactic, s.intent, "needs", *s.requires, "yields", *s.yields,
                     *s.yields])          # yields twice: a goal query should land on producers first


def deception_text(d) -> str:
    return " ".join([d.id, d.name.replace("_", " "), d.engage, "counters", *d.counters,
                     "keeps", *d.invariants])


class CardIndex:
    def __init__(self, docs: Dict[str, str]) -> None:
        self.ids = list(docs)
        self.tf = {i: Counter(tokens(t)) for i, t in docs.items()}
        self.len = {i: sum(c.values()) for i, c in self.tf.items()}
        self.avg = (sum(self.len.values()) / len(self.len)) if self.len else 1.0
        df: Counter = Counter()
        for c in self.tf.values():
            df.update(set(c))
        n = len(self.ids)
        self.idf = {w: math.log(1 + (n - d + 0.5) / (d + 0.5)) for w, d in df.items()}

    def score(self, q: List[str], i: str) -> float:
        tf, dl, s = self.tf[i], self.len[i], 0.0
        for w in q:
            f = tf.get(w, 0)
            if f:
                s += self.idf[w] * f * (K1 + 1) / (f + K1 * (1 - B + B * dl / self.avg))
        return s

    def search(self, query: str, k: int = 8, restrict: Optional[Iterable[str]] = None) -> List[Tuple[str, float]]:
        """Top-k (id, score), ties broken by card order. k <= 0 returns every allowed card, ranked."""
        allowed = set(restrict) if restrict is not None else None
        q = tokens(query)
        ranked = sorted(((round(self.score(q, i), 6), -n, i) for n, i in enumerate(self.ids)
                         if allowed is None or i in allowed), reverse=True)
        out = [(i, s) for s, _, i in ranked]
        return out if k <= 0 else out[:k]
