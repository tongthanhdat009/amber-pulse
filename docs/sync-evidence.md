# Production sync log

The daily job starts at 02:00 UTC (09:00 in Vietnam). [Latest public log](https://optibot.jadt.io.vn/api/sync/runs/latest/log)

## Scheduled run before migration

[Run #6](https://optibot.jadt.io.vn/api/sync/runs/6) · CRON · success · 2026-12-17 02:00:05 to 02:00:14 UTC

```text
Chunking: 400 words, 60 overlap
activeDocumentsCount: 55 | sizeBytes: 291413
Articles fetched: 55 | Added: 0 | Updated: 0 | Skipped: 55 | Uploaded: 0 | Estimated chunks embedded: 0
Files embedded: 0
```

## Migration to one Gemini document per chunk

[Run #7](https://optibot.jadt.io.vn/api/sync/runs/7) · CLI · success · 2026-12-17 04:47:06 to 05:04:07 UTC

```text
Chunking: 400 words, 60 overlap
activeDocumentsCount: 133 | sizeBytes: 325732
Articles fetched: 55 | Added: 0 | Updated: 29 | Skipped: 26 | Uploaded: 29 | Chunks embedded: 107
Files embedded: 29
```

## Repeat run on unchanged articles

[Run #8](https://optibot.jadt.io.vn/api/sync/runs/8) · CLI · success · 2026-12-17 05:04:16 to 05:04:29 UTC

```text
Chunking: 400 words, 60 overlap
activeDocumentsCount: 133 | sizeBytes: 325732
Articles fetched: 55 | Added: 0 | Updated: 0 | Skipped: 55 | Uploaded: 0 | Chunks embedded: 0
Files embedded: 0
```

Run #7 split 29 articles into 107 chunks and reused 26 single-document articles. All 133 published chunk IDs matched active Gemini documents. The 55 Markdown files matched the SHA-256 hashes in PostgreSQL. The YouTube guide spans four chunks.

## Chunk positions after schema upgrade 0005

[Run #10](https://optibot.jadt.io.vn/api/sync/runs/10) restored chunk positions from Gemini metadata. [Run #11](https://optibot.jadt.io.vn/api/sync/runs/11) repeated the sync after the API restart. Both CLI runs skipped all 55 unchanged articles and uploaded zero files. A separate check matched all 133 document IDs to their article and one-based position in PostgreSQL. No uploads or deletions were pending.
