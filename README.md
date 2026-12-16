# Amber Pulse

[OptiBot](https://optibot.jadt.io.vn) answers questions from the OptiSigns Help Center. The daily worker cleans 50 articles by default, including the YouTube guide.

## Run locally

1. Install Python 3.12 and Node 22. Run `pip install -e "./backend[test]"` in a virtual environment.
2. Copy `.env.sample` to `.env` and set `GEMINI_API_KEY`. Leave `DATABASE_URL` empty for SQLite.
3. Run `python main.py` to migrate, seed and index. Use `python main.py --prepare` for Markdown only.
4. Run `python -m app.services.assistant "How do I add a YouTube video?"` to inspect citations and indexed documents.
5. Run `npm --prefix frontend ci`, then `npm --prefix frontend run build` and `uvicorn app.api.main:app`. Open [the workspace](http://127.0.0.1:8000). Run `pytest tests` for offline checks.

## Run the worker in Docker

Export `API_KEY` in your shell. Both commands run once. The named volume keeps local state.

```sh
docker build -t amber-pulse .
docker run --rm -v amber-data:/app/data -e API_KEY amber-pulse main.py
docker run --rm -v amber-data:/app/data -e API_KEY amber-pulse
```

## Indexing and daily logs

Python uploads Markdown via the Gemini File Search API and attaches the store to chat requests. Windows of 400 whitespace-delimited words overlap by 60 words to retain context, below the 512-word limit. Counts are estimates. Empty files count as zero, up to 400 words as one, then `ceil((words - 60) / 340)`. A SHA-256 digest identifies changes.

The daily schedule is 02:00 UTC (09:00 in Vietnam). [Latest run and cron history](https://optibot.jadt.io.vn/api/sync/runs/latest/log)

[Deployment guide](docs/architecture.md)
