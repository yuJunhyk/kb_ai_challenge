"""시연 종목 시세 사전 캐싱 (설계서 §10).

시연 전에 한 번 돌려두면 데모 중 네트워크가 끊겨도 앱이 정상 동작한다.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.market import MarketAdapter, MarketDataError  # noqa: E402
from core.universe import DEMO_TICKERS, INDEX_CODE  # noqa: E402


def main() -> int:
    market = MarketAdapter()
    targets = [(t.ticker, t.name) for t in DEMO_TICKERS] + [(INDEX_CODE, "KOSPI")]

    failures = []
    for ticker, name in targets:
        try:
            df = market.refresh(ticker)
            last = df.index[-1]
            date_str = last.date() if hasattr(last, "date") else last
            print(f"  OK   {ticker} {name:<12} {len(df):>4}행  최근 {date_str}")
        except MarketDataError as exc:
            failures.append((ticker, name, str(exc)))
            print(f"  FAIL {ticker} {name:<12} {exc}")

    print()
    if failures:
        print(f"{len(failures)}종목 실패. 네트워크 확인 후 다시 실행하세요.")
        return 1

    print(f"{len(targets)}종목 캐싱 완료 → cache/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
