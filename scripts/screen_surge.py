"""급등주 후보를 넓은 범위에서 찾는 보조 스크리너 (설계서 §9).

시총 상위 250위 안에서는 5일 +20% 이상 종목이 부족했다. 유동성 하한만 두고
범위를 넓혀 `no_chase`가 실데이터로 발화할 후보를 확보한다.

1회성 스크립트다. 앱 실행 경로에 포함되지 않는다.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import FinanceDataReader as fdr  # noqa: E402

WINDOW_DAYS = 5
MIN_AMOUNT = 20_000_000_000  # 일 거래대금 200억 이상 — 시연 종목의 유동성 하한
MIN_MARCAP = 300_000_000_000  # 시총 3000억 이상 — 잡주 배제
MIN_PRICE = 3_000  # 동전주 배제


def main() -> None:
    listing = fdr.StockListing("KRX")
    listing = listing[listing["Market"].isin(["KOSPI", "KOSDAQ"])]
    listing = listing[listing["Amount"].fillna(0) >= MIN_AMOUNT]
    listing = listing[listing["Marcap"].fillna(0) >= MIN_MARCAP]
    listing = listing[listing["Close"].fillna(0) >= MIN_PRICE]

    print(f"후보 {len(listing)}종목 조회 시작...", flush=True)

    rows = []
    for i, (_, row) in enumerate(listing.iterrows(), start=1):
        code, name = row["Code"], row["Name"]
        try:
            closes = fdr.DataReader(code)["Close"].dropna()
            if len(closes) < WINDOW_DAYS + 1:
                continue
            start = float(closes.iloc[-1 - WINDOW_DAYS])
            if start <= 0:
                continue
            ret = (float(closes.iloc[-1]) / start - 1.0) * 100.0
            rows.append(
                {
                    "Code": code,
                    "Name": name,
                    "Market": row["Market"],
                    "Close": float(closes.iloc[-1]),
                    "Ret5d": ret,
                    "Marcap": row["Marcap"],
                    "Amount": row["Amount"],
                }
            )
        except Exception as exc:  # noqa: BLE001
            print(f"  skip {code}: {exc}", flush=True)
        if i % 50 == 0:
            print(f"  ...{i}/{len(listing)}", flush=True)

    out = pd.DataFrame(rows).sort_values("Ret5d", ascending=False)
    path = Path(__file__).resolve().parent.parent / "cache" / "_surge.csv"
    out.to_csv(path, index=False, encoding="utf-8-sig")

    surging = out[out["Ret5d"] >= 20.0]
    print(f"\n5일 +20% 이상: {len(surging)}종목")
    print(f"전체 결과: {path}")


if __name__ == "__main__":
    main()
