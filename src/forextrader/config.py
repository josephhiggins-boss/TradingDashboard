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

    symbols: list[str] = Field(default_factory=lambda: ["EURUSD", "GBPUSD", "USDJPY"])
    risk_per_trade: float = 0.01
    lot_size: float = 0.01
    demo: bool = True

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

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

    raw_symbols = os.environ.get("SYMBOLS", "EURUSD,GBPUSD,USDJPY").strip()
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
        telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
    )
