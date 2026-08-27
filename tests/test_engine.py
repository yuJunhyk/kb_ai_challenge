"""판정 엔진 테스트 (설계서 §12 5단계 완료 조건: 샘플 주문 3건).

MarketAdapter를 스텁으로 대체해 네트워크 없이 검증한다.
"""

from __future__ import annotations

import datetime
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import engine  # noqa: E402
from core.market import MarketDataError  # noqa: E402
from core.models import (  # noqa: E402
    STATUS_COMPLIED,
    STATUS_NOT_APPLICABLE,
    STATUS_REMINDER,
    STATUS_VIOLATED,
    Holding,
    Order,
    Principle,
)
from core.principles import default_principles  # noqa: E402

TODAY = datetime.date(2026, 8, 1)


class StubMarket:
    """네트워크 없이 동작하는 MarketAdapter 대체품."""

    def __init__(self, series: dict[str, list[float]]) -> None:
        self.series = series

    def _frame(self, ticker: str) -> pd.DataFrame:
        if ticker not in self.series:
            raise MarketDataError(f"'{ticker}' 시세 없음")
        closes = self.series[ticker]
        idx = pd.bdate_range(end=TODAY, periods=len(closes))
        return pd.DataFrame(
            {
                "Open": closes,
                "High": closes,
                "Low": closes,
                "Close": closes,
                "Volume": [1_000_000.0] * len(closes),
            },
            index=idx,
        )

    def get_ohlcv(self, ticker: str, days: int = 60) -> pd.DataFrame:
        return self._frame(ticker).tail(days)

    def get_close(self, ticker: str) -> float:
        return float(self._frame(ticker)["Close"].iloc[-1])


SURGE = [10_000.0] * 30 + [10_000, 10_800, 11_600, 12_400, 13_200, 13_400]
CALM = [10_000.0] * 30 + [10_000, 10_020, 10_040, 10_060, 10_080, 10_100]
LOSER = [10_000.0] * 30 + [9_400, 9_200, 9_000, 8_800, 8_700, 8_600]


def make_market() -> StubMarket:
    return StubMarket({"SURGE": SURGE, "CALM": CALM, "LOSER": LOSER})


def make_order(**kwargs) -> Order:
    defaults = dict(
        ticker="CALM",
        name="테스트",
        side="buy",
        order_type="limit",
        amount_krw=1_000_000,
        is_split=True,
        date=TODAY,
    )
    defaults.update(kwargs)
    return Order(**defaults)


def enabled_principles() -> list[Principle]:
    ps = default_principles()
    for p in ps:
        p.enabled = True
    return ps


def status_of(verdicts, principle_id: str) -> str:
    return next(v.status for v in verdicts if v.principle_id == principle_id)


def test_위반_주문_급등주_시장가_전량():
    """급등주를 시장가 전량 매수 → no_chase + no_market_all 위반 (§14 시나리오 2)"""
    order = make_order(ticker="SURGE", order_type="market", is_split=False)
    verdicts = engine.judge(order, enabled_principles(), [], [], make_market())

    assert status_of(verdicts, "no_chase") == STATUS_VIOLATED
    assert status_of(verdicts, "no_market_all") == STATUS_VIOLATED
    assert len(engine.violated(verdicts)) >= 2


def test_준수_주문_대형주_지정가_분할():
    """대형주를 지정가 분할 매수 → 준수 (§14 시나리오 6)

    cap_weight까지 준수시키려면 분산된 포트폴리오가 있어야 한다.
    보유가 비어 있으면 어떤 주문이든 비중 100%가 되는 것이 정상이다.
    """
    holdings = [
        Holding(ticker="CALM", name="대형주", quantity=100, avg_price=10_000),
        Holding(ticker="SURGE", name="급등주", quantity=1_000, avg_price=10_000),
        Holding(ticker="LOSER", name="손실주", quantity=1_000, avg_price=10_000),
    ]
    order = make_order(
        ticker="CALM", order_type="limit", is_split=True, amount_krw=100_000
    )
    verdicts = engine.judge(order, enabled_principles(), holdings, [], make_market())

    assert status_of(verdicts, "no_chase") == STATUS_COMPLIED
    assert status_of(verdicts, "no_market_all") == STATUS_COMPLIED
    assert status_of(verdicts, "cap_weight") == STATUS_COMPLIED
    assert engine.violated(verdicts) == []


def test_보유가_비면_비중은_100퍼센트로_위반():
    """첫 매수는 필연적으로 단일 종목 100%다 — 수식대로 위반이 맞다."""
    verdicts = engine.judge(
        make_order(ticker="CALM"), enabled_principles(), [], [], make_market()
    )

    assert status_of(verdicts, "cap_weight") == STATUS_VIOLATED


def test_손실_보유종목_추가매수():
    """-14% 손실 보유 종목 추가 매수 → no_avg_down 위반"""
    holdings = [Holding(ticker="LOSER", name="손실주", quantity=100, avg_price=10_000)]
    order = make_order(ticker="LOSER")
    verdicts = engine.judge(order, enabled_principles(), holdings, [], make_market())

    assert status_of(verdicts, "no_avg_down") == STATUS_VIOLATED


def test_미보유_종목은_판정불가이며_화면에_표시되지_않는다():
    order = make_order(ticker="CALM")
    verdicts = engine.judge(order, enabled_principles(), [], [], make_market())

    assert status_of(verdicts, "no_avg_down") == STATUS_NOT_APPLICABLE
    assert all(
        v.status != STATUS_NOT_APPLICABLE for v in engine.displayable(verdicts)
    )


def test_비활성_원칙은_평가하지_않는다():
    ps = enabled_principles()
    for p in ps:
        if p.id == "no_chase":
            p.enabled = False
    verdicts = engine.judge(make_order(ticker="SURGE"), ps, [], [], make_market())

    assert all(v.principle_id != "no_chase" for v in verdicts)


def test_매핑되지_않은_custom_원칙은_reminder():
    ps = enabled_principles()
    ps.append(
        Principle(
            id="custom_1",
            kind="custom",
            label="뉴스만 보고 사지 않는다",
            enabled=True,
            signal=None,
            params={},
            raw_text="뉴스만 보고 사지 않는다",
        )
    )
    verdicts = engine.judge(make_order(), ps, [], [], make_market())

    assert status_of(verdicts, "custom_1") == STATUS_REMINDER


def test_매도_주문은_판정하지_않는다():
    """MVP는 매수만 판정한다 (§11)."""
    order = make_order(ticker="SURGE", side="sell")
    verdicts = engine.judge(order, enabled_principles(), [], [], make_market())

    assert verdicts == []


def test_시세_없는_종목도_예외없이_판정불가():
    order = make_order(ticker="UNKNOWN")
    verdicts = engine.judge(order, enabled_principles(), [], [], make_market())

    assert status_of(verdicts, "no_chase") == STATUS_NOT_APPLICABLE


# ------------------------------------------------- 원칙 중복 판정 (카드 중복 방지)


def test_같은_문장은_중복이다():
    from core.principles import find_duplicate

    existing = [
        Principle(
            id="custom_1", kind="custom", label="급락한 종목은 사지 않는다.",
            enabled=True, signal=None, params={},
            raw_text="급락한 종목은 사지 않는다.",
        )
    ]

    dup = find_duplicate(existing, label="급락한 종목은 사지않는다", raw_text=None)

    assert dup is not None and dup.id == "custom_1"


def test_원문이_같으면_라벨이_달라도_중복이다():
    """LLM이 표현을 다르게 정제해도 같은 문장에서 나온 원칙이다."""
    from core.principles import find_duplicate

    existing = [
        Principle(
            id="custom_8", kind="custom",
            label="코스피 지수 대비 초과 상승한 종목은 사지 않는다",
            enabled=True, signal=None, params={},
            raw_text="코스피보다 많이 오른 종목은 안산다",
        )
    ]

    dup = find_duplicate(
        existing,
        label="코스피 지수 대비 상승률이 높은 종목은 매수하지 않는다",
        raw_text="코스피보다 많이 오른 종목은 안산다",
    )

    assert dup is not None and dup.id == "custom_8"


def test_판정이_같으면_문장이_달라도_중복이다():
    """주문 화면에서 알림이 두 번 뜬다."""
    from core.principles import find_duplicate

    existing = [
        Principle(
            id="cap_weight", kind="builtin", label="한 종목 비중을 20%를 넘기지 않는다",
            enabled=True, signal="position_weight", params={"threshold_pct": 20.0},
        )
    ]

    dup = find_duplicate(
        existing, label="단일 종목 비중 20% 상한",
        signal="position_weight", params={"threshold_pct": 20},
    )

    assert dup is not None and dup.id == "cap_weight"


def test_기준값이_다르면_중복이_아니다():
    from core.principles import find_duplicate

    existing = [
        Principle(
            id="cap_weight", kind="builtin", label="한 종목 비중을 20%를 넘기지 않는다",
            enabled=True, signal="position_weight", params={"threshold_pct": 20.0},
        )
    ]

    dup = find_duplicate(
        existing, label="한 종목 비중을 40%를 넘기지 않는다",
        signal="position_weight", params={"threshold_pct": 40.0},
    )

    assert dup is None


def test_자기_자신은_중복으로_보지_않는다():
    from core.principles import find_duplicate

    p = Principle(
        id="custom_1", kind="custom", label="한 종목에 30% 넘게 담지 않는다",
        enabled=True, signal="position_weight", params={"threshold_pct": 30.0},
    )

    dup = find_duplicate(
        [p], label=p.label, signal=p.signal, params=p.params, exclude_id="custom_1"
    )

    assert dup is None
