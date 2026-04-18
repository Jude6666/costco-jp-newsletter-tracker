"""
Entry point: starts the FastAPI web app + background email scheduler.

Usage:
    python run.py
    python run.py --port 8080
    python run.py --no-scheduler   # web only, no auto email check
"""

import argparse
import os
import sys

from dotenv import load_dotenv

load_dotenv()  # Load .env file


def main():
    parser = argparse.ArgumentParser(description="Costco Price Tracker")
    parser.add_argument("--host", default="0.0.0.0",
                        help="Host to bind (default: 0.0.0.0)")
    parser.add_argument("--port", type=int,
                        default=int(os.getenv("PORT", 8000)),
                        help="Port to listen on (default: 8000)")
    parser.add_argument("--no-scheduler", action="store_true",
                        help="Disable nightly email check")
    parser.add_argument("--hour", type=int,
                        default=int(os.getenv("NIGHTLY_FETCH_HOUR", 3)),
                        help="Hour of the day to fetch emails (0-23, default: 3)")
    args = parser.parse_args()

    # Validate required env vars
    if not os.getenv("GOOGLE_APPLICATION_CREDENTIALS") and not os.getenv("GOOGLE_API_KEY"):
        print("ERROR: Set GOOGLE_APPLICATION_CREDENTIALS or GOOGLE_API_KEY in your .env file.")
        sys.exit(1)

    # Initialize DB
    from database import init_db
    init_db()
    print("Database initialized")

    # Start background email scheduler
    scheduler = None
    if not args.no_scheduler:
        from email_processor import start_scheduler
        scheduler = start_scheduler(hour=args.hour)

    # Start web server
    import uvicorn
    print(f"\nCostco Price Tracker starting...")
    print(f"    http://localhost:{args.port}\n")

    try:
        uvicorn.run(
            "main:app",
            host=args.host,
            port=args.port,
            reload=False,
        )
    finally:
        if scheduler:
            scheduler.shutdown()


if __name__ == "__main__":
    main()
