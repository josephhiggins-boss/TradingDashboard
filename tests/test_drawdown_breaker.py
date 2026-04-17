"""Tests for DrawdownBreaker — synthetic equity curves tripping daily/weekly halts."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from forextrader.drawdown_breaker import DrawdownBreaker


@pytest.fixture
def tmp_db(tmp_path: Path) -> Path:
    return tmp_path / "test_trades.db"


def _utc(y: int, m: int, d: int, hh: int = 12) -> datetime:
    return datetime(y, m, d, hh, 0, 0, tzinfo=timezone.utc)


def test_arms_on_first_update(tmp_db: Path):
    b = DrawdownBreaker(db_path=tmp_db, now=_utc(2026, 4, 16))
    b.update_equity(100_000.0)
    s = b.state()
    assert s is not None
    assert s.baseline_day_equity == 100_000.0
    assert s.baseline_week_equity == 100_000.0
    assert not s.halt_day
    assert not s.halt_week
    assert b.can_trade()


def test_daily_trips_at_2pct_drop(tmp_db: Path):
    b = DrawdownBreaker(db_path=tmp_db, now=_utc(2026, 4, 16))
    b.update_equity(100_000.0)
    # 1.9% drop — no trip
    b.update_equity(98_100.0)
    assert b.can_trade()
    # 2.01% drop — trip
    b.update_equity(97_990.0)
    assert not b.can_trade()
    assert b.state().halt_day
    assert not b.state().halt_week


def test_weekly_trips_at_5pct_drop(tmp_db: Path):
    b = DrawdownBreaker(db_path=tmp_db, now=_utc(2026, 4, 16))
    b.update_equity(100_000.0)
    # Keep daily fresh (re-baseline by moving day forward), then drop 5.1% against week baseline
    b._now = _utc(2026, 4, 17)
    b.update_equity(98_000.0)   # new day baseline 98k; week still baselined at 100k
    b._now = _utc(2026, 4, 18)
    b.update_equity(94_900.0)   # -5.1% vs week baseline 100k
    assert not b.can_trade()
    assert b.state().halt_week
    # Daily: baseline today was 94.9k (this update) — shouldn't have tripped daily
    # (daily snapshot happens at rollover BEFORE the evaluation of drop).
    assert not b.state().halt_day


def test_daily_halt_clears_on_next_utc_day(tmp_db: Path):
    b = DrawdownBreaker(db_path=tmp_db, now=_utc(2026, 4, 16))
    b.update_equity(100_000.0)
    b.update_equity(97_000.0)  # -3% daily trip
    assert not b.can_trade()
    # Next UTC day -> halt should clear
    b._now = _utc(2026, 4, 17)
    b.update_equity(97_000.0)
    assert b.can_trade()
    assert not b.state().halt_day


def test_weekly_halt_clears_on_next_iso_week(tmp_db: Path):
    # Thursday 2026-04-16 ISO week = 2026-W16; Monday 2026-04-20 = 2026-W17
    b = DrawdownBreaker(db_path=tmp_db, now=_utc(2026, 4, 16))
    b.update_equity(100_000.0)
    b.update_equity(94_000.0)  # -6% -> weekly trip
    assert not b.can_trade()
    b._now = _utc(2026, 4, 20)  # Monday, new ISO week
    b.update_equity(94_000.0)
    assert b.can_trade()
    assert not b.state().halt_week


def test_halt_persists_across_restart(tmp_db: Path):
    b1 = DrawdownBreaker(db_path=tmp_db, now=_utc(2026, 4, 16))
    b1.update_equity(100_000.0)
    b1.update_equity(97_000.0)  # trip daily
    assert not b1.can_trade()
    b1.close()

    # Simulate restart same day -> halt must still be active
    b2 = DrawdownBreaker(db_path=tmp_db, now=_utc(2026, 4, 16, hh=18))
    assert b2.state() is not None
    assert b2.state().halt_day
    assert not b2.can_trade()
    # An equity update same day should NOT clear the halt
    b2.update_equity(97_500.0)
    assert not b2.can_trade()
    b2.close()

    # Restart next day -> halt clears on first update
    b3 = DrawdownBreaker(db_path=tmp_db, now=_utc(2026, 4, 17))
    b3.update_equity(97_000.0)
    assert b3.can_trade()


def test_daily_trips_but_weekly_already_halted(tmp_db: Path):
    b = DrawdownBreaker(db_path=tmp_db, now=_utc(2026, 4, 13))  # Monday W16
    b.update_equity(100_000.0)
    # 6% drop same day -> both daily and weekly trip
    b.update_equity(94_000.0)
    s = b.state()
    assert s.halt_day
    assert s.halt_week
    assert not b.can_trade()


def test_equity_rising_does_not_trip(tmp_db: Path):
    b = DrawdownBreaker(db_path=tmp_db, now=_utc(2026, 4, 16))
    b.update_equity(100_000.0)
    for eq in (100_500, 101_000, 102_500, 103_000):
        b.update_equity(float(eq))
        assert b.can_trade()


def test_half_kelly_inputs():
    """Sanity-check _half_kelly_from_floor matches hand calc for XAU MTF."""
    from forextrader.risk import _half_kelly_from_floor, HALF_KELLY_CAP
    # MTF: floor=1.29, avg_win=151.95, avg_loss=62.26
    # R = 2.441, W = 1.29 / (2.441 + 1.29) = 0.3459
    # f* = 0.3459 - (1-0.3459)/2.441 = 0.3459 - 0.2680 = 0.0779
    # half = 0.0389; capped at 0.005
    f = _half_kelly_from_floor(1.29, 151.95, 62.26)
    assert f == HALF_KELLY_CAP  # cap binds

    # DeltaER: floor=1.03, avg_win=135.54, avg_loss=70.42
    # R = 1.924, W = 1.03 / (1.924 + 1.03) = 0.3487
    # f* = 0.3487 - (1-0.3487)/1.924 = 0.3487 - 0.3386 = 0.01011
    # half = 0.00506; still above cap at 0.005 by a hair
    f2 = _half_kelly_from_floor(1.03, 135.54, 70.42)
    assert f2 == HALF_KELLY_CAP  # cap binds (or is right at it)

    # Degenerate: floor <= 1 -> 0
    assert _half_kelly_from_floor(1.0, 100.0, 50.0) == 0.0
    assert _half_kelly_from_floor(0.8, 100.0, 50.0) == 0.0
    # Pathological inputs -> 0
    assert _half_kelly_from_floor(1.5, 0.0, 50.0) == 0.0
    assert _half_kelly_from_floor(1.5, 100.0, 0.0) == 0.0


def test_half_kelly_below_cap():
    """A small edge should give a Kelly fraction below the cap."""
    from forextrader.risk import _half_kelly_from_floor
    # floor=1.05, R=1.0 (symmetric) -> W = 1.05/2.05 = 0.5122
    # f* = 0.5122 - (1-0.5122)/1.0 = 0.0244; half = 0.0122 -> still above cap
    # Use floor=1.02, R=1.0: W=0.5050, f*=0.01, half=0.005 — right at cap
    # floor=1.01, R=1.0: W=0.5025, f*=0.005, half=0.0025 — below cap
    f = _half_kelly_from_floor(1.01, 100.0, 100.0)
    assert 0 < f < 0.005
