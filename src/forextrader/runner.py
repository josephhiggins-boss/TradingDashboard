"""Main loop: connect to MT5 -> poll candles -> analyze -> execute."""

from __future__ import annotations

import json
import logging
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from rich.console import Console
from rich.logging import RichHandler
from ta.momentum import RSIIndicator
from ta.trend import EMAIndicator

from forextrader import broker, mt5_bridge, binance_bridge
from forextrader.commands import CommandHandler
from forextrader.config import Config, load_config
from forextrader.executor import Executor
from forextrader.instruments import get_pip_size, is_crypto_symbol
from forextrader.ledger import Ledger
from forextrader.notifier import TelegramNotifier
from forextrader.paper_tracker import PaperTracker
from forextrader.risk import (
    DEMO_STARTING_EQUITY,
    calculate_demo_lot_size,
    calculate_lot_size,
    check_max_positions,
    count_open_crypto_positions,
)
from forextrader.drawdown_breaker import DrawdownBreaker
from forextrader.risk_agent import load_risk_config
from forextrader.risk_guard import RiskGuard
from forextrader.sentiment import SentimentEngine
from forextrader.prop_firm import PropFirmConfig, PropFirmGuard
from forextrader.strategies import ALL_STRATEGIES, MTFPullback, Side, Strategy
from forextrader.position_monitor import PositionMonitor
from forextrader.position_snapshot import open_positions_for_dashboard
from forextrader.sl_tp_sanity import clamp_signal_to_history
from forextrader.supervisor import TradeSupervisor
from forextrader.chart_cache import symbols_for_chart_cache, write_m15_chart_cache

log = logging.getLogger("forextrader")
console = Console()

_SHUTDOWN = False


def _setup_logging(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(data_dir / "forextrader.log", encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"))

    ch = RichHandler(console=console, show_path=False)
    ch.setLevel(logging.INFO)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.addHandler(fh)
    root.addHandler(ch)


def _handle_shutdown(sig: int, frame: object) -> None:
    global _SHUTDOWN
    _SHUTDOWN = True
    log.info("Shutdown requested (signal %s)", sig)


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.rolling(period).mean()


def _compute_setup_proximity(
    symbol: str,
    strategies: list[Strategy],
    h4_df: pd.DataFrame | None,
    h1_df: pd.DataFrame | None,
    h4_trend: str,
) -> list[dict[str, Any]]:
    """Compute how close each strategy's entry conditions are to firing."""
    results: list[dict[str, Any]] = []
    now_utc = datetime.now(timezone.utc)

    for strat in strategies:
        if not strat.should_trade(symbol):
            continue
        df = h1_df if strat.timeframe == "H1" else h4_df
        if df is None or df.empty or len(df) < 210:
            continue

        info: dict[str, Any] = {
            "strategy": strat.name,
            "symbol": symbol,
            "timeframe": strat.timeframe,
            "conditions": {},
            "readiness": 0,
        }
        met = 0
        total = 0

        if strat.name == "EMA_Crossover":
            dfc = df.copy()
            dfc["ema_f"] = EMAIndicator(dfc["close"], window=8).ema_indicator()
            dfc["ema_s"] = EMAIndicator(dfc["close"], window=21).ema_indicator()
            dfc["ema200"] = EMAIndicator(dfc["close"], window=200).ema_indicator()
            dfc["rsi"] = RSIIndicator(dfc["close"], window=14).rsi()
            dfc["atr"] = _atr(dfc, 14)
            cur = dfc.iloc[-1]
            prev = dfc.iloc[-2]
            price = cur["close"]

            ema_gap = abs(cur["ema_f"] - cur["ema_s"])
            ema_gap_pct = (ema_gap / price * 100) if price > 0 else 0
            prev_gap = abs(prev["ema_f"] - prev["ema_s"])
            converging = bool(ema_gap < prev_gap)

            session_ok = 7 <= now_utc.hour < 17
            rsi_val = cur["rsi"] if not pd.isna(cur["rsi"]) else 50
            trend_above = price > cur["ema200"] if not pd.isna(cur["ema200"]) else False
            trend_below = price < cur["ema200"] if not pd.isna(cur["ema200"]) else False
            atr_avg = dfc["atr"].rolling(100).mean().iloc[-1]
            vol_ratio = (cur["atr"] / atr_avg) if not pd.isna(atr_avg) and atr_avg > 0 else 1.0

            # Score each condition
            total = 5
            ema_score = max(0, 1 - ema_gap_pct / 0.15) if converging else max(0, 1 - ema_gap_pct / 0.3)
            met += ema_score
            met += 1 if session_ok else 0
            met += 1 if (30 < rsi_val < 70) else 0.5
            met += 1 if (trend_above or trend_below) else 0
            met += 1 if (0.4 <= vol_ratio <= 2.5) else max(0, 1 - abs(vol_ratio - 1.45) / 2)

            buy_dir = cur["ema_f"] > cur["ema_s"]
            info["conditions"] = {
                "ema_gap_pct": round(ema_gap_pct, 4),
                "ema_converging": converging,
                "ema_direction": "bullish" if buy_dir else "bearish",
                "rsi": round(float(rsi_val), 1),
                "session_active": session_ok,
                "trend_aligned": bool(trend_above if buy_dir else trend_below),
                "vol_ratio": round(float(vol_ratio), 2),
                "vol_ok": bool(0.4 <= vol_ratio <= 2.5),
            }

        elif strat.name == "MTF_Pullback":
            dfc = df.copy()
            dfc["ema_pb"] = EMAIndicator(dfc["close"], window=21).ema_indicator()
            dfc["rsi"] = RSIIndicator(dfc["close"], window=14).rsi()
            dfc["atr"] = _atr(dfc, 14)
            cur = dfc.iloc[-1]
            price = cur["close"]
            ema_pb = cur["ema_pb"]
            rsi_val = cur["rsi"] if not pd.isna(cur["rsi"]) else 50
            atr_val = cur["atr"] if not pd.isna(cur["atr"]) else 1.0

            session_ok = 7 <= now_utc.hour < 17
            dist_ema_atr = abs(price - ema_pb) / atr_val if atr_val > 0 and not pd.isna(ema_pb) else 99
            rsi_in_zone = 35 <= rsi_val <= 65

            total = 4
            met += 1 if h4_trend in ("UP", "DOWN") else 0
            met += max(0, 1 - (dist_ema_atr / 1.5)) if dist_ema_atr < 3 else 0
            met += 1 if rsi_in_zone else max(0, 1 - min(abs(rsi_val - 50), 20) / 20)
            met += 1 if session_ok else 0

            info["conditions"] = {
                "h4_trend": h4_trend,
                "dist_to_ema21_atr": round(float(dist_ema_atr), 2),
                "pullback_near": bool(dist_ema_atr <= 1.5),
                "rsi": round(float(rsi_val), 1),
                "rsi_in_zone": bool(rsi_in_zone),
                "session_active": session_ok,
            }

        elif strat.name == "RSI_MeanReversion":
            dfc = df.copy()
            dfc["rsi"] = RSIIndicator(dfc["close"], window=14).rsi()
            dfc["atr"] = _atr(dfc, 14)
            cur = dfc.iloc[-1]
            price = cur["close"]
            rsi_val = cur["rsi"] if not pd.isna(cur["rsi"]) else 50
            atr_val = cur["atr"] if not pd.isna(cur["atr"]) else 1.0

            session_ok = 7 <= now_utc.hour < 17
            dist_oversold = rsi_val - 30
            dist_overbought = 70 - rsi_val

            window = dfc.iloc[-20:]
            swing_low = window["low"].min()
            swing_high = window["high"].max()
            dist_swing_low = (price - swing_low) / atr_val if atr_val > 0 else 99
            dist_swing_high = (swing_high - price) / atr_val if atr_val > 0 else 99

            near_extreme = rsi_val < 40 or rsi_val > 60
            atr_avg = dfc["atr"].rolling(100).mean().iloc[-1]
            vol_ratio = (cur["atr"] / atr_avg) if not pd.isna(atr_avg) and atr_avg > 0 else 1.0

            total = 4
            rsi_progress = max(0, 1 - min(dist_oversold, dist_overbought) / 20)
            met += rsi_progress
            swing_near = min(dist_swing_low, dist_swing_high) <= 1.5
            met += 1 if swing_near else max(0, 1 - min(dist_swing_low, dist_swing_high) / 3)
            met += 1 if session_ok else 0
            met += 1 if (0.4 <= vol_ratio <= 2.0) else 0

            info["conditions"] = {
                "rsi": round(float(rsi_val), 1),
                "dist_oversold": round(float(dist_oversold), 1),
                "dist_overbought": round(float(dist_overbought), 1),
                "near_swing_low_atr": round(float(dist_swing_low), 2),
                "near_swing_high_atr": round(float(dist_swing_high), 2),
                "session_active": session_ok,
                "vol_ratio": round(float(vol_ratio), 2),
            }
        else:
            continue

        info["readiness"] = round((met / total * 100) if total > 0 else 0, 0)
        results.append(info)

    return results


def _write_conditions(
    data_dir: Path,
    cfg: Config,
    sentiment: SentimentEngine,
    supervisor: TradeSupervisor,
    paper: PaperTracker | None,
    strategies_by_tf: dict[str, list[Strategy]],
    h4_cache: dict[str, str],
) -> None:
    """Write market conditions + setup proximity to data/conditions.json."""
    try:
        state = sentiment.get_state()
        regime_detector = supervisor.regime_detector
        conditions: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "fear_greed": {
                "value": state.fear_greed_value,
                "label": state.fear_greed_label,
                "signal": state.fear_greed_signal,
            },
            "regimes": {},
            "sentiment_biases": {},
            "calendar_events": [],
            "setups": [],
        }

        blocked_symbols = []
        for sym in cfg.symbols:
            blocked, reason = supervisor.calendar.has_upcoming_event(sym)
            if blocked:
                blocked_symbols.append({"symbol": sym, "reason": reason})
        conditions["calendar_events"] = blocked_symbols

        all_strats = []
        for strats in strategies_by_tf.values():
            all_strats.extend(strats)

        for sym in cfg.symbols:
            asset_score = state.asset_scores.get(sym)
            if asset_score is not None:
                bias = "bullish" if asset_score > 0.1 else ("bearish" if asset_score < -0.1 else "neutral")
                conditions["sentiment_biases"][sym] = {
                    "score": round(asset_score, 2),
                    "bias": bias,
                }

            h4_df = broker.get_rates(sym, timeframe="H4", count=300)
            h1_df = broker.get_rates(sym, timeframe="H1", count=500)

            # Compute regime directly from H4 data (not dependent on signals)
            if h4_df is not None and not h4_df.empty and len(h4_df) > 220:
                regime = regime_detector.detect(h4_df)
                conditions["regimes"][sym] = regime.value
            else:
                conditions["regimes"][sym] = supervisor.last_regime.get(sym, "unknown")

            h4t = h4_cache.get(sym, "NONE")
            proximity = _compute_setup_proximity(sym, all_strats, h4_df, h1_df, h4t)
            conditions["setups"].extend(proximity)

        (data_dir / "conditions.json").write_text(
            json.dumps(conditions, indent=None, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
    except Exception:
        log.debug("Failed to write conditions.json", exc_info=True)


def _write_position_monitor_status(data_dir: Path, cfg: Config) -> None:
    """Expose monitor config + heartbeat for the Trading Dashboard."""
    try:
        payload = {
            "enabled": cfg.position_monitor_enabled,
            "execute": cfg.position_monitor_execute,
            "model": cfg.position_monitor_model,
            "min_sec_between_llm": cfg.position_monitor_min_sec_between_llm,
            "fallback_sec": cfg.position_monitor_fallback_sec,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        (data_dir / "position_monitor_status.json").write_text(
            json.dumps(payload, indent=2),
            encoding="utf-8",
        )
    except Exception:
        log.debug("Failed to write position_monitor_status.json", exc_info=True)


def _write_open_positions(data_dir: Path, demo: bool, paper: PaperTracker | None) -> None:
    """Write open positions (demo + live) with unrealized P&L to data/open_positions.json."""
    try:
        positions = open_positions_for_dashboard(demo, paper)
        (data_dir / "open_positions.json").write_text(
            json.dumps(positions, indent=None, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
    except Exception:
        log.debug("Failed to write open_positions.json", exc_info=True)


def run() -> None:
    # Always use ForexTrader project/data (not cwd) so chart_cache + trades.db match DASHBOARD_FOREX_DATA.
    _project_root = Path(__file__).resolve().parent.parent.parent
    data_dir = _project_root / "data"
    _setup_logging(data_dir)

    cfg = load_config()

    mode = "[bold green]DEMO[/bold green]" if cfg.demo else "[bold red]LIVE[/bold red]"
    console.print(f"\n  Forex Trader  |  Mode: {mode}")
    console.print(f"  Symbols: {', '.join(cfg.symbols)}")
    crypto_cap = (
        str(cfg.max_concurrent_crypto)
        if cfg.max_concurrent_crypto > 0
        else "off (use max_concurrent only)"
    )
    console.print(
        f"  Lot size: {cfg.lot_size}  |  Risk/trade: {cfg.risk_per_trade*100:.1f}%  |  "
        f"Max concurrent: {cfg.max_concurrent}  |  Max crypto: {crypto_cap}  |  "
        f"Daily SL limit: {cfg.daily_loss_limit}\n"
    )

    signal.signal(signal.SIGINT, _handle_shutdown)
    if sys.platform != "win32":
        signal.signal(signal.SIGTERM, _handle_shutdown)

    ledger = Ledger(data_dir / "trades.db")
    log.info("Trade ledger opened at %s", data_dir / "trades.db")

    tg: TelegramNotifier | None = None
    cmd_handler: CommandHandler | None = None
    if cfg.telegram_enabled:
        tg = TelegramNotifier(cfg.telegram_bot_token, cfg.telegram_chat_id)
        tg.notify_startup(symbols=cfg.symbols, lot_size=cfg.lot_size, demo=cfg.demo)
        cmd_handler = CommandHandler(
            cfg.telegram_bot_token, cfg.telegram_chat_id, ledger, prefix="[FOREX]",
            data_dir=data_dir, openai_api_key=cfg.openai_api_key or "",
        )
        cmd_handler.start()
        log.info("Telegram notifications + commands enabled")

    # Configure broker routing from config
    broker.configure(cfg.binance_symbols)

    # Connect MT5 for forex/metals/indices symbols
    mt5_symbols = [s for s in cfg.symbols if not broker.is_binance_symbol(s)]
    if mt5_symbols:
        if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
            console.print("[red]Failed to connect to MetaTrader 5[/red]")
            if tg:
                tg.notify_error("Failed to connect to MT5")
                tg.close()
            return
        for sym in mt5_symbols:
            mt5_bridge.symbol_select(sym)

    # Connect Binance for crypto symbols (SOLUSD etc.)
    binance_symbols = [s for s in cfg.symbols if broker.is_binance_symbol(s)]
    if binance_symbols and cfg.binance_api_key:
        if not binance_bridge.connect(cfg.binance_api_key, cfg.binance_secret, cfg.binance_testnet):
            console.print("[red]Failed to connect to Binance Futures[/red]")
            if tg:
                tg.notify_error("Failed to connect to Binance Futures")
            # Remove Binance symbols but continue with MT5
            cfg.symbols = mt5_symbols
            binance_symbols = []
        else:
            mode_str = "TESTNET" if cfg.binance_testnet else "LIVE"
            console.print(f"  Binance Futures: [bold]{mode_str}[/bold] | Symbols: {', '.join(binance_symbols)}")
    elif binance_symbols:
        log.warning("Binance symbols configured but BINANCE_API_KEY not set — skipping: %s", binance_symbols)
        cfg.symbols = mt5_symbols
        binance_symbols = []

    executor = Executor(cfg)
    paper = PaperTracker(ledger) if cfg.demo else None
    risk_guard = RiskGuard(
        max_consecutive_sl=cfg.daily_loss_limit,
        session_start_utc=7,
    )
    dd_breaker = DrawdownBreaker(db_path=data_dir / "trades.db")

    sentiment = SentimentEngine(
        openai_api_key=cfg.openai_api_key or None,
        data_dir=data_dir,
    )
    log.info("Sentiment engine initialized (LLM: %s)", "enabled" if cfg.openai_api_key else "disabled")

    supervisor = TradeSupervisor(
        sentiment=sentiment,
        openai_api_key=cfg.openai_api_key or None,
        buffer_before_hours=cfg.news_buffer_before_hours,
        buffer_after_hours=cfg.news_buffer_after_hours,
        data_dir=data_dir,
        llm_history_lookback_bars=cfg.sl_tp_lookback_bars,
        llm_max_atr_beyond_extreme=cfg.sl_tp_max_atr_beyond_extreme,
    )
    log.info(
        "AI Supervisor initialized (calendar=%s, regime=%s, correlation=%s, LLM=%s)",
        "ON", "ON", "ON", "ON" if cfg.openai_api_key else "OFF",
    )

    position_monitor = PositionMonitor(cfg, data_dir)
    log.info(
        "Position monitor: %s | execute=%s | model=%s",
        "ON" if cfg.position_monitor_enabled and bool(cfg.openai_api_key) else "OFF",
        cfg.position_monitor_execute,
        cfg.position_monitor_model,
    )

    prop_guard: PropFirmGuard | None = None
    if cfg.prop_firm_mode:
        pf_config = PropFirmConfig(
            firm_name=cfg.prop_firm_name,
            account_size=cfg.prop_firm_account_size,
            phase=cfg.prop_firm_phase,
            profit_target_pct=cfg.prop_firm_profit_target_pct,
            daily_dd_pct=cfg.prop_firm_daily_dd_pct,
            total_dd_pct=cfg.prop_firm_total_dd_pct,
            risk_per_trade_pct=cfg.prop_firm_risk_per_trade_pct,
        )
        prop_guard = PropFirmGuard(pf_config)
        console.print(
            f"\n  [bold yellow]PROP FIRM MODE[/bold yellow]: {pf_config.firm_name} Phase {pf_config.phase}"
            f"\n  Target: {pf_config.profit_target_pct}% (${pf_config.profit_target:,.0f})"
            f"  |  Daily DD: {pf_config.daily_dd_pct}%  |  Total DD: {pf_config.total_dd_pct}%"
            f"  |  Risk/trade: {pf_config.risk_per_trade_pct}%\n"
        )
        log.info("PropFirmGuard active: %s Phase %d", pf_config.firm_name, pf_config.phase)

    if cmd_handler and paper:
        cmd_handler.set_paper_tracker(paper)
    if cmd_handler:
        cmd_handler.set_risk_guard(risk_guard)
        cmd_handler.set_sentiment(sentiment)

    strategies_by_tf: dict[str, list[Strategy]] = {}
    for s in ALL_STRATEGIES:
        strategies_by_tf.setdefault(s.timeframe, []).append(s)

    poll_interval = 15

    last_signal: dict[str, str] = {}

    log.info("Starting main loop (poll every %ds)...", poll_interval)
    try:
        while not _SHUTDOWN:
            if paper:
                closed = paper.check_all()
                for pos, outcome, pnl in closed:
                    icon = "\u2705" if outcome == "tp" else "\u274c"
                    console.print(
                        f"  {icon} CLOSED {pos.side.value} {pos.symbol} "
                        f"{'TP' if outcome == 'tp' else 'SL'} hit  "
                        f"P&L: {pnl:+.1f} pips ({pos.strategy})"
                    )
                    risk_guard.record_close(pnl, outcome)
                    if supervisor.llm_scorer is not None:
                        supervisor.llm_scorer.update_trade_outcome(
                            pos.symbol, pos.strategy,
                            outcome="win" if outcome == "tp" else "loss",
                            pnl_pips=pnl,
                        )
                    if prop_guard:
                        from forextrader.instruments import pip_value_per_lot
                        pnl_usd = pnl * pip_value_per_lot(pos.symbol) * pos.lot_size
                        prop_guard.record_trade(pnl_usd, won=(outcome == "tp"))
                    if tg:
                        bal = broker.account_info(pos.symbol).get("balance", 0) if not cfg.demo else 100_000.0
                        tg.notify_close(pos, outcome, pnl, balance=bal)
                    last_signal.pop(pos.symbol, None)

                    if risk_guard.daily_stats["paused"] and tg:
                        tg.notify_error(
                            f"Trading PAUSED: {risk_guard.daily_stats['pause_reason']}"
                        )

            # Drawdown circuit breaker: mark book to market each tick and
            # evaluate daily/weekly halts. For demo, equity is starting +
            # realized + unrealized USD from the ledger + paper tracker.
            # For live, we pull broker.account_info balance; fall back on
            # starting equity if the broker doesn't answer.
            if paper is not None:
                try:
                    current_equity = paper.mark_to_market_usd(DEMO_STARTING_EQUITY)
                    dd_breaker.update_equity(current_equity)
                except Exception:
                    log.warning("DrawdownBreaker update failed", exc_info=True)
            else:
                try:
                    acct = broker.account_info(cfg.symbols[0]) if cfg.symbols else {}
                    bal = float(acct.get("balance", 0) or 0)
                    if bal > 0:
                        dd_breaker.update_equity(bal)
                except Exception:
                    log.warning("DrawdownBreaker live equity fetch failed", exc_info=True)

            position_monitor.run_once(
                paper=paper,
                executor=executor,
                demo=cfg.demo,
                risk_guard=risk_guard,
                prop_guard=prop_guard,
                supervisor=supervisor,
            )
            _write_position_monitor_status(data_dir, cfg)
            # Broker OHLC for Trading Dashboard (chart_cache/*.json — same prices as MT5)
            try:
                syms = symbols_for_chart_cache(cfg.symbols, paper)
                write_m15_chart_cache(data_dir, syms)
            except Exception:
                log.debug("chart_cache write failed", exc_info=True)

            # Prop firm guard check
            if prop_guard:
                pf_ok, pf_reason = prop_guard.can_trade()
                if not pf_ok:
                    if "PROFIT TARGET" in pf_reason:
                        console.print(f"  [bold green]{pf_reason}[/bold green]")
                        if tg:
                            tg.notify_error(pf_reason)
                        log.info("PropFirmGuard: %s", pf_reason)
                        break
                    _sleep_interruptible(poll_interval)
                    continue

            if not risk_guard.can_trade():
                _sleep_interruptible(poll_interval)
                continue

            if not dd_breaker.can_trade():
                log.info("DrawdownBreaker blocking entries: %s", dd_breaker.reason())
                _sleep_interruptible(poll_interval)
                continue

            # Portfolio risk envelope from Claude agent (None if absent/expired)
            risk_config = load_risk_config(data_dir)

            sent_skip, sent_reason = sentiment.should_skip_trade("", "")
            if sent_skip:
                log.info("Sentiment filter (global): %s", sent_reason)
                _sleep_interruptible(poll_interval)
                continue

            paper_open = {p.symbol for p in paper.open_positions} if paper else set()
            total_open = len(paper_open) + sum(check_max_positions(cfg).values())

            if total_open >= cfg.max_concurrent:
                _sleep_interruptible(poll_interval)
                continue

            h4_cache: dict[str, object] = {}
            for symbol in cfg.symbols:
                if total_open >= cfg.max_concurrent:
                    break
                if symbol in paper_open:
                    continue

                for tf, strats in strategies_by_tf.items():
                    if total_open >= cfg.max_concurrent:
                        break
                    if symbol in paper_open:
                        break

                    df = broker.get_rates(symbol, timeframe=tf, count=500)

                    if tf == "H1":
                        has_mtf = any(isinstance(s, MTFPullback) for s in strats)
                        if has_mtf and symbol not in h4_cache:
                            h4_df = broker.get_rates(symbol, timeframe="H4", count=300)
                            if not h4_df.empty and len(h4_df) > 210:
                                from ta.trend import EMAIndicator
                                h4_df = h4_df.copy()
                                ef = EMAIndicator(h4_df["close"], window=8).ema_indicator()
                                es = EMAIndicator(h4_df["close"], window=21).ema_indicator()
                                et = EMAIndicator(h4_df["close"], window=200).ema_indicator()
                                last_ef = ef.iloc[-1]
                                last_es = es.iloc[-1]
                                last_et = et.iloc[-1]
                                last_p = h4_df["close"].iloc[-1]
                                import pandas as _pd
                                if not _pd.isna(last_ef) and not _pd.isna(last_es) and not _pd.isna(last_et):
                                    if last_ef > last_es and last_p > last_et:
                                        h4_cache[symbol] = "UP"
                                    elif last_ef < last_es and last_p < last_et:
                                        h4_cache[symbol] = "DOWN"
                                    else:
                                        h4_cache[symbol] = "NONE"
                                else:
                                    h4_cache[symbol] = "NONE"
                            else:
                                h4_cache[symbol] = "NONE"
                        for s in strats:
                            if isinstance(s, MTFPullback):
                                s.set_h4_trend(symbol, h4_cache.get(symbol, "NONE"))
                    if df.empty:
                        continue

                    candle_key = f"{symbol}:{tf}:{df.index[-1]}"

                    # Build open-sides map for correlation guard
                    open_sides: dict[str, Side] = {}
                    if paper:
                        for p in paper.open_positions:
                            open_sides[p.symbol] = p.side

                    for strat in strats:
                        if symbol in paper_open:
                            break
                        sig = strat.analyze(df, symbol)
                        if sig is None:
                            continue

                        if cfg.sl_tp_clamp_enabled:
                            sig = clamp_signal_to_history(
                                sig,
                                df,
                                lookback=cfg.sl_tp_lookback_bars,
                                max_atr_beyond=cfg.sl_tp_max_atr_beyond_extreme,
                            )

                        dedup_key = f"{candle_key}:{strat.name}:{sig.side.value}"
                        if last_signal.get(symbol) == dedup_key:
                            continue
                        last_signal[symbol] = dedup_key

                        if risk_config is not None and sig.symbol in risk_config.blocked_symbols:
                            log.info(
                                "RiskAgent BLOCKED %s %s: %s",
                                sig.side.value, sig.symbol, risk_config.summary,
                            )
                            continue

                        # AI Supervisor: calendar + regime + correlation + LLM
                        approval = supervisor.approve(
                            sig, df,
                            open_positions=paper_open,
                            open_sides=open_sides,
                        )
                        _ar = approval.reason or ""
                        llm_demo_override = (
                            cfg.demo
                            and cfg.llm_demo_override_skip
                            and approval.action == "skip"
                            and (
                                _ar.startswith("LLM score")
                                or _ar.startswith("LLM:")
                            )
                        )
                        if approval.action == "skip" and not llm_demo_override:
                            log.info(
                                "Supervisor BLOCKED %s %s: %s",
                                sig.side.value, sig.symbol, approval.reason,
                            )
                            if tg:
                                tg.notify_error(
                                    f"Blocked {sig.side.value} {sig.symbol}: {approval.reason}"
                                )
                            continue

                        if llm_demo_override:
                            log.warning(
                                "LLM_DEMO_OVERRIDE_SKIP: opening DEMO trade anyway | %s %s | supervisor said: %s",
                                sig.side.value,
                                sig.symbol,
                                approval.reason,
                            )
                            if tg:
                                tg.notify_error(
                                    f"DEMO override (LLM wanted skip): {sig.side.value} {sig.symbol} — {approval.reason}"
                                )

                        if (
                            cfg.max_concurrent_crypto > 0
                            and is_crypto_symbol(sig.symbol)
                        ):
                            crypto_open = count_open_crypto_positions(cfg, paper)
                            if crypto_open >= cfg.max_concurrent_crypto:
                                log.info(
                                    "Skip %s %s: crypto concurrent cap (%d/%d)",
                                    sig.side.value,
                                    sig.symbol,
                                    crypto_open,
                                    cfg.max_concurrent_crypto,
                                )
                                continue

                        log.info(
                            "Signal: %s %s %s @ %.5f (%s) [%s]",
                            sig.side.value, sig.symbol, sig.strategy,
                            sig.price, sig.reason, approval.reason,
                        )

                        # Capital gating: unverified strategies log the signal
                        # but do not submit orders. Flip via _VERIFIED_ALLOCATIONS
                        # in strategies.py once bootstrap passes.
                        _cap_w = float(getattr(strat, "capital_weight", 0.0))
                        if _cap_w <= 0.0:
                            log.info(
                                "GATED (unverified %s): %s %s @ %.5f — signal logged, no order",
                                strat.__class__.__name__, sig.side.value, sig.symbol, sig.price,
                            )
                            ledger.record(
                                side=sig.side.value, symbol=sig.symbol, strategy=sig.strategy,
                                price=sig.price, sl=sig.sl, tp=sig.tp, lot_size=0.0,
                                reason=sig.reason, mode="LIVE" if not cfg.demo else "DEMO",
                                status="gated_unverified",
                            )
                            continue

                        if not cfg.demo:
                            sig_lot = calculate_lot_size(sig, cfg, strat=strat)
                            if _cap_w != 1.0:
                                sig_lot = round(max(0.01, sig_lot * _cap_w), 2)
                            if approval.action == "resize":
                                sig_lot = round(max(0.01, sig_lot * approval.factor), 2)
                                log.info("Supervisor RESIZED lot %.2f -> %.2f: %s", sig_lot / approval.factor, sig_lot, approval.reason)
                            if risk_config is not None:
                                agent_mult = risk_config.global_multiplier * risk_config.symbol_multipliers.get(sig.symbol, 1.0)
                                if abs(agent_mult - 1.0) > 1e-6:
                                    new_lot = round(max(0.01, sig_lot * agent_mult), 2)
                                    log.info(
                                        "RiskAgent RESIZED lot %.2f -> %.2f (x%.2f) for %s",
                                        sig_lot, new_lot, agent_mult, sig.symbol,
                                    )
                                    sig_lot = new_lot
                            cfg_copy = cfg.model_copy()
                            cfg_copy.lot_size = sig_lot
                            ex = Executor(cfg_copy)
                            result = ex.execute(sig)
                            filled = result and result.get("retcode") == 10009
                            ledger.record(
                                side=sig.side.value,
                                symbol=sig.symbol,
                                strategy=sig.strategy,
                                price=sig.price,
                                sl=sig.sl,
                                tp=sig.tp,
                                lot_size=sig_lot,
                                reason=sig.reason,
                                mode="LIVE",
                                order_id=str(result.get("order")) if result else None,
                                deal_id=str(result.get("deal")) if result else None,
                                status="filled" if filled else "failed",
                            )
                            if tg:
                                if filled:
                                    tg.notify_fill(sig, result)
                                    total_open += 1
                                else:
                                    tg.notify_error(f"Order failed for {sig.symbol}: {result}")
                        else:
                            realized = paper.stats["realized_pnl_pips"] if paper else 0.0
                            sig_lot = calculate_demo_lot_size(sig, cfg, realized, strat=strat)
                            if _cap_w != 1.0:
                                sig_lot = round(max(0.01, sig_lot * _cap_w), 2)
                            if approval.action == "resize":
                                sig_lot = round(max(0.01, sig_lot * approval.factor), 2)
                            if risk_config is not None:
                                agent_mult = risk_config.global_multiplier * risk_config.symbol_multipliers.get(sig.symbol, 1.0)
                                if abs(agent_mult - 1.0) > 1e-6:
                                    new_lot = round(max(0.01, sig_lot * agent_mult), 2)
                                    log.info(
                                        "RiskAgent RESIZED demo lot %.2f -> %.2f (x%.2f) for %s",
                                        sig_lot, new_lot, agent_mult, sig.symbol,
                                    )
                                    sig_lot = new_lot
                            if prop_guard:
                                from forextrader.instruments import get_pip_size, pip_value_per_lot
                                max_risk = prop_guard.max_risk_per_trade()
                                sl_pips = abs(sig.price - sig.sl) / get_pip_size(sig.symbol)
                                pv = pip_value_per_lot(sig.symbol)
                                max_lot = max_risk / (sl_pips * pv) if sl_pips * pv > 0 else sig_lot
                                if sig_lot > max_lot:
                                    sig_lot = round(max(0.01, max_lot / 0.01) * 0.01, 2)

                            demo_tag = "[dim]DEMO[/dim]"
                            if llm_demo_override:
                                demo_tag = "[yellow]DEMO LLM-OVERRIDE[/yellow]"
                            console.print(
                                f"  {demo_tag} {sig.side.value} {sig.symbol} "
                                f"@ {sig.price:.5f} SL={sig.sl:.5f} TP={sig.tp:.5f} "
                                f"lot={sig_lot:.2f} ({sig.strategy}: {sig.reason})"
                            )
                            demo_reason = sig.reason
                            demo_mode = "DEMO"
                            if llm_demo_override:
                                demo_mode = "DEMO_LLM_SKIP_OVERRIDE"
                                demo_reason = f"{sig.reason} | LLM wanted SKIP: {approval.reason}"
                            db_id = ledger.record(
                                side=sig.side.value,
                                symbol=sig.symbol,
                                strategy=sig.strategy,
                                price=sig.price,
                                sl=sig.sl,
                                tp=sig.tp,
                                lot_size=sig_lot,
                                reason=demo_reason,
                                mode=demo_mode,
                                status="open",
                            )
                            if paper:
                                paper.open(sig, sig_lot, db_id=db_id)
                                paper_open.add(sig.symbol)
                                total_open += 1
                            if tg:
                                tg.notify_signal(
                                    sig, demo=True,
                                    regime=supervisor.last_regime.get(sig.symbol, ""),
                                    llm_score=supervisor._last_llm_score,
                                    llm_reasoning=supervisor._last_llm_reasoning or "",
                                )

            _write_open_positions(data_dir, cfg.demo, paper)
            _write_conditions(data_dir, cfg, sentiment, supervisor, paper, strategies_by_tf, h4_cache)

            _sleep_interruptible(poll_interval)
    finally:
        mt5_bridge.disconnect()
        if binance_bridge.is_connected():
            binance_bridge.disconnect()
        supervisor.close()
        sentiment.close()
        if cmd_handler:
            cmd_handler.stop()
        if tg:
            tg.notify_shutdown()
            tg.close()
        dd_breaker.close()
        ledger.close()
        log.info("Shutdown complete")


def _sleep_interruptible(seconds: int) -> None:
    for _ in range(seconds):
        if _SHUTDOWN:
            break
        time.sleep(1)
