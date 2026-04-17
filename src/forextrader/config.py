"""Configuration loaded from environment / .env file."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, Field

_ENV_LOADED = False


def _ensure_env() -> None:
    global _ENV_LOADED
    if _ENV_LOADED:
        return
    env_path = Path.cwd() / ".env"
    if env_path.exists():
        load_dotenv(env_path, override=False)
    _ENV_LOADED = True


class Config(BaseModel):
    mt5_login: int
    mt5_password: str
    mt5_server: str
    mt5_path: str | None = None

    symbols: list[str] = Field(default_factory=lambda: [
        "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "NZDUSD", "USDCAD", "XAUUSD",
        "BTCUSD", "ETHUSD", "SOLUSD",
    ])
    risk_per_trade: float = 0.01
    lot_size: float = 0.01
    demo: bool = True

    max_concurrent: int = 3
    # Cap simultaneous crypto (BTC/ETH) positions; 0 = no separate limit (only max_concurrent applies)
    max_concurrent_crypto: int = 1
    daily_loss_limit: int = 3

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    openai_api_key: str = ""
    anthropic_api_key: str = ""

    # Claude portfolio risk agent (writes data/risk_config.json consumed by runner)
    risk_agent_enabled: bool = True
    risk_agent_model: str = "claude-opus-4-6"
    risk_agent_max_tokens: int = 4096

    # Binance Futures (for SOLUSD and optionally other crypto)
    binance_api_key: str = ""
    binance_secret: str = ""
    binance_testnet: bool = True
    # Symbols routed to Binance instead of MT5
    binance_symbols: list[str] = Field(default_factory=lambda: ["SOLUSD"])

    news_buffer_before_hours: float = 4.0
    news_buffer_after_hours: float = 1.0

    # Prop firm challenge mode
    prop_firm_mode: bool = False
    prop_firm_name: str = "IC Funded"
    prop_firm_account_size: float = 10_000.0
    prop_firm_phase: int = 1
    prop_firm_profit_target_pct: float = 10.0
    prop_firm_daily_dd_pct: float = 4.0
    prop_firm_total_dd_pct: float = 8.0
    prop_firm_risk_per_trade_pct: float = 1.5

    # LLM open-position monitor (manage SL/TP / partial / close while trade is open)
    position_monitor_enabled: bool = True
    position_monitor_execute: bool = False  # if False: log advice only (shadow mode)
    position_monitor_min_sec_between_llm: int = 90
    position_monitor_min_sec_between_actions: int = 45
    position_monitor_fallback_sec: int = 240  # re-check without new H1 bar
    position_monitor_max_llm_per_min: int = 12
    position_monitor_model: str = "gpt-4o"

    # DEMO only: if LLM returns skip (low score), still open paper trade and tag ledger — for comparing LLM vs outcomes
    llm_demo_override_skip: bool = False

    # Cap TP vs recent range highs/lows (see sl_tp_sanity.py); set false to use raw strategy ATR targets only
    sl_tp_clamp_enabled: bool = True
    sl_tp_lookback_bars: int = 400
    sl_tp_max_atr_beyond_extreme: float = 1.5

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)


def load_config() -> Config:
    """Build Config from environment variables."""
    _ensure_env()

    login = os.environ.get("MT5_LOGIN", "").strip()
    if not login:
        raise RuntimeError("MT5_LOGIN not set in .env")

    password = os.environ.get("MT5_PASSWORD", "").strip()
    if not password:
        raise RuntimeError("MT5_PASSWORD not set in .env")

    server = os.environ.get("MT5_SERVER", "").strip()
    if not server:
        raise RuntimeError("MT5_SERVER not set in .env")

    raw_symbols = os.environ.get(
        "SYMBOLS",
        "EURUSD,GBPUSD,USDJPY,AUDUSD,NZDUSD,USDCAD,XAUUSD,BTCUSD,ETHUSD,SOLUSD",
    ).strip()
    symbols = [s.strip() for s in raw_symbols.split(",") if s.strip()]

    return Config(
        mt5_login=int(login),
        mt5_password=password,
        mt5_server=server,
        mt5_path=os.environ.get("MT5_PATH", "").strip() or None,
        symbols=symbols,
        risk_per_trade=float(os.environ.get("RISK_PER_TRADE", "0.01")),
        lot_size=float(os.environ.get("LOT_SIZE", "0.01")),
        demo=os.environ.get("DEMO", "true").strip().lower() in ("true", "1", "yes"),
        max_concurrent=int(os.environ.get("MAX_CONCURRENT", "1")),
        max_concurrent_crypto=int(os.environ.get("MAX_CONCURRENT_CRYPTO", "1")),
        daily_loss_limit=int(os.environ.get("DAILY_LOSS_LIMIT", "2")),
        telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        openai_api_key=os.environ.get("OPENAI_API_KEY", "").strip(),
        anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY", "").strip(),
        risk_agent_enabled=os.environ.get("RISK_AGENT_ENABLED", "true").strip().lower()
        in ("true", "1", "yes"),
        risk_agent_model=os.environ.get("RISK_AGENT_MODEL", "claude-opus-4-6").strip(),
        risk_agent_max_tokens=int(os.environ.get("RISK_AGENT_MAX_TOKENS", "4096")),
        binance_api_key=os.environ.get("BINANCE_API_KEY", "").strip(),
        binance_secret=os.environ.get("BINANCE_SECRET", "").strip(),
        binance_testnet=os.environ.get("BINANCE_TESTNET", "true").strip().lower() in ("true", "1", "yes"),
        binance_symbols=[
            s.strip()
            for s in os.environ.get("BINANCE_SYMBOLS", "SOLUSD").split(",")
            if s.strip()
        ],
        news_buffer_before_hours=float(os.environ.get("NEWS_BUFFER_BEFORE_HOURS", "4.0")),
        news_buffer_after_hours=float(os.environ.get("NEWS_BUFFER_AFTER_HOURS", "1.0")),
        prop_firm_mode=os.environ.get("PROP_FIRM_MODE", "false").strip().lower() in ("true", "1", "yes"),
        prop_firm_name=os.environ.get("PROP_FIRM_NAME", "IC Funded").strip(),
        prop_firm_account_size=float(os.environ.get("PROP_FIRM_ACCOUNT_SIZE", "10000")),
        prop_firm_phase=int(os.environ.get("PROP_FIRM_PHASE", "1")),
        prop_firm_profit_target_pct=float(os.environ.get("PROP_FIRM_PROFIT_TARGET_PCT", "10.0")),
        prop_firm_daily_dd_pct=float(os.environ.get("PROP_FIRM_DAILY_DD_PCT", "4.0")),
        prop_firm_total_dd_pct=float(os.environ.get("PROP_FIRM_TOTAL_DD_PCT", "8.0")),
        prop_firm_risk_per_trade_pct=float(os.environ.get("PROP_FIRM_RISK_PER_TRADE_PCT", "1.5")),
        position_monitor_enabled=os.environ.get("POSITION_MONITOR_ENABLED", "true").strip().lower()
        in ("true", "1", "yes"),
        position_monitor_execute=os.environ.get("POSITION_MONITOR_EXECUTE", "false").strip().lower()
        in ("true", "1", "yes"),
        position_monitor_min_sec_between_llm=int(os.environ.get("POSITION_MONITOR_MIN_SEC_BETWEEN_LLM", "90")),
        position_monitor_min_sec_between_actions=int(
            os.environ.get("POSITION_MONITOR_MIN_SEC_BETWEEN_ACTIONS", "45")
        ),
        position_monitor_fallback_sec=int(os.environ.get("POSITION_MONITOR_FALLBACK_SEC", "240")),
        position_monitor_max_llm_per_min=int(os.environ.get("POSITION_MONITOR_MAX_LLM_PER_MIN", "12")),
        position_monitor_model=os.environ.get("POSITION_MONITOR_MODEL", "gpt-4o").strip(),
        llm_demo_override_skip=os.environ.get("LLM_DEMO_OVERRIDE_SKIP", "false").strip().lower()
        in ("true", "1", "yes"),
        sl_tp_clamp_enabled=os.environ.get("SL_TP_CLAMP_ENABLED", "true").strip().lower()
        in ("true", "1", "yes"),
        sl_tp_lookback_bars=int(os.environ.get("SL_TP_LOOKBACK_BARS", "400")),
        sl_tp_max_atr_beyond_extreme=float(os.environ.get("SL_TP_MAX_ATR_BEYOND_EXTREME", "1.5")),
    )
