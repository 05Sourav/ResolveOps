import hashlib
import math
import re
from typing import Protocol

from app.config import Settings, get_settings

_TOKEN_RE = re.compile(r"[a-z0-9]+")
MOCK_EMBEDDING_MODEL = "mock-hash-1536"


def format_document_input(title: str, text: str) -> str:
    """Format a policy chunk using Gemini Embedding 2's document task prefix."""
    return f"title: {title} | text: {text}"


def format_query_input(query: str) -> str:
    """Format a search query using Gemini Embedding 2's retrieval task prefix."""
    return f"task: search result | query: {query}"


class EmbeddingProvider(Protocol):
    """Swappable interface for generating one embedding per chunk or query."""

    model_name: str
    dimensions: int

    def embed_document(self, title: str, text: str) -> list[float]: ...

    def embed_query(self, query: str) -> list[float]: ...


class MockEmbeddingProvider:
    """Deterministic local embedding provider for tests/CI (zero API spend).

    Uses a distinct model_name so mock vectors are never mixed with real vectors.
    """

    def __init__(self, dimensions: int = 1536) -> None:
        self.model_name = MOCK_EMBEDDING_MODEL
        self.dimensions = dimensions

    def _embed_text(self, text: str) -> list[float]:
        vec = [0.0] * self.dimensions
        tokens = _TOKEN_RE.findall(text.lower())
        if not tokens:
            return vec

        for token in tokens:
            # Stable signed feature hashing so similar words share dimensions.
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign

        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec

    def embed_document(self, title: str, text: str) -> list[float]:
        return self._embed_text(format_document_input(title, text))

    def embed_query(self, query: str) -> list[float]:
        return self._embed_text(format_query_input(query))


class GeminiEmbeddingProvider:
    """Google Gemini Embedding 2 provider using task prefixes (no legacy task_type)."""

    def __init__(
        self,
        *,
        api_key: str,
        model_name: str = "gemini-embedding-2",
        dimensions: int = 1536,
    ) -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required when EMBEDDING_PROVIDER=gemini.")
        from google import genai
        from google.genai import types

        self._client = genai.Client(api_key=api_key)
        self._types = types
        self.model_name = model_name
        self.dimensions = dimensions

    def _embed_single(self, formatted_text: str) -> list[float]:
        response = self._client.models.embed_content(
            model=self.model_name,
            contents=formatted_text,
            config=self._types.EmbedContentConfig(output_dimensionality=self.dimensions),
        )
        if not response.embeddings:
            raise RuntimeError(f"Empty embedding response from model {self.model_name!r}.")
        values = list(response.embeddings[0].values)
        if len(values) != self.dimensions:
            raise RuntimeError(
                f"Expected {self.dimensions} embedding dims, got {len(values)} "
                f"from {self.model_name!r}."
            )
        return values

    def embed_document(self, title: str, text: str) -> list[float]:
        return self._embed_single(format_document_input(title, text))

    def embed_query(self, query: str) -> list[float]:
        return self._embed_single(format_query_input(query))


def get_embedding_provider(settings: Settings | None = None) -> EmbeddingProvider:
    """Return the configured embedding provider."""
    cfg = settings or get_settings()
    if cfg.embedding_provider == "mock":
        return MockEmbeddingProvider(dimensions=cfg.embedding_dimensions)
    if cfg.embedding_provider == "gemini":
        return GeminiEmbeddingProvider(
            api_key=cfg.gemini_api_key or "",
            model_name=cfg.gemini_embedding_model,
            dimensions=cfg.embedding_dimensions,
        )
    raise ValueError(f"Unsupported embedding provider: {cfg.embedding_provider!r}")
