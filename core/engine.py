"""판정 엔진 (설계서 §5.1).

**LLM을 쓰지 않는다.** 판정은 결정론적 룰로만 하고, 표현만 LLM에 맡긴다 (§1-1).
순수 함수로 유지하며 화면·프레임워크 의존성을 넣지 않는다.
"""

from __future__ import annotations

from core import signals
from core.market import MarketAdapter, MarketDataError
from core.models import (
    STATUS_NOT_APPLICABLE,
    STATUS_REMINDER,
    STATUS_VIOLATED,
    Holding,
    Order,
    Principle,
    Trade,
    Verdict,
)

# ret_n_days 계산에 필요한 최소 조회 창 (거래량 배수 기준 기간 포함).
OHLCV_LOOKBACK = 120


def _find_holding(holdings: list[Holding], ticker: str) -> Holding | None:
    for h in holdings:
        if h.ticker == ticker:
            return h
    return None


def _price_map(
    tickers: list[str], market: MarketAdapter
) -> dict[str, float]:
    prices: dict[str, float] = {}
    for t in tickers:
        try:
            prices[t] = market.get_close(t)
        except MarketDataError:
            continue
    return prices


def _evaluate(
    principle: Principle,
    order: Order,
    holdings: list[Holding],
    trades: list[Trade],
    market: MarketAdapter,
) -> signals.SignalOutcome:
    """원칙 1개를 해당 시그널로 평가한다."""
    params = principle.params or {}

    if principle.signal == "ret_n_days":
        try:
            ohlcv = market.get_ohlcv(order.ticker, days=OHLCV_LOOKBACK)
        except MarketDataError as exc:
            return signals.SignalOutcome(STATUS_NOT_APPLICABLE, str(exc), None)
        return signals.ret_n_days(
            ohlcv,
            window_days=int(params.get("window_days", 5)),
            threshold_pct=float(params.get("threshold_pct", 20.0)),
        )

    if principle.signal == "unrealized_pnl":
        holding = _find_holding(holdings, order.ticker)
        if holding is None:
            return signals.unrealized_pnl(None, None)
        try:
            price = market.get_close(order.ticker)
        except MarketDataError as exc:
            return signals.SignalOutcome(STATUS_NOT_APPLICABLE, str(exc), None)
        return signals.unrealized_pnl(
            holding, price, threshold_pct=float(params.get("threshold_pct", -10.0))
        )

    if principle.signal == "order_style":
        return signals.order_style(order)

    if principle.signal == "position_weight":
        tickers = [h.ticker for h in holdings]
        prices = _price_map(tickers, market)
        if len(prices) < len(set(tickers)):
            return signals.SignalOutcome(
                STATUS_NOT_APPLICABLE, "보유 종목 시세 없음", None
            )
        return signals.position_weight(
            order,
            holdings,
            prices,
            threshold_pct=float(params.get("threshold_pct", 20.0)),
        )

    if principle.signal == "trade_count_today":
        return signals.trade_count_today(
            trades,
            order.date,
            threshold_count=int(params.get("threshold_count", 3)),
        )

    # 매핑되지 않은 custom 원칙 — 판정하지 않고 상기만 시킨다 (§4.1).
    return signals.SignalOutcome(STATUS_REMINDER, principle.raw_text or "", None)


def judge(
    order: Order,
    principles: list[Principle],
    holdings: list[Holding],
    trades: list[Trade],
    market: MarketAdapter,
) -> list[Verdict]:
    """활성 원칙 전체를 순회해 Verdict 목록을 만든다.

    enabled=True인 원칙만 평가한다. MVP는 매수만 판정한다 (§11).
    """
    verdicts: list[Verdict] = []

    if order.side != "buy":
        return verdicts

    for principle in principles:
        if not principle.enabled:
            continue

        if principle.signal is None:
            verdicts.append(
                Verdict(
                    principle_id=principle.id,
                    label=principle.label,
                    status=STATUS_REMINDER,
                    evidence="",
                    metric=None,
                )
            )
            continue

        outcome = _evaluate(principle, order, holdings, trades, market)
        verdicts.append(
            Verdict(
                principle_id=principle.id,
                label=principle.label,
                status=outcome.status,
                evidence=outcome.evidence,
                metric=outcome.metric,
            )
        )

    return verdicts


def violated(verdicts: list[Verdict]) -> list[Verdict]:
    return [v for v in verdicts if v.status == STATUS_VIOLATED]


def displayable(verdicts: list[Verdict]) -> list[Verdict]:
    """not_applicable은 UI에 표시하지 않는다 (§4.4)."""
    return [v for v in verdicts if v.status != STATUS_NOT_APPLICABLE]
