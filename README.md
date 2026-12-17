# Amber Pulse

[OptiBot](https://optibot.jadt.io.vn) answers questions using the OptiSigns Help Center. [Daily job logs](https://optibot.jadt.io.vn/api/sync/runs/latest/log) · [Deployment guide](docs/architecture.md) · [Trial](docs/task-0-trial.jpg) · [Original OptiBot chat](docs/task-0-question.jpg)

## Run locally

1. Use Python 3.12 in a virtual environment and Node 22.18+ or 24. Run `pip install -e "./backend[test]"`.
2. Copy `.env.sample` to `.env` and set `GEMINI_API_KEY`. Production uses PostgreSQL 16. Set `DATABASE_URL` to a `postgresql+psycopg://` URL or leave it empty for standalone SQLite.
3. Run `python main.py` to index the articles or `python main.py --prepare` for Markdown only.
4. Run `npm --prefix frontend ci`, then `npm --prefix frontend run build` and `uvicorn app.api.main:app`. Open [OptiBot locally](http://127.0.0.1:8000). Run offline tests with `pytest tests` and `npm --prefix frontend test`.

## Run the worker once

Export `API_KEY` in your shell. The volume keeps the article hashes and Gemini store ID between runs.

```sh
docker build -t amber-pulse .
docker run --rm -v amber-data:/app/data -e API_KEY amber-pulse main.py
```

The first run selects 50 articles including the YouTube guide. Daily at 09:00 Vietnam time (02:00 UTC), the worker checks known articles and discovers additions and edits since the last successful run started. It compares SHA-256 hashes and uploads changed Markdown through the Gemini File Search API.

The worker splits Markdown into 400-word windows with 60 words of overlap to preserve context. Each chunk maps to one Gemini document with the article URL and hash. Logs count source files and indexed chunks. Gemini keeps its internal vector count private. [Production logs](docs/sync-evidence.md) show 55 articles, 133 active chunks and zero uploads on the repeat run.

## How do I add a YouTube video?

[OptiBot](docs/optibot-youtube.jpg) queries Gemini File Search directly. In the AI Studio test below, the Playground called `searchOptiSignsDocs`. A Python script queried the same store, and browser automation submitted the four matching Markdown chunks as the function response. [Retrieval traces](docs/task-2-evidence.md)

![Google AI Studio answering the YouTube question in five steps and citing the OptiSigns guide](docs/ai-studio-youtube-file-search.jpg)
