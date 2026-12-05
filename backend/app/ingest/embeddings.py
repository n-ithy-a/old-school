"""Local text embeddings. FastEmbed is optional; install requirements-embeddings.txt to enable it."""
import hashlib
from math import sqrt
from typing import Protocol

from app.db.evidence import EMBEDDING_DIMENSIONS

DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class FastEmbedder:
    """Loads the ONNX model on first use, so constructing it never downloads weights."""

    def __init__(self, model_name: str = DEFAULT_MODEL, batch_size: int = 64) -> None:
        self.model_name = model_name
        self.batch_size = batch_size
        self._model = None

    def _load(self):
        if self._model is None:
            try:
                from fastembed import TextEmbedding
            except ImportError as error:
                raise RuntimeError(
                    "FastEmbed is not installed. Run pip install -r requirements-embeddings.txt "
                    "or import with --no-embeddings."
                ) from error
            self._model = TextEmbedding(model_name=self.model_name)
        return self._model

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = [[float(value) for value in vector]
                   for vector in self._load().embed(texts, batch_size=self.batch_size)]
        if any(len(vector) != EMBEDDING_DIMENSIONS for vector in vectors):
            raise RuntimeError(f"{self.model_name} does not produce {EMBEDDING_DIMENSIONS} dimensions")
        return vectors


class FakeEmbedder:
    """Deterministic bag-of-words hashing embedder for tests. Shared words give positive cosine similarity."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        from app.retrieval.hybrid import words

        self.calls.append(list(texts))
        vectors = []
        for text in texts:
            vector = [0.0] * EMBEDDING_DIMENSIONS
            for word in words(text):
                vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % EMBEDDING_DIMENSIONS] += 1.0
            norm = sqrt(sum(value * value for value in vector)) or 1.0
            vectors.append([value / norm for value in vector])
        return vectors
