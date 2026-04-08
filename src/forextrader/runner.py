"""Main loop: connect to MT5 -> poll candles -> analyze -> execute."""

from __future__ import annotations

import logging
import signal
import sys
import time
from pathlib import Path

from rich.console import Console
from rich.logging import RichHandler

from forextrader import mt5_bridge
from forextrader.config import Config, load_config
from forextrader.executor import Executor
from forextrader.notifier import TelegramNotifier
from forextrader.risk import calculate_lot_size, check_max_positions
from forextrader.strategies import ALL_STRATEGIES, Strategy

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


def run() -> None:
    data_dir = Path("data")
    _setup_logging(data_dir)

    cfg = load_config()

    mode = "[bold green]DEMO[/bold green]" if cfg.demo else "[bold red]LIVE[/bold red]"
    console.print(f"\n  Forex Trader  |  Mode: {mode}")
    console.print(f"  Symbols: {', '.join(cfg.symbols)}")
    console.print(f"  Lot size: {cfg.lot_size}  |  Risk/trade: {cfg.risk_per_trade*100:.1f}%\n")

    signal.signal(signal.SIGINT, _handle_shutdown)
    if sys.platform != "win32":
        signal.signal(signal.SIGTERM, _handle_shutdown)

    tg: TelegramNotifier | None = None
    if cfg.telegram_enabled:
        tg = TelegramNotifier(cfg.telegram_bot_token, cfg.telegram_chat_id)
        tg.notify_startup(symbols=cfg.symbols, lot_size=cfg.lot_size, demo=cfg.demo)
        log.info("Telegram notifications enabled")

    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        console.print("[red]Failed to connect to MetaTrader 5[/red]")
        if tg:
            tg.notify_error("Failed to connect to MT5")
            tg.close()
        return

    executor = Executor(cfg)

    strategies_by_tf: dict[str, list[Strategy]] = {}
    for s in ALL_STRATEGIES:
        strategies_by_tf.setdefault(s.timeframe, []).append(s)

    poll_interval = 15

    log.info("Starting main loop (poll every %ds)...", poll_interval)
    try:
        while not _SHUTDOWN:
            pos_counts = check_max_positions(cfg)

            for symbol in cfg.symbols:
                if pos_counts.get(symbol, 0) >= 1:
                    continue

                for tf, strats in strategies_by_tf.items():
                    df = mt5_bridge.get_rates(symbol, timeframe=tf, count=500)
                    if df.empty:
                        continue

                    for strat in strats:
                        sig = strat.analyze(df, symbol)
                        if sig is None:
                            continue

                        log.info("Signal: %s %s %s @ %.5f (%s)", sig.side.value, sig.symbol, sig.strategy, sig.price, sig.reason)

                        if not cfg.demo:
                            sig_lot = calculate_lot_size(sig, cfg)
                            cfg_copy = cfg.model_copy()
                            cfg_copy.lot_size = sig_lot
                            ex = Executor(cfg_copy)
                            result = ex.execute(sig)
                            if tg:
                                if result and result.get("retcode") == 10009:
                                    tg.notify_fill(sig, result)
                                else:
                                    tg.notify_error(f"Order failed for {sig.symbol}: {result}")
                        else:
                            console.print(
                                f"  [dim]DEMO[/dim] {sig.side.value} {sig.symbol} "
                                f"@ {sig.price:.5f} SL={sig.sl:.5f} TP={sig.tp:.5f} "
                                f"({sig.strategy}: {sig.reason})"
                            )
                            if tg:
                                tg.notify_signal(sig, demo=True)

            _sleep_interruptible(poll_interval)
    finally:
        mt5_bridge.disconnect()
        if tg:
            tg.notify_shutdown()
            tg.close()
        log.info("Shutdown complete")


def _sleep_interruptible(seconds: int) -> None:
    for _ in range(seconds):
        if _SHUTDOWN:
            break
        time.sleep(1)
