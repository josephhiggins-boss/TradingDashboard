"""SQLite persistence for LLM sentiment analyses."""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from forextrader.llm_analyst import AnalysisResult, AssetBias

log = logging.getLogger(__name__)


class SentimentDB:
    """Store and retrieve LLM analysis results."""

    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._create_tables()

    def _create_tables(self) -> None:
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS analyses (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                ts       TEXT NOT NULL,
                summary  TEXT NOT NULL DEFAULT '',
                raw_json TEXT NOT NULL DEFAULT '{}',
                risk_events TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS asset_biases (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                analysis_id INTEGER NOT NULL,
                symbol      TEXT NOT NULL,
                bias        TEXT NOT NULL DEFAULT 'neutral',
                confidence  INTEGER NOT NULL DEFAULT 0,
                reasoning   TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (analysis_id) REFERENCES analyses(id)
            );
        """)
        self._conn.commit()

    def save(self, result: AnalysisResult) -> int:
        cur = self._conn.execute(
            "INSERT INTO analyses (ts, summary, raw_json, risk_events) VALUES (?, ?, ?, ?)",
            (
                result.timestamp,
                result.summary,
                result.raw_json,
                json.dumps(result.risk_events),
            ),
        )
        analysis_id = cur.lastrowid or 0
        for sym, bias in result.asset_biases.items():
            self._conn.execute(
                "INSERT INTO asset_biases (analysis_id, symbol, bias, confidence, reasoning) "
                "VALUES (?, ?, ?, ?, ?)",
                (analysis_id, sym, bias.bias, bias.confidence, bias.reasoning),
            )
        self._conn.commit()
        log.info("Saved LLM analysis #%d (%d asset biases)", analysis_id, len(result.asset_biases))
        return analysis_id

    def latest(self) -> AnalysisResult | None:
        """Get the most recent analysis."""
        row = self._conn.execute(
            "SELECT * FROM analyses ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        return self._row_to_result(dict(row))

    def recent(self, limit: int = 10) -> list[AnalysisResult]:
        rows = self._conn.execute(
            "SELECT * FROM analyses ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self._row_to_result(dict(r)) for r in rows]

    def _row_to_result(self, row: dict[str, Any]) -> AnalysisResult:
        analysis_id = row["id"]
        bias_rows = self._conn.execute(
            "SELECT * FROM asset_biases WHERE analysis_id = ?", (analysis_id,)
        ).fetchall()
        biases = {}
        for br in bias_rows:
            biases[br["symbol"]] = AssetBias(
                bias=br["bias"],
                confidence=br["confidence"],
                reasoning=br["reasoning"],
            )
        return AnalysisResult(
            summary=row["summary"],
            asset_biases=biases,
            risk_events=json.loads(row.get("risk_events") or "[]"),
            timestamp=row["ts"],
            raw_json=row.get("raw_json") or "{}",
        )

    def cleanup(self, keep_days: int = 30) -> int:
        """Delete analyses older than keep_days."""
        cur = self._conn.execute(
            "DELETE FROM analyses WHERE ts < datetime('now', ?)",
            (f"-{keep_days} days",),
        )
        self._conn.commit()
        return cur.rowcount

    def close(self) -> None:
        self._conn.close()
