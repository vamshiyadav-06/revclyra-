import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { SystemConfig } from '../../services/api';
import { AdminSystemPage } from './AdminSystemPage';
import { makeOperations } from './testOperations';

const config = (over: Partial<SystemConfig> = {}): SystemConfig => ({
  embedding_model: 'all-MiniLM-L6-v2',
  embedding_dim: 384,
  retrieval_embedding: { profile: 'bge_small_en_v1_5', model: 'BAAI/bge-small-en-v1.5', dimensions: 384 },
  llm_provider: 'groq',
  llm_model: 'openai/gpt-oss-120b',
  answer_model_chain: [
    { provider: 'groq', model: 'openai/gpt-oss-120b', last_resort: false },
    { provider: 'gemini', model: 'gemini-2.5-flash', last_resort: false },
    { provider: 'groq', model: 'allam-2-7b', last_resort: true },
  ],
  similarity_threshold: 0.6,
  internal_evidence_threshold: 0.7,
  grounding_threshold: 0.8,
  admin_api_key_enabled: true,
  signed_in_admin: 'admin@example.com',
  ...over,
});

const render = (initial?: SystemConfig) => renderToStaticMarkup(<AdminSystemPage initial={initial} />);
const text = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
const row = (html: string, label: string) => {
  const match = html.match(new RegExp(`<dt>${label}(?:<span[^>]*>[^<]*</span>)?</dt><dd>(.*?)</dd>`));
  return match ? text(match[1]).trim() : null;
};

describe('System configuration page', () => {
  it('shows the retrieval embedding the dense profile uses, and the base model separately', () => {
    const html = render(config());
    expect(row(html, 'Retrieval embedding model')).toBe('BAAI/bge-small-en-v1.5 (profile bge_small_en_v1_5)');
    expect(row(html, 'Retrieval vector dimensions')).toBe('384');
    expect(row(html, 'Base embedding model')).toBe('all-MiniLM-L6-v2 (384 dimensions)');
    expect(html).not.toContain('<dt>Embedding model</dt>');
  });

  it('flags an unknown dense profile instead of showing a model', () => {
    const html = render(config({ retrieval_embedding: { profile: 'mystery', model: null, dimensions: null } }));
    expect(row(html, 'Retrieval embedding model')).toBe('Unknown profile: mystery');
    expect(row(html, 'Retrieval vector dimensions')).toBe('Unknown');
  });

  it('lists the answer models in the order they are tried, marking last-resort models', () => {
    const html = render(config());
    const items = [...html.matchAll(/<li class="adm-model-chain-item">(.*?)<\/li>/g)].map(([, inner]) => text(inner).trim());
    expect(items).toEqual(['groq · openai/gpt-oss-120b', 'gemini · gemini-2.5-flash', 'groq · allam-2-7b last resort']);
    expect(html).toMatch(/<ol class="adm-model-chain"/);
    expect(html).not.toContain('<dt>Answer model</dt>');
  });

  it('says when no answer model is available', () => {
    expect(row(render(config({ answer_model_chain: [] })), 'Answer models, in order')).toBe(
      'None: no allowed provider has an API key',
    );
  });

  it('reports the answer grounding gate and the other live values', () => {
    const html = render(config());
    expect(row(html, 'Answer grounding threshold')).toBe('0.80');
    expect(row(html, 'Similarity threshold')).toBe('0.60');
    expect(row(html, 'Internal evidence threshold')).toBe('0.70');
    expect(row(html, 'Admin API key')).toBe('Enabled');
    expect(row(html, 'Signed-in administrator')).toBe('admin@example.com');
  });

  it('describes access control as the backend enforces it', () => {
    const copy = text(render(config()));
    // The admin API key works for documents and BRIM folders only; /rag-inspect needs a signed-in admin.
    expect(copy).toContain(
      '/documents/* , /knowledge/brim/* and /admin/documents/ingest accept a signed-in administrator or the admin API key',
    );
    expect(copy).toContain('/rag-inspect/* and the other /admin/* endpoints accept a signed-in administrator only');
    expect(copy).not.toMatch(/\/rag-inspect\/\* strictly require authenticated administrator credentials or valid admin API key/);
    // Both the message list and the streamed answer are sanitised.
    expect(copy).toContain('/chats/{chat_id}/messages');
    expect(copy).toContain('/chats/{chat_id}/messages/stream');
  });

  it('shows a loading state until the configuration arrives', () => {
    expect(render()).toContain('aria-label="Loading configuration"');
  });

  it('puts the operations card first', () => {
    const html = renderToStaticMarkup(<AdminSystemPage initial={config()} initialOperations={makeOperations()} />);
    const operations = html.indexOf('>Operations</h2>');
    expect(operations).toBeGreaterThan(-1);
    expect(operations).toBeLessThan(html.indexOf('>System configuration</h2>'));
    expect(html).toContain('No active alerts');
  });
});

describe('Live embedding runtime panel', () => {
  const runtime = {
    embedding: {
      configured: { dense_profile: 'bge_m3', dense_runtime: 'pytorch' },
      models: [
        {
          role: 'dense', profile: 'bge_m3', model: 'BAAI/bge-m3', revision: '5617a9f61b028005a4858fdac845db406aefb181',
          runtime: 'pytorch', device: 'cpu', precision: 'fp32', state: 'ready' as const, observed_dimensions: 1024,
          load_seconds: 7.04, integrity: { status: 'verified_sizes_and_small_files' },
        },
        {
          role: 'base', profile: 'minilm', model: 'sentence-transformers/all-MiniLM-L6-v2', revision: null,
          runtime: 'pytorch', state: 'failed' as const, error: 'MissingModelFiles: tokenizer',
        },
      ],
      required_ready: false,
      required_states: { base: 'failed', dense: 'ready' },
      schedulers: {
        'bge_m3:pytorch': {
          name: 'bge_m3:pytorch', queue: { interactive: 3, bulk: 1, active_texts: 2 },
          counters: { rejected_interactive: 2, timeouts_interactive: 1 },
          encode_ms: { p50: 180, p95: 240, p99: 250, samples: 40 }, queue_wait_ms: {}, last_error: null,
        },
      },
    },
    retrieval: {
      dense_backend: 'memory', index_ready: true,
      index_coverage: { indexed_chunks: 100, base_compatible: 100,
        profiles: { bge_m3: { compatible: 90, indexed_chunks: 100, missing_or_incompatible: 10 } } },
      degraded_lexical_only_searches: { EmbeddingTimeout: 2 },
      base_chunk_vectors_used_for_ranking: false,
    },
    features: {
      relevance_gate: { enabled: false, anchors: 'not_loaded', anchor_error: null },
      cross_encoder: { enabled: true, state: 'failed', error: 'OSError' },
    },
  };
  const html = render(config({ retrieval_embedding: { profile: 'bge_m3', model: 'BAAI/bge-m3', dimensions: 1024 }, runtime }));
  const copy = text(html);

  it('shows loaded models from runtime state, including failures, not configuration echoes', () => {
    expect(copy).toContain('Live embedding runtime');
    expect(copy).toContain('Not ready (base: failed, dense: ready)');
    expect(copy).toContain('BAAI/bge-m3@5617a9f6 · pytorch cpu fp32 · 1024-d · loaded in 7.0 s');
    expect(copy).toContain('sentence-transformers/all-MiniLM-L6-v2@unpinned');
    expect(copy).toContain('MissingModelFiles: tokenizer');
  });

  it('reports queueing, coverage gaps, lexical fallbacks and optional feature readiness', () => {
    expect(copy).toContain('3 · 1 · 240 ms · 2 · 1');
    expect(copy).toContain('90 of 100');
    expect(copy).toContain('10 missing or incompatible');
    expect(copy).toContain('2 searches ran without dense retrieval');
    expect(copy).toContain('Cross-encoder rerank Enabled · failed');
  });

  it('explains that base chunk vectors are not used for ranking under a dense profile', () => {
    expect(copy).toContain('kept for rollback, not used for ranking');
  });

  it('omits the panel for backends that do not report runtime state', () => {
    expect(render(config())).not.toContain('Live embedding runtime');
  });
});
