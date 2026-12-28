"""Centralized token optimization engine (see pipeline.py). Public entry points:

    token_optimizer.optimize(ContextInput, build, render_evidence, candidates) -> OptimizedContext
    analytics.set_conversation(chat_id)   (api/messages.py, before generation)
"""

from backend.app.services.token_optimizer.pipeline import ContextInput, OptimizedContext, token_optimizer

__all__ = ["ContextInput", "OptimizedContext", "token_optimizer"]
