"""Opt-in smoke tests against the real embedding models (LIVE=1).

- local: needs the pinned multilingual-e5-small weights (scripts/search.sh models);
- openai: needs OPENAI_API_KEY and costs a fraction of a paisa.
"""

import os
from pathlib import Path

import pytest

from orderbol_core.schema import EMBEDDING_DIM
from orderbol_core.search.embedder import E5OnnxEmbedder, OpenAIEmbedder, cosine

LIVE = os.environ.get("LIVE") == "1"
pytestmark = pytest.mark.skipif(not LIVE, reason="set LIVE=1 to call real models")

MODELS = Path(os.environ.get("EMBEDDING_MODEL_DIR") or "data/models")


async def _check(embedder: E5OnnxEmbedder | OpenAIEmbedder) -> None:
    paneer, chicken = await embedder.embed_documents(
        ["Paneer Tikka (पनीर टिक्का): cottage cheese grilled in the tandoor", "Chicken Curry"]
    )
    query = await embedder.embed_query("पनीर वाली डिश")
    assert len(query) == EMBEDDING_DIM
    assert cosine(query, paneer) > cosine(query, chicken)


async def test_local_e5_model() -> None:
    embedder = E5OnnxEmbedder(MODELS)
    if not embedder.available():
        pytest.fail("LIVE=1 but the e5 weights are missing: run scripts/search.sh models")
    await _check(embedder)


async def test_openai_embeddings() -> None:
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        pytest.skip("OPENAI_API_KEY is not set")
    embedder = OpenAIEmbedder(key)
    await _check(embedder)
    assert embedder.tokens_used > 0
