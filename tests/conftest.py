"""테스트 격리.

앱은 `data/principles.json`과 `data/trades.csv`에 실제로 쓴다. 테스트가
이 파일들을 영구히 바꾸면 다음 테스트와 데모가 오염되므로, 쓰기 대상만
tmp로 돌린다. 읽는 내용은 실제 파일을 복사해 그대로 유지한다.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import principles as principles_mod  # noqa: E402
from core import store as store_mod  # noqa: E402


@pytest.fixture(autouse=True)
def isolate_writable_data(tmp_path, monkeypatch):
    monkeypatch.setattr(
        principles_mod, "PRINCIPLES_PATH", tmp_path / "principles.json"
    )

    real_trades = store_mod.TRADES_PATH
    if real_trades.exists():
        sandbox = tmp_path / "trades.csv"
        shutil.copy(real_trades, sandbox)
        monkeypatch.setattr(store_mod, "TRADES_PATH", sandbox)

    yield
