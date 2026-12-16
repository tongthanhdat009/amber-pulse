# Amber Pulse

[OptiBot](https://optibot.jadt.io.vn) answers questions using the OptiSigns Help Center. [Daily job logs](https://optibot.jadt.io.vn/api/sync/runs/latest/log) · [Deployment guide](docs/architecture.md)

## Run locally

1. Use Python 3.12 in a virtual environment and Node 22. Run `pip install -e "./backend[test]"`.
2. Copy `.env.sample` to `.env` and set `GEMINI_API_KEY`. Production uses PostgreSQL 16. Set `DATABASE_URL` to a `postgresql+psycopg://` URL or leave it empty for standalone SQLite.
3. Run `python main.py` to index the articles or `python main.py --prepare` for Markdown only.
4. Run `npm --prefix frontend ci`, then `npm --prefix frontend run build` and `uvicorn app.api.main:app`. Open [OptiBot locally](http://127.0.0.1:8000). Run `pytest tests` for offline tests.

## Run the worker once

Export `API_KEY` in your shell. The volume keeps the article hashes and Gemini store ID between runs.

```sh
docker build -t amber-pulse .
docker run --rm -v amber-data:/app/data -e API_KEY amber-pulse main.py
```

The first run selects 50 recently updated articles including the YouTube guide. Every day at 09:00 Vietnam time (02:00 UTC), the worker checks known articles and discovers additions and edits since the last successful run started. It compares SHA-256 hashes and uploads changed Markdown through the Gemini File Search API.

Windows of 400 words overlap by 60 to keep context across boundaries. Gemini reports active documents and bytes. Logs estimate chunks from whitespace-separated words, counting one for 1–400 words and `ceil((words - 60) / 340)` above 400.

## How do I add a YouTube video?

[OptiBot queries File Search directly](docs/optibot-youtube.jpg). In Google AI Studio, I manually supplied the relevant Markdown and URL from the article File Search found as the result of the Playground’s `searchOptiSignsDocs` function call.

![Google AI Studio answer with a citation to the OptiSigns YouTube guide](docs/ai-studio-youtube.jpg)
