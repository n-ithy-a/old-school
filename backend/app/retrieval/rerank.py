"""Local cross-encoder used to rerank the shortlist of past problems."""
from collections.abc import Sequence
from math import isfinite, tanh
from threading import Lock
from typing import Protocol


class Reranker(Protocol):
    def score(self, query: str, candidates: Sequence[str]) -> list[float]: ...


class FastReranker:
    def __init__(self) -> None:
        self.model = None
        self.lock = Lock()

    def score(self, query: str, candidates: Sequence[str]) -> list[float]:
        if not candidates:
            return []
        with self.lock:
            if self.model is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                self.model = TextCrossEncoder("jinaai/jina-reranker-v1-tiny-en")
            raw = [float(value) for value in self.model.rerank(query, list(candidates))]
        # Rescale the raw scores consistently. The result is a ranking signal, not a probability.
        return [0.5 + 0.5 * tanh(value / 2) if isfinite(value) else 0.0 for value in raw]
