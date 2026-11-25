"""Pinned, isolated embedding profiles for shadow evaluation and reversible dense retrieval."""
from dataclasses import dataclass


@dataclass(frozen=True)
class EmbeddingProfile:
    key: str
    model: str
    revision: str
    version: str
    dimensions: int
    backend: str
    max_length: int
    preprocessing: str
    query_prefix: str = ""


PROFILES = {
    "minilm": EmbeddingProfile(
        key="minilm", model="sentence-transformers/all-MiniLM-L6-v2",
        # Existing local cache has no recorded commit; do not invent a pin for the baseline.
        revision="unrecorded-local-baseline", version="1", dimensions=384,
        backend="sentence-transformers", max_length=256,
        preprocessing="strip whitespace; SentenceTransformer default truncation",
    ),
    "bge_m3": EmbeddingProfile(
        key="bge_m3", model="BAAI/bge-m3",
        revision="5617a9f61b028005a4858fdac845db406aefb181", version="1",
        dimensions=1024, backend="sentence-transformers-dense", max_length=8192,
        preprocessing="strip whitespace; dense-only; truncate at 8192 model tokens",
    ),
    "bge_small_en_v1_5": EmbeddingProfile(
        key="bge_small_en_v1_5", model="BAAI/bge-small-en-v1.5",
        revision="5c38ec7c405ec4b44b94cc5a9bb96e735b38267a", version="1",
        dimensions=384, backend="sentence-transformers", max_length=512,
        preprocessing=("strip whitespace; query prefix only='Represent this sentence for searching relevant passages: '; "
                       "documents have no prefix; truncate at 512 model tokens"),
        query_prefix="Represent this sentence for searching relevant passages: ",
    ),
}


def get_profile(key: str) -> EmbeddingProfile:
    try:
        return PROFILES[key]
    except KeyError as exc:
        raise ValueError(f"Unknown dense embedding profile: {key!r}") from exc
