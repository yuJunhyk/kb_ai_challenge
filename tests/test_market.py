"""시장 데이터 어댑터 테스트 (설계서 §10, §12 2단계 완료 조건).

핵심 계약 두 가지를 고정한다.
1. 캐시가 있으면 네트워크를 건드리지 않는다 (오프라인 데모 안전성).
2. 캐시도 네트워크도 없으면 **명확한 예외**를 던진다. 조용히 0을 반환하지 않는다.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import market as market_mod  # noqa: E402
from core.market import MarketAdapter, MarketDataError  # noqa: E402


@pytest.fixture
def tmp_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(market_mod, "CACHE_DIR", tmp_path)
    return tmp_path


def write_cache(tmp_cache: Path, ticker: str, closes: list[float]) -> None:
    idx = pd.bdate_range(end="2026-08-01", periods=len(closes))
    pd.DataFrame(
        {
            "Open": closes,
            "High": closes,
            "Low": closes,
            "Close": closes,
            "Volume": [1_000.0] * len(closes),
        },
        index=idx,
    ).to_parquet(tmp_cache / f"{ticker}.parquet")


def boom(_key: str):
    raise RuntimeError("네트워크 없음")


def test_캐시가_있으면_네트워크를_타지_않는다(tmp_cache, monkeypatch):
    write_cache(tmp_cache, "TEST", [100.0, 101.0, 102.0])
    monkeypatch.setattr(market_mod, "_fetch", boom)

    assert MarketAdapter().get_close("TEST") == pytest.approx(102.0)


def test_네트워크_실패시_캐시로_대체한다(tmp_cache, monkeypatch):
    write_cache(tmp_cache, "TEST", [100.0, 105.0])
    monkeypatch.setattr(market_mod, "_fetch", boom)

    df = MarketAdapter().refresh("TEST")  # refresh는 네트워크를 먼저 시도한다

    assert len(df) == 2


def test_캐시도_네트워크도_없으면_명확한_예외(tmp_cache, monkeypatch):
    monkeypatch.setattr(market_mod, "_fetch", boom)

    with pytest.raises(MarketDataError) as exc:
        MarketAdapter().get_close("NOPE")

    assert "warm_cache" in str(exc.value)


def test_조용히_0을_반환하지_않는다(tmp_cache, monkeypatch):
    """실패를 0/빈값으로 흡수하면 판정이 조용히 틀리게 된다."""
    monkeypatch.setattr(market_mod, "_fetch", boom)
    adapter = MarketAdapter()

    for call in (
        lambda: adapter.get_close("NOPE"),
        lambda: adapter.get_ohlcv("NOPE"),
        lambda: adapter.get_index("NOPE"),
    ):
        with pytest.raises(MarketDataError):
            call()


def test_days_인자는_최근_영업일수를_자른다(tmp_cache, monkeypatch):
    write_cache(tmp_cache, "TEST", [float(i) for i in range(100)])
    monkeypatch.setattr(market_mod, "_fetch", boom)

    assert len(MarketAdapter().get_ohlcv("TEST", days=20)) == 20
