"""Standalone one-shot LLM sentiment analyser.

Context: The LLM writer for `data/sentiment.db` used to live inside a
scheduler thread spawned by the archived `runner.py`. After the 2026-04-17
legacy-stack archive, that thread no longer exists, so the Sentiment tab's
GPT-4o-mini analysis + per-asset biases stopped updating (Fear & Greed and
headlines stay fresh because the dashboard fetches them live).

This script instantiates `SentimentEngine` just long enough to run one
analysis pass, write to `data/sentiment.db`, and exit. Schedule it via
Windows Task Scheduler at 07:00 and 13:00 UTC (the same cadence the
original scheduler used — before London / before NY).

Usage:
    python scripts/run_sentiment_analyst.py

Requires OPENAI_API_KEY in .env.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

try:
    from dotenv import load_dotenv  # type: ignore
    load_dotenv(ROOT / ".env")
except Exception:
    pass

from forextrader.sentiment import SentimentEngine  # type: ignore  # noqa: E402


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("sentiment_analyst")


def main() -> int:
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        log.error("OPENAI_API_KEY not set; cannot run LLM analysis")
        return 1

    engine = SentimentEngine(openai_api_key=key, data_dir=ROOT / "data")
    try:
        result = engine.run_llm_analysis()
        if result is None:
            log.error("run_llm_analysis returned None (engine misconfigured?)")
            return 1
        log.info("analysis saved: %s", result.summary[:120])
        biases = getattr(result, "asset_biases", None) or {}
        if biases:
            log.info("asset biases: %s", {k: v for k, v in biases.items()})
        return 0
    finally:
        engine.close()


if __name__ == "__main__":
    sys.exit(main())
