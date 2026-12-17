# Amber Pulse

[OptiBot](https://optibot.jadt.io.vn) answers questions using the OptiSigns Help Center.<br>
[Daily logs](https://optibot.jadt.io.vn/api/sync/runs/latest/log) · [Deployment guide](docs/architecture.md) · [Trial](docs/task-0-trial.jpg) · [Original OptiBot chat](docs/task-0-question.jpg)

**Local setup.** Use a Python 3.12 virtual environment and Node 22.18+ or 24.

1. Run `pip install -e "./backend[test]"`. Copy `.env.sample` to `.env` and set `GEMINI_API_KEY`.
2. Leave `DATABASE_URL` blank for SQLite or use a `postgresql+psycopg://` URL for PostgreSQL 16.
3. Run `python main.py` to index articles or `python main.py --prepare` for Markdown only.
4. Run `npm --prefix frontend ci`, then `npm --prefix frontend run build`.
5. Start `uvicorn app.api.main:app` and open [127.0.0.1:8000](http://127.0.0.1:8000).
6. Run offline tests with `pytest tests` and `npm --prefix frontend test`.

**Run once in Docker.** Export `API_KEY` in your shell. The volume keeps hashes and the store ID.

```sh
docker build -t amber-pulse .
docker run --rm -v amber-data:/app/data -e API_KEY amber-pulse main.py
```

Sync starts with 50 articles, including the YouTube guide. Daily at 02:00 UTC (09:00 in Vietnam), the job checks SHA-256 hashes and uploads new or changed Markdown to Gemini File Search.

The worker splits Markdown into 400-word chunks with a 60-word overlap to preserve context. It stores each chunk as one document with the source URL and hash. [Production logs](docs/sync-evidence.md) show 55 articles, 133 active chunks and zero uploads on the repeat run. Gemini keeps its vector count private.

**How do I add a YouTube video?** [OptiBot](docs/optibot-youtube.jpg) queries File Search directly. Google AI Studio called `searchOptiSignsDocs`. A Python script retrieved four chunks from the same store. Browser automation submitted them as the function response. [Retrieval traces](docs/task-2-evidence.md)

[![Google AI Studio answering the YouTube question in five steps and citing the OptiSigns guide](docs/ai-studio-youtube-file-search.jpg)](docs/ai-studio-youtube-file-search.jpg)
