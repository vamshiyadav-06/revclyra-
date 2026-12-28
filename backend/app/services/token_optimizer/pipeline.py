"""The centralized token optimization pipeline. Runs once per answer, BEFORE the provider router: the optimized
prompt is built once and the router sends that same prompt to every provider / key / model it tries (fallback and
retries reuse it; nothing is re-optimized per provider).

    inputs (question, system prompt, evidence, chat history, stored rolling summary, recalled memory)
      -> measure the prompt the application would send today (baseline, estimated)
      -> classify complexity -> allocate budgets (adaptive, context-window aware, output reserved)
      -> history optimizer (latest N, duplicates removed, older turns -> summary lines)
      -> summary optimizer (relevance + decision + recency selection of summary lines, cached)
      -> RAG optimizer (top chunks, relevance threshold, duplicates, aspect coverage, semantic compression, cached)
      -> instruction profile: "compact" (reference mode) = one static system prompt stating every rule once plus a
         small per-request part, instead of instruction blocks that repeat each other; "full" = the original blocks
      -> system prompt optimizer (exact duplicate lines/blank runs only, cached)
      -> rebuild the prompt with the application's own builder -> validate budget -> record analytics
    mode "on": the optimized prompt is sent (unless it is not smaller: then the original, reason "no_gain")
    mode "shadow": everything is measured and recorded, the original is sent
    mode "off": nothing runs

Any error inside the optimizer falls back to the original inputs (reason "optimizer_error"): optimization must
never cost an answer.
"""

import logging
import time
import zlib
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.app.services.token_optimizer import analytics, budget as budgets
from backend.app.services.token_optimizer.cache import optimizer_cache
from backend.app.services.token_optimizer.config import optimizer_config
from backend.app.services.token_optimizer.text_ops import (
    DECISION_WORDS, anchors, compress, dedupe_segments, digest, is_duplicate, relevance, safe_truncate, terms,
    validate_compression,
)
from backend.app.services.token_optimizer.tokenizer import tokenizers

logger = logging.getLogger(__name__)

ALWAYS_KEEP_LAST = 2  # the immediate exchange is never dropped (follow-ups depend on it)
RECALLED_TRUSTED = 2  # the memory search's top results are kept even without a shared word (semantic matches)


@dataclass
class ContextInput:
    path: str  # scholar | sprint | general
    query: str
    system_prompt: str
    evidence: Optional[List[Dict[str, Any]]] = None
    chat_history: Optional[List[Dict[str, Any]]] = None
    summary: Optional[str] = None
    recalled: Optional[List[Dict[str, Any]]] = None
    attachments: Optional[List[Dict[str, Any]]] = None
    answer_plan: Any = None
    # {"full": system prompt, "compact": ...}: the instruction profiles the path offers (absent = full only).
    system_variants: Optional[Dict[str, str]] = None
    instruction_profile: str = "full"  # rendered by the path's builder


@dataclass
class OptimizedContext:
    inputs: ContextInput
    prompt: str
    system_prompt: str
    record: Optional[analytics.OptimizationRecord] = None
    applied: bool = False


@dataclass
class _Work:
    cfg: Dict[str, Any]
    count: Callable[[str], int]
    record: analytics.OptimizationRecord
    stats: Dict[str, Any] = field(default_factory=dict)


def _strip(text: Any) -> str:
    from backend.app.services.evidence_markers import strip_markers
    return strip_markers(str(text or ""))


def _rollout_bucket(user_id: Optional[str]) -> int:
    return zlib.crc32((user_id or "anonymous").encode("utf-8")) % 100


class TokenOptimizer:
    # ------------------------------------------------------------------ entry point

    def optimize(self, inp: ContextInput, build: Callable[[ContextInput], str],
                 render_evidence: Optional[Callable[[List[Dict[str, Any]]], str]] = None,
                 candidates: Optional[List[Tuple[str, str]]] = None) -> OptimizedContext:
        """`build(inputs) -> prompt` is the application's own prompt builder for this path; `render_evidence`
        renders evidence exactly as the prompt does (for counting); `candidates` are the (provider, model) pairs the
        router may use, first = most likely (counting model, context-window cap)."""
        cfg = optimizer_config.current()
        mode = cfg.get("mode", "on")
        if mode == "off":
            analytics.activate(None)
            return OptimizedContext(inp, build(inp), inp.system_prompt)
        started = time.perf_counter()
        scope_user, scope_request = self._scope_ids()
        record = analytics.OptimizationRecord(path=inp.path, user_id=scope_user, request_id=scope_request,
                                              conversation_id=analytics.conversation())
        applied_mode = mode == "on" and _rollout_bucket(scope_user) < int(cfg.get("rollout_percent", 100))
        record.mode = "on" if applied_mode else "shadow"
        candidates = [c for c in (candidates or []) if c and c[0]][:12]
        provider, model = candidates[0] if candidates else (None, None)

        def count(text: str) -> int:
            return tokenizers.count(text, provider, model).tokens

        record.counting_model = f"{provider}:{model}" if provider else None
        record.token_method = tokenizers.count("probe", provider, model).method
        original_prompt = build(inp)
        record.original_tokens = count(inp.system_prompt) + count(original_prompt)
        work = _Work(cfg, count, record)
        work.stats["original_prompt_tokens"] = count(original_prompt)
        try:
            optimized_inp, optimized_system = self._optimize_inputs(inp, work, build, render_evidence, candidates)
            optimized_prompt = build(optimized_inp)
            record.optimized_tokens = count(optimized_system) + count(optimized_prompt)
        except Exception as exc:
            logger.warning("Token optimizer failed (%s); the original context is sent", type(exc).__name__)
            record.reason = "optimizer_error"
            record.optimized_tokens = record.original_tokens
            optimized_inp, optimized_system, optimized_prompt = inp, inp.system_prompt, original_prompt
        send_optimized = applied_mode and record.reason != "optimizer_error" and (
            record.optimized_tokens < record.original_tokens)
        if applied_mode and not send_optimized and not record.reason:
            record.reason = "no_gain"
        record.applied = send_optimized
        if send_optimized:
            final_inp, final_prompt, final_system = optimized_inp, optimized_prompt, optimized_system
        else:
            final_inp, final_prompt, final_system = inp, original_prompt, inp.system_prompt
            if record.mode == "shadow" and not record.reason:
                record.reason = "shadow"
        record.sent_tokens = record.optimized_tokens if send_optimized else record.original_tokens
        record.details["sent_estimates"] = self._estimates(final_system + "\n" + final_prompt, candidates)
        record.details["prefix_repeat"] = self._prefix_repeat(final_system, candidates)
        record.details["cache"] = dict(work.stats.get("cache", {}))
        record.optimizer_ms = (time.perf_counter() - started) * 1000
        record.details["tokenizers"] = tokenizers.status()
        analytics.activate(record)
        analytics.persist(record)
        return OptimizedContext(final_inp, final_prompt, final_system, record, send_optimized)

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _scope_ids() -> Tuple[Optional[str], Optional[str]]:
        try:
            from backend.app.services.llm_resources.manager import _scope
            scope = _scope.get()
            if scope is not None:
                return scope.user_id, scope.request_id
        except Exception:
            pass
        return None, None

    @staticmethod
    def _estimates(text: str, candidates: List[Tuple[str, str]]) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for provider, model in candidates:
            out[f"{provider}:{model}"] = tokenizers.count(text, provider, model).tokens
        return out

    @staticmethod
    def _prefix_repeat(system_prompt: str, candidates: List[Tuple[str, str]]) -> Optional[bool]:
        if not candidates or not system_prompt:
            return None
        provider, model = candidates[0]
        return optimizer_cache.prefix_seen(provider, model, digest(system_prompt))

    def _cache_stat(self, work: _Work, kind: str, hit: bool) -> None:
        stats = work.stats.setdefault("cache", {})
        name = f"{kind}_{'hit' if hit else 'miss'}"
        stats[name] = stats.get(name, 0) + 1

    # ------------------------------------------------------------------ the optimizers

    def _optimize_inputs(self, inp: ContextInput, work: _Work, build, render_evidence, candidates):
        cfg, count, record = work.cfg, work.count, work.record
        query = (inp.query or "").strip()
        history = [
            {**item, "content": _strip(item.get("content"))}
            for item in (inp.chat_history or [])[-20:]
            if item.get("role") in {"user", "assistant"}
        ]
        complexity = budgets.classify(query, inp.answer_plan, len(history))
        record.complexity = complexity
        profile_cfg = cfg["profiles"][complexity]

        # Instruction profile: the compact one when the path offers it (reference mode) and it is configured.
        variants = inp.system_variants or {"full": inp.system_prompt}
        wanted = str(cfg.get("instruction_profile", "compact"))
        profile = wanted if wanted in variants else "full"
        base = replace(inp, instruction_profile=profile, system_prompt=variants.get(profile, inp.system_prompt))

        # Section needs, measured exactly as rendered. RAG need = the passages kept after relevance selection (each
        # at most its complexity's chunk size), so unused room is never lent to padding.
        evidence = list(inp.evidence or [])
        render = render_evidence or (lambda items: "\n\n".join(str(i.get("chunk_text") or "") for i in items))
        max_chunks = max(1, int(profile_cfg.get("rag_chunks", cfg.get("rag_max_chunks", 5))))
        chunk_tokens = max(80, int(profile_cfg.get("rag_chunk_tokens", cfg.get("rag_chunk_tokens", 450))))
        selected, rag_stats = (self._optimize_evidence(evidence, query, 10 ** 9, render, work, max_chunks, chunk_tokens)
                               if evidence else ([], {}))
        rag_need = count(render(selected)) if selected else 0
        history_need = count(self._render_history(history))
        memory_need = count(self._render_recalled(inp.recalled))
        summary_need = count(inp.summary or "")
        question_tokens = count(query)
        empty = dict(evidence=[], chat_history=[], summary=None, recalled=None)
        scaffold = build(replace(base, **empty))
        scaffold_full = build(replace(inp, **empty)) if profile != inp.instruction_profile else scaffold
        # What each section takes in the prompt the application sends today (the builder applies its own caps)
        original_prompt_tokens = work.stats.get("original_prompt_tokens") or count(build(inp))
        sent_original = {
            "rag": max(0, original_prompt_tokens - count(build(replace(inp, evidence=[])))) if evidence else 0,
            "history": max(0, original_prompt_tokens - count(build(replace(inp, chat_history=[])))) if history else 0,
            "memory": max(0, original_prompt_tokens - count(build(replace(inp, recalled=None)))) if inp.recalled else 0,
            "summary": max(0, original_prompt_tokens - count(build(replace(inp, summary=None)))) if inp.summary else 0,
        }
        system_opt = self._optimize_system_prompt(base.system_prompt, work)
        fixed = count(system_opt) + max(0, count(scaffold) - question_tokens)
        fixed_original = count(inp.system_prompt) + max(0, count(scaffold_full) - question_tokens)
        window = budgets.smallest_window(cfg, candidates) if candidates else None
        alloc = budgets.allocate(complexity, cfg, fixed=fixed, question=question_tokens,
                                 needs={"rag": rag_need, "history": history_need, "memory": memory_need,
                                        "summary": summary_need},
                                 window=window)
        record.profile_total = alloc.total
        record.effective_total = alloc.effective_total
        record.mandatory_overflow = alloc.mandatory_overflow
        record.output_reserve = int(cfg.get("output_reserve_tokens", 0))

        kept_history, older_lines, history_stats = self._optimize_history(history, query, alloc.sections["history"], work)
        summary_text, summary_stats = self._optimize_summary(
            inp.summary, older_lines, query, min(alloc.sections["summary"], int(cfg.get("summary_max_tokens", 700))),
            work, kept=kept_history)
        recalled, recalled_stats = self._optimize_recalled(
            inp.recalled, query, alloc.sections.get("memory", 0), work, kept=kept_history, summary=summary_text)
        if not evidence:
            optimized_evidence = []
        elif rag_need <= alloc.sections["rag"]:
            optimized_evidence = selected
        else:
            optimized_evidence, rag_stats = self._optimize_evidence(
                evidence, query, alloc.sections["rag"], render, work, max_chunks, chunk_tokens)

        counts = {
            "rag": count(render(optimized_evidence)) if optimized_evidence else 0,
            "history": count(self._render_history(kept_history)),
            "memory": count(self._render_recalled(recalled)),
            "summary": count(summary_text or ""),
        }
        validation = budgets.validate(alloc, {**counts, "fixed": fixed, "question": question_tokens})
        record.budget_ok = validation["ok"]
        record.details.update({
            "allocation": alloc.as_dict(),
            "validation": validation,
            "instruction_profile": profile,
            "sections": {
                "system": {"original": count(inp.system_prompt), "optimized": count(system_opt)},
                "question": {"original": question_tokens, "optimized": question_tokens},
                "fixed_instructions": {"original": fixed_original, "optimized": fixed},
                "rag": {"original": sent_original["rag"], "available": rag_need, "optimized": counts["rag"],
                        "allocated": alloc.sections["rag"]},
                "history": {"original": sent_original["history"], "available": history_need,
                            "optimized": counts["history"], "allocated": alloc.sections["history"]},
                "memory": {"original": sent_original["memory"], "available": memory_need,
                           "optimized": counts["memory"], "allocated": alloc.sections.get("memory", 0)},
                "summary": {"original": sent_original["summary"], "available": summary_need,
                            "optimized": counts["summary"], "allocated": alloc.sections["summary"]},
            },
            "history": {**history_stats, **recalled_stats},
            "summary": summary_stats,
            "rag": {**rag_stats, "max_chunks": max_chunks, "chunk_tokens": chunk_tokens},
            "output_cap": int(profile_cfg.get("output", 0)) or None,
            "window": window,
        })
        optimized = replace(base, evidence=optimized_evidence if inp.evidence is not None else None,
                            chat_history=kept_history if inp.chat_history is not None else None,
                            summary=summary_text, recalled=recalled)
        return optimized, system_opt

    # ---- system prompt

    def _optimize_system_prompt(self, system_prompt: str, work: _Work) -> str:
        """Removes exact duplicate lines and runs of blank lines only; every distinct instruction stays, in order."""
        if not system_prompt:
            return system_prompt
        key = digest(system_prompt)
        cached = optimizer_cache.get("system", key)
        self._cache_stat(work, "system", cached is not None)
        if cached is not None:
            return cached
        seen = set()
        out: List[str] = []
        blank = False
        for line in system_prompt.split("\n"):
            normalized = " ".join(line.split()).lower()
            if not normalized:
                if not blank and out:
                    out.append("")
                blank = True
                continue
            blank = False
            if len(normalized) > 20 and normalized in seen:  # short lines (headers, bullets) may legitimately repeat
                continue
            seen.add(normalized)
            out.append(line.rstrip())
        result = "\n".join(out).strip("\n")
        # Validation: every distinct non-empty line of the original is still present.
        if {" ".join(l.split()).lower() for l in system_prompt.split("\n") if l.strip()} - {
                " ".join(l.split()).lower() for l in result.split("\n") if l.strip()}:
            result = system_prompt
        optimizer_cache.put("system", key, result)
        return result

    # ---- history

    @staticmethod
    def _render_history(history: List[Dict[str, Any]]) -> str:
        return "\n\n".join(f"{'User' if m.get('role') == 'user' else 'Assistant'}: {m.get('content') or ''}"
                           for m in history or [])

    @staticmethod
    def _render_recalled(recalled: Optional[List[Dict[str, Any]]]) -> str:
        return "\n\n".join(str(m.get("content") or "")[:2000] for m in recalled or [])

    def _optimize_history(self, history: List[Dict[str, Any]], query: str, allowed: int, work: _Work):
        """(kept messages, summary lines for older messages, stats). Keeps the latest N messages (after removing
        repeats); a long older-in-window message becomes a summary line; if the kept messages exceed the history
        allocation, long messages are compressed by relevance (question + the latest user turn), and only then the
        least relevant (never the last ALWAYS_KEEP_LAST) dropped into the summary lines."""
        from backend.app.services.conversation_memory_service import conversation_memory_service
        cfg, count = work.cfg, work.count
        keep_n = max(1, int(cfg.get("history_messages", 6)))
        stats = {"messages_original": len(history), "duplicates_removed": 0, "compressed": 0, "moved_to_summary": 0}
        # Remove repeated messages (same role, same text), keeping the latest occurrence
        deduped: List[Dict[str, Any]] = []
        for message in reversed(history):
            if any(m["role"] == message["role"] and is_duplicate(m["content"], message["content"], 0.95)
                   for m in deduped):
                stats["duplicates_removed"] += 1
                continue
            deduped.append(message)
        deduped.reverse()
        older, recent = deduped[:-keep_n], deduped[-keep_n:]
        older_lines = [line for m in older if (line := conversation_memory_service.summary_entry(m["role"], m["content"]))]
        last_user = next((m["content"] for m in reversed(recent) if m["role"] == "user"), "")
        focus = f"{query}\n{last_user[:500]}"
        total = count(self._render_history(recent))
        if total > allowed and recent:
            # Compress long messages, oldest first, never the latest user message's text
            per_message = max(60, allowed // max(1, len(recent)))
            for index, message in enumerate(recent):
                if total <= allowed:
                    break
                is_latest = index >= len(recent) - 1
                tokens = count(message["content"])
                if tokens <= per_message or (is_latest and message["role"] == "user"):
                    continue
                compressed = compress(message["content"], per_message, count, focus)
                ok, _ = validate_compression(message["content"], compressed, focus, min_anchor_share=0.3)
                if not ok:
                    compressed = safe_truncate(message["content"], per_message, count)
                if compressed and count(compressed) < tokens:
                    total -= tokens - count(compressed)
                    recent[index] = {**message, "content": compressed}
                    stats["compressed"] += 1
            # Still too long: move the least relevant older messages to summary lines
            q_terms, q_anchors = terms(focus), anchors(focus)
            droppable = sorted(range(max(0, len(recent) - ALWAYS_KEEP_LAST)),
                               key=lambda i: relevance(recent[i]["content"], q_terms, q_anchors))
            removed = set()
            for index in droppable:
                if count(self._render_history([m for i, m in enumerate(recent) if i not in removed])) <= allowed:
                    break
                removed.add(index)
            for index in sorted(removed):
                line = conversation_memory_service.summary_entry(recent[index]["role"], recent[index]["content"])
                if line:
                    older_lines.append(line)
            stats["moved_to_summary"] = len(removed)
            recent = [m for i, m in enumerate(recent) if i not in removed]
            # Still too long (the kept last exchange is long): compress the longest kept messages harder, never the
            # latest user message, until the history fits or nothing more can be shortened meaningfully.
            for _ in range(len(recent)):
                total = count(self._render_history(recent))
                if total <= allowed:
                    break
                candidates = [i for i, m in enumerate(recent)
                              if not (i == len(recent) - 1 and m["role"] == "user") and count(m["content"]) > 40]
                if not candidates:
                    break
                index = max(candidates, key=lambda i: count(recent[i]["content"]))
                content = recent[index]["content"]
                target = max(40, count(content) - (total - allowed) - 8)
                shorter = compress(content, target, count, focus)
                if not validate_compression(content, shorter, focus, min_anchor_share=0.3)[0] or count(shorter) > target:
                    shorter = safe_truncate(content, target, count) or shorter
                if not shorter or count(shorter) >= count(content):
                    break
                recent[index] = {**recent[index], "content": shorter}
                stats["compressed"] += 1
        stats["messages_kept"] = len(recent)
        stats["older_to_summary"] = len(older)
        return recent, older_lines, stats

    def _optimize_recalled(self, recalled, query: str, allowed: int, work: _Work,
                           kept: Optional[List[Dict[str, Any]]] = None, summary: Optional[str] = None):
        """Recalled memory from earlier chats: only items related to the question (sharing a term or technical anchor;
        the memory search's own top RECALLED_TRUSTED results are trusted as semantic matches), never a repeat of a
        message or summary line already in the prompt or of another recalled item, most relevant first within the
        memory budget, in their original order."""
        if not recalled:
            return recalled, {}
        count = work.count
        q_terms, q_anchors = terms(query), anchors(query)
        present = [str(m.get("content") or "") for m in kept or []] + [l for l in (summary or "").split("\n") if l.strip()]
        stats = {"recalled_original": len(recalled), "recalled_duplicates": 0, "recalled_unrelated": 0}
        candidates = []
        for index, item in enumerate(recalled):
            text = str(item.get("content") or "")
            score = relevance(text, q_terms, q_anchors)
            if score <= 0 and index >= RECALLED_TRUSTED:
                stats["recalled_unrelated"] += 1
                continue
            if any(is_duplicate(text, other, 0.85) for other in present):
                stats["recalled_duplicates"] += 1
                continue
            candidates.append((score, index, text))
        kept_idx, used, chosen = [], 0, []
        for score, index, text in sorted(candidates, key=lambda c: (-c[0], c[1])):
            if any(is_duplicate(text, other, 0.85) for other in chosen):
                stats["recalled_duplicates"] += 1
                continue
            tokens = count(text[:2000])
            if used + tokens > allowed:
                continue
            kept_idx.append(index)
            chosen.append(text)
            used += tokens
        result = [recalled[i] for i in sorted(kept_idx)]
        stats["recalled_kept"] = len(result)
        return result, stats

    # ---- summary

    def _optimize_summary(self, summary: Optional[str], older_lines: List[str], query: str, allowed: int,
                          work: _Work, kept: Optional[List[Dict[str, Any]]] = None):
        """Selects summary lines (stored rolling summary + older in-window turns) by relevance to the question,
        decisions/requirements wording and recency, keeps them in order. No LLM call: the stored rolling summary is
        already maintained incrementally (conversation_memory_service.update_rolling_summary)."""
        count = work.count
        lines = [l for l in (summary or "").split("\n") if l.strip()] + list(older_lines)
        stats = {"lines_original": len(lines)}
        if kept and lines:
            # The rolling summary also records the latest exchanges, which are sent word for word: not twice.
            before = len(lines)
            lines = [l for l in lines if not self._repeats_kept(l, kept)]
            stats["repeats_of_kept_messages"] = before - len(lines)
            if not lines:
                stats["lines_kept"] = 0
                return None, stats
        if not lines:
            return (summary.strip() if summary and summary.strip() else None), stats
        text = "\n".join(lines)
        if count(text) <= allowed:
            stats["lines_kept"] = len(lines)
            return text, stats
        if allowed <= 0:  # no room left for a summary in this request (strict total / tiny window)
            stats["lines_kept"] = 0
            stats["dropped_no_budget"] = True
            return None, stats
        conversation = analytics.conversation() or ""
        key = digest(conversation, text, " ".join(sorted(terms(query))), str(allowed))
        cached = optimizer_cache.get("summary", key)
        self._cache_stat(work, "summary", cached is not None)
        if cached is not None:
            stats["lines_kept"] = len(cached.split("\n")) if cached else 0
            stats["cached"] = True
            return cached or None, stats
        try:
            lines, removed = dedupe_segments(lines, 0.9)
            stats["duplicates_removed"] = removed
            q_terms, q_anchors = terms(query), anchors(query)
            n = len(lines)
            scored = []
            for index, line in enumerate(lines):
                words = terms(line)
                score = relevance(line, q_terms, q_anchors) + (0.5 if words & DECISION_WORDS else 0.0) \
                    + 0.6 * (index + 1) / n + (0.3 if anchors(line) else 0.0)
                scored.append((-score, index))
            scored.sort()
            chosen, used = set(), 0
            for _, index in scored:
                tokens = count(lines[index]) + 1
                if used + tokens > allowed:
                    continue
                chosen.add(index)
                used += tokens
            result = "\n".join(lines[i] for i in sorted(chosen))
            if not result.strip():  # every line is longer than the budget: compress the most relevant one
                best = lines[scored[0][1]]
                result = compress(best, allowed, count, query)
                if count(result) > allowed:
                    result = ""
                    stats["dropped_no_budget"] = True
        except Exception as exc:  # summarization failure: keep the most recent lines that fit
            logger.info("Summary selection failed (%s); keeping the latest summary lines", type(exc).__name__)
            stats["fallback"] = True
            result = safe_truncate("\n".join(lines), allowed, count, keep_end=True)
        optimizer_cache.put("summary", key, result)
        stats["lines_kept"] = len(result.split("\n")) if result else 0
        return result or None, stats

    @staticmethod
    def _repeats_kept(line: str, kept: List[Dict[str, Any]]) -> bool:
        """A summary line ("User: text" / "Assistant: text", long text cut to start … end) of a message that is kept."""
        role, _, body = line.partition(": ")
        role = {"User": "user", "Assistant": "assistant"}.get(role.strip())
        if role is None or not body.strip():
            return False
        head = " ".join(body.split(" … ")[0].split()).lower()[:160]
        if len(head) < 20:
            return False
        return any(m.get("role") == role and head in " ".join(str(m.get("content") or "").split()).lower() for m in kept)

    # ---- evidence (RAG + GitHub + web + attachments retrieved as evidence)

    def _optimize_evidence(self, evidence: List[Dict[str, Any]], query: str, allowed: int, render, work: _Work,
                           max_chunks: Optional[int] = None, chunk_tokens: Optional[int] = None):
        cfg, count = work.cfg, work.count
        stats = {"chunks_original": len(evidence), "duplicates_removed": 0, "below_threshold": 0,
                 "compressed": 0, "compression_rejected": 0, "chunks_kept": 0}
        if not evidence:
            return evidence, stats
        q_terms, q_anchors = terms(query), anchors(query)
        min_rel = float(cfg.get("rag_min_relevance", 0.05))
        max_chunks = int(max_chunks or cfg.get("rag_max_chunks", 5))
        min_chunks = min(max_chunks, int(cfg.get("rag_min_chunks", 3)))
        chunk_tokens = int(chunk_tokens or cfg.get("rag_chunk_tokens", 450))

        def content(item):
            meta = item.get("citation_metadata") or {}
            return str(item.get("chunk_text") or item.get("snippet") or meta.get("snippet") or "")

        mandatory, scored = [], []
        lexical: Dict[int, float] = {}
        for rank, item in enumerate(evidence):
            if item.get("source_type") == "retrieval_gap" or item.get("retrieval_gap"):
                mandatory.append(rank)  # retrieval limitation markers are tiny and change the answer's honesty
                continue
            if item.get("source_type") == "attached_document":
                mandatory.append(rank)  # the user's own document: compressed, never dropped
                continue
            lexical[rank] = relevance(content(item), q_terms, q_anchors)
            scored.append((lexical[rank] + 0.6 / (1 + rank), rank))  # retrieval order is a prior, not relevance
        # Aspect / block-type coverage: the best passage of every question part stays
        coverage = []
        for key in ("question_aspect", "restriction_scope"):
            best: Dict[str, Tuple[float, int]] = {}
            for score, rank in scored:
                value = evidence[rank].get(key)
                if value and (value not in best or score > best[value][0]):
                    best[value] = (score, rank)
            coverage.extend(rank for _, rank in best.values())
        scored.sort(key=lambda p: (-p[0], p[1]))
        selected: List[int] = []
        for score, rank in scored:
            text = content(evidence[rank])
            if any(is_duplicate(text, content(evidence[other])) for other in selected + mandatory):
                stats["duplicates_removed"] += 1
                continue
            if rank in coverage:
                selected.append(rank)
                continue
            # Below the (lexical) relevance threshold: dropped, except retrieval's own top `min_chunks` results while
            # fewer than `min_chunks` are selected (dense retrieval may match without shared words; lower-ranked
            # unrelated text is never used as padding).
            if lexical.get(rank, 0.0) < min_rel and (len(selected) >= min_chunks or rank >= min_chunks):
                stats["below_threshold"] += 1
                continue
            if len([r for r in selected if r not in coverage]) >= max_chunks:
                continue
            selected.append(rank)
        keep = sorted(set(selected) | set(mandatory))

        # Semantic compression of each kept passage to its share of the RAG budget
        share = max(80, min(chunk_tokens, allowed // max(1, len(keep)))) if keep else chunk_tokens
        out: Dict[int, Dict[str, Any]] = {}
        for rank in keep:
            item = evidence[rank]
            if item.get("source_type") == "retrieval_gap" or item.get("retrieval_gap"):
                out[rank] = item
                continue
            text = content(item)
            limit = share * 3 if item.get("source_type") == "attached_document" else share
            if count(text) <= limit:
                out[rank] = item
                continue
            key = digest(text, " ".join(sorted(q_terms)), str(limit))
            cached = optimizer_cache.get("evidence", key)
            self._cache_stat(work, "evidence", cached is not None)
            if cached is None:
                compressed = compress(text, limit, count, query)
                ok, reason = validate_compression(text, compressed, query)
                if not ok:
                    stats["compression_rejected"] += 1
                    compressed = text  # keep the passage whole rather than send a meaning-changing cut
                optimizer_cache.put("evidence", key, compressed)
                cached = compressed
            if cached != text:
                stats["compressed"] += 1
            out[rank] = {**item, "chunk_text": cached, "snippet": "" if item.get("snippet") else item.get("snippet")}
        result = [out[rank] for rank in keep]
        # Fit the RAG allocation: drop the lowest scoring non-mandatory, non-coverage passages
        score_of = {rank: score for score, rank in scored}
        while result and count(render(result)) > allowed:
            droppable = [rank for rank in keep if rank not in mandatory and rank not in coverage and rank in out]
            if not droppable or len(keep) <= 1:
                break
            worst = min(droppable, key=lambda r: score_of.get(r, 0.0))
            keep.remove(worst)
            out.pop(worst, None)
            result = [out[rank] for rank in keep]
        stats["chunks_kept"] = len(result)
        stats["github_files_kept"] = len({str(i.get("file_path")) for i in result
                                          if i.get("source_type") == "github_repo" or i.get("repo_url")})
        return result, stats


token_optimizer = TokenOptimizer()
