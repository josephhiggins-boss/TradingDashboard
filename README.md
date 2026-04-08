# Forex Trader

MetaTrader 5 forex trading bot with multiple strategies, risk management, and Telegram notifications.

## Strategies

| Strategy | Timeframe | Type | Description |
|---|---|---|---|
| EMA Crossover | M15 | Trend-following | 8/21 EMA cross with RSI confirmation, 1:2 RR |
| RSI Mean Reversion | H1 | Mean reversion | RSI extremes + Bollinger Band confirmation |
| London Breakout | M15 | Breakout | Asian session range breakout at London open |

## Quick Start

```bash
# 1. Install
cd E:\Projects\ForexTrader
pip install -e .

# 2. Configure
cp .env.example .env
# Edit .env: add MT5_LOGIN, MT5_PASSWORD, MT5_SERVER

# 3. Run (demo mode by default)
python -m forextrader
```

## Prerequisites

- **MetaTrader 5** terminal installed and running (Windows only)
- A broker demo account (IC Markets, Pepperstone, OANDA, etc.)
- Python 3.10+

## Environment Variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `MT5_LOGIN` | Yes | - | MT5 account number |
| `MT5_PASSWORD` | Yes | - | MT5 password |
| `MT5_SERVER` | Yes | - | MT5 server name |
| `MT5_PATH` | No | auto | Path to terminal64.exe |
| `SYMBOLS` | No | `EURUSD,GBPUSD,USDJPY` | Comma-separated symbols |
| `RISK_PER_TRADE` | No | `0.01` | Risk per trade (1% of balance) |
| `LOT_SIZE` | No | `0.01` | Default lot size (micro lot) |
| `DEMO` | No | `true` | Set to `false` for live trading |
| `TELEGRAM_BOT_TOKEN` | No | - | Telegram bot token |
| `TELEGRAM_CHAT_ID` | No | - | Telegram chat ID |

## Backtesting

The backtester requires MT5 to be running (for historical data):

```python
from forextrader.backtester import run_all_backtests
from forextrader import mt5_bridge

mt5_bridge.connect(login, password, server)
df = mt5_bridge.get_rates_range("EURUSD", "M15", date_from, date_to)
reports = run_all_backtests({"EURUSD": df})
for r in reports:
    print(r.summary())
```

## Project Structure

```
src/forextrader/
  __init__.py
  __main__.py       <- entry point
  config.py         <- env loading + Config model
  mt5_bridge.py     <- MetaTrader 5 Python API wrapper
  strategies.py     <- EMA Crossover, RSI Mean Reversion, London Breakout
  executor.py       <- MT5 order execution
  risk.py           <- position sizing + risk management
  backtester.py     <- walk-forward backtester
  notifier.py       <- Telegram notifications with [FOREX] prefix
  runner.py         <- main loop
```

## Risk Warnings

- **Demo first.** Always test on a demo account before live trading.
- **Past performance != future results.** Backtests are not guarantees.
- **Forex is leveraged.** You can lose more than your deposit.
- **This is NOT financial advice.** Use entirely at your own risk.

## License

MIT
