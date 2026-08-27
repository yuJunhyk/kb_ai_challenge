"""시연 종목 6개를 실데이터로 고르기 위한 1회성 스크리너 (설계서 §9).

`no_chase`가 실데이터로 발화하는 장면이 이 프로토타입의 유일한 "진짜 데이터"
구간이므로, 급등주는 실제로 최근 급등한 종목을 골라야 한다.

결과를 보고 `core/universe.py`의 DEMO_TICKERS를 손으로 확정한다.
이 스크립트는 앱 실행 경로에 포함되지 않는다.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import FinanceDataReader as fdr  # noqa: E402

WINDOW_DAYS = 5
TOP_N_BY_MARCAP = 250
MIN_AMOUNT = 5_000_000_000  # 일 거래대금 50억 이상 — 유동성 필터


def main() -> None:
    listing = fdr.StockListing("KRX")
    listing = listing[listing["Market"].isin(["KOSPI", "KOSDAQ"])]
    listing = listing[listing["Amount"].fillna(0) >= MIN_AMOUNT]
    listing = listing.sort_values("Marcap", ascending=False).head(TOP_N_BY_MARCAP)

    print(f"후보 {len(listing)}종목 조회 시작...", flush=True)

    rows = []
    for i, (_, row) in enumerate(listing.iterrows(), start=1):
        code, name = row["Code"], row["Name"]
        try:
            df = fdr.DataReader(code)
            closes = df["Close"].dropna()
            if len(closes) < WINDOW_DAYS + 1:
                continue
            start = float(closes.iloc[-1 - WINDOW_DAYS])
            end = float(closes.iloc[-1])
            if start <= 0:
                continue
            ret = (end / start - 1.0) * 100.0
            rows.append(
                {
                    "Code": code,
                    "Name": name,
                    "Market": row["Market"],
                    "Close": end,
                    "Ret5d": ret,
                    "Marcap": row["Marcap"],
                    "Amount": row["Amount"],
                }
            )
        except Exception as exc:  # noqa: BLE001 — 개별 실패는 건너뛴다
            print(f"  skip {code} {name}: {exc}", flush=True)
        if i % 25 == 0:
            print(f"  ...{i}/{len(listing)}", flush=True)

    out = pd.DataFrame(rows)
    if out.empty:
        print("조회 결과 없음")
        return

    out = out.sort_values("Ret5d", ascending=False)
    pd.set_option("display.width", 200)

    print("\n=== 급등 상위 15 (no_chase 위반 후보) ===")
    print(out.head(15).to_string(index=False))

    print("\n=== 5일 수익률 안정권 (대형주/준수 후보, 시총 상위 60 중 저변동) ===")
    big = out.sort_values("Marcap", ascending=False).head(60)
    calm = big.reindex(big["Ret5d"].abs().sort_values().index)
    print(calm.head(15).to_string(index=False))

    print("\n=== 하락 상위 10 (손실 보유 후보) ===")
    print(out.tail(10).to_string(index=False))

    out.to_csv(
        Path(__file__).resolve().parent.parent / "cache" / "_screen.csv",
        index=False,
        encoding="utf-8-sig",
    )
    print("\n전체 결과: cache/_screen.csv")


if __name__ == "__main__":
    main()
