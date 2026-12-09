"""Text embedders for menu search, behind one small interface.

- ``E5OnnxEmbedder``: ``intfloat/multilingual-e5-small`` run locally with ONNX
  Runtime, from weights fetched once at a pinned revision (``download_e5``).
  Inference runs in a worker thread so it never blocks the event loop.
- ``OpenAIEmbedder``: ``text-embedding-3-small`` over HTTPS, asked for
  ``EMBEDDING_DIM`` dimensions so both models fit the same pgvector column.
- ``HashEmbedder``: deterministic fake for tests (no model, no network).

All return L2-normalised vectors, so cosine distance in pgvector (``<=>``) ranks
them. ``model_id`` names model and revision; an embedding made by another model
id is never compared with a query (store.search checks it).
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import httpx2
import numpy as np
import numpy.typing as npt

from orderbol_core.schema import EMBEDDING_DIM

if TYPE_CHECKING:
    from onnxruntime import InferenceSession
    from tokenizers import Tokenizer

Vector = list[float]


class EmbedderError(RuntimeError):
    """The embedder cannot produce vectors (missing weights, API failure)."""


class Embedder(Protocol):
    model_id: str
    dim: int

    async def embed_documents(self, texts: Sequence[str]) -> list[Vector]: ...

    async def embed_query(self, text: str) -> Vector: ...


def _normalise(matrix: npt.NDArray[np.float32]) -> list[Vector]:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return [[float(x) for x in row] for row in matrix / norms]


# ---------- local: multilingual-e5-small (ONNX) ----------

E5_REPO = "intfloat/multilingual-e5-small"
E5_REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
E5_FILES = ("onnx/model.onnx", "onnx/tokenizer.json")
E5_MAX_TOKENS = 512


def e5_dir(models_root: Path) -> Path:
    return models_root / E5_REPO.replace("/", "--") / E5_REVISION


def e5_is_downloaded(models_root: Path) -> bool:
    return all((e5_dir(models_root) / f).is_file() for f in E5_FILES)


def download_e5(models_root: Path) -> Path:
    """Fetch the pinned revision's ONNX weights and tokenizer (~490 MB)."""
    from huggingface_hub import snapshot_download

    target = e5_dir(models_root)
    target.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        E5_REPO, revision=E5_REVISION, local_dir=str(target), allow_patterns=list(E5_FILES)
    )
    if not e5_is_downloaded(models_root):
        raise EmbedderError(f"download of {E5_REPO}@{E5_REVISION} is incomplete")
    return target


class E5OnnxEmbedder:
    """Mean-pooled, normalised e5 embeddings; "query: " / "passage: " prefixes
    as the model card requires."""

    dim = EMBEDDING_DIM

    def __init__(self, models_root: Path, *, threads: int = 2) -> None:
        self.model_id = f"{E5_REPO}@{E5_REVISION[:12]}"
        self._dir = e5_dir(models_root)
        self._threads = threads
        self._lock = threading.Lock()
        self._session: InferenceSession | None = None
        self._tokenizer: Tokenizer | None = None
        self._inputs: tuple[str, ...] = ()

    def available(self) -> bool:
        return all((self._dir / f).is_file() for f in E5_FILES)

    def _load(self) -> tuple[InferenceSession, Tokenizer]:
        with self._lock:
            if self._session is None or self._tokenizer is None:
                if not self.available():
                    raise EmbedderError(
                        f"{E5_REPO}@{E5_REVISION[:8]} is not downloaded (scripts/search.sh models)"
                    )
                import onnxruntime as ort
                from tokenizers import Tokenizer

                options = ort.SessionOptions()
                options.intra_op_num_threads = self._threads
                options.inter_op_num_threads = 1
                session = ort.InferenceSession(
                    str(self._dir / "onnx/model.onnx"),
                    sess_options=options,
                    providers=["CPUExecutionProvider"],
                )
                tokenizer = Tokenizer.from_file(str(self._dir / "onnx/tokenizer.json"))
                pad_id = tokenizer.token_to_id("<pad>")
                if pad_id is None:
                    raise EmbedderError("tokenizer has no <pad> token")
                tokenizer.enable_padding(pad_id=pad_id, pad_token="<pad>")  # noqa: S106
                tokenizer.enable_truncation(max_length=E5_MAX_TOKENS)
                self._inputs = tuple(i.name for i in session.get_inputs())
                self._session, self._tokenizer = session, tokenizer
            return self._session, self._tokenizer

    def _encode(self, texts: Sequence[str]) -> list[Vector]:
        session, tokenizer = self._load()
        encodings = tokenizer.encode_batch(list(texts))
        ids = np.array([e.ids for e in encodings], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encodings], dtype=np.int64)
        feeds: dict[str, Any] = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._inputs:
            feeds["token_type_ids"] = np.zeros_like(ids)
        hidden = session.run(None, {k: v for k, v in feeds.items() if k in self._inputs})[0]
        weights = mask[..., None].astype(np.float32)
        pooled = (hidden * weights).sum(axis=1) / np.clip(weights.sum(axis=1), 1e-9, None)
        return _normalise(pooled.astype(np.float32))

    async def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        if not texts:
            return []
        return await asyncio.to_thread(self._encode, [f"passage: {t}" for t in texts])

    async def embed_query(self, text: str) -> Vector:
        return (await asyncio.to_thread(self._encode, [f"query: {text}"]))[0]


# ---------- OpenAI: text-embedding-3-small ----------

OPENAI_EMBEDDINGS_URL = "https://api.openai.com/v1/embeddings"
OPENAI_MODEL = "text-embedding-3-small"
OPENAI_TIMEOUT_S = 20.0
OPENAI_MAX_BATCH = 2048  # API limit on inputs per request


class OpenAIEmbedder:
    dim = EMBEDDING_DIM

    def __init__(self, api_key: str, *, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        if not api_key:
            raise EmbedderError("OPENAI_API_KEY is not set")
        self.model_id = f"openai/{OPENAI_MODEL}@{EMBEDDING_DIM}"
        self._key = api_key
        self._transport = transport
        self.tokens_used = 0

    async def _embed(self, texts: Sequence[str]) -> list[Vector]:
        out: list[Vector] = []
        async with httpx2.AsyncClient(
            timeout=OPENAI_TIMEOUT_S,
            transport=self._transport,
            headers={"Authorization": f"Bearer {self._key}"},
        ) as client:
            for start in range(0, len(texts), OPENAI_MAX_BATCH):
                batch = list(texts[start : start + OPENAI_MAX_BATCH])
                try:
                    response = await client.post(
                        OPENAI_EMBEDDINGS_URL,
                        json={
                            "model": OPENAI_MODEL,
                            "input": batch,
                            "dimensions": EMBEDDING_DIM,
                            "encoding_format": "float",
                        },
                    )
                except httpx2.HTTPError as exc:
                    raise EmbedderError(f"OpenAI embeddings: {type(exc).__name__}") from exc
                if response.status_code != 200:
                    raise EmbedderError(f"OpenAI embeddings HTTP {response.status_code}")
                body = response.json()
                rows = sorted(body["data"], key=lambda d: d["index"])
                if len(rows) != len(batch):
                    raise EmbedderError("OpenAI returned a different number of embeddings")
                self.tokens_used += int(body.get("usage", {}).get("total_tokens", 0))
                matrix = np.array([r["embedding"] for r in rows], dtype=np.float32)
                if matrix.shape[1] != EMBEDDING_DIM:
                    raise EmbedderError(f"expected {EMBEDDING_DIM} dimensions")
                out.extend(_normalise(matrix))
        return out

    async def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        return await self._embed(texts) if texts else []

    async def embed_query(self, text: str) -> Vector:
        return (await self._embed([text]))[0]


# ---------- fake ----------


class HashEmbedder:
    """Deterministic vectors from word hashes: similar words, similar vectors.

    Good enough to exercise the vector path in tests; never used for real
    rankings. ``calls`` counts embedded texts so tests can check refreshes.
    """

    dim = EMBEDDING_DIM

    def __init__(self, model_id: str = "fake/hash@1") -> None:
        self.model_id = model_id
        self.calls = 0

    def _vector(self, text: str) -> Vector:
        v = np.zeros(EMBEDDING_DIM, dtype=np.float32)
        for word in text.lower().split():
            digest = hashlib.sha256(word.encode()).digest()
            for i in range(0, 8, 2):
                v[int.from_bytes(digest[i : i + 2], "big") % EMBEDDING_DIM] += 1.0
        if not v.any():
            v[0] = 1.0
        return _normalise(v[None, :])[0]

    async def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        self.calls += len(texts)
        return [self._vector(t) for t in texts]

    async def embed_query(self, text: str) -> Vector:
        return self._vector(text)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0
