# Fullstack architecture and Markdown UI design (OptiBot Mini-Clone)

Sections 1 through 6 describe the implementation. Section 7 describes the current workspace and preserves the initial wireframes. Sections 8 and 9 record the original take-home plan. See the [VPS deployment guide](docs/architecture.md) for operational checks.

> [!IMPORTANT]
> **Hard constraints from the take-home PDF (~8 focused hours, 70/75 pass bar)**
> 1. Core Python deliverables carry all 75 points (Scrape 25, API Vector Store upload 20, Daily Docker job and logs 15, Code clarity and README 10, Bonus tests 5). The React UI and extra REST endpoints are extra credit and must never delay Phase 1.
> 2. One Python 3.12 codebase runs both the daily job (`main.py`) and the FastAPI server. The root `Dockerfile` satisfies `docker run -e API_KEY=... <image> main.py` and `docker run -e API_KEY=... <image>`, running once and exiting `0`.
> 3. API upload is mandatory with zero UI drag-and-drop. Section 3 documents how Google Gemini `FileSearchStore` satisfies Task 2 cleanly without violating this rule.
> 4. The GitHub repository name, description, and topics must not contain `optisigns`. Use a cryptic name such as `orbit-echo` or `pulse-index` (do not reuse the local folder name `OptiSign`).

---

## 1. System architecture on `vps70`

```mermaid
flowchart LR
    ZD["Zendesk Help Center API (support.optisigns.com)"] --> SCR["Scraper and HTML to MD cleaner"]
    SCR --> DELTA["SHA-256 delta detector"]
    DELTA --> DISK["Local Markdown files (data/articles/*.md)"]
    DELTA <--> DB[("PostgreSQL 16 (pg_data) or SQLite fallback")]
    DELTA -->|"Missing chunks"| GFS["Gemini File Search Store (google-genai)"]
    CRON["vps70 host crontab (flock + docker compose run --rm -T job)"] --> SCR
    API["FastAPI backend + built React SPA"] <--> DB
    API <-->|"interactions.create + file_search"| GFS
    CF["Cloudflare Tunnel (cloudflared)"] <--> API
    USER["Reviewer or user (HTTPS)"] <--> CF
```

**Why this topology fits an 8-hour take-home**
- Single Python 3.12 codebase shares `SQLModel` tables, `Alembic` migrations, scraper/cleaner logic, Gemini store client, and `pytest` fixtures between `main.py` and FastAPI.
- Production on `vps70` stores state in PostgreSQL 16 with a named volume `pg_data`. Standalone grader runs via `docker run -e API_KEY=... <image> main.py` without `DATABASE_URL` fall back automatically to SQLite at `/app/data/state.db` and still exit `0`.
- The host's Cloudflare Tunnel forwards HTTPS requests for the public job log (`/api/sync/runs/latest/log`) and React app to `127.0.0.1:18070` on `vps70`.

---

## 2. Final tech stack

### 2.1 Backend and daily worker (Python 3.12)

| Layer | Technology | Concrete role |
| :--- | :--- | :--- |
| Runtime | `Python 3.12` + `uv` (or `pip` + `pyproject.toml`) | Shared runtime for `main.py` daily job and FastAPI web service. |
| Web API | `FastAPI` + `Uvicorn` + `pydantic-settings` | Serves public log link in Phase 1, plus stateless chat, articles, and sync APIs plus built React static files in Phase 2. |
| ORM and schema | `SQLModel` (`SQLAlchemy 2.0` + `Pydantic v2`) | Single class per DB table with dialect-portable column types for both PostgreSQL 16 and SQLite. |
| Migrations | `Alembic` | Versioned schema migrations (`alembic upgrade head`) with `import sqlmodel` in `script.py.mako` and `render_as_batch=True` on SQLite. |
| Seeding | `python -m app.db.seed --mode base\|demo` | Dialect-agnostic idempotent upsert. `base` seeds required assistant config only; `demo` is blocked when `APP_ENV=production`. |
| Scraping and cleaning | `httpx` + `beautifulsoup4` + `markdownify` | Paginates Zendesk Help Center API, strips noisy DOM tags before conversion, writes clean `<slug>.md` files to disk, preserves relative links, code blocks, and headings. |
| AI and vector store | `google-genai==2.34.0` | The worker uploads each Markdown chunk to Gemini File Search. Chat uses `interactions.create` with File Search and can retry through Generate Content. |
| Automated tests (+5 pts) | `pytest` + `respx` + `FastAPI TestClient` | Verifies HTML-to-MD cleaning, exact verbatim System Prompt match, Alembic + seed on SQLite, delta sync idempotency, mocked Gemini API upload/swap/delete, and API auth/rate-limit rules. |

### 2.2 Database

| Environment | Engine | Connection and portability rules |
| :--- | :--- | :--- |
| Production (`vps70`) and local Compose | PostgreSQL 16 (`postgres:16-alpine`) | `postgresql+psycopg://optibot:${POSTGRES_PASSWORD}@db:5432/optibot` backed by named volume `pg_data`. |
| Standalone `docker run` and `pytest` | SQLite (automatic fallback) | Single `DATA_DIR` setting (default `./data` locally, `ENV DATA_DIR=/app/data` in Docker) derives `sqlite:///{DATA_DIR}/state.db`, `{DATA_DIR}/articles/`, and `{DATA_DIR}/sync.lock` when `DATABASE_URL` is unset (`sqlite:///:memory:` in tests). Startup creates parent dirs and sets `PRAGMA foreign_keys=ON; PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;` plus `check_same_thread=False`. |

### 2.3 Frontend (React Markdown UI)

| Layer | Technology | Concrete role |
| :--- | :--- | :--- |
| App framework | `React 19` + `TypeScript` + `Vite 6` | Compiled into `frontend/dist` during multi-stage Docker build and served by FastAPI on the same origin (zero CORS issues through Cloudflare Tunnel). |
| Styling | `Tailwind CSS v4` + `@tailwindcss/typography` + `lucide-react` | Clean light SaaS styling matching OptiSigns palette (`#00A86B` emerald, `#F8FAFC` canvas, `#FFFFFF` panels). |
| Markdown pipeline | `react-markdown` + `remark-gfm` + `rehype-sanitize` + `rehype-highlight` | Do not install `rehype-raw`. Run `rehypeSanitize` before `rehypeHighlight` so XSS is blocked while `language-*` syntax classes remain intact. |
| Data fetching | `@tanstack/react-query` | Polls async sync runs (`202 Accepted`), loads articles and rendered/raw Markdown, and keeps chat history in browser `localStorage`. |

---

## 3. Core pipeline specification (Tasks 1, 2, and 3)

### 3.1 Verbatim system prompt (Task 2)

The backend seeds `assistant_configs.system_prompt` from `PROMPT` and passes it as `system_instruction` on both chat paths. The public assistant configuration exposes only the fields listed in section 6.2.

```text
You are OptiBot, the customer-support bot for OptiSigns.com.
• Tone: helpful, factual, concise.
• Only answer using the uploaded docs.
• Max 5 bullet points; else link to the doc.
• Cite up to 3 "Article URL:" lines per reply.
```

### 3.2 Zendesk scraping, cleaning, and disk persistence (Task 1)

1. **Deterministic pagination and YouTube guarantee:** Query `GET https://support.optisigns.com/api/v2/help_center/en-us/articles.json?per_page=100&include=sections&sort_by=updated_at&sort_order=desc`, following `next_page` with `30s` timeout and exponential retry on HTTP `429` (`Retry-After`) and `5xx`. Skip entries where `draft=True` or `body` is null/empty. Map `section_id` to `section_name` from the sideloaded `sections` array.
2. **Article selection.** Start with the most recently updated published articles, including the YouTube guide (`360051014713`). Use the targeted Zendesk search when the guide is outside the first page. `MAX_ARTICLES` defaults to 50 for the initial selection. Subsequent runs page through the feed to recheck known articles and discover additions and edits since the last successful non-demo run began. A value of `0` enables a full scan and cleanup.
3. **Pre-conversion DOM cleanup:** Parse `article["body"]` with BeautifulSoup and decompose `<script>`, `<style>`, `<iframe>`, `<noscript>`, `<svg>`, nav/breadcrumb/ad elements, and HTML comments before calling `markdownify`. Demote any body `<h1>` to `<h2>` so the document keeps one top-level heading. Configure `markdownify` with `code_language_callback` to preserve fenced code languages and keep relative links (`/hc/en-us/...`) unmodified inside the `.md` file.
4. **Canonical URL and physical `<slug>.md` files:** Use Zendesk's authoritative `article["html_url"]` (never synthesize URLs). Generate an ASCII-safe unique filename `<external_id>-<ascii-slug>.md` (capped to safe length) and write each cleaned article to `{DATA_DIR}/articles/<slug>.md` (overridable via `ARTICLES_DIR`) with UTF-8 LF normalization:
   ```markdown
   # <Article Title>

   Article URL: <article.html_url>

   <cleaned_markdown_body>
   ```
5. **Change detection key:** Compute `SHA-256` strictly over the final normalized UTF-8 LF `.md` text. Store `zendesk_updated_at` as audit metadata only so non-content Zendesk edits do not cause unnecessary re-uploads.

### 3.3 Gemini File Search upload, chunking, citations, and Task 2 AI Studio compliance

1. The backend pins `google-genai==2.34.0`. The default chat model is `GEMINI_MODEL=gemini-3.1-flash-lite`. New stores use `models/gemini-embedding-001` to embed Markdown.
2. **Automatic store bootstrap:** Resolve the target store in strict order:
   1. `GEMINI_STORE_NAME` env var if set.
   2. `assistant_configs.file_search_store_name` in DB.
   3. Create a dedicated File Search store with display name `optibot-kb-store` and persist its resource name in the database. A display name can match stores used by other projects.
3. The worker calls `split_markdown` before uploading. It slices the original Markdown into windows of up to 400 whitespace-delimited words with 60 words of overlap by default. The next window starts 340 words later. Each slice preserves whitespace and line breaks. [Chunking and upload code](backend/app/services/gemini_store.py)
4. Each chunk becomes one File Search document. Single chunks use `<slug>.md`. Multi-part files use `<slug>.part-0001.md` and subsequent part numbers. Each upload carries `source_url`, `slug`, `title`, `external_id`, the full article's `content_hash` and `optibot_store`. Multi-part uploads also carry `part` and `window` (default `400:60`). The SDK's `white_space_config` uses a 512-word limit and zero overlap per upload. Gemini keeps its internal vector count private.
5. Chat uses `interactions.create` with `store=False` and the configured File Search store. A completed search without annotations triggers a Generate Content request for grounding metadata. The backend checks references against published document IDs and part numbers. It strips model-supplied links and appends up to three verified `Article URL:` lines. If the reply exceeds five list items or contains only links, the article title introduces the verified links. For a short reply without evidence, a separate Gemini call classifies the draft alone. Only social replies, clarification requests and scope refusals can pass without a source. Invalid evidence blocks the reply. [Answer validation](backend/app/services/assistant.py)
6. **Task 2 verification.** Run `python -m app.services.assistant "How do I add a YouTube video?"` against the API-populated store. [OptiBot](docs/optibot-youtube.jpg) uses File Search directly. The [Google AI Studio test](docs/ai-studio-youtube-file-search.jpg) uses the same system prompt. An external script queried File Search for the Playground function call, and browser automation returned the matching Markdown chunks. [Retrieval traces](docs/task-2-evidence.md)

### 3.4 Idempotent delta sync and crash recovery (Task 3)

1. **Cross-process locks (migrations separated from sync, Windows-safe):** Use two distinct lock keys so `api` startup never fails when restarting mid-cron sync:
   - Startup migrations: blocking `pg_advisory_lock(MIGRATION_LOCK_ID)` (with short `lock_timeout`) on PostgreSQL, or file lock `{DATA_DIR}/migrate.lock` on POSIX SQLite.
   - Sync runs: non-blocking `pg_try_advisory_lock(SYNC_LOCK_ID)` on PostgreSQL, or `{DATA_DIR}/sync.lock` on POSIX SQLite (skip file lock for `:memory:`; guard `fcntl` behind `sys.platform != "win32"` with a `threading.Lock` fallback on Windows local dev and `pytest`).
   - In `POST /api/sync/trigger`, acquire `SYNC_LOCK_ID` on a dedicated `engine.connect()` connection before returning `202 Accepted`, transfer that open connection to the background sync worker, and run `pg_advisory_unlock` + `conn.close()` inside `finally:` (and on any pre-enqueue error). An overlapping manual trigger returns `409 Conflict`; an overlapping cron run logs and exits cleanly.
2. **Pre-sync remote reconciliation.** List the store’s documents and group managed records by `external_id`. Verify the store marker, source URL and SHA-256 digest on new uploads. For legacy documents, require an exact document name recorded in the database. Adopt an active matching version after interruption and delete superseded versions after committing its replacement.
3. Before uploading each missing part, the worker commits a `pending_chunk_uploads` row keyed by store, Zendesk ID, content hash, window and part. It polls the operation and checks the document name and `STATE_ACTIVE`. A retry reuses matching active parts and defers parts still indexing.
4. Once all parts are active, the worker commits the article, its `article_chunks` rows and any superseded document names queued for deletion. `remote_file_id` points to the first part. A failed replacement keeps the previous version available if its documents are still active. Cleanup skips referenced documents and retries failed deletes on later runs.
5. A full scan (`MAX_ARTICLES=0`) removes unpublished articles only after processing at least 30 documents without errors.
6. The worker redacts sensitive values before storing and printing the log. `Uploaded` and `Files embedded` count source articles with at least one new upload confirmed in the run. `Chunks embedded` counts confirmed parts, including recovered uploads. The worker clears confirmed pending rows as it records those counts, even if another part fails. Reusing an already counted part adds zero. Older runs retain the label `Estimated chunks embedded`. [Sync and recovery code](backend/app/services/sync_pipeline.py)

---

## 4. Database schema, migrations, and seed

Cutting `chat_sessions` and `chat_messages` removes 2 tables, eliminates cross-visitor session leakage on a public URL, and keeps Phase 1 and Phase 2 inside 8 hours. Chat stays stateless on the server (`POST /api/chat` accepting up to 6 recent turns) with browser `localStorage` history.

### 4.1 Entity-relationship diagram

```mermaid
erDiagram
    articles ||--o{ article_chunks : "publishes"
    article_chunks {
        varchar name PK "Active Gemini document name"
        int article_id FK "ON DELETE CASCADE"
        int part "One-based position, unique within article"
    }
    pending_chunk_uploads {
        varchar store_name PK
        bigint external_id PK
        char64 content_hash PK
        varchar window PK
        int part PK
    }
    pending_document_deletes {
        varchar name PK "Gemini document resource name"
    }
    pending_markdown_deletes {
        varchar slug PK "Superseded Markdown file"
        varchar content_hash "SHA-256 before rename"
    }
    pending_markdown_writes {
        varchar slug PK "Planned Markdown filename"
        char64 content_hash "Expected SHA-256 after replacement"
    }
    articles ||--o{ sync_run_items : "tracked in"
    sync_runs ||--o{ sync_run_items : "contains"

    articles {
        int id PK
        bigint external_id UK "Zendesk article ID (BigInteger)"
        varchar slug UK "ASCII-safe filename stem"
        varchar title
        varchar section_name "nullable"
        text source_url "Canonical Zendesk html_url"
        char64 content_hash "SHA-256 of normalized .md"
        text markdown_content
        varchar remote_file_id "nullable, Gemini document name"
        int chunk_count "Published parts or legacy estimate"
        datetime zendesk_updated_at "nullable, UTC metadata"
        varchar sync_status "synced | pending | failed"
        datetime created_at "UTC"
        datetime updated_at "UTC"
    }

    sync_runs {
        int id PK
        varchar trigger_type "cron | manual | cli | demo"
        varchar status "running | success | failed"
        int articles_fetched "default 0"
        int added_count "default 0"
        int updated_count "default 0"
        int skipped_count "default 0"
        int uploaded_count "default 0"
        int chunks_embedded "Confirmed parts or legacy estimate"
        text log_output "nullable, secret-redacted plain log"
        text error_message "nullable, secret-redacted summary"
        datetime started_at "UTC"
        datetime finished_at "nullable, UTC"
    }

    sync_run_items {
        int id PK
        int sync_run_id FK "ON DELETE CASCADE"
        int article_id FK "nullable, ON DELETE SET NULL"
        varchar action "added | updated | skipped | failed"
        char64 content_hash
        int chunks_count "default 0"
        text detail "nullable"
        datetime created_at "UTC"
    }

    assistant_configs {
        int id PK
        varchar name UK "default: optibot-default"
        varchar model_name "default: gemini-3.1-flash-lite"
        varchar file_search_store_name "nullable until bootstrapped"
        varchar embedding_model "default: models/gemini-embedding-001"
        text system_prompt "Verbatim 5-line prompt from PDF"
        int max_tokens_per_chunk "default 400 words"
        int max_overlap_tokens "default 60 words"
        json starter_prompts "sa.JSON with Postgres JSONB variant"
        boolean is_active "default true"
        datetime updated_at "UTC"
    }
```

### 4.2 Dialect-portable migrations (`SQLModel` + `Alembic`)

- Use `sa.Integer` for generated primary keys and `sa.BigInteger` for 64-bit Zendesk IDs in `articles.external_id`.
- Use `sa.JSON().with_variant(postgresql.JSONB(), "postgresql")` on `assistant_configs.starter_prompts` so `alembic upgrade head` works identically on PostgreSQL 16 and SQLite.
- Add `import sqlmodel` to `backend/alembic/script.py.mako` and set `render_as_batch=(dialect == "sqlite")` in `backend/alembic/env.py`.
- Revision `0001` creates the four initial application tables. Revision `0002` tracks superseded Gemini documents and Markdown files.
- Revision [0003](backend/alembic/versions/0003_article_chunks.py) adds `article_chunks`. Existing articles gain published document mappings on sync. Revision [0004](backend/alembic/versions/0004_pending_chunk_uploads.py) adds `pending_chunk_uploads` for uploads awaiting confirmation.
- Revision [0005](backend/alembic/versions/0005_article_chunk_parts.py) identifies part 1 by `remote_file_id`. The next sync reads the other part numbers from Gemini metadata, including for unchanged articles.
- Revision [0006](backend/alembic/versions/0006_pending_markdown_writes.py) records the slug and expected hash before `--prepare` replaces a Markdown file. The next prepare or sync checks interrupted writes against the files on disk. Only matching files qualify for cleanup after a rename.
- Serialize startup migrations with the blocking `MIGRATION_LOCK_ID` lock (`RUN_MIGRATIONS=true` by default; tested on SQLite inside `pytest`).

### 4.3 Idempotent seeding (`backend/app/db/seed.py`)

Use dialect-agnostic transactional `SELECT`-then-`UPDATE/INSERT` (no Postgres-only `ON CONFLICT`) keyed on deterministic unique values:

| Mode | Command | Records created | Guard and usage |
| :--- | :--- | :--- | :--- |
| `base` | `python -m app.db.seed --mode base` | Upserts `assistant_configs` (`name="optibot-default"`) with the exact verbatim System Prompt, chunking defaults (`400` / `60` words), and 4 starter prompts led by `"How do I add a YouTube video?"`, preserving any existing non-null `file_search_store_name` when `GEMINI_STORE_NAME` is unset. Zero fake articles or runs. | Runs automatically in both `api` and `main.py` startup on production (`vps70`) and standalone `docker run`. |
| `demo` | `python -m app.db.seed --mode demo` | Runs `base` plus upserts 3 sample `.md` fixtures (by deterministic negative `external_id`) and 2 deterministic demo `sync_runs` (matched by fixed `trigger_type="demo"` marker) for offline UI styling. | **Hard-blocked when `APP_ENV=production`**. Never run on `vps70` so public Task 3 logs reflect real sync jobs only. |

---

## 5. Deployment on `vps70` (Docker + Cloudflare Tunnel)

### 5.1 Standalone `Dockerfile` contract (Deliverables requirement)

Root `Dockerfile` guarantees both `docker run -e API_KEY=... <image>` and `docker run -e API_KEY=... <image> main.py` succeed and exit `0`:

- `ENTRYPOINT ["python"]` and `CMD ["main.py"]`
- `ENV DATA_DIR=/app/data`, `RUN mkdir -p /app/data/articles`, and `VOLUME ["/app/data"]`
- `app/config.py` resolves `GEMINI_API_KEY`, `GOOGLE_API_KEY`, or `API_KEY` (`AliasChoices`) and passes `api_key=...` explicitly into `genai.Client(api_key=...)`.
- When `DATABASE_URL` is omitted, `main.py` runs migrations + `seed_base()` against `/app/data/state.db`, writes `<slug>.md` to `/app/data/articles`, bootstraps the Gemini File Search Store, syncs the delta, logs counts, and exits `0`.

### 5.2 `docker-compose.yml` topology on `vps70`

| Service | Build / Image | Runtime configuration |
| :--- | :--- | :--- |
| `db` | `postgres:16-alpine` | Volume `pg_data`, `POSTGRES_PASSWORD` from `.env`, healthcheck `pg_isready`. Binds to `127.0.0.1:5432`. |
| `gemini-ssh` | `deploy/Dockerfile.ssh` | The [Compose override](deploy/compose.gemini.yml) forwards Gemini requests through `GEMINI_SSH_HOST`. Both `api` and `job` wait for healthy `db` and `gemini-ssh` services. |
| `api` | `backend/Dockerfile.api` (Node 22 and Python 3.12) | Runs migrations and seeds the base configuration. One Uvicorn worker serves the API and `frontend/dist` on host address `127.0.0.1:18070`. |
| `job` | `Dockerfile` (`job` profile) | Runs `python main.py --trigger cron` once. Shares the `articles_data` volume with `api`. |
| `cloudflared` | `cloudflare/cloudflared:2025.11.1` | The host runs the connector under systemd. Keep the Compose `tunnel` profile disabled on `vps70`. |

### 5.3 Daily cron schedule and security controls

- Follow the [VPS setup](docs/architecture.md) to install the SSH override as `/opt/orbit-echo/docker-compose.override.yml`. Run `mkdir -p /opt/orbit-echo/logs` before installing [deploy/cron](deploy/cron) as `/etc/cron.d/orbit-echo`. The host runs the job daily at 09:00 in `Asia/Ho_Chi_Minh` (02:00 UTC). Compose loads both files from `/opt/orbit-echo`. [Logrotate](deploy/logrotate) keeps 14 daily logs.
- A missing Gemini key makes the scheduled sync record a failed run and exit with code 1. Use `docker compose run --rm -T job main.py --prepare` to stage Markdown explicitly.
- `GET /api/sync/runs/latest/log` returns the latest completed non-demo run and up to five completed cron summaries. Each summary includes the article and chunk counts. The response uses `text/plain` and `Cache-Control: no-store`.
- **Public tunnel security:**
  - `POST /api/chat`: rate-limited per client using `CF-Connecting-IP` (fallback `request.client.host` in local dev) with `--workers 1` (`20 req/min/IP`), plus a global daily cap (`200 req/day`). Pydantic strictly validates `message` (`<= 1000` chars), `history` (`<= 6` turns, `role: Literal["user", "model"]`, per-turn `content <= 2000` chars), and total request text `<= 8000` chars.
  - `POST /api/sync/trigger`: returns `202 Accepted` with `{"run_id": ...}` via FastAPI `BackgroundTasks` (never blocks past Cloudflare's 100s timeout) and `409 Conflict` when locked. Protected by `X-Admin-Key` verified with `hmac.compare_digest` (fails closed with `503` when `ADMIN_API_KEY` is unset).
  - Never expose `ADMIN_API_KEY` via `VITE_*` env vars in the frontend bundle. If the UI shows a `[Run Delta Sync]` button, prompt for the admin key in an in-memory modal (never persisted in build output).
  - `.env.sample` lists `API_KEY` / `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_STORE_NAME`, `DATABASE_URL`, `POSTGRES_PASSWORD`, `ADMIN_API_KEY`, `CLOUDFLARE_TUNNEL_TOKEN`, `APP_ENV`, and `MAX_ARTICLES` with zero real secrets.

---

## 6. Monorepo layout and REST API contract

### 6.1 Directory layout

```text
<cryptic-repo-name>/                # Example: orbit-echo (no "optisigns" anywhere)
├── main.py                         # Daily job entrypoint (exits 0)
├── Dockerfile                      # Standalone daily job (ENTRYPOINT python, CMD main.py)
├── docker-compose.yml              # db + api + job, optional Cloudflare tunnel
├── .env.sample                     # Template env vars, zero secrets
├── README.md                       # Strictly <= 1 page (all 5 PDF items)
├── docs/
│   └── architecture.md             # Extra-credit fullstack & deployment details
├── data/                           # Gitignored local volume (articles/*.md, state.db)
├── backend/
│   ├── pyproject.toml
│   ├── Dockerfile.api              # Multi-stage: build frontend/dist + FastAPI runtime
│   ├── alembic.ini
│   ├── alembic/
│   │   ├── env.py                  # render_as_batch on SQLite
│   │   ├── script.py.mako          # includes import sqlmodel
│   │   └── versions/
│   │       ├── 0001_initial_schema.py
│   │       ├── 0002_pending_document_deletes.py
│   │       ├── 0003_article_chunks.py
│   │       ├── 0004_pending_chunk_uploads.py
│   │       ├── 0005_article_chunk_parts.py
│   │       └── 0006_pending_markdown_writes.py
│   └── app/
│       ├── config.py               # AliasChoices(GEMINI_API_KEY, GOOGLE_API_KEY, API_KEY)
│       ├── api/
│       │   ├── main.py             # FastAPI app, CF-Connecting-IP limiter, SPA static mount
│       │   └── routes/
│       │       ├── health.py
│       │       ├── sync.py         # Latest log, run history and manual trigger
│       │       ├── articles.py
│       │       └── chat.py         # Stateless POST /api/chat
│       ├── db/
│       │   ├── session.py          # Postgres + SQLite WAL/FK pragmas + advisory/file locks
│       │   ├── models.py           # SQLModel tables
│       │   ├── seed.py             # --mode base | demo (blocked in production)
│       │   └── fixtures/           # 3 sample .md files for local demo mode only
│       └── services/
│           ├── scraper.py          # Zendesk paginated client + YouTube coverage merge
│           ├── cleaner.py          # Pre-strip DOM + markdownify + canonical URL + SHA-256
│           ├── gemini_store.py     # Split Markdown, list documents and verify uploads
│           ├── assistant.py        # File Search answers and citation validation
│           └── sync_pipeline.py    # Reconcile uploads, publish versions and record counts
├── frontend/
│   ├── package.json
│   ├── vite.config.ts
│   └── src/
│       ├── App.tsx
│       ├── api/
│       └── components/
│           ├── layout/             # Sidebar, Dialog
│           ├── guide/              # GuideCenter, Guide and tour definitions
│           ├── markdown/           # MarkdownRenderer, CodeBlock, CopyButton
│           ├── chat/               # OptiBotChatView and browser history
│           ├── kb/                 # ArticleInspector (Rendered | Raw .md)
│           └── sync/               # SyncLogs and manual sync dialog
└── tests/
    ├── test_cleaner.py             # Nav/ads stripping, headings, code blocks, relative links
    ├── test_db_migrations.py       # Alembic upgrade + seed_base/demo idempotency on SQLite
    ├── test_delta_sync.py          # Added/updated/skipped, failed retry, atomic swap, reconcile
    ├── test_gemini_store.py        # Mock google-genai upload, chunking_config, force=True delete
    └── test_api.py                 # Public log route order, redaction, rate limit, X-Admin-Key
```

### 6.2 REST API contract

| Method and path | Access | Response |
| :--- | :--- | :--- |
| `GET /api/health` | Public | `database`, `store_configured` and `chat_ready`. Chat needs a key, a configured store and a synced article in that store. |
| `GET /api/config/assistant` | Public | `model_name`, `max_tokens_per_chunk`, `max_overlap_tokens`, `starter_prompts`, `article_count` and `chat_ready`. The system prompt stays on the backend. |
| `POST /api/chat` | Limits in section 5.3 | Accepts `message` and optional `history`. Returns `content_markdown` and up to three `citations` with `url`, `slug` and `title`. Blocked replies carry `status: "unverified"` with empty content and citations. With `Accept: text/event-stream`, only cited answers emit `verified` and `delta`. Other results arrive in `done`. Failures emit `error`. |
| `GET /api/articles` | Public | Filters titles and sections by `q` and sync state by `status`. Returns article summaries with `chunk_count` and `chunks_verified`. |
| `GET /api/articles/{slug}` | Public | Article details including `markdown_content`, `content_hash`, `chunk_count` and `source_url`. The response excludes `remote_file_id`. |
| `GET /api/sync/runs` | Public | Up to 100 recent runs with status, counts and redacted logs, newest first. |
| `GET /api/sync/runs/latest/log` | Public | Redacted plain text with up to five completed cron summaries and the latest completed non-demo run, including failures. |
| `GET /api/sync/runs/{run_id}` | Public | One run with redacted `log_output`, `error_message` and per-article `sync_run_items`. |
| `POST /api/sync/trigger` | `X-Admin-Key` | Returns `202` and `run_id`, `409` if busy, `403` for an invalid key or `503` if a required key is missing. |

---

## 7. Markdown-first UI layout design

### Current workspace

The top bar's **Guide** opens the OptiBot guide center. It offers tours of the workspace, chat, Knowledge Base and Sync Logs. The browser saves completed tours in `localStorage` under `optibot.guide.v1`. [Tour definitions](frontend/src/components/guide/tours.ts)

- **Chat** saves cited answers and approved conversational replies from `done`. It shows a retry option for blocked replies and excludes them from conversation history. Stop and connection errors discard the partial response. Select a citation to open the article in Knowledge Base.
- **Knowledge Base** shows a verified count when the article is synced and all part numbers from 1 to `chunk_count` are present. The list labels other counts as estimates. A filtered total is an estimate if it includes an unverified positive count.
- **Sync Logs** shows the selected run's counts and delta items. The copy button always links to the latest completed non-demo run. Older estimated counts retain their label.

### 7.1 Original visual design and wireframes

- **Theme:** Clean light SaaS matching OptiSigns dashboard and widget.
- **Colors:** Primary Opti Emerald `#00A86B` (hover `#059669`, soft tint `#ECFDF5`), canvas `#F8FAFC`, surface `#FFFFFF`, border `#E2E8F0`, primary text `#0F172A`, muted text `#475569`.
- **Delta badges:** `Added/Synced` `#059669`, `Updated` `#D97706`, `Skipped` `#64748B`, `Failed` `#DC2626`.
- **Typography:** `Inter` for UI and rendered Markdown prose; `JetBrains Mono` for `<slug>.md`, SHA-256 hashes, code blocks, and terminal sync logs.

### 7.2 Original three-tab proposal

To stay inside 8 hours while preserving the authentic OptiBot look from PDF page 2, Chat Studio and the OptiSigns Floating Widget share **one component** (`OptiBotChatView`) with a single layout toggle (`Wide` vs `Widget 380x580`). Clicking any citation jumps directly to Tab 2 on that article (no separate slide-over drawer).

#### Tab 1: OptiBot Chat (demonstrates Task 2)

```text
+---------------------------------------------------------------------------------------------------+
| OptiBot Mini-Clone   | [Chat]  [Knowledge Base (35)]  [Sync Logs] | [Synced 2h ago] [Widget View] |
+---------------------------------------------------------------------------------------------------+
|  +---------------------------------------------------------------------------------------------+  |
|  | Contact Support Team   | OptiBot Guardrails: Docs-only · <= 5 bullets · <= 3 URLs           |  |
|  | Have a problem? Call our Houston team: (832) 410-8132 · support@optisigns.com               |  |
|  +---------------------------------------------------------------------------------------------+  |
|  | [Bot] Hi, I am OptiBot. Ask about OptiSigns features like "YouTube video" or "caching".     |  |
|  |       Quick questions: [How do I add a YouTube video?] [Getting Started] [Split Screens]    |  |
|  |                                                                                             |  |
|  | [User] How do I add a YouTube video?                                                        |  |
|  |                                                                                             |  |
|  | [Bot]  To add a YouTube video in OptiSigns:                                                 |  |
|  |        - Go to **Files/Assets**, click **Apps**, and choose **YouTube**.                    |  |
|  |        - Paste the YouTube video or playlist link into the URL field.                       |  |
|  |        - Set optional playback options (captions, mute, start time).                        |  |
|  |        - Click **Save** and assign the asset to a screen or playlist.                       |  |
|  |                                                                                             |  |
|  |        Citations (up to 3 verified sources):                                                |  |
|  |        [MD] Article URL: https://support.optisigns.com/hc/en-us/articles/...  [Inspect .md] |  |
|  +---------------------------------------------------------------------------------------------+  |
|  | Type your message here... (max 1000 chars)                                       [Clear][>] |  |
|  +---------------------------------------------------------------------------------------------+  |
```

- Toggling `[Widget View]` switches the outer card to a `380px x 580px` bottom-right OptiBot panel mirroring the screenshot on PDF page 2, reusing the exact same message list and input state.
- Citation cards display the literal **`Article URL: https://...`** string visibly so any screenshot taken from the app satisfies the Deliverables checklist (`with cited URLs`).

#### Tab 2: Knowledge Base Markdown inspector (demonstrates Task 1, 25 pts)

```text
+--------------------------------------+------------------------------------------------------------+
| Search articles... [Filter: All v]   | How to Use YouTube App with OptiSigns                      |
| 35 articles · 214 est. chunks        | file: 360016247974-how-to-use-youtube.md · sha256: 8f3a91  |
+--------------------------------------+------------------------------------------------------------+
| > [SYNCED]  How to Use YouTube App   | [ Rendered ]  [ Raw .md ]                  [Open Source ->]|
|             6 est. chunks            +------------------------------------------------------------+
| ------------------------------------ |                                                            |
|   [SYNCED]  Getting Started Guide    |  # How to Use YouTube App with OptiSigns                   |
|             9 est. chunks            |                                                            |
| ------------------------------------ |  Article URL: https://support.optisigns.com/hc/en-us/...   |
|   [SYNCED]  Split Screens & Zones    |                                                            |
|             7 est. chunks · updated  |  ## Prerequisites                                          |
| ------------------------------------ |  - Active OptiSigns account ([portal](/hc/en-us/...))      |
|   [SYNCED]  How Caching Works        |                                                            |
|             5 est. chunks            |  ```json                                                   |
|                                      |  { "assetType": "youtube", "autoplay": true }              |
|                                      |  ```                                                       |
+--------------------------------------+------------------------------------------------------------+
```

#### Tab 3: Daily sync and delta logs (demonstrates Task 3, 15 pts)

```text
+------------------------+------------------------+------------------------+------------------------+
| Articles Fetched       | Delta Uploaded         | Skipped (Unchanged)    | Est. Chunks Embedded   |
| 35                     | 5  (+2 Added, ~3 Upd)  | 30                     | 214                    |
+------------------------+------------------------+------------------------+------------------------+
| Daily Cron: 09:00 ICT (02:00 UTC)            [Copy Public Log URL]            [Run Delta Sync]    |
+-----------------------------------------+---------------------------------------------------------+
| Run History                             | Run #12 Log Output (2026-12-18 02:00:04 UTC · Exit 0)   |
|  #12  CRON   Success   +2  ~3  =30      | ------------------------------------------------------- |
|  #11  CRON   Success   +0  ~1  =33      | Articles fetched: 35 | Added: 2 | Updated: 3            |
|  #10  CLI    Success   +35 ~0  =0       | Skipped: 30 | Uploaded: 5 | Est. chunks embedded: 31    |
|                                         |                                                         |
|                                         | Delta Items:                                            |
|                                         |  [ADDED]   new-playlist-schedule.md    (sha: 4a1b9e)    |
|                                         |  [UPDATED] how-to-use-youtube-app.md   (sha: 8f3a91)    |
|                                         |  [SKIPPED] getting-started-guide.md    (unchanged)      |
+-----------------------------------------+---------------------------------------------------------+
```

### 7.3 Markdown rendering and XSS security rules

| Element | Frontend rule (`MarkdownRenderer.tsx` and `OptiBotChatView.tsx`) |
| :--- | :--- |
| Raw HTML | `react-markdown` skips raw HTML with `skipHtml`. |
| Rehype plugin order | Enforce exact order `rehypePlugins={[rehypeSanitize, rehypeHighlight]}` so HTML is sanitized before syntax classes (`hljs-*`) are injected. |
| Relative links | Resolve only when `href.startsWith("/") && !href.startsWith("//")` (blocks protocol-relative `//evil.com`) to `https://support.optisigns.com${href}` with `target="_blank" rel="noopener noreferrer"`. Keep relative links untouched in the raw `.md` file. |
| Citation URLs (`Article URL:`) | Only HTTPS links to `support.optisigns.com` and `optisigns.com` pass source validation. **Inspect .md** opens the article by slug. |
| Fenced code blocks | Syntax highlight via `rehype-highlight` with language label and a `Copy` button. |

---

## 8. Original eight-hour phased execution plan

| Phase | Budget | Deliverable and verification gate | Checkpoints and points |
| :--- | :--- | :--- | :--- |
| **Pre-flight: Task 0 warm-up** | 15 min | Create free `optisigns.com` trial, test real OptiBot, create `aistudio.google.com` API key, and verify `.md` upload with a 1-file Gemini File Search smoke test. | **[ASK USER: CP-1]** Eliminates API surprises early. |
| **Phase 1: Core pipeline + public log link (Hard Cut-Line)** | 4h 30m | 4 `SQLModel` tables + portable `Alembic` migration + `seed --mode base` -> Zendesk scraper + cleaner saving `{DATA_DIR}/articles/<slug>.md` (guaranteed >= 30 articles + YouTube guide) -> Gemini File Search uploader (`chunking_config` + `custom_metadata` + atomic upload-then-delete with `force=True` + reconcile) -> `assistant.py` CLI (`python -m app.services.assistant "How do I add a YouTube video?"`) -> `main.py` + standalone root `Dockerfile` (`docker run -e API_KEY=... main.py` exits `0`) -> minimal FastAPI `/api/health` + `/api/sync/runs/latest/log` + `vps70` Compose + `cloudflared` + `crontab` -> Task 2 sanity check screenshots -> `pytest` suite. | **[ASK USER: CP-2]** Locks **75/75 points** before any UI work. |
| **Phase 2: Extra-credit Fullstack Markdown UI** | 2h 15m | Add `POST /api/chat`, `GET /api/articles`, `GET /api/sync/runs`, `POST /api/sync/trigger` -> build 3-tab React Markdown UI (`OptiBotChatView` with `Wide`/`Widget` toggle, `ArticleInspector`, `SyncLogs`) -> bundle `frontend/dist` in `Dockerfile.api` -> verify live through `cloudflared`. | **[ASK USER: CP-3]** Strong Fullstack extra credit without risking core score. |
| **Phase 3: Deliverables and submission** | 1h 00m | Cover setup, local Docker usage, chunking, public logs and screenshots with cited URLs in `README.md`. Include deployment details in [the VPS guide](docs/architecture.md). Verify `.env.sample`, repository naming and commits. Record the demo video. | **[ASK USER: CP-4]** Submission links and repository. |

---

## 9. Original user input and secret checkpoints

> [!CAUTION]
> **Model handling rules for secrets and external actions**
> 1. Never invent, guess, print, log, or commit real secrets, API keys, tokens, or passwords.
> 2. Store real secrets only in gitignored `.env` files on local dev or `vps70`. Keep only placeholders in `.env.sample` and `docker-compose.yml`.
> 3. Always pause and ask the user at the checkpoints below before executing live API calls, deploying to `vps70`, creating remote repositories, or pushing commits. If a secret is not ready yet at `CP-1`, proceed with offline scaffolding, mocked `pytest` tests, and local `--mode demo` first, then ask again before live verification.

| Checkpoint | Trigger step | Exact inputs the model must ask the user for | If not ready yet |
| :--- | :--- | :--- | :--- |
| **CP-1 (Pre-flight / Live Gemini Smoke Test)** | Before running the 1-file Gemini File Search upload or first live `main.py` sync | 1. Confirm `GEMINI_API_KEY` (or `API_KEY`) from `aistudio.google.com` is placed in local `.env` (prefer user editing `.env` directly over pasting raw secrets in chat).<br>2. Optional `GEMINI_STORE_NAME` if reusing an existing File Search Store (leave blank to auto-create `optibot-kb-store`).<br>3. Confirm Task 0 warm-up on free `optisigns.com` trial is complete. | Build Phase 1 code, Alembic migrations, `seed --mode base`, and mocked `pytest` suite offline; pause before live Gemini upload. |
| **CP-2 (Phase 1 Deployment on `vps70`)** | Before deploying Docker Compose, Cloudflare Tunnel, and `crontab` on `vps70` | 1. The host's Cloudflare connector maps the public HTTPS hostname to `http://127.0.0.1:18070`. The [SSH override](docs/architecture.md) uses `GEMINI_SSH_HOST`.<br>2. `POSTGRES_PASSWORD` and `ADMIN_API_KEY` (or ask permission for the model to generate strong random values into `vps70`'s `.env`).<br>3. Deployment confirmation and `vps70` SSH access (or confirm whether the user will run `docker compose up -d` and install `crontab` manually on `vps70`). | Verify standalone `docker build` + `docker run -e API_KEY=... <image> main.py` locally and generate exact copy-paste deploy commands for `vps70`. |
| **CP-3 (Phase 2 Live UI & Sanity Check)** | Before locking screenshots for `README.md` | 1. Confirm the live `POST /api/chat` answer and citations for `"How do I add a YouTube video?"` (both CLI output and React UI) match expectations.<br>2. If testing `[Run Delta Sync]` from the UI, remind the user to enter `ADMIN_API_KEY` in the in-memory modal (never set `VITE_*`). | Keep Phase 1 CLI + `documents.list` screenshots as fallback deliverable. |
| **CP-4 (Phase 3 Repo & Submission)** | Before creating/pushing GitHub repo and finalizing submission links | 1. Chosen cryptic GitHub repository name (for example `orbit-echo` or `pulse-index`; verify no `optisigns` in name, description, or topics) and remote URL.<br>2. Explicit confirmation before `git commit` / `git push`.<br>3. Demo video URL (per recruitment email) if embedding or referencing it in submission notes. | Leave changes uncommitted locally and output the final verification checklist. |
