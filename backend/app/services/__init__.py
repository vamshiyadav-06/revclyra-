"""Service package with lazy singleton exports.

Importing one service must not eagerly initialize the full RAG stack or load MiniLM anchor
embeddings. Attribute names formerly exported as singletons remain available on demand.
"""
from importlib import import_module


_EXPORTS = {
    "sap_classifier": ("sap_classifier", "sap_classifier"),
    "embedding_service": ("embedding_service", "embedding_service"),
    "document_service": ("document_service", "document_service"),
    "retrieval_service": ("retrieval_service", "retrieval_service"),
    "reranking_service": ("reranking_service", "reranking_service"),
    "grounding_service": ("grounding_service", "grounding_service"),
    "web_search_service": ("web_search_service", "web_search_service"),
    "llm_service": ("llm_service", "llm_service"),
    "rag_service": ("rag_service", "rag_service"),
}
__all__ = list(_EXPORTS)


def __getattr__(name):
    try:
        module_name, attribute_name = _EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc
    value = getattr(import_module(f"{__name__}.{module_name}"), attribute_name)
    globals()[name] = value
    return value
