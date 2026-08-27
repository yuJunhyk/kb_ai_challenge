"""시그널 계산 (설계서 §5.2).

순수 함수만 둔다. 화면·LLM 의존성을 넣지 않는다 — 판정은 재현
가능해야 한다 (§1-1).
"""

from __future__ import annotations

import datetime
import math
from dataclasses import dataclass

import pandas as pd

from core.models import (
    STATUS_COMPLIED,
    STATUS_NOT_APPLICABLE,
    STATUS_VIOLATED,
    Holding,
    Order,
    Trade,
)

# 부동소수점 오차로 경계값 판정이 뒤집히는 것을 막는다.
# 예: (120/100 - 1) * 100 == 19.999999999999996 이지만 이는 "정확히 +20%"다.
EPS = 1e-9

# 거래량 배수 계산용 기준 기간 (보조 지표. 판정 기준이 아니다).
VOLUME_BASELINE_DAYS = 60


@dataclass
class SignalOutcome:
    """시그널 1개의 판정 결과."""

    status: str
    evidence: str
    metric: float | None = None


def _na(reason: str) -> SignalOutcome:
    return SignalOutcome(status=STATUS_NOT_APPLICABLE, evidence=reason, metric=None)


def _fmt_pct(value: float) -> str:
    return f"{value:+.1f}%"


def _volume_multiple(ohlcv: pd.DataFrame, window_days: int) -> float | None:
    """직전 window_days 평균 거래량 / 그 이전 구간 평균 거래량.

    보조 지표일 뿐이며 **판정 기준이 아니다** (§5.2).
    """
    if "Volume" not in ohlcv.columns:
        return None

    volumes = ohlcv["Volume"].dropna()
    if len(volumes) < window_days + 2:
        return None

    recent = volumes.iloc[-window_days:]
    baseline = volumes.iloc[-(window_days + VOLUME_BASELINE_DAYS) : -window_days]
    if baseline.empty:
        return None

    baseline_mean = float(baseline.mean())
    if baseline_mean <= 0 or math.isnan(baseline_mean):
        return None

    recent_mean = float(recent.mean())
    if math.isnan(recent_mean):
        return None

    return recent_mean / baseline_mean


def ret_n_days(
    ohlcv: pd.DataFrame,
    window_days: int = 5,
    threshold_pct: float = 20.0,
) -> SignalOutcome:
    """직전 N영업일 종가 수익률 (§5.2 `ret_n_days`).

    violated if ret >= threshold_pct  (이상 조건 — 경계값은 위반)
    """
    if ohlcv is None or ohlcv.empty or "Close" not in ohlcv.columns:
        return _na("시세 데이터 없음")

    closes = ohlcv["Close"].dropna()
    if len(closes) < window_days + 1:
        return _na("시세 데이터 부족")

    start = float(closes.iloc[-1 - window_days])
    end = float(closes.iloc[-1])
    if start <= 0:
        return _na("시세 데이터 이상")

    ret = (end / start - 1.0) * 100.0

    evidence = f"직전 {window_days}일 {_fmt_pct(ret)}"
    multiple = _volume_multiple(ohlcv, window_days)
    if multiple is not None and multiple >= 1.0:
        evidence += f" (거래량 평시 {multiple:.1f}배)"

    status = STATUS_VIOLATED if ret >= threshold_pct - EPS else STATUS_COMPLIED
    return SignalOutcome(status=status, evidence=evidence, metric=ret)


def unrealized_pnl(
    holding: Holding | None,
    current_price: float | None,
    threshold_pct: float = -10.0,
) -> SignalOutcome:
    """보유 종목 평가손익 (§5.2 `unrealized_pnl`).

    보유하지 않은 종목이면 not_applicable.
    violated if pnl <= threshold_pct
    """
    if holding is None:
        return _na("미보유 종목")
    if current_price is None or holding.avg_price <= 0:
        return _na("시세 데이터 없음")

    pnl = (current_price / holding.avg_price - 1.0) * 100.0

    if pnl <= threshold_pct + EPS:
        return SignalOutcome(
            status=STATUS_VIOLATED,
            evidence=f"현재 {pnl:.1f}% 손실 중인 보유 종목",
            metric=pnl,
        )
    return SignalOutcome(
        status=STATUS_COMPLIED,
        evidence=f"보유 중 평가손익 {_fmt_pct(pnl)}",
        metric=pnl,
    )


def order_style(order: Order) -> SignalOutcome:
    """시장가 전량 여부 (§5.2 `order_style`).

    violated if order_type == "market" and not is_split
    """
    if order.order_type == "market" and not order.is_split:
        return SignalOutcome(
            status=STATUS_VIOLATED, evidence="시장가 · 분할 없음", metric=None
        )

    parts = ["시장가" if order.order_type == "market" else "지정가"]
    parts.append("분할" if order.is_split else "일괄")
    return SignalOutcome(
        status=STATUS_COMPLIED, evidence=" · ".join(parts) + " 주문", metric=None
    )


def position_weight(
    order: Order,
    holdings: list[Holding],
    prices: dict[str, float],
    threshold_pct: float = 20.0,
) -> SignalOutcome:
    """주문 체결 후 단일 종목 비중 (§5.2 `position_weight`).

    violated if weight > threshold_pct  (초과 조건)
    """
    current_value = 0.0
    ticker_value = 0.0

    for h in holdings:
        price = prices.get(h.ticker)
        if price is None:
            return _na("보유 종목 시세 없음")
        value = h.quantity * float(price)
        current_value += value
        if h.ticker == order.ticker:
            ticker_value += value

    after_ticker = ticker_value + order.amount_krw
    after_total = current_value + order.amount_krw
    if after_total <= 0:
        return _na("포트폴리오 평가액 없음")

    weight = after_ticker / after_total * 100.0
    before = (ticker_value / current_value * 100.0) if current_value > 0 else 0.0

    status = STATUS_VIOLATED if weight > threshold_pct + EPS else STATUS_COMPLIED
    return SignalOutcome(
        status=status,
        evidence=f"체결 시 비중 {weight:.1f}% (현재 {before:.1f}%)",
        metric=weight,
    )


def trade_count_today(
    trades: list[Trade],
    order_date: datetime.date,
    threshold_count: int = 3,
) -> SignalOutcome:
    """당일 거래 횟수 (§5.2 `trade_count_today`).

    n = 당일 기존 거래 수 + 1 (이번 주문)
    violated if n >= threshold_count
    """
    n = sum(1 for t in trades if t.date == order_date) + 1

    status = STATUS_VIOLATED if n >= threshold_count else STATUS_COMPLIED
    return SignalOutcome(
        status=status, evidence=f"오늘 {n}번째 매매", metric=float(n)
    )
