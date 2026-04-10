"""Orchestrates LLM position management with policy validation and execution."""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from forextrader import mt5_bridge
from forextrader.config import Config
from forextrader.executor import Executor
from forextrader.llm_position_advisor import LLMPositionAdvisor
from forextrader.position_policy import ValidatedAction, validate_advice, validate_sl_tp
from forextrader.sl_tp_sanity import clamp_tp_price, open_position_tp_history_context
from forextrader.position_snapshot import PositionView, h1_bar_time, snapshots_for_runner
from forextrader.regime import RegimeDetector
from forextrader.strategies import Side

log = logging.getLogger(__name__)

# Recent OHLC lines for the advisor (same H1 series as TP-vs-range / clamp below).
BARS_SUMMARY_TAIL = 8


def _bars_summary_from_df(df: pd.DataFrame | None, *, tail: int = BARS_SUMMARY_TAIL) -> str:
    """Last `tail` completed H1 rows as text — must use the same df as history_context / clamp."""
    if df is None or df.empty:
        return "(no data)"
    n = min(tail, len(df))
    chunk = df.tail(n)
    lines = []
    for ts, row in chunk.iterrows():
        lines.append(
            f"{ts} O={row['open']:.5f} H={row['high']:.5f} L={row['low']:.5f} C={row['close']:.5f}"
        )
    return "\n".join(lines)


class PositionMonitor:
    def __init__(
        self,
        cfg: Config,
        data_dir: Path,
        *,
        regime_detector: RegimeDetector | None = None,
    ) -> None:
        self._cfg = cfg
        self._data_dir = data_dir
        self._regime = regime_detector or RegimeDetector()
        self._advisor: LLMPositionAdvisor | None = None
        if cfg.openai_api_key and cfg.position_monitor_enabled:
            self._advisor = LLMPositionAdvisor(
                api_key=cfg.openai_api_key,
                model=cfg.position_monitor_model,
            )
        self._last_llm: dict[int, float] = {}
        self._last_h1: dict[str, Any] = {}
        self._last_action: dict[int, float] = {}
        self._llm_times: deque[float] = deque(maxlen=64)

    def _macro_block(self) -> str:
        try:
            p = self._data_dir / "conditions.json"
            if not p.exists():
                return ""
            data = json.loads(p.read_text(encoding="utf-8"))
            fg = data.get("fear_greed") or {}
            return f"Fear&Greed: {fg.get('value', 'n/a')} ({fg.get('label', '')})"
        except Exception:
            return ""

    def _should_eval(self, pos: PositionView, now: float) -> bool:
        tid = pos.ticket
        min_gap = float(self._cfg.position_monitor_min_sec_between_llm)
        if tid in self._last_llm and now - self._last_llm[tid] < min_gap:
            return False

        sym = pos.symbol
        t_h1 = h1_bar_time(sym)
        if t_h1 is None:
            return True

        prev = self._last_h1.get(sym)
        new_bar = prev is None or t_h1 != prev
        self._last_h1[sym] = t_h1

        if new_bar:
            return True

        fb = float(self._cfg.position_monitor_fallback_sec)
        if tid not in self._last_llm:
            return True
        return now - self._last_llm[tid] >= fb

    def _rate_limit_global(self, now: float) -> bool:
        cap = int(self._cfg.position_monitor_max_llm_per_min)
        cutoff = now - 60.0
        while self._llm_times and self._llm_times[0] < cutoff:
            self._llm_times.popleft()
        return len(self._llm_times) < cap

    def _can_act(self, ticket: int, now: float) -> bool:
        gap = float(self._cfg.position_monitor_min_sec_between_actions)
        return ticket not in self._last_action or now - self._last_action[ticket] >= gap

    def _append_log(self, row: dict[str, Any]) -> None:
        path = self._data_dir / "position_monitor_log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        row["ts"] = datetime.now(timezone.utc).isoformat()
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

    def run_once(
        self,
        *,
        paper: Any,
        executor: Executor,
        demo: bool,
        risk_guard: Any | None = None,
        prop_guard: Any | None = None,
        supervisor: Any | None = None,
    ) -> None:
        if not self._cfg.position_monitor_enabled or self._advisor is None:
            return

        views = snapshots_for_runner(demo, paper)
        if not views:
            return

        now = time.time()
        if not self._rate_limit_global(now):
            return

        h4_cache: dict[str, str] = {}

        for pos in views:
            if not self._should_eval(pos, now):
                continue
            if not self._rate_limit_global(now):
                break

            tick = mt5_bridge.get_tick(pos.symbol)
            if tick is None:
                continue
            bid, ask = tick["bid"], tick["ask"]
            pnl_pips = pos.pnl_pips(bid, ask)

            if pos.symbol not in h4_cache:
                h4_df = mt5_bridge.get_rates(pos.symbol, "H4", 220)
                if h4_df is not None and len(h4_df) > 200:
                    h4_cache[pos.symbol] = self._regime.detect(h4_df).value
                else:
                    h4_cache[pos.symbol] = "unknown"
            regime = h4_cache[pos.symbol]

            macro = self._macro_block()

            df_h1 = mt5_bridge.get_rates(
                pos.symbol, "H1", max(500, self._cfg.sl_tp_lookback_bars + 50)
            )
            bars = _bars_summary_from_df(df_h1)
            history_ctx = ""
            if df_h1 is not None and not df_h1.empty:
                history_ctx = open_position_tp_history_context(
                    pos.side,
                    pos.tp,
                    df_h1,
                    lookback=self._cfg.sl_tp_lookback_bars,
                    max_atr_beyond=self._cfg.sl_tp_max_atr_beyond_extreme,
                )

            raw = self._advisor.advise(
                pos,
                bid=bid,
                ask=ask,
                pnl_pips=pnl_pips,
                regime=regime,
                macro_lines=macro,
                bars_summary=bars,
                history_context=history_ctx,
            )
            self._llm_times.append(now)
            self._last_llm[pos.ticket] = now

            validated = validate_advice(
                raw,
                symbol=pos.symbol,
                side=pos.side,
                bid=bid,
                ask=ask,
                current_sl=pos.sl,
                current_tp=pos.tp,
                volume=pos.volume,
                allow_widen_sl=False,
            )

            if (
                validated.action == "set_levels"
                and self._cfg.sl_tp_clamp_enabled
                and df_h1 is not None
                and not df_h1.empty
                and validated.tp is not None
            ):
                from forextrader.strategies import Side as SideEnum

                sde = SideEnum.BUY if pos.side == SideEnum.BUY.value else SideEnum.SELL
                new_tp, tp_clamped = clamp_tp_price(
                    sde,
                    validated.tp,
                    df_h1,
                    lookback=self._cfg.sl_tp_lookback_bars,
                    max_atr_beyond=self._cfg.sl_tp_max_atr_beyond_extreme,
                )
                if tp_clamped:
                    sl_v, tp_v, err = validate_sl_tp(
                        pos.symbol,
                        pos.side,
                        bid,
                        ask,
                        validated.sl,
                        new_tp,
                        allow_widen_sl=False,
                        original_sl=pos.sl,
                    )
                    if not err and tp_v is not None:
                        final_sl = sl_v if sl_v is not None else validated.sl
                        validated = ValidatedAction(
                            "set_levels",
                            0.0,
                            final_sl,
                            tp_v,
                            "set_levels_tp_clamped_to_history",
                        )
                        log.info(
                            "PositionMonitor: TP clamped to history for %s #%s",
                            pos.symbol,
                            pos.ticket,
                        )
                    else:
                        log.warning(
                            "PositionMonitor: TP history clamp skipped (broker policy): %s",
                            err or "unknown",
                        )

            execute = self._cfg.position_monitor_execute
            shadow = not execute

            log.info(
                "PositionMonitor %s #%s raw=%s validated=%s execute=%s",
                pos.symbol,
                pos.ticket,
                raw.get("action"),
                validated.action,
                execute,
            )

            self._append_log({
                "ticket": pos.ticket,
                "symbol": pos.symbol,
                "raw": raw,
                "validated": {
                    "action": validated.action,
                    "close_fraction": validated.close_fraction,
                    "sl": validated.sl,
                    "tp": validated.tp,
                },
                "execute": execute,
                "shadow": shadow,
            })

            if validated.action == "hold" or not execute:
                continue

            if not self._can_act(pos.ticket, now):
                continue

            if demo and paper is not None:
                self._execute_demo(pos, validated, paper, risk_guard, prop_guard, supervisor)
            else:
                self._execute_live(pos, validated, executor)

            self._last_action[pos.ticket] = time.time()

    def _execute_demo(
        self,
        pos: PositionView,
        validated: ValidatedAction,
        paper: Any,
        risk_guard: Any | None,
        prop_guard: Any | None,
        supervisor: Any | None,
    ) -> None:
        lid = pos.ledger_id
        if lid is None:
            return

        if validated.action == "close_full":
            pnl = paper.close_market(lid)
            if pnl is not None and risk_guard is not None:
                risk_guard.record_close(pnl, "tp" if pnl > 0 else "sl")
            if pnl is not None and prop_guard is not None:
                from forextrader.instruments import pip_value_per_lot

                pv = pip_value_per_lot(pos.symbol)
                pnl_usd = pnl * pv * pos.volume
                prop_guard.record_trade(pnl_usd, won=(pnl > 0))
            if (
                pnl is not None
                and supervisor is not None
                and supervisor.llm_scorer is not None
            ):
                supervisor.llm_scorer.update_trade_outcome(
                    pos.symbol,
                    pos.strategy,
                    outcome="win" if pnl > 0 else "loss",
                    pnl_pips=pnl,
                )

        elif validated.action == "close_partial":
            paper.close_partial(lid, validated.close_fraction)

        elif validated.action == "set_levels":
            if validated.sl is not None and validated.tp is not None:
                paper.apply_sltp(lid, validated.sl, validated.tp)

    def _execute_live(self, pos: PositionView, validated: ValidatedAction, executor: Executor) -> None:
        s = Side.BUY if pos.side == "BUY" else Side.SELL

        if validated.action == "close_full":
            executor.close_position(pos.symbol, pos.ticket, pos.volume, s)

        elif validated.action == "close_partial":
            step = 0.01
            raw = pos.volume * validated.close_fraction
            vol = round(raw / step) * step
            vol = round(min(max(step, vol), pos.volume - step), 2)
            if vol >= step:
                executor.close_position(pos.symbol, pos.ticket, vol, s)

        elif validated.action == "set_levels":
            if validated.sl is not None and validated.tp is not None:
                executor.modify_sltp(pos.symbol, pos.ticket, validated.sl, validated.tp)
