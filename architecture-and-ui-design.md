# Fullstack architecture and Markdown UI design (OptiBot Mini-Clone)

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
    SCR --> DISK["Local Markdown files (data/articles/*.md)"]
    DISK --> DELTA["SHA-256 delta detector"]
    DELTA --> DB[("PostgreSQL 16 (pg_data) or SQLite fallback")]
    DELTA -->|"Added or updated only"| GFS["Gemini File Search Store (google-genai)"]
    CRON["vps70 host crontab (flock + docker compose run --rm -T job)"] --> SCR
    API["FastAPI backend + built React SPA"] <--> DB
    API <-->|"interactions.create + file_search"| GFS
    CF["Cloudflare Tunnel (cloudflared)"] <--> API
    USER["Reviewer or user (HTTPS)"] <--> CF
```

**Why this topology fits an 8-hour take-home**
- Single Python 3.12 codebase shares `SQLModel` tables, `Alembic` migrations, scraper/cleaner logic, Gemini store client, and `pytest` fixtures between `main.py` and FastAPI.
- Production on `vps70` stores state in PostgreSQL 16 with a named volume `pg_data`. Standalone grader runs via `docker run -e API_KEY=... <image> main.py` without `DATABASE_URL` fall back automatically to SQLite at `/app/data/state.db` and still exit `0`.
- Cloudflare Tunnel (`cloudflared`) publishes HTTPS access to both the public job log endpoint (`/api/sync/runs/latest/log`) and the live React demo without opening host ports on `vps70`.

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
| AI and vector store | `google-genai>=2.0.0` (Google Gemini) | Uses persistent `file_search_stores` (`models/gemini-embedding-001`), `upload_to_file_search_store` with `chunking_config`, `documents.delete(..., config={"force": True})`, and `interactions.create` (`file_search` tool). |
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

Store and assert this exact 5-line string in `assistant_configs.system_prompt` and pass it in `system_instruction` on every Gemini call (never concatenate into user messages):

```text
You are OptiBot, the customer-support bot for OptiSigns.com.
• Tone: helpful, factual, concise.
• Only answer using the uploaded docs.
• Max 5 bullet points; else link to the doc.
• Cite up to 3 "Article URL:" lines per reply.
```

### 3.2 Zendesk scraping, cleaning, and disk persistence (Task 1)

1. **Deterministic pagination and YouTube guarantee:** Query `GET https://support.optisigns.com/api/v2/help_center/en-us/articles.json?per_page=100&include=sections&sort_by=created_at&sort_order=asc`, following `next_page` with `30s` timeout and exponential retry on HTTP `429` (`Retry-After`) and `5xx`. Skip entries where `draft=True` or `body` is null/empty. Map `section_id` to `section_name` from the sideloaded `sections` array.
2. **Minimum volume and sanity-check coverage:** Collect at least 30 published articles (default cap `MAX_ARTICLES=50`, or `0` for all articles). If the cap excludes the YouTube guide, run one targeted query (`/api/v2/help_center/articles/search.json?query=youtube&locale=en-us`, reading the `"results"` array) and merge matching published articles so the Task 2 question `"How do I add a YouTube video?"` always has ground-truth docs.
3. **Pre-conversion DOM cleanup:** Parse `article["body"]` with BeautifulSoup and decompose `<script>`, `<style>`, `<iframe>`, `<noscript>`, `<svg>`, nav/breadcrumb/ad elements, and HTML comments before calling `markdownify`. Demote any body `<h1>` to `<h2>` so the document keeps one top-level heading. Configure `markdownify` with `code_language_callback` to preserve fenced code languages and keep relative links (`/hc/en-us/...`) unmodified inside the `.md` file.
4. **Canonical URL and physical `<slug>.md` files:** Use Zendesk's authoritative `article["html_url"]` (never synthesize URLs). Generate an ASCII-safe unique filename `<external_id>-<ascii-slug>.md` (capped to safe length) and write each cleaned article to `{DATA_DIR}/articles/<slug>.md` (overridable via `ARTICLES_DIR`) with UTF-8 LF normalization:
   ```markdown
   # <Article Title>

   Article URL: <article.html_url>

   <cleaned_markdown_body>
   ```
5. **Change detection key:** Compute `SHA-256` strictly over the final normalized UTF-8 LF `.md` text. Store `zendesk_updated_at` as audit metadata only so non-content Zendesk edits do not cause unnecessary re-uploads.

### 3.3 Gemini File Search upload, chunking, citations, and Task 2 AI Studio compliance

1. **Pinned SDK and models:** Pin `google-genai>=2.0.0`. Use `GEMINI_MODEL=gemini-4-hydrogen` (or `gemini-3.8-flash`, both Free Tier and File Search supported; avoid deprecated `gemini-2.5-flash`). Create stores with text embedding model `models/gemini-embedding-001` (immutable once created; cheaper than multimodal `gemini-embedding-2` because uploads are pure text Markdown).
2. **Automatic store bootstrap:** Resolve the target store in strict order:
   1. `GEMINI_STORE_NAME` env var if set.
   2. `assistant_configs.file_search_store_name` in DB.
   3. `client.file_search_stores.list()` matching deterministic `display_name="optibot-kb-store"`.
   4. `client.file_search_stores.create(config={"display_name": "optibot-kb-store", "embedding_model": "models/gemini-embedding-001"})`, then persist `store.name` to DB and log it.
3. **Chunking strategy and honest chunk logging:** Pass `chunking_config={"white_space_config": {"max_tokens_per_chunk": 400, "max_overlap_tokens": 60}}` to `upload_to_file_search_store` (in Gemini's schema, `white_space_config` counts whitespace-delimited words with a 512-word hard cap). Because Gemini's `UploadToFileSearchStoreResponse` returns only `parent`, `documentName`, `mimeType`, and `sizeBytes` (no chunk count field exists in `Document` or `OperationMetadata`), compute a deterministic local chunk count matching the exact window (`words = len(md.split())`; `0` if `0`, `1` if `words <= 400`, else `ceil((words - 60) / 340)`). Log `Files embedded: N`, `Estimated chunks embedded: M`, and authoritative `sizeBytes` / `activeDocumentsCount`, and explain the formula and 512-word unit transparently in `README.md`.
4. **Upload compatibility and `custom_metadata`:** Upload the ASCII-named `<slug>.md` file path without forcing `mime_type="text/markdown"` (verify `.md` acceptance in a 1-file live smoke test; if rejected, pass `config={"mime_type": "text/plain", ...}` directly to `upload_to_file_search_store`, or use `files.upload(file=..., config={"mime_type": "text/plain"})` + `file_search_stores.import_file` forwarding `chunking_config` and `custom_metadata`). Attach `custom_metadata`:
   - `{"key": "source_url", "string_value": html_url}`
   - `{"key": "slug", "string_value": slug}`
   - `{"key": "title", "string_value": title}`
   - `{"key": "external_id", "string_value": str(external_id)}`
   - `{"key": "content_hash", "string_value": content_hash}`
5. **Dual-channel citations (fixes Chunk 2+ URL omission):** Query via `client.interactions.create(model=..., store=False, system_instruction=VERBATIM_PROMPT, input=step_history, generation_config={"thinking_level": "low"}, tools=[{"type": "file_search", "file_search_store_names": [store_name]}])` inside a sync FastAPI `def` route (or `asyncio.to_thread`) so Uvicorn's event loop stays non-blocking and chat latency stays well under Cloudflare's 100s timeout. Format stateless multi-turn `step_history` using the May 2026 `Step` schema (`{"type": "user_input", "content": [{"type": "text", "text": ...}]}` and `{"type": "model_output", "content": [{"type": "text", "text": ...}]}`). Parse replies from `interaction.steps` (`step.type == "model_output"` -> `content.type == "text"`). Because Chunk 2+ of long articles no longer contains line 3's `Article URL:`, extract ground-truth URLs from `FileCitation.custom_metadata` on response annotations (falling back to local `articles` DB lookup by `file_name`), merge and deduplicate against any `Article URL:` lines in the model text, validate every URL against `https://support.optisigns.com` / `optisigns.com`, cap at 3 unique URLs, and append missing verified `Article URL:` lines to the final Markdown reply.
6. **Task 2 Google AI Studio compliance (zero UI drag-and-drop):** Standard Google AI Studio chat UI (`aistudio.google.com`) has no native picker to attach an API-created `fileSearchStores/...` store, and manually dragging `.md` files into AI Studio violates `MANDATORY: API upload is mandatory — no UI drag-and-drop here`. Furthermore, `aistudio.google.com/logs` only persists `store=True` interaction traces on Paid Tier. Therefore:
   - Never drag-and-drop files in AI Studio UI.
   - Include `assistant.py` plus a CLI command (`python -m app.services.assistant "How do I add a YouTube video?"`) inside Phase 1 so the Task 2 sanity check runs programmatically against the API-populated `fileSearchStores/...` with the verbatim System Prompt before any UI is built.
   - Capture screenshots of the verified answer with cited `Article URL:` lines and `file_search_stores.documents.list` proof in Phase 1 (supplementing with the React OptiBot UI screenshot once Phase 2 ships, and optional `store=True` AI Studio log trace only if on Paid Tier). Add one transparent note in `README.md` explaining that Gemini File Search Stores are API-bound to honor the no-drag-and-drop rule.

### 3.4 Idempotent delta sync and crash recovery (Task 3)

1. **Cross-process locks (migrations separated from sync, Windows-safe):** Use two distinct lock keys so `api` startup never fails when restarting mid-cron sync:
   - Startup migrations: blocking `pg_advisory_lock(MIGRATION_LOCK_ID)` (with short `lock_timeout`) on PostgreSQL, or file lock `{DATA_DIR}/migrate.lock` on POSIX SQLite.
   - Sync runs: non-blocking `pg_try_advisory_lock(SYNC_LOCK_ID)` on PostgreSQL, or `{DATA_DIR}/sync.lock` on POSIX SQLite (skip file lock for `:memory:`; guard `fcntl` behind `sys.platform != "win32"` with a `threading.Lock` fallback on Windows local dev and `pytest`).
   - In `POST /api/sync/trigger`, acquire `SYNC_LOCK_ID` on a dedicated `engine.connect()` connection before returning `202 Accepted`, transfer that open connection to the background sync worker, and run `pg_advisory_unlock` + `conn.close()` inside `finally:` (and on any pre-enqueue error). An overlapping manual trigger returns `409 Conflict`; an overlapping cron run logs and exits cleanly.
2. **Pre-sync remote reconciliation:** Call `client.file_search_stores.documents.list(parent=store_name)` once at start of sync and group documents as `dict[external_id, list[Document]]`. Adopt only `STATE_ACTIVE` documents matching `content_hash` when recovering from a crash or a fresh standalone SQLite file. Queue any stale, duplicate, or `STATE_FAILED` remote documents for that `external_id` for `documents.delete(..., config={"force": True})` after the active row commits.
3. **Strict skip rule:** Mark an article `SKIPPED` only when `db_article.content_hash == new_hash and db_article.sync_status == "synced" and db_article.remote_file_id`. Previously failed uploads automatically retry on the next run.
4. **Atomic upload-then-delete swap (`UPDATED`):**
   1. Upload the new `.md` file and poll `client.operations.get(op)` with a `120s` timeout. Check `if op.error: raise ...`, read `new_doc_name = op.response.document_name`, and normalize to `f"{store_name}/documents/{new_doc_name}"` if `"/documents/" not in new_doc_name` (verified in the Pre-flight smoke test).
   2. Persist `content_hash`, `markdown_content`, `remote_file_id=new_doc_name`, `chunk_count`, and `sync_status="synced"` in DB and **commit per article** inside an isolated `try/except` (never update `content_hash` when upload fails).
   3. Delete the superseded document after DB commit via `client.file_search_stores.documents.delete(name=old_remote_file_id, config={"force": True})` (best-effort, ignore HTTP 404).
5. **Unpublished article cleanup:** Only when the Zendesk fetch completes cleanly with zero pagination errors and `MAX_ARTICLES == 0` (full corpus), delete remote docs whose `external_id` disappeared from Zendesk using `config={"force": True}`.
6. **Exact log output and secret redaction:** Redact `AIza...`, `key=...`, `postgresql://...`, and bearer tokens before persisting `sync_runs.log_output`, `sync_runs.error_message`, or `sync_run_items.detail` (never store raw stack traces in public fields). Emit to both stdout and DB:
   `Articles fetched: 35 | Added: 2 | Updated: 3 | Skipped: 30 | Uploaded: 5 | Estimated chunks embedded: 31`

---

## 4. Database schema, migrations, and seed (4 lean tables)

Cutting `chat_sessions` and `chat_messages` removes 2 tables, eliminates cross-visitor session leakage on a public URL, and keeps Phase 1 and Phase 2 inside 8 hours. Chat stays stateless on the server (`POST /api/chat` accepting up to 6 recent turns) with browser `localStorage` history.

### 4.1 Entity-relationship diagram

```mermaid
erDiagram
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
        int chunk_count "default 0, estimated"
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
        int chunks_embedded "default 0, estimated"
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
        varchar model_name "default: gemini-4-hydrogen"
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

- Use `sa.Integer` on all primary keys (required for SQLite autoincrement) and explicit `sa.Column(sa.BigInteger, unique=True, nullable=False)` on `articles.external_id` (required for 64-bit Zendesk IDs on PostgreSQL).
- Use `sa.JSON().with_variant(postgresql.JSONB(), "postgresql")` on `assistant_configs.starter_prompts` so `alembic upgrade head` works identically on PostgreSQL 16 and SQLite.
- Add `import sqlmodel` to `backend/alembic/script.py.mako` and set `render_as_batch=(dialect == "sqlite")` in `backend/alembic/env.py`.
- Revision `0001_initial_schema.py` creates all 4 tables plus indexes on `articles.external_id`, `articles.slug`, `articles.content_hash`, `sync_run_items.sync_run_id`, and `sync_runs.started_at`.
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
| `db` | `postgres:16-alpine` | Volume `pg_data`, `POSTGRES_PASSWORD` from `.env`, healthcheck `pg_isready`. No host port exposed. |
| `api` | `context: .`, `dockerfile: backend/Dockerfile.api` (multi-stage Node 22 + Python 3.12) | `depends_on: { db: { condition: service_healthy } }`. No host port exposed (reachable only over Docker bridge from `cloudflared`). Runs locked `alembic upgrade head` + `seed --mode base`, then `uvicorn app.api.main:app --host 0.0.0.0 --port 8000 --workers 1 --proxy-headers --forwarded-allow-ips="*"`. Serves compiled `frontend/dist` at `/`. `restart: unless-stopped`. |
| `job` | `context: .`, `dockerfile: Dockerfile` (`profiles: ["job"]`) | `depends_on: { db: { condition: service_healthy } }`. Runs `python main.py` once and exits `0`. Shares `ARTICLES_DIR` volume (`articles_data`) with `api` if disk inspection is needed. |
| `cloudflared` | `cloudflare/cloudflared:2025.11.1` (pinned tag) | `tunnel --no-autoupdate run --token ${CLOUDFLARE_TUNNEL_TOKEN}` routing public hostname to `http://api:8000`. `restart: unless-stopped`. |

### 5.3 Daily cron schedule and security controls

- **Host `crontab` on `vps70` (with overlap guard, timeout, non-TTY flag, and logrotate):**
  ```cron
  0 2 * * * /usr/bin/flock -n /opt/orbit-echo/sync.lock /usr/bin/timeout 900 /usr/bin/docker compose -f /opt/orbit-echo/docker-compose.yml run --rm -T job >> /opt/orbit-echo/logs/sync.log 2>&1
  ```
  Configure `/etc/logrotate.d/orbit-echo` with daily rotation and 14-day retention.
- **Public job log URL (for README Task 3):**
  - Plain text log: `https://<domain>/api/sync/runs/latest/log` (registered before `/api/sync/runs/{id}`, returns the latest finished run `status IN ('success', 'failed')` plus a short 5-run cron history header, `Content-Type: text/plain; charset=utf-8`, `Cache-Control: no-store`).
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
├── docker-compose.yml              # vps70 stack: db + api + job + cloudflared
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
│   │       └── 0001_initial_schema.py
│   └── app/
│       ├── config.py               # AliasChoices(GEMINI_API_KEY, GOOGLE_API_KEY, API_KEY)
│       ├── api/
│       │   ├── main.py             # FastAPI app, CF-Connecting-IP limiter, SPA static mount
│       │   └── routes/
│       │       ├── health.py
│       │       ├── sync.py         # /api/sync/runs/latest/log registered before /{id}
│       │       ├── articles.py
│       │       └── chat.py         # Stateless POST /api/chat
│       ├── db/
│       │   ├── session.py          # Postgres + SQLite WAL/FK pragmas + advisory/file locks
│       │   ├── models.py           # 4 SQLModel tables
│       │   ├── seed.py             # --mode base | demo (blocked in production)
│       │   └── fixtures/           # 3 sample .md files for local demo mode only
│       └── services/
│           ├── scraper.py          # Zendesk paginated client + YouTube coverage merge
│           ├── cleaner.py          # Pre-strip DOM + markdownify + canonical URL + SHA-256
│           ├── gemini_store.py     # File Search Store bootstrap, upload, atomic swap, reconcile
│           ├── assistant.py        # interactions.create + dual-channel citation extractor
│           └── sync_pipeline.py    # Locked end-to-end sync + redacted logging
├── frontend/
│   ├── package.json
│   ├── vite.config.ts
│   └── src/
│       ├── App.tsx
│       ├── api/
│       └── components/
│           ├── layout/             # AppHeader, NavTabs, SyncStatusPill
│           ├── markdown/           # MarkdownRenderer, CodeBlock, CitationList
│           ├── chat/               # OptiBotChatView (full/widget container toggle), StarterPrompts
│           ├── kb/                 # ArticleList, ArticleInspector (Rendered | Raw .md)
│           └── sync/               # SyncKpiCards, SyncRunsTable, TerminalLogPanel, AdminKeyModal
└── tests/
    ├── test_cleaner.py             # Nav/ads stripping, headings, code blocks, relative links
    ├── test_db_migrations.py       # Alembic upgrade + seed_base/demo idempotency on SQLite
    ├── test_delta_sync.py          # Added/updated/skipped, failed retry, atomic swap, reconcile
    ├── test_gemini_store.py        # Mock google-genai upload, chunking_config, force=True delete
    └── test_api.py                 # Public log route order, redaction, rate limit, X-Admin-Key
```

### 6.2 REST API contract (9 lean endpoints)

| Method and path | Auth / Guard | Purpose |
| :--- | :--- | :--- |
| `GET /api/health` | Public | Checks DB connectivity and active store configuration. |
| `GET /api/sync/runs/latest/log` | Public (`text/plain`) | **Phase 1 deliverable:** latest finished run summary + recent cron history, redacted. |
| `GET /api/config/assistant` | Public | Returns verbatim `system_prompt`, `model_name`, chunking params, `starter_prompts`, article count. |
| `POST /api/chat` | `CF-Connecting-IP` rate limit + daily cap | Stateless RAG turn (`message` <= 1000 chars, optional `history` <= 6 turns with `role: Literal["user", "model"]`, <= 2000 chars/turn, <= 8000 chars total). Returns `content_markdown` and up to 3 validated `citations`. |
| `GET /api/articles` | Public | Lists and searches scraped articles (`?q=&status=`). |
| `GET /api/articles/{slug}` | Public | Returns single article with `markdown_content`, `content_hash`, `chunk_count`, `source_url`. |
| `GET /api/sync/runs` | Public | Lists sync run history with counts and status. |
| `GET /api/sync/runs/{id}` | Public | Returns single run metadata, redacted `log_output`, and per-article `sync_run_items`. |
| `POST /api/sync/trigger` | `X-Admin-Key` (`hmac.compare_digest`) | Enqueues async background delta sync (`202 Accepted` + `run_id`, or `409 Conflict` if locked). |

---

## 7. Markdown-first UI layout design

### 7.1 Visual system (aligned with OptiSigns PDF page 2)

- **Theme:** Clean light SaaS matching OptiSigns dashboard and widget.
- **Colors:** Primary Opti Emerald `#00A86B` (hover `#059669`, soft tint `#ECFDF5`), canvas `#F8FAFC`, surface `#FFFFFF`, border `#E2E8F0`, primary text `#0F172A`, muted text `#475569`.
- **Delta badges:** `Added/Synced` `#059669`, `Updated` `#D97706`, `Skipped` `#64748B`, `Failed` `#DC2626`.
- **Typography:** `Inter` for UI and rendered Markdown prose; `JetBrains Mono` for `<slug>.md`, SHA-256 hashes, code blocks, and terminal sync logs.

### 7.2 Three focused tabs (zero duplicate components)

To stay inside 8 hours while preserving the authentic OptiBot look from PDF page 2, Chat Studio and the OptiSigns Floating Widget share **one component** (`OptiBotChatView`) with a single layout toggle (`Wide` vs `Widget 380x580`). Clicking any citation jumps directly to Tab 2 on that article (no separate slide-over drawer).

#### Tab 1: OptiBot Chat (demonstrates Task 2)

```text
+---------------------------------------------------------------------------------------------------+
| OptiBot Mini-Clone   | [Chat]  [Knowledge Base (35)]  [Sync Logs] | [Synced 2h ago] [Widget View] |
+---------------------------------------------------------------------------------------------------+
|  +---------------------------------------------------------------------------------------------+  |
|  | Contact Support Team   | OptiBot Guardrails: Docs-only · <= 5 bullets · <= 3 URLs  [Prompt] |  |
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
| Daily Cron: 02:00 UTC on vps70               [Copy Public Log URL]            [Run Delta Sync]    |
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

| Element | Frontend rule (`MarkdownRenderer.tsx` and `CitationList.tsx`) |
| :--- | :--- |
| Raw HTML | Do not install `rehype-raw`. Keep `react-markdown` raw-HTML escaping enabled. |
| Rehype plugin order | Enforce exact order `rehypePlugins={[rehypeSanitize, rehypeHighlight]}` so HTML is sanitized before syntax classes (`hljs-*`) are injected. |
| Relative links | Resolve only when `href.startsWith("/") && !href.startsWith("//")` (blocks protocol-relative `//evil.com`) to `https://support.optisigns.com${href}` with `target="_blank" rel="noopener noreferrer"`. Keep relative links untouched in the raw `.md` file. |
| Citation URLs (`Article URL:`) | Parse with the `URL` constructor on both backend and frontend. Allow only `https:` protocol and hosts `support.optisigns.com` or `optisigns.com` (reject `javascript:` or untrusted domains). Display the literal `Article URL: https://...` text inside each citation card and link its `[Inspect .md]` button to Tab 2. |
| Fenced code blocks | Syntax highlight via `rehype-highlight` with language label and a `Copy` button. |

---

## 8. Eight-hour phased execution plan

| Phase | Budget | Deliverable and verification gate | Checkpoints and points |
| :--- | :--- | :--- | :--- |
| **Pre-flight: Task 0 warm-up** | 15 min | Create free `optisigns.com` trial, test real OptiBot, create `aistudio.google.com` API key, and verify `.md` upload with a 1-file Gemini File Search smoke test. | **[ASK USER: CP-1]** Eliminates API surprises early. |
| **Phase 1: Core pipeline + public log link (Hard Cut-Line)** | 4h 30m | 4 `SQLModel` tables + portable `Alembic` migration + `seed --mode base` -> Zendesk scraper + cleaner saving `{DATA_DIR}/articles/<slug>.md` (guaranteed >= 30 articles + YouTube guide) -> Gemini File Search uploader (`chunking_config` + `custom_metadata` + atomic upload-then-delete with `force=True` + reconcile) -> `assistant.py` CLI (`python -m app.services.assistant "How do I add a YouTube video?"`) -> `main.py` + standalone root `Dockerfile` (`docker run -e API_KEY=... main.py` exits `0`) -> minimal FastAPI `/api/health` + `/api/sync/runs/latest/log` + `vps70` Compose + `cloudflared` + `crontab` -> Task 2 sanity check screenshots -> `pytest` suite. | **[ASK USER: CP-2]** Locks **75/75 points** before any UI work. |
| **Phase 2: Extra-credit Fullstack Markdown UI** | 2h 15m | Add `POST /api/chat`, `GET /api/articles`, `GET /api/sync/runs`, `POST /api/sync/trigger` -> build 3-tab React Markdown UI (`OptiBotChatView` with `Wide`/`Widget` toggle, `ArticleInspector`, `SyncLogs`) -> bundle `frontend/dist` in `Dockerfile.api` -> verify live through `cloudflared`. | **[ASK USER: CP-3]** Strong Fullstack extra credit without risking core score. |
| **Phase 3: Deliverables and submission** | 1h 00m | Write `README.md` strictly <= 1 page covering all 5 PDF items (`setup`, `how to run locally` with `docker run -e API_KEY=... main.py`, `chunking strategy` with 512-word unit and estimation formula, `public daily job logs link`, `screenshots with cited URLs`); move extra-credit architecture notes to `docs/architecture.md`; verify `.env.sample`, cryptic repo name/description/topics (no `optisigns`), clean commits; record demo video (per recruitment email). | **[ASK USER: CP-4]** Completes every PDF and email deliverable. |

---

## 9. User input and secret checkpoints for the implementing model

> [!CAUTION]
> **Model handling rules for secrets and external actions**
> 1. Never invent, guess, print, log, or commit real secrets, API keys, tokens, or passwords.
> 2. Store real secrets only in gitignored `.env` files on local dev or `vps70`. Keep only placeholders in `.env.sample` and `docker-compose.yml`.
> 3. Always pause and ask the user at the checkpoints below before executing live API calls, deploying to `vps70`, creating remote repositories, or pushing commits. If a secret is not ready yet at `CP-1`, proceed with offline scaffolding, mocked `pytest` tests, and local `--mode demo` first, then ask again before live verification.

| Checkpoint | Trigger step | Exact inputs the model must ask the user for | If not ready yet |
| :--- | :--- | :--- | :--- |
| **CP-1 (Pre-flight / Live Gemini Smoke Test)** | Before running the 1-file Gemini File Search upload or first live `main.py` sync | 1. Confirm `GEMINI_API_KEY` (or `API_KEY`) from `aistudio.google.com` is placed in local `.env` (prefer user editing `.env` directly over pasting raw secrets in chat).<br>2. Optional `GEMINI_STORE_NAME` if reusing an existing File Search Store (leave blank to auto-create `optibot-kb-store`).<br>3. Confirm Task 0 warm-up on free `optisigns.com` trial is complete. | Build Phase 1 code, Alembic migrations, `seed --mode base`, and mocked `pytest` suite offline; pause before live Gemini upload. |
| **CP-2 (Phase 1 Deployment on `vps70`)** | Before deploying Docker Compose, Cloudflare Tunnel, and `crontab` on `vps70` | 1. `CLOUDFLARE_TUNNEL_TOKEN` from Cloudflare Zero Trust Dashboard and the public HTTPS hostname mapped to `http://api:8000` (needed for README daily log URL).<br>2. `POSTGRES_PASSWORD` and `ADMIN_API_KEY` (or ask permission for the model to generate strong random values into `vps70`'s `.env`).<br>3. Deployment confirmation and `vps70` SSH access (or confirm whether the user will run `docker compose up -d` and install `crontab` manually on `vps70`). | Verify standalone `docker build` + `docker run -e API_KEY=... <image> main.py` locally and generate exact copy-paste deploy commands for `vps70`. |
| **CP-3 (Phase 2 Live UI & Sanity Check)** | Before locking screenshots for `README.md` | 1. Confirm the live `POST /api/chat` answer and citations for `"How do I add a YouTube video?"` (both CLI output and React UI) match expectations.<br>2. If testing `[Run Delta Sync]` from the UI, remind the user to enter `ADMIN_API_KEY` in the in-memory modal (never set `VITE_*`). | Keep Phase 1 CLI + `documents.list` screenshots as fallback deliverable. |
| **CP-4 (Phase 3 Repo & Submission)** | Before creating/pushing GitHub repo and finalizing submission links | 1. Chosen cryptic GitHub repository name (for example `orbit-echo` or `pulse-index`; verify no `optisigns` in name, description, or topics) and remote URL.<br>2. Explicit confirmation before `git commit` / `git push`.<br>3. Demo video URL (per recruitment email) if embedding or referencing it in submission notes. | Leave changes uncommitted locally and output the final verification checklist. |
