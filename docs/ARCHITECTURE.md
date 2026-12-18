# ILDE — Architecture

## 1. Core idea

ILDE is not a site-specific scraper. It discovers publishing **assets**, learns
their structure, then captures and qualifies content. Everything is policy-driven
via YAML files, so targeting rules change without touching the core.

```
Origin → Instance → Branch → Endpoint
```

| Level | Meaning | Example |
|---|---|---|
| Origin | registrable publishing domain | `cafe-x.us` |
| Instance | a site/community on the origin, with platform + kind | WordPress blog, Discourse forum, Shopify store |
| Branch | an internal section/feed/API of the instance | `/feed/`, `/wp-json/wp/v2/posts`, `/latest.json` |
| Endpoint | a concrete capture point with connector + cursor + schedule | RSS endpoint polled every 900s |

## 2. Three feedback loops

1. **Discovery expansion (`discovery/expander.py`, `discovery/service.py`)**
   Search (SearXNG with per-language queries + sector × service templates),
   Common Crawl (wide/historical), CDX, outlinks/referrals on captured pages,
   and sitemaps register new origins, branches and crawl seeds. Every
   registration is scope-checked (markets, excluded sources). Common Crawl/CDX
   URL paths are pushed into the durable crawl queue (and URLFrontier when on).
2. **Adaptive capture (`crawl/scheduler.py`)**
   Revisit interval follows activity: high-yield branches get faster revisits,
   idle branches slow down, failures back off exponentially. Cursor + schedule
   are persisted per endpoint, so a restart resumes from the last saved point.
3. **Commercial yield (`feedback.py`)**
   Source priority grows with unique leads, qualified opportunities, and valid
   contacts — not with page counts — and decays when a source stays idle.

## 3. Data flow

```
SearXNG / Common Crawl / CDX / referrals
        │  DiscoveryService
        ▼
   origins (PostgreSQL) ──► InspectionService (httpx/Scrapling)
        │                         │ detect platform, JSON-LD, feeds, contacts
        │                         │ fetch linked contact/about pages + sitemaps
        ▼                         ▼
   instances ──► branches ──► endpoints (connector family, cursor, revisit)
        │           │             │
        │           └── web_page ──► crawl_queue (PostgreSQL/SQLite)
        │                              │  PageCrawler (robots.txt, retries)
        │                              ▼
        │                        URLFrontier gRPC + StormCrawler
        │                              │
        │                              ▼  CaptureEvent (connector=frontier)
        │        connectors: rss_atom · rest_json · bsky_jetstream · websub · rsshub
        │                              │  unified CaptureEvent
        │                              ▼
                        NATS JetStream  subject: ilde.capture
                                  │
                                  ▼
                      ExtractionPipeline (Trafilatura → extruct
                       → Scrapling → Tika → builtin)
                                  │  ExtractedDocument
                     ┌────────────┴─────────────┐
                     ▼                          ▼
              OpenSearch index            IntelligencePipeline
              (BM25 + kNN hybrid)     lingua → flashtext → fastembed
                                       → Qwen3-Reranker-8B → Qwen4-35B-A3B
                                                │  SignalAnalysis
                                                ▼
                                      QualificationEngine (evidence gate)
                                                │
                                                ▼
                                       Opportunity (qualified / needs_review)
                                                │
                                                ▼
                                  FeedbackLoops → yield + priority → loops 1–3
```

## 4. Event subjects (NATS JetStream stream `ILDE`, subjects `ilde.>`)

| Subject | Payload | Idempotency |
|---|---|---|
| `ilde.discovery.candidate` | candidate domain | domain key |
| `ilde.inspection.done` | origin, profile, endpoints | inspection run |
| `ilde.capture` | unified capture event | `idempotency_key` (sha256) |
| `ilde.document` | extracted document id | document id |
| `ilde.signal` | analysis result | signal id |
| `ilde.opportunity` | opportunity record | opportunity id |
| `ilde.run.finished` | run stats | run id |
| `ilde.deadletter` | failed processing (reserved) | event id |

Publishing uses `Nats-Msg-Id = idempotency_key`; consumers use durable pull
subscriptions with explicit ack/nak. Locally, `InMemoryBus` implements the same
contract (dedupe + retries + dead letters) for tests and single-process mode.

## 5. Storage model

Tables (see `src/ilde/storage/tables.py` and `src/ilde/storage/migrations/001_init.sql`):
`origins`, `instances`, `branches`, `endpoints`, `captures`, `documents`,
`signals`, `opportunities`, `source_yield`, `crawl_queue`, `runs`.

- **Idempotency:** deterministic ids (`stable_id(prefix, parts)`), unique
  `captures.idempotency_key`, `captures.event_id`, `documents.capture_id`.
- **Resume:** `endpoints.cursor` (connector cursor), `endpoints.next_fetch_at`,
  `crawl_queue` leases with expiry and attempts, `source_yield` counters.
- **Search:** OpenSearch mapping in `opensearch_store.py` (BM25 on title/text +
  `embedding` knn_vector dimension 384 for FastEmbed `bge-small-en-v1.5`).

## 6. Qualification gate (deterministic, evidence-first)

Order in `intelligence/qualification.py`:

0. Signal must not be rejected (negation, no keywords, low rerank score, LLM says no).
1. Service must be one of the three in `policies/services.yaml` (a fourth is rejected).
2. Source must not be in excluded sources (Upwork, Fiverr, Freelancer, job boards, tenders…).
3. Language must not be excluded (`ar`); allowed languages from policy.
4. Strict exclusions: jobs, staffing/training, tenders/procurement, enterprise
   procurement, funding/investment, legal/medical services, basic tech support,
   intermediaries without owner, abstract/educational, marketplaces.
5. Negation patterns.
6. Freshness: `published_at` required; older than `max_age_days` → rejected;
   within `ideal_hours` → full recency score.
7. Market: country confirmed by TLD / JSON-LD / explicit local hints / LLM only
   when the same country is evidenced by text; excluded market → rejected;
   unconfirmed → `needs_review` gap `market_unconfirmed`.
8. Owner/business identity: own business site with business name/JSON-LD is
   strong evidence; community posts require explicit ownership link and a named
   business, else `needs_review` gaps.
9. Need evidence: intent pattern or LLM verdict with a quote that exists verbatim
   in the source text (normalized). Undated / keyword-only / fabricated quote →
   `needs_review` or rejected.
10. Contacts: only public contacts extracted from the page (mailto/tel/contact
    page/form/social) or written literally in the source text; every contact
    keeps `source_url` and `verified` flag. AI contacts not present in text are dropped.

Hard outputs: `qualified` if no blocking gaps and quality ≥ 0.55 and confidence
≥ 0.65 (thresholds in policy), otherwise `needs_review` with explicit gaps.
Rejected signals never produce an opportunity row.

## 7. Tiered AI

`lingua` → `flashtext` → `fastembed` → `qwen3_reranker_8b` → `qwen4_35b_a3b`.

- Cheap tiers always run; heavy tiers only above thresholds
  (`escalation_min_prescreen_score`, `rerank_min_score`, `llm_min_preliminary_score`).
- Missing AI servers never block the pipeline: items stop at `needs_review`
  and `tier_trace` records what was unavailable.
- AI output is validated: service id must be allowed; `evidence_quote` must be a
  substring of the source text; otherwise the verdict is rejected/downgraded.
- Deterministic exclusions always win over AI.

## 8. Crawl tier

- **URLFrontier 2.6**: official gRPC proto compiled to Python stubs
  (`crawl/urlfrontier_pb2*.py`). `URLFrontierClient` implements `PutURLs`,
  `PutDiscovered`, `GetURLs`, `PutURLs(known)` and `GetStats`.
  `URLFrontierBridge` always persists URLs to the local durable queue first,
  pushes to URLFrontier when available, and degrades to the local queue if the
  frontier is down. On completion it calls `PutURLs(known)` to update remote
  frontier state.
- **PageCrawler (`crawl/worker.py`)**: leases URLs from the frontier, checks
  `robots.txt` per host, fetches text/HTML pages, retries failures with
  exponential backoff (bounded by `max_attempts`), and feeds each page into the
  unified pipeline as a `connector=frontier` capture. Sitemap pages discovered
  at inspection time and Common Crawl/CDX paths seed this queue.
- **Apache StormCrawler 4.0.0**: built from the official Maven archetype in
  `deploy/stormcrawler/Dockerfile`, configured with URLFrontier spout/status
  updater and `stormcrawler-opensearch` IndexerBolt into `ilde_crawl`. It
  handles broad continuous HTML crawling; Python connectors handle feeds, JSON
  APIs, WebSub and Bluesky Jetstream, and the full qualification pipeline.

## 9. Failure handling and observability

- Connector failure → endpoint stays active, `failure_count` increments,
  exponential backoff schedule, cursor untouched.
- Capture processing is transactional per item; duplicates return `duplicate`.
- Queue leases expire and are reclaimed (`attempts` increments) — crash recovery.
- `runs` table stores per-run stats; API exposes `/healthz`, `/readyz`,
  `/api/stats`, `/api/sources`, `/api/branches`, `/api/instances`,
  `/api/endpoints`, `/api/search`, `/api/opportunities`, `/api/policies`,
  `/api/connectors`, `/api/runs`, plus `GET/POST /hooks/websub`.
- Structured log lines with logger prefixes `ilde.*`.
