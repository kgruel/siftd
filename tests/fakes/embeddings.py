"""A deterministic local backend; no model loads or network calls."""

from dataclasses import dataclass


@dataclass
class FakeBackend:
    name: str = "fake"
    model: str = "fake-model"
    dimension: int = 3

    def embed_documents(self, texts):
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text):
        return [1.0 / self.dimension] * self.dimension
