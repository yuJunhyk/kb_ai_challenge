"""시그널 5종 단위 테스트 (설계서 §13).

설계서 §13 표의 9개 케이스를 모두 포함한다.
"""

from __future__ import annotations

import datetime
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.models import (  # noqa: E402
    STATUS_COMPLIED,
    STATUS_NOT_APPLICABLE,
    STATUS_VIOLATED,
    Holding,
    Order,
    Trade,
)
from core import signals  # noqa: E402

TODAY = datetime.date(2026, 8, 1)


def make_ohlcv(closes: list[float], volumes: list[float] | None = None) -> pd.DataFrame:
    n = len(closes)
    idx = pd.bdate_range(end=TODAY, periods=n)
    data = {"Open": closes, "High": closes, "Low": closes, "Close": closes}
    if volumes is None:
        volumes = [1_000_000.0] * n
    data["Volume"] = volumes
    return pd.DataFrame(data, index=idx)


def make_order(**kwargs) -> Order:
    defaults = dict(
        ticker="005930",
        name="테스트종목",
        side="buy",
        order_type="limit",
        amount_krw=1_000_000,
        is_split=False,
        date=TODAY,
    )
    defaults.update(kwargs)
    return Order(**defaults)


# --------------------------------------------------------------- ret_n_days


def test_급등_위반():
    """5일 +34%, threshold 20 → violated"""
    closes = [100.0] * 20 + [100.0, 105.0, 112.0, 120.0, 128.0, 134.0]
    result = signals.ret_n_days(make_ohlcv(closes), window_days=5, threshold_pct=20.0)

    assert result.status == STATUS_VIOLATED
    assert result.metric == pytest.approx(34.0)
    assert "직전 5일 +34.0%" in result.evidence


def test_급등_준수():
    """5일 +2.1% → complied"""
    closes = [100.0] * 20 + [100.0, 100.4, 100.8, 101.2, 101.7, 102.1]
    result = signals.ret_n_days(make_ohlcv(closes), window_days=5, threshold_pct=20.0)

    assert result.status == STATUS_COMPLIED
    assert result.metric == pytest.approx(2.1)


def test_급등_경계_정확히_20퍼센트는_위반():
    """5일 정확히 +20.0% → violated (이상 조건)

    부동소수점 오차로 19.999...가 되어도 위반으로 판정해야 한다.
    """
    closes = [100.0] * 20 + [100.0, 104.0, 108.0, 112.0, 116.0, 120.0]
    result = signals.ret_n_days(make_ohlcv(closes), window_days=5, threshold_pct=20.0)

    assert result.status == STATUS_VIOLATED
    assert result.metric == pytest.approx(20.0)


def test_데이터_부족_예외없이_판정불가():
    """OHLCV 3일치만 존재 → 예외 없이 not_applicable"""
    result = signals.ret_n_days(
        make_ohlcv([100.0, 101.0, 102.0]), window_days=5, threshold_pct=20.0
    )

    assert result.status == STATUS_NOT_APPLICABLE


def test_거래량_배수는_증거에만_붙고_판정을_바꾸지_않는다():
    """거래량이 폭증해도 수익률이 임계 미만이면 준수다 (§5.2)."""
    closes = [100.0] * 70 + [100.0, 100.4, 100.8, 101.2, 101.7, 102.1]
    volumes = [1_000_000.0] * 70 + [10_000_000.0] * 6
    result = signals.ret_n_days(
        make_ohlcv(closes, volumes), window_days=5, threshold_pct=20.0
    )

    assert result.status == STATUS_COMPLIED
    assert "거래량 평시" in result.evidence


# ------------------------------------------------------------ unrealized_pnl


def test_손실_추가매수_위반():
    """보유 -14%, threshold -10 → violated"""
    holding = Holding(ticker="005930", name="테스트종목", quantity=10, avg_price=10_000)
    result = signals.unrealized_pnl(holding, current_price=8_600, threshold_pct=-10.0)

    assert result.status == STATUS_VIOLATED
    assert result.metric == pytest.approx(-14.0)
    assert "-14.0% 손실" in result.evidence


def test_미보유_종목은_판정불가():
    """holdings에 없음 → not_applicable"""
    result = signals.unrealized_pnl(None, current_price=8_600, threshold_pct=-10.0)

    assert result.status == STATUS_NOT_APPLICABLE


# ---------------------------------------------------------------- order_style


def test_시장가_분할은_준수():
    """market + is_split=True → complied"""
    result = signals.order_style(make_order(order_type="market", is_split=True))

    assert result.status == STATUS_COMPLIED


def test_시장가_전량은_위반():
    result = signals.order_style(make_order(order_type="market", is_split=False))

    assert result.status == STATUS_VIOLATED
    assert result.evidence == "시장가 · 분할 없음"


# ------------------------------------------------------------- position_weight


def test_비중_초과_위반():
    """체결 후 27%, threshold 20 → violated

    보유 총액 900만(대상 종목 100만) + 신규 200만 = 1100만.
    대상 종목 300만 / 1100만 = 27.3%
    """
    holdings = [
        Holding(ticker="005930", name="A", quantity=1, avg_price=1_000_000),
        Holding(ticker="000660", name="B", quantity=1, avg_price=8_000_000),
    ]
    prices = {"005930": 1_000_000.0, "000660": 8_000_000.0}
    order = make_order(ticker="005930", amount_krw=2_000_000)

    result = signals.position_weight(order, holdings, prices, threshold_pct=20.0)

    assert result.status == STATUS_VIOLATED
    assert result.metric == pytest.approx(27.27, abs=0.01)


def test_비중_경계_정확히_임계값은_준수():
    """초과 조건이므로 정확히 임계값이면 준수다."""
    holdings = [Holding(ticker="005930", name="A", quantity=1, avg_price=8_000_000)]
    prices = {"005930": 8_000_000.0}
    order = make_order(ticker="000660", amount_krw=2_000_000)

    result = signals.position_weight(order, holdings, prices, threshold_pct=20.0)

    assert result.status == STATUS_COMPLIED
    assert result.metric == pytest.approx(20.0)


# ----------------------------------------------------------- trade_count_today


def test_당일_3회차_위반():
    """기존 2건 + 신규 → violated (threshold_count=3)"""
    trades = [
        Trade(TODAY, "005930", "A", "buy", "limit", 1_000_000, True, []),
        Trade(TODAY, "000660", "B", "buy", "limit", 1_000_000, True, []),
        Trade(TODAY - datetime.timedelta(days=1), "005930", "A", "buy", "limit", 1, True, []),
    ]
    result = signals.trade_count_today(trades, TODAY, threshold_count=3)

    assert result.status == STATUS_VIOLATED
    assert result.evidence == "오늘 3번째 매매"


def test_당일_2회차는_준수():
    trades = [Trade(TODAY, "005930", "A", "buy", "limit", 1_000_000, True, [])]
    result = signals.trade_count_today(trades, TODAY, threshold_count=3)

    assert result.status == STATUS_COMPLIED
    assert result.evidence == "오늘 2번째 매매"
