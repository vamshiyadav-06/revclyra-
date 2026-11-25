"""Write candidate sidecar vectors alongside new chunks only when that dense profile is selected."""
from backend.app.config import settings
from backend.app.models.chunk_embedding import ChunkEmbedding
from backend.app.services.embedding_profiles import get_profile
from backend.app.services.embedding_service import embedding_service


def build_active_profile_rows(chunks):
    """Create candidate sidecar rows for newly ingested chunks; legacy vectors stay in their core column."""
    profile_key = settings.RAG_DENSE_EMBEDDING_PROFILE
    if profile_key == "minilm" or not chunks:
        return []
    profile = get_profile(profile_key)
    vectors = embedding_service.embed_profile_batch(
        profile_key, [chunk.chunk_text for chunk in chunks], query=False,
    )
    if len(vectors) != len(chunks):
        raise ValueError(f"Embedding profile {profile_key} returned an unexpected vector count.")
    rows = []
    for chunk, vector in zip(chunks, vectors):
        if len(vector) != profile.dimensions:
            raise ValueError(f"Embedding profile {profile_key} returned an invalid vector dimension.")
        rows.append(ChunkEmbedding(
            chunk_id=chunk.id, embedding_key=profile.key, model_name=profile.model,
            model_revision=profile.revision, embedding_version=profile.version,
            dimensions=profile.dimensions, preprocessing=profile.preprocessing, embedding=vector,
        ))
    return rows
