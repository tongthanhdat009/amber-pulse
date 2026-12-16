import argparse

from app.config import Settings
from app.db.seed import initialize
from app.db.session import Busy, database
from app.services.sync_pipeline import execute, prepare, reserve


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--trigger", choices=["cli", "cron"], default="cli")
    parser.add_argument(
        "--prepare",
        action="store_true",
        help="Stage Markdown without contacting Gemini",
    )
    args = parser.parse_args()
    settings = Settings()
    engine = database(settings)
    initialize(engine, settings)
    try:
        if args.prepare:
            prepare(engine, settings)
            return 0
        if not settings.api_key:
            print("Configure GEMINI_API_KEY or API_KEY before syncing.")
            if args.trigger == "cli":
                return 1
        run_id, lease = reserve(engine, settings, args.trigger)
    except Busy:
        print("Another sync is running.")
        return 0
    return 0 if execute(engine, settings, run_id, lease) else 1


if __name__ == "__main__":
    raise SystemExit(main())
