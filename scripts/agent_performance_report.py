"""Track 1 performance reporter: resolve agent proposals against forward bars.

Reads `data/agent_proposals.jsonl`, looks up bars from the entry timestamp
forward, determines outcome (SL / TP / timeout), and aggregates:

- Hit rate
- Profit factor (sum wins / sum losses in $R units)
- Average win / average loss
- **Promotion metric**: hit_rate × (avg_win/avg_loss). Plan gate: > 1.0.
- Max drawdown of cumulative R-stream.
- Sharpe of daily R aggregates.
- Per-symbol and per-confidence breakdowns.

Outputs:
  data/agent_reports/agent_report_YYYY-MM-DD.md
  data/agent_reports/agent_report_YYYY-MM-DD.json

Unresolved proposals (insufficient forward bars) are reported as "pending".
Runs against whatever parquet data is on disk — get a fresh download
(`scripts/backfill_dukascopy.py`) before running for final metrics.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from forextrader.instruments import get_pip_size, get_total_cost_pips  # noqa: E402

PROPOSAL_LOG = ROOT / "data" / "agent_proposals.jsonl"
BAR_DIR = ROOT / "data" / "dukascopy"
CRYPTO_DIR = ROOT / "data" / "crypto_cache"
OUT_DIR = ROOT / "data" / "agent_reports"

CRYPTO = {"BTCUSD", "ETHUSD", "SOLUSD"}
MAX_HOLD_BARS = 24 * 7  # 1 week of H1 bars


def _bars_for(symbol: str) -> pd.DataFrame | None:
    path = (CRYPTO_DIR if symbol in CRYPTO else BAR_DIR) / f"{symbol}_H1.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path).sort_index()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def resolve_outcome(prop: dict, entry_ts: pd.Timestamp) -> dict:
    """Walk forward bars from entry_ts. Return outcome dict.

    outcome.status: 'tp' | 'sl' | 'timeout' | 'pending'
    outcome.pnl_pips: realized pips (after cost), 0.0 for pending
    outcome.r_multiple: pnl expressed in R units (1R = initial risk in pips)
    """
    symbol = prop["symbol"]
    bars = _bars_for(symbol)
    if bars is None:
        return {"status": "no_bars", "pnl_pips": 0.0, "r_multiple": 0.0, "hold_bars": 0}
    fwd = bars.loc[bars.index > entry_ts]
    if len(fwd) == 0:
        return {"status": "pending", "pnl_pips": 0.0, "r_multiple": 0.0, "hold_bars": 0}

    sl = float(prop["stop_loss"])
    tp = float(prop["take_profit"])
    direction = 1 if prop["direction"] == "long" else -1
    pip = get_pip_size(symbol)
    cost_pips = get_total_cost_pips(symbol)
    # Use next-bar-open as the actual fill — the agent's entry_price is the
    # snapshot's last close, which may be several bars stale. Research-clean:
    # treat the proposal as "market order at time T, filled at bar-open T+1".
    entry = float(fwd.iloc[0]["open"])
    risk_pips = abs(entry - sl) / pip
    if risk_pips == 0:
        return {"status": "invalid_zero_risk", "pnl_pips": 0.0, "r_multiple": 0.0, "hold_bars": 0}

    status = "pending"
    exit_price = None
    hold_bars = 0
    # Skip the bar we filled on — don't let the fill bar's range trigger SL/TP.
    for i, (ts, row) in enumerate(fwd.iloc[1:].iterrows()):
        if i >= MAX_HOLD_BARS:
            status = "timeout"
            exit_price = float(row["close"])
            hold_bars = i
            break
        hi = float(row["high"])
        lo = float(row["low"])
        # Conservative: if the bar's range covers both SL and TP, assume SL first.
        if direction == 1:
            if lo <= sl:
                status, exit_price, hold_bars = "sl", sl, i + 1
                break
            if hi >= tp:
                status, exit_price, hold_bars = "tp", tp, i + 1
                break
        else:
            if hi >= sl:
                status, exit_price, hold_bars = "sl", sl, i + 1
                break
            if lo <= tp:
                status, exit_price, hold_bars = "tp", tp, i + 1
                break
    else:
        # Fell off end of available bars without resolution.
        return {"status": "pending", "pnl_pips": 0.0, "r_multiple": 0.0, "hold_bars": len(fwd)}

    gross_pips = direction * (exit_price - entry) / pip
    pnl_pips = gross_pips - cost_pips
    r_multiple = pnl_pips / risk_pips if risk_pips > 0 else 0.0
    return {
        "status": status,
        "pnl_pips": round(pnl_pips, 2),
        "r_multiple": round(r_multiple, 3),
        "hold_bars": hold_bars,
    }


def load_proposals() -> list[dict]:
    if not PROPOSAL_LOG.exists():
        return []
    out = []
    with PROPOSAL_LOG.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            for p in rec.get("approved", []):
                out.append({
                    "cycle_id": rec["cycle_id"],
                    "timestamp_utc": rec["timestamp_utc"],
                    "symbol": p["symbol"],
                    "direction": p["direction"],
                    "entry_price": p["entry_price"],
                    "stop_loss": p["stop_loss"],
                    "take_profit": p["take_profit"],
                    "risk_pct": p.get("risk_pct"),
                    "confidence": p.get("confidence"),
                    "sl_pips": p.get("sl_pips"),
                    "tp_pips": p.get("tp_pips"),
                    "rr": p.get("rr"),
                })
    return out


def _aggregate(rs: list[float]) -> dict:
    if not rs:
        return {"n": 0, "hit_rate": 0.0, "avg_win": 0.0, "avg_loss": 0.0,
                "pf": 0.0, "promotion_metric": 0.0, "mean_r": 0.0}
    wins = [r for r in rs if r > 0]
    losses = [-r for r in rs if r < 0]
    hit_rate = len(wins) / len(rs) if rs else 0.0
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    pf = sum(wins) / sum(losses) if losses else (999.0 if wins else 0.0)
    ratio = avg_win / avg_loss if avg_loss > 0 else (999.0 if avg_win > 0 else 0.0)
    promo = hit_rate * ratio
    return {
        "n": len(rs),
        "hit_rate": round(hit_rate, 3),
        "avg_win": round(avg_win, 3),
        "avg_loss": round(avg_loss, 3),
        "pf": round(pf, 3),
        "promotion_metric": round(promo, 3),
        "mean_r": round(sum(rs) / len(rs), 3),
    }


def _max_drawdown(rs: list[float]) -> float:
    if not rs:
        return 0.0
    eq = np.cumsum(rs)
    peak = np.maximum.accumulate(eq)
    dd = eq - peak
    return round(float(dd.min()), 3)


def _sharpe(rs_by_day: dict[str, float]) -> float:
    if len(rs_by_day) < 2:
        return 0.0
    s = pd.Series(list(rs_by_day.values()))
    mu, sd = s.mean(), s.std(ddof=1)
    if sd == 0 or math.isnan(sd):
        return 0.0
    return round(float(mu / sd * math.sqrt(252)), 3)


def build_report(proposals: list[dict]) -> dict:
    outcomes = []
    for p in proposals:
        entry_ts = pd.Timestamp(p["timestamp_utc"]).tz_convert(None) if "+" in p["timestamp_utc"] else pd.Timestamp(p["timestamp_utc"])
        if entry_ts.tzinfo is not None:
            entry_ts = entry_ts.tz_localize(None)
        oc = resolve_outcome(p, entry_ts)
        outcomes.append({**p, **oc})

    resolved = [o for o in outcomes if o["status"] in ("tp", "sl", "timeout")]
    pending = [o for o in outcomes if o["status"] == "pending"]
    no_bars = [o for o in outcomes if o["status"] == "no_bars"]

    rs_all = [o["r_multiple"] for o in resolved]
    agg_all = _aggregate(rs_all)
    agg_all["max_dd_r"] = _max_drawdown(rs_all)

    # per-day Sharpe (group by UTC date of entry)
    by_day: dict[str, float] = {}
    for o in resolved:
        day = o["timestamp_utc"][:10]
        by_day[day] = by_day.get(day, 0.0) + o["r_multiple"]
    agg_all["sharpe_daily"] = _sharpe(by_day)

    # per-symbol
    by_sym: dict[str, list[float]] = {}
    for o in resolved:
        by_sym.setdefault(o["symbol"], []).append(o["r_multiple"])
    per_symbol = {sym: _aggregate(rs) for sym, rs in by_sym.items()}

    # per-confidence
    by_conf: dict[str, list[float]] = {}
    for o in resolved:
        by_conf.setdefault(o.get("confidence", "n/a"), []).append(o["r_multiple"])
    per_confidence = {k: _aggregate(rs) for k, rs in by_conf.items()}

    return {
        "as_of_utc": datetime.now(timezone.utc).isoformat(),
        "total_proposals": len(proposals),
        "resolved": len(resolved),
        "pending": len(pending),
        "no_bars": len(no_bars),
        "overall": agg_all,
        "per_symbol": per_symbol,
        "per_confidence": per_confidence,
        "outcomes": outcomes,
    }


def format_markdown(rep: dict) -> str:
    L = []
    as_of = rep["as_of_utc"][:19] + "Z"
    L += [
        f"# Agent Performance Report — {as_of}",
        "",
        f"- Total proposals: **{rep['total_proposals']}**",
        f"- Resolved (SL/TP/timeout): **{rep['resolved']}**",
        f"- Pending (no forward bars yet): {rep['pending']}",
        f"- Missing bar data: {rep['no_bars']}",
        "",
        "## Promotion gate",
        "",
        "Plan rule: promote when **hit_rate × (avg_win/avg_loss) > 1.0**",
        "after ≥100 resolved proposals.",
        "",
    ]
    o = rep["overall"]
    L += [
        f"- Current promotion metric: **{o['promotion_metric']}**",
        f"  (hit_rate={o['hit_rate']}, avg_win={o['avg_win']}R, avg_loss={o['avg_loss']}R)",
        f"- Profit factor: {o['pf']}",
        f"- Mean R per trade: {o['mean_r']}",
        f"- Max drawdown: {o['max_dd_r']}R",
        f"- Sharpe (daily R): {o['sharpe_daily']}",
        "",
    ]
    if rep["resolved"] < 100:
        L += [
            "> Still below 100-resolved threshold. Numbers are indicative only.",
            "",
        ]

    if rep["per_symbol"]:
        L += ["## Per-symbol", "", "| Symbol | n | Hit% | Avg win R | Avg loss R | PF | Mean R |",
              "|---|---|---|---|---|---|---|"]
        for sym in sorted(rep["per_symbol"].keys()):
            a = rep["per_symbol"][sym]
            L.append(f"| {sym} | {a['n']} | {a['hit_rate']*100:.1f} | {a['avg_win']} | {a['avg_loss']} | {a['pf']} | {a['mean_r']} |")
        L.append("")

    if rep["per_confidence"]:
        L += ["## Per-confidence (calibration)", "",
              "| Confidence | n | Hit% | Avg win R | Avg loss R | PF | Mean R |",
              "|---|---|---|---|---|---|---|"]
        for c in ("high", "medium", "low"):
            if c not in rep["per_confidence"]:
                continue
            a = rep["per_confidence"][c]
            L.append(f"| {c} | {a['n']} | {a['hit_rate']*100:.1f} | {a['avg_win']} | {a['avg_loss']} | {a['pf']} | {a['mean_r']} |")
        L.append("")

    # Outcomes table (last 30)
    recent = rep["outcomes"][-30:] if len(rep["outcomes"]) > 30 else rep["outcomes"]
    if recent:
        L += ["## Recent outcomes (latest 30)", "",
              "| Time | Symbol | Dir | Conf | Status | R |",
              "|---|---|---|---|---|---|"]
        for o in recent:
            ts = o["timestamp_utc"][:16]
            L.append(f"| {ts} | {o['symbol']} | {o['direction']} | {o.get('confidence','')} | "
                     f"{o['status']} | {o.get('r_multiple', 0.0)} |")
        L.append("")

    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", type=str, default=str(OUT_DIR))
    args = ap.parse_args()

    proposals = load_proposals()
    rep = build_report(proposals)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    md_path = out_dir / f"agent_report_{stamp}.md"
    json_path = out_dir / f"agent_report_{stamp}.json"

    md_path.write_text(format_markdown(rep), encoding="utf-8")
    json_path.write_text(json.dumps(rep, default=str, indent=2), encoding="utf-8")

    print(f"proposals={rep['total_proposals']} resolved={rep['resolved']} pending={rep['pending']}")
    if rep["resolved"]:
        o = rep["overall"]
        print(f"promotion_metric={o['promotion_metric']} pf={o['pf']} hit={o['hit_rate']} meanR={o['mean_r']}")
    print(f"Wrote {md_path}")
    print(f"Wrote {json_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
