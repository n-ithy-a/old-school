from collections.abc import Sequence
from typing import Protocol


class Embedder(Protocol):
    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class FastEmbedder:
    def __init__(self) -> None:
        self.model = None

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self.model is None:
            from fastembed import TextEmbedding

            self.model = TextEmbedding("BAAI/bge-small-en-v1.5")
        return [vector.tolist() for vector in self.model.embed(texts)]
