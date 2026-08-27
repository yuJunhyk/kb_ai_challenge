"""가상 보유내역·거래이력 CSV 로더 (설계서 §9).

⚠️ 거래·보유 내역은 **가상 샘플**이다. 시세만 실데이터다.
"""

from __future__ import annotations

import csv
import datetime
from pathlib import Path

from core.models import Holding, Trade

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
HOLDINGS_PATH = DATA_DIR / "holdings.csv"
TRADES_PATH = DATA_DIR / "trades.csv"


class DataNotGeneratedError(FileNotFoundError):
    """합성 데이터가 아직 생성되지 않았을 때."""


def _require(path: Path) -> None:
    if not path.exists():
        raise DataNotGeneratedError(
            f"{path.name}이 없습니다. `python scripts/gen_synthetic.py`를 먼저 실행하세요."
        )


def load_holdings(path: Path | None = None) -> list[Holding]:
    target = path or HOLDINGS_PATH
    _require(target)

    rows = []
    with target.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            rows.append(
                Holding(
                    ticker=row["ticker"],
                    name=row["name"],
                    quantity=int(row["quantity"]),
                    avg_price=float(row["avg_price"]),
                )
            )
    return rows


def load_trades(path: Path | None = None) -> list[Trade]:
    target = path or TRADES_PATH
    _require(target)

    rows = []
    with target.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            violated = row.get("violated_ids", "")
            rows.append(
                Trade(
                    date=datetime.date.fromisoformat(row["date"]),
                    ticker=row["ticker"],
                    name=row["name"],
                    side=row["side"],
                    order_type=row["order_type"],
                    amount_krw=int(row["amount_krw"]),
                    complied=row["complied"].strip().lower() == "true",
                    violated_ids=[v for v in violated.split("|") if v],
                )
            )
    return rows


def append_trade(trade: Trade, path: Path | None = None) -> None:
    """체결 처리된 주문을 거래이력에 덧붙인다."""
    target = path or TRADES_PATH
    _require(target)

    with target.open("a", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerow(
            [
                trade.date.isoformat(),
                trade.ticker,
                trade.name,
                trade.side,
                trade.order_type,
                trade.amount_krw,
                str(trade.complied).lower(),
                "|".join(trade.violated_ids),
            ]
        )
