"""FinanceDataReader 어댑터 + 디스크 캐시 (설계서 §10).

캐시 정책은 TTL 무시다 — 데모 중 재조회가 필요 없다. 시연 전에
`scripts/warm_cache.py`로 미리 채워둔다.

네트워크가 실패하면 캐시를 쓰고, 캐시도 없으면 명확한 예외를 던진다.
조용히 0을 반환하지 않는다.
"""

from __future__ import annotations

import datetime
from pathlib import Path

import pandas as pd

CACHE_DIR = Path(__file__).resolve().parent.parent / "cache"

# 캐시에는 넉넉한 창을 저장하고, 조회 시 필요한 만큼만 잘라 쓴다.
CACHE_LOOKBACK_DAYS = 500

KOSPI_CODE = "KS11"


class MarketDataError(RuntimeError):
    """시세를 확보할 수 없을 때 던진다. 절대 0이나 빈 값으로 대체하지 않는다."""


def _cache_path(key: str) -> Path:
    return CACHE_DIR / f"{key}.parquet"


def _read_cache(key: str) -> pd.DataFrame | None:
    path = _cache_path(key)
    if not path.exists():
        return None
    try:
        df = pd.read_parquet(path)
    except Exception:
        return None
    if df.empty:
        return None
    return df


def _write_cache(key: str, df: pd.DataFrame) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        df.to_parquet(_cache_path(key))
    except Exception:
        # 캐시 쓰기 실패가 앱을 멈추면 안 된다.
        pass


def _fetch(key: str) -> pd.DataFrame:
    """FDR에서 내려받는다. 실패하면 예외가 그대로 올라간다."""
    import FinanceDataReader as fdr  # 지연 임포트 — 오프라인 캐시 경로를 빠르게 유지

    end = datetime.date.today()
    start = end - datetime.timedelta(days=CACHE_LOOKBACK_DAYS)
    df = fdr.DataReader(key, start.isoformat(), end.isoformat())
    if df is None or df.empty:
        raise MarketDataError(f"'{key}' 시세가 비어 있습니다.")
    return df


class MarketAdapter:
    """시세 조회 창구. 캐시 우선, 네트워크는 캐시 미스일 때만."""

    def __init__(self, cache_dir: Path | None = None) -> None:
        if cache_dir is not None:
            global CACHE_DIR
            CACHE_DIR = cache_dir
        # 세션 메모. 돌아보기 화면은 거래 1건마다 시세를 조회하므로 이게 없으면
        # 페이지 한 번에 parquet을 수십 번 읽는다. 시세는 세션 중 변하지 않고,
        # refresh()가 명시적으로 무효화한다.
        self._memo: dict[str, pd.DataFrame] = {}

    # ---------------------------------------------------------------- 내부

    def _series(self, key: str, refresh: bool = False) -> pd.DataFrame:
        if not refresh:
            memo = self._memo.get(key)
            if memo is not None:
                return memo

            cached = _read_cache(key)
            if cached is not None:
                self._memo[key] = cached
                return cached

        try:
            df = _fetch(key)
        except MarketDataError:
            raise
        except Exception as exc:
            cached = _read_cache(key)
            if cached is not None:
                self._memo[key] = cached
                return cached
            raise MarketDataError(
                f"'{key}' 시세를 가져오지 못했고 캐시도 없습니다. "
                f"네트워크 연결 후 `python scripts/warm_cache.py`를 실행하세요. "
                f"(원인: {exc})"
            ) from exc

        _write_cache(key, df)
        self._memo[key] = df
        return df

    # ---------------------------------------------------------------- 공개 API

    def get_ohlcv(self, ticker: str, days: int = 60) -> pd.DataFrame:
        """직전 `days` 영업일의 OHLCV. 데이터가 부족하면 있는 만큼 반환한다."""
        df = self._series(ticker)
        return df.tail(days)

    def get_close(self, ticker: str) -> float:
        """최근 종가."""
        df = self._series(ticker)
        closes = df["Close"].dropna()
        if closes.empty:
            raise MarketDataError(f"'{ticker}'의 종가 데이터가 없습니다.")
        return float(closes.iloc[-1])

    def get_index(self, code: str = KOSPI_CODE, days: int = 60) -> pd.DataFrame:
        """지수 시세. 기본은 KOSPI(KS11)."""
        return self.get_ohlcv(code, days=days)

    def refresh(self, ticker: str) -> pd.DataFrame:
        """캐시를 무시하고 새로 받아 저장한다 (warm_cache 전용)."""
        return self._series(ticker, refresh=True)

    def has_cache(self, ticker: str) -> bool:
        return _cache_path(ticker).exists()
