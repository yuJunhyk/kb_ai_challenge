"""시연 종목 6개 (설계서 §9).

`scripts/screen_universe.py` / `scripts/screen_surge.py`로 실제 KRX 시세를
스크리닝해 고른 실재 종목이다. 시세는 FinanceDataReader 실데이터를 쓴다
(거래내역·보유내역만 가상 샘플이다 — README 참조).

선정 기준일: 2026-08-01
"""

from __future__ import annotations

from dataclasses import dataclass

# 대형주 2 / 급등주 2 / 손실 보유 2 (§9)
ROLE_LARGE = "large"
ROLE_SURGE = "surge"
ROLE_LOSER = "loser"


@dataclass(frozen=True)
class DemoTicker:
    ticker: str
    name: str
    role: str
    note: str  # 선정 근거 (선정일 기준 5영업일 수익률)


DEMO_TICKERS: list[DemoTicker] = [
    DemoTicker("035420", "NAVER", ROLE_LARGE, "5일 +0.2% — 준수 시연용"),
    DemoTicker("005490", "POSCO홀딩스", ROLE_LARGE, "5일 -0.2% — 준수 시연용"),
    DemoTicker("058610", "에스피지", ROLE_SURGE, "5일 +32.1% — no_chase 발화"),
    DemoTicker("399720", "가온칩스", ROLE_SURGE, "5일 +21.1% — no_chase 발화"),
    DemoTicker("475150", "SK이터닉스", ROLE_LOSER, "5일 -43.8% — no_avg_down 발화"),
    DemoTicker("352820", "하이브", ROLE_LOSER, "5일 -20.4% — no_avg_down 발화"),
]

INDEX_CODE = "KS11"  # KOSPI


def tickers() -> list[str]:
    return [t.ticker for t in DEMO_TICKERS]


def by_role(role: str) -> list[DemoTicker]:
    return [t for t in DEMO_TICKERS if t.role == role]


def name_of(ticker: str) -> str:
    for t in DEMO_TICKERS:
        if t.ticker == ticker:
            return t.name
    return ticker


def find(ticker: str) -> DemoTicker | None:
    for t in DEMO_TICKERS:
        if t.ticker == ticker:
            return t
    return None
