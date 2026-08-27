"""성과 집계 (설계서 §7).

⚠️ 표본 임계(§7.2)를 반드시 지킨다. 준수군 또는 위반군 표본이 30건 미만이면
수익률 비교를 화면에 표시하지 않는다.

이 제약이 없으면 강세장 표본 10건으로 "위반이 더 수익 좋음"이 나와 서비스가
투기를 강화하는 화면이 된다. 심사에서 가장 위험한 지점이다.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from core.market import MarketAdapter, MarketDataError
from core.models import Trade
from core.universe import INDEX_CODE

# §7.2 — 이 값 미만이면 수익률 비교를 표시하지 않는다.
MIN_SAMPLE = 30

# §7.1 — 체결일 기준 N영업일 후 수익률
HORIZON_DAYS = 20

CORRELATION_DISCLAIMER = (
    "이 비교는 상관관계이며 인과관계가 아닙니다. "
    "원칙 준수가 수익의 원인이라고 해석할 수 없습니다."
)

SAMPLE_NOTICE = (
    f"※ 성과 비교는 준수·위반 각 {MIN_SAMPLE}건 이상 누적 시 제공됩니다."
)


@dataclass
class ComplianceSummary:
    """준수율과 위반 원칙 집계 (§8.3의 메인 정보)."""

    total: int
    complied: int
    violated: int
    violation_counts: dict[str, int] = field(default_factory=dict)
    period_start: datetime.date | None = None
    period_end: datetime.date | None = None

    @property
    def compliance_rate(self) -> float:
        return self.complied / self.total if self.total else 0.0

    def top_violations(self, n: int = 3) -> list[tuple[str, int]]:
        return sorted(
            self.violation_counts.items(), key=lambda kv: (-kv[1], kv[0])
        )[:n]


@dataclass
class MonthlyCompliance:
    """월별 준수율 한 칸.

    ⚠️ `total`을 반드시 함께 노출한다. 버킷이 작으면 비율은 노이즈다.
    """

    label: str  # "2026-05"
    complied: int
    total: int

    @property
    def rate(self) -> float:
        return self.complied / self.total if self.total else 0.0

    @property
    def month_label(self) -> str:
        return f"{int(self.label.split('-')[1])}월"


@dataclass
class ExcessReturnComparison:
    """초과수익 비교 (§7.1). available=False면 화면에 표시하지 않는다."""

    available: bool
    reason: str
    complied_n: int
    violated_n: int
    complied_mean_excess: float | None = None
    violated_mean_excess: float | None = None


def summarize(trades: list[Trade], months: int = 3) -> ComplianceSummary:
    """최근 N개월 준수율과 원칙별 위반 횟수."""
    if not trades:
        return ComplianceSummary(total=0, complied=0, violated=0)

    cutoff = datetime.date.today() - datetime.timedelta(days=months * 31)
    recent = [t for t in trades if t.date >= cutoff]
    if not recent:
        recent = trades

    counts: dict[str, int] = {}
    for t in recent:
        for pid in t.violated_ids:
            counts[pid] = counts.get(pid, 0) + 1

    complied = sum(1 for t in recent if t.complied)
    dates = [t.date for t in recent]

    return ComplianceSummary(
        total=len(recent),
        complied=complied,
        violated=len(recent) - complied,
        violation_counts=counts,
        period_start=min(dates),
        period_end=max(dates),
    )


def monthly_compliance(
    trades: list[Trade], months: int = 3
) -> list[MonthlyCompliance]:
    """월별 준수율. 오래된 달부터 정렬한다.

    이건 수익률 주장이 아니라 **사용자 자신의 행동 기록**이므로 §7.2의
    MIN_SAMPLE 게이트를 적용하지 않는다. 대신 호출부가 건수를 반드시 함께
    표시해야 한다 — 작은 버킷의 비율을 추세로 읽으면 안 된다.
    """
    if not trades:
        return []

    cutoff = datetime.date.today() - datetime.timedelta(days=months * 31)
    recent = [t for t in trades if t.date >= cutoff] or trades

    buckets: dict[str, list[int]] = {}
    for t in recent:
        key = f"{t.date.year}-{t.date.month:02d}"
        slot = buckets.setdefault(key, [0, 0])
        slot[1] += 1
        if t.complied:
            slot[0] += 1

    return [
        MonthlyCompliance(label=k, complied=v[0], total=v[1])
        for k, v in sorted(buckets.items())
    ]


def _forward_return(
    market: MarketAdapter, ticker: str, start: datetime.date, horizon: int
) -> float | None:
    """체결일로부터 `horizon` 영업일 후 수익률(%). 기간 미경과면 None."""
    try:
        df = market.get_ohlcv(ticker, days=10_000)
    except MarketDataError:
        return None

    closes = df["Close"].dropna()
    if closes.empty:
        return None

    dates = [d.date() if hasattr(d, "date") else d for d in closes.index]

    entry = None
    for i, d in enumerate(dates):
        if d >= start:
            entry = i
            break
    if entry is None:
        return None

    exit_idx = entry + horizon
    if exit_idx >= len(closes):
        return None  # 아직 20영업일이 지나지 않았다

    begin = float(closes.iloc[entry])
    if begin <= 0:
        return None
    return (float(closes.iloc[exit_idx]) / begin - 1.0) * 100.0


def excess_returns(
    trades: list[Trade],
    market: MarketAdapter,
    horizon: int = HORIZON_DAYS,
) -> ExcessReturnComparison:
    """준수군 vs 위반군 초과수익 비교 (§7.1, §7.2).

    excess = stock_return_20d - kospi_return_20d
    단순 수익률만 쓰면 시장 상황이 교란 변수로 작용한다.
    """
    complied_excess: list[float] = []
    violated_excess: list[float] = []

    for t in trades:
        stock = _forward_return(market, t.ticker, t.date, horizon)
        if stock is None:
            continue
        index = _forward_return(market, INDEX_CODE, t.date, horizon)
        if index is None:
            continue

        excess = stock - index
        (complied_excess if t.complied else violated_excess).append(excess)

    n_complied = len(complied_excess)
    n_violated = len(violated_excess)

    if n_complied < MIN_SAMPLE or n_violated < MIN_SAMPLE:
        return ExcessReturnComparison(
            available=False,
            reason=(
                f"표본 부족 (준수 {n_complied}건 / 위반 {n_violated}건, "
                f"각 {MIN_SAMPLE}건 이상 필요)"
            ),
            complied_n=n_complied,
            violated_n=n_violated,
        )

    return ExcessReturnComparison(
        available=True,
        reason="",
        complied_n=n_complied,
        violated_n=n_violated,
        complied_mean_excess=sum(complied_excess) / n_complied,
        violated_mean_excess=sum(violated_excess) / n_violated,
    )
