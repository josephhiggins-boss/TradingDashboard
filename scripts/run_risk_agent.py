"""One-shot portfolio risk agent run.

Invokes the Claude Opus risk agent and writes data/risk_config.json. The
runner.py poll loop will pick it up on its next iteration.

Usage:
    python scripts/run_risk_agent.py                  # default: uses live CalendarFilter
    python scripts/run_risk_agent.py --no-calendar    # skip event lookup (faster / offline)
    python scripts/run_risk_agent.py --note "Fed day" # extra context passed to the agent

Schedule via Task Scheduler / cron to run hourly (or every 30 min around session opens).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from forextrader.config import load_config
from forextrader.risk_agent import RiskAgent


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-calendar", action="store_true", help="Do not wire CalendarFilter")
    parser.add_argument("--no-sentiment", action="store_true", help="Do not wire SentimentEngine")
    parser.add_argument("--note", default="", help="Extra operator context for the agent")
    parser.add_argument("--data-dir", default="data", help="Data directory (default: ./data)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )
    log = logging.getLogger("run_risk_agent")

    cfg = load_config()

    if not cfg.anthropic_api_key:
        log.error("ANTHROPIC_API_KEY is not set in .env -- cannot run. Exiting.")
        return 2

    data_dir = Path(args.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)

    calendar = None
    if not args.no_calendar:
        try:
            from forextrader.calendar_filter import CalendarFilter
            calendar = CalendarFilter(
                buffer_before_hours=cfg.news_buffer_before_hours,
                buffer_after_hours=cfg.news_buffer_after_hours,
            )
            log.info("CalendarFilter wired")
        except Exception:
            log.exception("CalendarFilter init failed; continuing without it")

    sentiment = None
    if not args.no_sentiment and cfg.openai_api_key:
        try:
            from forextrader.sentiment import SentimentEngine
            sentiment = SentimentEngine(openai_api_key=cfg.openai_api_key, data_dir=data_dir)
            log.info("SentimentEngine wired")
        except Exception:
            log.exception("SentimentEngine init failed; continuing without it")

    agent = RiskAgent(
        api_key=cfg.anthropic_api_key,
        data_dir=data_dir,
        symbols=cfg.symbols,
        model=cfg.risk_agent_model,
        max_tokens=cfg.risk_agent_max_tokens,
        calendar=calendar,
        sentiment=sentiment,
    )

    try:
        result = agent.run(extra_context=args.note)
    finally:
        if calendar is not None:
            try:
                calendar.close()
            except Exception:
                pass

    log.info("=" * 60)
    log.info("RISK AGENT SUMMARY")
    log.info("=" * 60)
    log.info("Summary:    %s", result.summary)
    log.info("Global x:   %.2f", result.global_multiplier)
    log.info("Per-symbol: %s", result.symbol_multipliers)
    log.info("Blocked:    %s", result.blocked_symbols)
    log.info("Expires:    %s", result.expires_at)
    log.info("Tool calls: %d", result.tool_calls_used)
    log.info("Tokens:     in=%d  out=%d", result.token_usage.get("input", 0), result.token_usage.get("output", 0))
    log.info("Reasoning:  %s", result.reasoning)
    return 0


if __name__ == "__main__":
    sys.exit(main())
