"""데이터 모델 정의 (설계서 §4).

모든 모델은 dataclass이며 외부 의존성이 없다.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field


# 판정 상태 (§4.4)
STATUS_VIOLATED = "violated"
STATUS_COMPLIED = "complied"
STATUS_NOT_APPLICABLE = "not_applicable"
STATUS_REMINDER = "reminder"


@dataclass
class Principle:
    """사용자가 선언한 매매 원칙 (§4.1).

    signal이 None인 custom 원칙은 판정하지 않고 주문 화면에서 상기만 시킨다
    (status = reminder).
    """

    id: str  # "no_chase" 등 고유 키
    kind: str  # "builtin" | "custom"
    label: str  # 사용자에게 보이는 문장
    enabled: bool
    signal: str | None  # 매핑된 시그널 키. None이면 판정 불가
    params: dict  # {"window_days": 5, "threshold_pct": 20.0}
    raw_text: str | None = None  # custom인 경우 사용자 원문


@dataclass
class Order:
    """판정 대상 주문 (§4.3). MVP는 buy만 판정한다."""

    ticker: str  # "005930"
    name: str  # "삼성전자"
    side: str  # "buy" | "sell"
    order_type: str  # "market" | "limit"
    amount_krw: int
    is_split: bool  # 분할 매수 여부 (사용자 체크박스)
    date: datetime.date


@dataclass
class Holding:
    """보유 종목 1행 (holdings.csv)."""

    ticker: str
    name: str
    quantity: int
    avg_price: float


@dataclass
class Trade:
    """거래 이력 1행 (trades.csv)."""

    date: datetime.date
    ticker: str
    name: str
    side: str
    order_type: str
    amount_krw: int
    complied: bool  # 당시 원칙 준수 여부
    violated_ids: list[str] = field(default_factory=list)  # 위반한 원칙 id 목록


@dataclass
class Verdict:
    """원칙 1개에 대한 판정 결과 (§4.4).

    not_applicable은 해당 원칙을 평가할 데이터가 없을 때(예: 미보유 종목에
    no_avg_down). UI에 표시하지 않는다.
    """

    principle_id: str
    label: str
    status: str  # violated | complied | not_applicable | reminder
    evidence: str  # "직전 5일 +34.2% (거래량 평시 6.1배)"
    metric: float | None = None  # 판정에 쓰인 실제 수치


@dataclass
class RebuttalResult:
    """반론 해석 결과 (§6.1).

    internal_label은 로깅·평가 전용이다. UI에 절대 전달하지 않는다 (§6).
    """

    is_planned: bool  # 사전 계획에 근거한 매매인가
    confidence: float
    internal_label: str  # 로깅 전용. UI 전달 금지
    user_message: str  # 사용자에게 보일 문장
    source: str = "fallback"  # "llm" | "fallback" — 로깅 전용
