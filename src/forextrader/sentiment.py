"""
Market sentiment engine -- aggregates Fear & Greed, news headlines,
keyword-based scoring, and scheduled LLM analysis into a trade filter.

Data sources:
  - Fear & Greed Index (alternative.me)  -- free
  - Financial news RSS (public feeds)    -- free
  - GPT-4o-mini analysis (twice daily)   -- ~$0.01/day
"""

from __future__ import annotations

import logging
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)

FEAR_GREED_URL = "https://api.alternative.me/fng/?limit=1&format=json"

NEWS_FEEDS: list[dict[str, str]] = [
    {
        "url": (
            "https://feeds.finance.yahoo.com/rss/2.0/headline?"
            "s=EURUSD=X,GBPUSD=X,JPY=X,GC=F,AUDUSD=X,BTC-USD,ETH-USD&region=US&lang=en-US"
        ),
        "name": "Yahoo Finance",
    },
    {"url": "https://www.investing.com/rss/news.rss", "name": "Investing.com"},
    {"url": "https://feeds.bbci.co.uk/news/business/rss.xml", "name": "BBC Business"},
]

BULLISH_KEYWORDS = [
    "rally", "surge", "soar", "jump", "gain", "rise", "bullish", "breakout",
    "record high", "strong", "upbeat", "optimis", "boost", "accelerat",
    "recover", "positive", "growth", "expand", "beat expectations",
    "rate cut", "stimulus", "dovish", "easing",
]
BEARISH_KEYWORDS = [
    "crash", "plunge", "drop", "fall", "decline", "slump", "bearish",
    "sell-off", "selloff", "weak", "pessimis", "fear", "recession",
    "downturn", "crisis", "risk-off", "hawkish", "tighten", "inflation",
    "miss expectations", "disappointing", "concern", "warn", "tariff",
    "trade war", "sanctions", "default", "debt ceiling",
]

ASSET_KEYWORDS: dict[str, list[str]] = {
    "XAUUSD": ["gold", "precious metal", "safe haven", "xau", "bullion"],
    "EURUSD": ["euro", "eur/usd", "eurozone", "ecb", "europe"],
    "GBPUSD": ["pound", "sterling", "gbp", "bank of england", "boe", "uk economy"],
    "USDJPY": ["yen", "jpy", "boj", "bank of japan", "japan"],
    "AUDUSD": ["aussie", "australian dollar", "aud", "rba", "australia"],
    "BTCUSD": ["bitcoin", "btc", "crypto", "digital asset", "spot etf bitcoin"],
    "ETHUSD": ["ethereum", "eth", "ether", "crypto"],
}

CACHE_TTL = 300  # 5 minutes


@dataclass
class HeadlineSentiment:
    title: str
    source: str
    sentiment: str  # "bullish", "bearish", "neutral"
    score: float    # -1.0 to +1.0
    relevant_assets: list[str] = field(default_factory=list)


@dataclass
class SentimentState:
    fear_greed_value: int = 50
    fear_greed_label: str = "Neutral"
    fear_greed_signal: str = "NEUTRAL"
    headlines: list[HeadlineSentiment] = field(default_factory=list)
    asset_scores: dict[str, float] = field(default_factory=dict)
    last_update: float = 0.0


LLM_SCHEDULE_HOURS_UTC = [7, 13]  # before London open, before NY open


class SentimentEngine:
    """Aggregates multiple sentiment sources into a unified trade filter."""

    def __init__(
        self,
        cache_ttl: int = CACHE_TTL,
        openai_api_key: str | None = None,
        data_dir: Path | None = None,
    ) -> None:
        self._http = httpx.Client(
            timeout=httpx.Timeout(10.0),
            headers={"User-Agent": "ForexTrader/1.0"},
            follow_redirects=True,
        )
        self._cache_ttl = cache_ttl
        self._state = SentimentState()

        self._llm: Any = None
        self._sdb: Any = None
        self._latest_llm: Any = None  # AnalysisResult | None
        self._scheduler_stop = threading.Event()
        self._scheduler_thread: threading.Thread | None = None

        if openai_api_key:
            from forextrader.llm_analyst import LLMAnalyst
            from forextrader.sentiment_db import SentimentDB
            self._llm = LLMAnalyst(openai_api_key)
            db_path = (data_dir or Path("data")) / "sentiment.db"
            self._sdb = SentimentDB(db_path)
            self._latest_llm = self._sdb.latest()
            log.info(
                "LLM sentiment enabled (schedule: %s UTC). "
                "Last analysis: %s",
                LLM_SCHEDULE_HOURS_UTC,
                self._latest_llm.timestamp[:16] if self._latest_llm else "none",
            )
            self._start_scheduler()

    def _start_scheduler(self) -> None:
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop, daemon=True, name="llm-scheduler",
        )
        self._scheduler_thread.start()

    def _scheduler_loop(self) -> None:
        last_run_hour: int | None = None
        while not self._scheduler_stop.is_set():
            now = datetime.now(timezone.utc)
            if now.hour in LLM_SCHEDULE_HOURS_UTC and last_run_hour != now.hour:
                try:
                    self.run_llm_analysis()
                    last_run_hour = now.hour
                except Exception:
                    log.error("Scheduled LLM analysis failed", exc_info=True)
            self._scheduler_stop.wait(60)

    def run_llm_analysis(self) -> Any:
        """Run LLM analysis on current headlines. Returns AnalysisResult."""
        if not self._llm or not self._sdb:
            return None
        self.refresh()
        titles = [h.title for h in self._state.headlines]
        log.info("Running LLM analysis on %d headlines", len(titles))
        result = self._llm.analyze(titles)
        self._sdb.save(result)
        self._latest_llm = result
        self._sdb.cleanup(keep_days=30)
        log.info("LLM analysis saved: %s", result.summary[:80])
        return result

    @property
    def latest_llm_analysis(self) -> Any:
        return self._latest_llm

    def close(self) -> None:
        self._scheduler_stop.set()
        if self._scheduler_thread:
            self._scheduler_thread.join(timeout=5)
        self._http.close()
        if self._sdb:
            self._sdb.close()

    def _is_stale(self) -> bool:
        return (time.time() - self._state.last_update) > self._cache_ttl

    def refresh(self) -> SentimentState:
        """Fetch fresh data from all sources."""
        self._fetch_fear_greed()
        self._fetch_news()
        self._compute_asset_scores()
        self._state.last_update = time.time()
        return self._state

    def get_state(self) -> SentimentState:
        if self._is_stale():
            try:
                self.refresh()
            except Exception:
                log.warning("Sentiment refresh failed", exc_info=True)
        return self._state

    def should_skip_trade(self, symbol: str, side: str = "") -> tuple[bool, str]:
        """
        Returns (should_skip, reason) based on sentiment.

        Rules:
          - If Fear & Greed is extreme (<15 or >85), skip all trades.
          - If LLM analysis opposes the trade direction with >=70% confidence, skip.
        """
        state = self.get_state()

        if state.fear_greed_value < 10:
            return True, f"Extreme Fear ({state.fear_greed_value}) -- sitting out"
        if state.fear_greed_value > 85:
            return True, f"Extreme Greed ({state.fear_greed_value}) -- sitting out"

        if side and symbol and self._latest_llm:
            from forextrader.llm_analyst import AnalysisResult
            llm: AnalysisResult = self._latest_llm
            bias = llm.asset_biases.get(symbol)
            if bias and bias.opposes(side):
                return True, (
                    f"LLM says {bias.bias} on {symbol} "
                    f"({bias.confidence}% confidence: {bias.reasoning})"
                )

        return False, ""

    def sentiment_bias(self, symbol: str) -> str:
        """Returns 'bullish', 'bearish', or 'neutral' for a specific asset."""
        state = self.get_state()
        score = state.asset_scores.get(symbol, 0.0)
        if score > 0.3:
            return "bullish"
        if score < -0.3:
            return "bearish"
        return "neutral"

    def snapshot(self) -> dict[str, Any]:
        """Full snapshot for the /sentiment command."""
        state = self.get_state()
        asset_sentiments = {}
        for sym, score in state.asset_scores.items():
            if score > 0.3:
                bias = "bullish"
            elif score < -0.3:
                bias = "bearish"
            else:
                bias = "neutral"
            asset_sentiments[sym] = {"score": score, "bias": bias}

        llm_data: dict[str, Any] | None = None
        if self._latest_llm:
            from forextrader.llm_analyst import AnalysisResult
            llm: AnalysisResult = self._latest_llm
            llm_data = {
                "summary": llm.summary,
                "timestamp": llm.timestamp,
                "risk_events": llm.risk_events,
                "asset_biases": {
                    sym: {
                        "bias": b.bias,
                        "confidence": b.confidence,
                        "reasoning": b.reasoning,
                    }
                    for sym, b in llm.asset_biases.items()
                },
            }

        return {
            "fear_greed_value": state.fear_greed_value,
            "fear_greed_label": state.fear_greed_label,
            "fear_greed_signal": state.fear_greed_signal,
            "news_headlines": [
                {"title": h.title, "source": h.source, "sentiment": h.sentiment}
                for h in state.headlines[:10]
            ],
            "asset_sentiments": asset_sentiments,
            "llm_analysis": llm_data,
        }

    # --- Data fetchers ---

    def _fetch_fear_greed(self) -> None:
        try:
            r = self._http.get(FEAR_GREED_URL)
            if r.status_code != 200:
                log.warning("Fear & Greed API returned %d", r.status_code)
                return
            data = r.json()
            entry = data.get("data", [{}])[0]
            value = int(entry.get("value", 50))
            label = entry.get("value_classification", "Neutral")
            self._state.fear_greed_value = value
            self._state.fear_greed_label = label

            if value < 25:
                self._state.fear_greed_signal = "EXTREME FEAR"
            elif value < 40:
                self._state.fear_greed_signal = "FEAR"
            elif value <= 60:
                self._state.fear_greed_signal = "NEUTRAL"
            elif value <= 75:
                self._state.fear_greed_signal = "GREED"
            else:
                self._state.fear_greed_signal = "EXTREME GREED"

            log.debug("Fear & Greed: %d (%s)", value, label)
        except Exception:
            log.warning("Failed to fetch Fear & Greed Index", exc_info=True)

    def _fetch_news(self) -> None:
        headlines: list[HeadlineSentiment] = []
        for feed in NEWS_FEEDS:
            try:
                r = self._http.get(feed["url"])
                if r.status_code != 200:
                    continue
                items = self._parse_rss(r.text, feed["name"])
                headlines.extend(items)
            except Exception:
                log.debug("Failed to fetch %s", feed["name"], exc_info=True)
        self._state.headlines = headlines
        log.debug("Fetched %d news headlines", len(headlines))

    def _parse_rss(self, xml_text: str, source: str) -> list[HeadlineSentiment]:
        results = []
        try:
            root = ET.fromstring(xml_text)
            for item in root.iter("item"):
                title_el = item.find("title")
                if title_el is None or not title_el.text:
                    continue
                title = title_el.text.strip()
                score = self._score_headline(title)
                sentiment = "bullish" if score > 0.2 else ("bearish" if score < -0.2 else "neutral")
                relevant = self._find_relevant_assets(title)
                results.append(HeadlineSentiment(
                    title=title,
                    source=source,
                    sentiment=sentiment,
                    score=score,
                    relevant_assets=relevant,
                ))
        except ET.ParseError:
            log.debug("RSS parse error for %s", source)
        return results[:20]

    @staticmethod
    def _score_headline(title: str) -> float:
        lower = title.lower()
        bull = sum(1 for kw in BULLISH_KEYWORDS if kw in lower)
        bear = sum(1 for kw in BEARISH_KEYWORDS if kw in lower)
        total = bull + bear
        if total == 0:
            return 0.0
        return (bull - bear) / total

    @staticmethod
    def _find_relevant_assets(title: str) -> list[str]:
        lower = title.lower()
        found = []
        for sym, keywords in ASSET_KEYWORDS.items():
            if any(kw in lower for kw in keywords):
                found.append(sym)
        return found

    def _compute_asset_scores(self) -> None:
        """Average sentiment score across relevant headlines per asset."""
        scores: dict[str, list[float]] = {sym: [] for sym in ASSET_KEYWORDS}
        for h in self._state.headlines:
            for sym in h.relevant_assets:
                if sym in scores:
                    scores[sym].append(h.score)
        self._state.asset_scores = {
            sym: (sum(vals) / len(vals)) if vals else 0.0
            for sym, vals in scores.items()
        }
