"""Weekly audit: did Haiku triage miss real setups?

Samples cycles where Haiku set escalate=False (and the portfolio was NOT at
capacity — at-capacity declines are never audited, there's no room for new
trades anyway). Replays each through Opus with the exact stored user message,
then compares: how often would Opus have proposed a trade on a cycle Haiku
declined?

Interpretation:
  - Miss rate <5% : triage is well-calibrated, leave alone.
  - Miss rate 5-15% : borderline — watch for trends across weeks.
  - Miss rate >15% : triage is too strict; relax the prompt or lower the bar.

Output:
  - `data/triage_audit.jsonl` — one line per audited cycle
  - Printed summary: N audited, % Opus would have proposed, total audit cost

Budget: ~$4/week at sample=20. Run weekly (Sunday 23:00 UTC, after FX weekend
close completes). Cycles logged before the `user_message` field was added are
silently skipped.

Usage:
    python -u scripts/audit_triage_decisions.py [--days 7] [--sample 20] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

try:
    from dotenv import load_dotenv  # type: ignore
    load_dotenv(ROOT / ".env")
except Exception:
    pass

from forextrader.agents.trading_agent import TradingAgent, proposal_log_path  # type: ignore  # noqa: E402


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("triage_audit")


# Opus 4.7 pricing per 1M tokens. Cache reads billed at 10% of base input.
OPUS_INPUT_PER_M = 15.0
OPUS_OUTPUT_PER_M = 75.0
OPUS_CACHE_READ_PER_M = 1.5
OPUS_CACHE_WRITE_1H_PER_M = 30.0  # 2× base for 1h TTL


def _opus_cost(tokens: dict) -> float:
    inp = tokens.get("input_tokens") or 0
    out = tokens.get("output_tokens") or 0
    cr = tokens.get("cache_read_tokens") or 0
    cw = tokens.get("cache_write_tokens") or 0
    return (
        inp * OPUS_INPUT_PER_M
        + out * OPUS_OUTPUT_PER_M
        + cr * OPUS_CACHE_READ_PER_M
        + cw * OPUS_CACHE_WRITE_1H_PER_M
    ) / 1_000_000.0


def _load_candidates(log_path: Path, cutoff: datetime) -> list[dict]:
    """Return cycles within `cutoff` where Haiku declined to escalate and the
    portfolio had headroom. Skips cycles missing the `user_message` field."""
    out: list[dict] = []
    if not log_path.exists():
        log.error("proposal log not found: %s", log_path)
        return out
    with log_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts_raw = rec.get("timestamp_utc")
            if not ts_raw:
                continue
            try:
                ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
            except ValueError:
                continue
            if ts < cutoff:
                continue
            triage = rec.get("triage") or {}
            if triage.get("escalate"):
                continue
            if triage.get("at_capacity"):
                continue
            if not rec.get("user_message"):
                continue
            out.append(rec)
    return out


def _replay(agent: TradingAgent, rec: dict) -> dict:
    """Ask Opus: given this exact briefing, would you have proposed anything?"""
    result = agent.propose(
        user_message=rec["user_message"],
        force_proposals_only=True,
    )
    proposals = result.get("proposals", [])
    return {
        "cycle_id": rec.get("cycle_id"),
        "timestamp_utc": rec.get("timestamp_utc"),
        "triage_reason": (rec.get("triage") or {}).get("reason"),
        "opus_proposal_count": len(proposals),
        "opus_proposals": proposals,
        "opus_cycle_note": result.get("cycle_note"),
        "opus_tokens": {
            "input_tokens": result.get("input_tokens"),
            "output_tokens": result.get("output_tokens"),
            "cache_read_tokens": result.get("cache_read_tokens"),
            "cache_write_tokens": result.get("cache_write_tokens"),
        },
        "opus_cost_usd": _opus_cost(result),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7,
                    help="Look back this many days (default 7)")
    ap.add_argument("--sample", type=int, default=20,
                    help="Audit at most N declined cycles (default 20)")
    ap.add_argument("--dry-run", action="store_true",
                    help="List candidates; don't call Opus")
    ap.add_argument("--seed", type=int, default=0,
                    help="Seed for deterministic sampling (0 = random)")
    args = ap.parse_args()

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key and not args.dry_run:
        log.error("ANTHROPIC_API_KEY not set")
        return 1

    cutoff = datetime.now(timezone.utc) - timedelta(days=args.days)
    candidates = _load_candidates(proposal_log_path(), cutoff)
    log.info("found %d candidate declined cycles in last %d days",
             len(candidates), args.days)
    if not candidates:
        log.info("nothing to audit")
        return 0

    if args.seed:
        random.seed(args.seed)
    sample = random.sample(candidates, k=min(args.sample, len(candidates)))
    log.info("sampling %d cycles for replay", len(sample))

    if args.dry_run:
        for rec in sample:
            log.info("would audit %s — triage reason: %s",
                     rec.get("cycle_id"),
                     ((rec.get("triage") or {}).get("reason") or "")[:100])
        return 0

    agent = TradingAgent(api_key=api_key)
    out_path = ROOT / "data" / "triage_audit.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    total_cost = 0.0
    would_have_proposed = 0
    audited = 0
    run_ts = datetime.now(timezone.utc).isoformat()

    with out_path.open("a", encoding="utf-8") as f:
        for i, rec in enumerate(sample, 1):
            try:
                result = _replay(agent, rec)
            except Exception:
                log.exception("replay failed for %s", rec.get("cycle_id"))
                continue
            result["audit_run_ts"] = run_ts
            f.write(json.dumps(result, default=str) + "\n")
            f.flush()
            total_cost += result["opus_cost_usd"]
            audited += 1
            if result["opus_proposal_count"] > 0:
                would_have_proposed += 1
            log.info(
                "[%d/%d] %s — opus proposals=%d cost=$%.4f",
                i, len(sample), result["cycle_id"],
                result["opus_proposal_count"], result["opus_cost_usd"],
            )

    miss_rate = (would_have_proposed / audited * 100.0) if audited else 0.0
    log.info("=" * 60)
    log.info("audit complete: %d cycles replayed", audited)
    log.info("Opus would have proposed on %d (%.1f%%)",
             would_have_proposed, miss_rate)
    log.info("total audit cost: $%.3f", total_cost)
    if miss_rate < 5.0:
        verdict = "OK — triage well-calibrated"
    elif miss_rate < 15.0:
        verdict = "WATCH — borderline, monitor across weeks"
    else:
        verdict = "TOO STRICT — consider relaxing triage prompt"
    log.info("verdict: %s", verdict)
    log.info("results appended to %s", out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
