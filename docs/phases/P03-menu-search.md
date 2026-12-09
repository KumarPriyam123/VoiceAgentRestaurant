# P03 — Menu search (RAG)

**Goal:** turn messy Hinglish requests and noisy transcripts into the right menu items, never breaking a diet or availability constraint.

**Read first:** CLAUDE.md (I1, I5); P01 seed; P02 transcripts (for noisy test strings).

## Build

1. Embeddings: one document per item (names in both scripts, aliases, description, tags). Compare two models: one OpenAI embedding model and one open multilingual model. Store the winner in a pgvector column with an HNSW index. Re-embed only items whose text hash changed.
2. Lexical: Postgres full-text plus `pg_trgm` trigram similarity on names and aliases, for misspellings.
3. Hybrid: fuse lexical and vector rankings with Reciprocal Rank Fusion. Hard filters in SQL **before** ranking: `available`, veg, Jain, max spice, category, exclude listed allergens.
4. `resolve_dish(text)` for transcript fragments → ranked item ids with confidence; ambiguous input returns candidates so the agent asks a clarifying question.
5. API: `POST /menu/search`, `POST /menu/resolve`, each returning a reason per hit (matched alias, tag, or semantic).
6. `evals/menu_search/`: 60 labelled queries (Hinglish, misspellings, constraints like "kuch bina pyaaz-lehsun ka", "not too spicy veg starter") plus 40 noisy resolve strings taken from P02 hypotheses.

## Out of scope

The agent (P05). Reranking with a cross-encoder is optional: add it only if the eval shows a gain.

## Decisions

- DECIDE and record: embedding model and dimension, RRF k, trigram threshold.

## Definition of done

- [x] Table: recall@5 and MRR for lexical-only, vector-only, hybrid (and rerank if added). (e5-small; the OpenAI embedding row waits on a key, see HANDOFF)
- [x] Filter violations = 0 across the whole eval (any violation fails the suite).
- [x] Resolve accuracy reported on the noisy strings.
- [x] Marking an item unavailable removes it from the very next search (test).
- [x] Embedding refresh only re-embeds changed items (test).

## Failure mode guarded against

Recommending an unavailable or diet-violating dish, or vector search blurring exact dish names. Filters are SQL, not prompts, and the eval fails on any violation.
