"""Entry point: python -m forextrader [run|backtest|walkforward]"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from rich.console import Console
from rich.table import Table


def _setup_basic_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )


def cmd_run(args: argparse.Namespace) -> None:
    from forextrader.runner import run
    run()


def cmd_backtest(args: argparse.Namespace) -> None:
    """Run all strategies on all pairs using MT5 historical data."""
    _setup_basic_logging()
    console = Console()

    from forextrader import mt5_bridge
    from forextrader.backtester import backtest_strategy, save_results
    from forextrader.config import load_config
    from forextrader.instruments import get_pip_size
    from forextrader.strategies import ALL_STRATEGIES, MTFPullback

    cfg = load_config()

    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        console.print("[red]Failed to connect to MT5[/red]")
        sys.exit(1)

    for sym in cfg.symbols:
        mt5_bridge.symbol_select(sym)

    bars = args.bars
    tf = args.timeframe
    console.print(f"\n  Backtesting {len(ALL_STRATEGIES)} strategies on {len(cfg.symbols)} pairs ({bars} {tf} bars, costs included)\n")

    from forextrader.backtester import _precompute

    has_mtf = any(isinstance(s, MTFPullback) for s in ALL_STRATEGIES)
    h1_strategies = [s for s in ALL_STRATEGIES if s.timeframe == "H1"]
    h4_strategies = [s for s in ALL_STRATEGIES if s.timeframe == "H4"]

    reports = []
    for symbol in cfg.symbols:
        df = mt5_bridge.get_rates(symbol, timeframe=tf, count=bars)
        if df.empty:
            console.print(f"  [yellow]No data for {symbol}[/yellow]")
            continue

        console.print(f"  Computing indicators for {symbol} ({len(df)} bars)...")
        pc = _precompute(df)

        for strat in h4_strategies:
            report = backtest_strategy(strat, df, symbol, precomputed_df=pc)
            reports.append(report)

        if h1_strategies:
            h1_df = mt5_bridge.get_rates(symbol, timeframe="H1", count=bars * 4)
            if h1_df.empty:
                continue
            h4_df_for_mtf = df if has_mtf else None
            h1_pc = _precompute(h1_df)
            for strat in h1_strategies:
                h4_arg = h4_df_for_mtf if isinstance(strat, MTFPullback) else None
                report = backtest_strategy(strat, h1_df, symbol, precomputed_df=h1_pc, h4_df=h4_arg)
                reports.append(report)

    mt5_bridge.disconnect()

    _print_results_table(console, reports)

    out_path = Path("data/backtest_results.json")
    save_results(reports, out_path)
    console.print(f"\n  Results saved to {out_path}\n")


def cmd_walkforward(args: argparse.Namespace) -> None:
    """Run walk-forward validation (train/test split) on all strategies."""
    _setup_basic_logging()
    console = Console()

    from forextrader import mt5_bridge
    from forextrader.backtester import walk_forward_test
    from forextrader.config import load_config
    from forextrader.strategies import ALL_STRATEGIES, MTFPullback

    cfg = load_config()

    if not mt5_bridge.connect(cfg.mt5_login, cfg.mt5_password, cfg.mt5_server, cfg.mt5_path):
        console.print("[red]Failed to connect to MT5[/red]")
        sys.exit(1)

    for sym in cfg.symbols:
        mt5_bridge.symbol_select(sym)

    bars = args.bars
    tf = args.timeframe
    train_ratio = args.train_ratio

    has_mtf = any(isinstance(s, MTFPullback) for s in ALL_STRATEGIES)
    h4_strategies = [s for s in ALL_STRATEGIES if s.timeframe == "H4"]
    h1_strategies = [s for s in ALL_STRATEGIES if s.timeframe == "H1"]

    console.print(
        f"\n  Walk-forward validation: {len(ALL_STRATEGIES)} strategies x "
        f"{len(cfg.symbols)} pairs ({bars} {tf} bars, {train_ratio:.0%} train / {1-train_ratio:.0%} test, costs included)\n"
    )

    results = []
    for symbol in cfg.symbols:
        df = mt5_bridge.get_rates(symbol, timeframe=tf, count=bars)
        if df.empty or len(df) < 400:
            console.print(f"  [yellow]Insufficient data for {symbol} ({len(df) if not df.empty else 0} bars)[/yellow]")
            continue

        console.print(f"  Processing {symbol} ({len(df)} bars)...")
        for strat in h4_strategies:
            wf = walk_forward_test(df, symbol, strat, train_ratio=train_ratio)
            results.append(wf)

        if h1_strategies:
            h1_df = mt5_bridge.get_rates(symbol, timeframe="H1", count=bars * 4)
            if h1_df.empty or len(h1_df) < 400:
                continue
            h4_df_for_mtf = df if has_mtf else None
            for strat in h1_strategies:
                h4_arg = h4_df_for_mtf if isinstance(strat, MTFPullback) else None
                wf = walk_forward_test(h1_df, symbol, strat, train_ratio=train_ratio, h4_df=h4_arg)
                results.append(wf)

    mt5_bridge.disconnect()

    _print_walkforward_table(console, results)

    out_path = Path("data/walkforward_results.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2))
    console.print(f"\n  Results saved to {out_path}\n")

    robust = [r for r in results if r["robust"]]
    fragile = [r for r in results if not r["robust"]]
    console.print(f"  [bold green]Robust (profitable out-of-sample): {len(robust)}[/bold green]")
    console.print(f"  [bold red]Fragile (unprofitable out-of-sample): {len(fragile)}[/bold red]")

    if fragile:
        console.print("\n  Fragile combinations (consider removing or re-tuning):")
        for r in fragile:
            console.print(f"    {r['strategy']} on {r['symbol']}: OOS P&L = {r['out_of_sample']['total_pnl']:.1f} pips")


def _print_results_table(console: Console, reports: list) -> None:
    table = Table(title="Backtest Results")
    table.add_column("Strategy", style="cyan")
    table.add_column("Symbol", style="green")
    table.add_column("Trades", justify="right")
    table.add_column("Win%", justify="right")
    table.add_column("PnL (pips)", justify="right")
    table.add_column("Avg PnL", justify="right")
    table.add_column("PF", justify="right")
    table.add_column("Max DD", justify="right")

    for r in reports:
        pnl_style = "green" if r.total_pnl_pips > 0 else "red"
        table.add_row(
            r.strategy,
            r.symbol,
            str(r.total_trades),
            f"{r.win_rate:.1f}%",
            f"[{pnl_style}]{r.total_pnl_pips:+.1f}[/{pnl_style}]",
            f"{r.avg_pnl:.1f}",
            f"{r.profit_factor:.2f}",
            f"{r.max_drawdown_pips:.1f}",
        )

    console.print(table)

    total_pnl = sum(r.total_pnl_pips for r in reports)
    total_trades = sum(r.total_trades for r in reports)
    total_wins = sum(r.wins for r in reports)
    wr = (total_wins / total_trades * 100) if total_trades else 0
    style = "bold green" if total_pnl > 0 else "bold red"
    console.print(f"\n  [{style}]TOTAL: {total_pnl:+.1f} pips across {total_trades} trades (win rate {wr:.1f}%)[/{style}]")


def _print_walkforward_table(console: Console, results: list) -> None:
    table = Table(title="Walk-Forward Validation")
    table.add_column("Strategy", style="cyan")
    table.add_column("Symbol", style="green")
    table.add_column("IS Trades", justify="right")
    table.add_column("IS PnL", justify="right")
    table.add_column("IS PF", justify="right")
    table.add_column("OOS Trades", justify="right")
    table.add_column("OOS PnL", justify="right")
    table.add_column("OOS PF", justify="right")
    table.add_column("Robust?", justify="center")

    for r in results:
        is_d = r["in_sample"]
        oos_d = r["out_of_sample"]
        is_style = "green" if is_d["total_pnl"] > 0 else "red"
        oos_style = "green" if oos_d["total_pnl"] > 0 else "red"
        robust = "[bold green]YES[/bold green]" if r["robust"] else "[bold red]NO[/bold red]"

        table.add_row(
            r["strategy"],
            r["symbol"],
            str(is_d["trades"]),
            f"[{is_style}]{is_d['total_pnl']:+.1f}[/{is_style}]",
            f"{is_d['profit_factor']:.2f}",
            str(oos_d["trades"]),
            f"[{oos_style}]{oos_d['total_pnl']:+.1f}[/{oos_style}]",
            f"{oos_d['profit_factor']:.2f}",
            robust,
        )

    console.print(table)


def main() -> None:
    parser = argparse.ArgumentParser(prog="forextrader", description="Forex Trading Bot")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("run", help="Start the live/demo trading bot (default)")

    bt = sub.add_parser("backtest", help="Run backtest on all strategies and pairs")
    bt.add_argument("--bars", type=int, default=5000, help="Number of bars to fetch (default: 5000 H4 bars ~ 3 years)")
    bt.add_argument("--timeframe", type=str, default="H4", help="Timeframe for candles (default: H4)")

    wf = sub.add_parser("walkforward", help="Walk-forward validation (train/test split)")
    wf.add_argument("--bars", type=int, default=5000, help="Number of bars to fetch (default: 5000 H4 bars ~ 3 years)")
    wf.add_argument("--timeframe", type=str, default="H4", help="Timeframe for candles (default: H4)")
    wf.add_argument("--train-ratio", type=float, default=0.67, help="Fraction for training (default: 0.67 = 67%%)")

    args = parser.parse_args()

    if args.command == "backtest":
        cmd_backtest(args)
    elif args.command == "walkforward":
        cmd_walkforward(args)
    else:
        cmd_run(args)


if __name__ == "__main__":
    main()
