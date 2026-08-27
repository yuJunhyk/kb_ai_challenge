"""성과 집계 테스트 (설계서 §7).

가장 중요한 계약: **표본 30건 미만이면 수익률 비교를 내보내지 않는다.**
이 제약이 없으면 소표본으로 "위반이 더 수익 좋음"이 나와 서비스가 투기를
강화하는 화면이 된다 (§7.2).
"""

from __future__ import annotations

import datetime
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import review  # noqa: E402
from core.models import Trade  # noqa: E402

TODAY = datetime.date(2026, 8, 1)


class StubMarket:
    """일정 비율로 우상향/우하향하는 가짜 시세."""

    def __init__(self, daily_pct: dict[str, float], periods: int = 400) -> None:
        self.daily_pct = daily_pct
        self.periods = periods

    def get_ohlcv(self, ticker: str, days: int = 60) -> pd.DataFrame:
        rate = self.daily_pct.get(ticker, 0.0)
        closes = [100.0 * (1 + rate) ** i for i in range(self.periods)]
        idx = pd.bdate_range(end=TODAY, periods=self.periods)
        return pd.DataFrame({"Close": closes}, index=idx).tail(days)


def make_trades(n_complied: int, n_violated: int, ticker: str = "GOOD") -> list[Trade]:
    trades = []
    start = TODAY - datetime.timedelta(days=300)
    for i in range(n_complied + n_violated):
        trades.append(
            Trade(
                date=start + datetime.timedelta(days=i),
                ticker=ticker,
                name="테스트",
                side="buy",
                order_type="limit",
                amount_krw=1_000_000,
                complied=i < n_complied,
                violated_ids=[] if i < n_complied else ["no_chase"],
            )
        )
    return trades


# ------------------------------------------------------ 표본 임계 (§7.2 핵심)


def test_표본_30건_미만이면_비교를_제공하지_않는다():
    market = StubMarket({"GOOD": 0.002, "KS11": 0.001})
    result = review.excess_returns(make_trades(29, 29), market)

    assert result.available is False
    assert result.complied_mean_excess is None
    assert result.violated_mean_excess is None
    assert "표본 부족" in result.reason


def test_한쪽만_30건_넘어도_제공하지_않는다():
    market = StubMarket({"GOOD": 0.002, "KS11": 0.001})
    result = review.excess_returns(make_trades(50, 5), market)

    assert result.available is False


def test_양쪽_모두_30건_이상이면_비교를_제공한다():
    market = StubMarket({"GOOD": 0.002, "KS11": 0.001})
    result = review.excess_returns(make_trades(35, 35), market)

    assert result.available is True
    assert result.complied_mean_excess is not None
    assert result.violated_mean_excess is not None


def test_실제_합성데이터로는_비교가_숨겨진다():
    """§14 시나리오 7 — 표본 부족으로 수익률 비교가 숨겨진 상태를 보여준다."""
    from core.market import MarketAdapter
    from core.store import load_trades

    result = review.excess_returns(load_trades(), MarketAdapter())

    assert result.available is False


def test_초과수익은_지수를_차감한다():
    """단순 수익률만 쓰면 시장 상황이 교란 변수로 작용한다 (§7.1)."""
    flat_market = StubMarket({"GOOD": 0.002, "KS11": 0.002})
    result = review.excess_returns(make_trades(35, 35), flat_market)

    # 종목과 지수가 같은 속도로 오르면 초과수익은 0이어야 한다
    assert result.complied_mean_excess == __import__("pytest").approx(0.0, abs=1e-6)


def test_20영업일_미경과_거래는_제외된다():
    market = StubMarket({"GOOD": 0.002, "KS11": 0.001})
    recent = [
        Trade(TODAY, "GOOD", "테스트", "buy", "limit", 1_000_000, True, [])
        for _ in range(40)
    ]
    result = review.excess_returns(recent, market)

    assert result.complied_n == 0


# ------------------------------------------------------------------ 준수율


def test_준수율과_위반_원칙_집계():
    trades = [
        Trade(TODAY, "A", "a", "buy", "limit", 1, True, []),
        Trade(TODAY, "A", "a", "buy", "limit", 1, True, []),
        Trade(TODAY, "A", "a", "buy", "market", 1, False, ["no_chase"]),
        Trade(TODAY, "A", "a", "buy", "market", 1, False, ["no_chase", "no_avg_down"]),
    ]
    summary = review.summarize(trades)

    assert summary.total == 4
    assert summary.complied == 2
    assert summary.violated == 2
    assert summary.compliance_rate == 0.5
    assert summary.violation_counts["no_chase"] == 2
    assert summary.top_violations(3)[0] == ("no_chase", 2)


def test_거래가_없어도_예외없이_동작한다():
    summary = review.summarize([])

    assert summary.total == 0
    assert summary.compliance_rate == 0.0
    assert summary.top_violations() == []
