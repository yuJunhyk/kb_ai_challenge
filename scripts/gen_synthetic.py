"""가상 보유내역·거래이력 생성 (설계서 §9).

실제 고객 데이터를 쓸 수 없으므로 거래내역은 가상 샘플이다.
**시세만 FinanceDataReader 실데이터이며, 이 사실은 README와 PPT에 명시한다.**

시드를 고정(42)해 재현 가능하게 만든다.
"""

from __future__ import annotations

import csv
import datetime
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.market import MarketAdapter  # noqa: E402
from core.universe import DEMO_TICKERS, name_of  # noqa: E402

SEED = 42
DATA_DIR = Path(__file__).resolve().parent.parent / "data"

TRADE_COUNT = 45
LOOKBACK_BUSINESS_DAYS = 65  # 최근 약 3개월
COMPLIED_RATIO = 0.7  # 준수:위반 ≈ 7:3

# 보유 종목 6개와 목표 평가손익률 (§9: 최소 1종목은 -10% 이하)
# 비중이 고르게 분산되도록 수량을 잡아 cap_weight 시연이 가능하게 한다.
HOLDING_PLAN = [
    ("035420", 19, 6.0),
    ("005490", 13, 2.0),
    ("058610", 42, 18.0),
    ("399720", 82, 9.0),
    ("475150", 88, -25.0),  # no_avg_down 데모용
    ("352820", 24, -14.0),  # no_avg_down 데모용
]

# 위반 조합 (실제로 일어날 법한 패턴)
VIOLATION_PATTERNS = [
    ["no_chase"],
    ["no_chase", "no_market_all"],
    ["no_avg_down"],
    ["no_market_all"],
    ["no_avg_down", "no_market_all"],
    ["cap_frequency"],
]


def business_days(end: datetime.date, count: int) -> list[datetime.date]:
    days: list[datetime.date] = []
    cursor = end
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= datetime.timedelta(days=1)
    return sorted(days)


def gen_holdings(market: MarketAdapter) -> list[dict]:
    rows = []
    for ticker, quantity, target_pnl in HOLDING_PLAN:
        close = market.get_close(ticker)
        avg_price = round(close / (1.0 + target_pnl / 100.0))
        rows.append(
            {
                "ticker": ticker,
                "name": name_of(ticker),
                "quantity": quantity,
                "avg_price": avg_price,
            }
        )
    return rows


def gen_trades(rng: random.Random, today: datetime.date) -> list[dict]:
    days = business_days(today - datetime.timedelta(days=1), LOOKBACK_BUSINESS_DAYS)
    tickers = [t.ticker for t in DEMO_TICKERS]

    n_violated = round(TRADE_COUNT * (1.0 - COMPLIED_RATIO))
    flags = [False] * n_violated + [True] * (TRADE_COUNT - n_violated)
    rng.shuffle(flags)

    rows = []
    for complied in flags:
        ticker = rng.choice(tickers)
        violated_ids = [] if complied else rng.choice(VIOLATION_PATTERNS)

        if complied:
            order_type = "limit"
        else:
            order_type = "market" if "no_market_all" in violated_ids else rng.choice(
                ["market", "limit"]
            )

        rows.append(
            {
                "date": rng.choice(days).isoformat(),
                "ticker": ticker,
                "name": name_of(ticker),
                "side": "buy",
                "order_type": order_type,
                "amount_krw": rng.randrange(500_000, 8_000_001, 100_000),
                "complied": str(complied).lower(),
                "violated_ids": "|".join(violated_ids),
            }
        )

    rows.sort(key=lambda r: r["date"])
    return rows


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    rng = random.Random(SEED)
    today = datetime.date.today()
    market = MarketAdapter()

    holdings = gen_holdings(market)
    write_csv(
        DATA_DIR / "holdings.csv",
        holdings,
        ["ticker", "name", "quantity", "avg_price"],
    )

    trades = gen_trades(rng, today)
    write_csv(
        DATA_DIR / "trades.csv",
        trades,
        [
            "date",
            "ticker",
            "name",
            "side",
            "order_type",
            "amount_krw",
            "complied",
            "violated_ids",
        ],
    )

    total = sum(h["quantity"] * market.get_close(h["ticker"]) for h in holdings)
    n_complied = sum(1 for t in trades if t["complied"] == "true")

    print(f"holdings.csv  {len(holdings)}행  평가액 {total:,.0f}원")
    for h in holdings:
        close = market.get_close(h["ticker"])
        pnl = (close / h["avg_price"] - 1.0) * 100.0
        weight = h["quantity"] * close / total * 100.0
        print(
            f"  {h['name']:<12} {h['quantity']:>4}주 "
            f"평단 {h['avg_price']:>9,}  평가손익 {pnl:>+6.1f}%  비중 {weight:>4.1f}%"
        )

    print(
        f"\ntrades.csv    {len(trades)}행  "
        f"준수 {n_complied} / 위반 {len(trades) - n_complied} "
        f"({n_complied / len(trades) * 100:.0f}% 준수)"
    )
    print(f"  기간 {trades[0]['date']} ~ {trades[-1]['date']}")
    print(f"\n※ 거래·보유 내역은 가상 샘플입니다. 시세만 실데이터입니다. (seed={SEED})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
