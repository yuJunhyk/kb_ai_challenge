"""제출 체크리스트 불변식 (설계서 §16) — 화면이 아니라 서버가 지킨다.

화면은 서버가 내려준 값을 그리기만 하므로, 응답을 잡으면 화면도 잡힌다.
그래서 "어떤 화면에서도 …하지 않는다"류의 약속을 API 응답 수준에서 검증한다.

버튼 순서·비활성화 금지처럼 프론트에서만 판단할 수 있는 규칙은
web/app.js의 주석과 test_api.py의 "체결을 거부하지 않는다"가 맡는다.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server  # noqa: E402
from core import rebuttal  # noqa: E402
from core.principles import default_principles  # noqa: E402
from core.theme import PRINCIPLE_COLORS, principle_color  # noqa: E402
from core.universe import DEMO_TICKERS  # noqa: E402

client = TestClient(server.app)


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    """상태를 새로 만들고 반론 해석을 결정론적 폴백으로 고정한다."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    server.STATE = server.AppState()
    yield


# ------------------------------------------------- 디자인 시스템 불변식


def test_빌트인_원칙마다_고유색이_정의되어_있다():
    ids = [p.id for p in default_principles()]

    assert set(ids) <= set(PRINCIPLE_COLORS), "색이 없는 빌트인 원칙이 있다"
    colors = [PRINCIPLE_COLORS[i] for i in ids]
    assert len(set(colors)) == len(colors), "원칙 색이 겹친다"


def test_같은_원칙은_판정과_돌아보기에서_같은_색으로_나온다():
    """색이 화면마다 달라지면 '같은 의미에 같은 색' 규칙이 깨진다."""
    expected = principle_color("no_chase")

    verdicts = client.post(
        "/api/judge",
        json={
            "ticker": "058610",
            "order_type": "market",
            "amount_krw": 1_000_000,
            "is_split": False,
        },
    ).json()["verdicts"]
    bars = client.get("/api/review").json()["bars"]

    judged = next(v for v in verdicts if v["principle_id"] == "no_chase")
    bar = next(b for b in bars if b["id"] == "no_chase")

    assert judged["color"] == expected, "주문 판정에 원칙 색이 없다"
    assert bar["color"] == expected, "돌아보기 막대에 원칙 색이 없다"


def test_색만으로_정보를_전달하지_않는다():
    """색맹 사용자를 위해 색이 붙는 자리에는 항상 라벨과 수치가 함께 있어야 한다."""
    bars = client.get("/api/review").json()["bars"]

    assert bars, "돌아보기 막대가 비어 있다"
    for bar in bars:
        assert bar["label"].strip(), f"{bar['id']} 막대에 이름이 없다"
        assert isinstance(bar["count"], int), f"{bar['id']} 막대에 횟수가 없다"


# ------------------------------------------------- §16 제출 전 체크리스트


def test_어떤_응답에도_편향_라벨이_노출되지_않는다():
    """내부 라벨(chasing/herding/…)은 로깅 전용이다. 화면으로 넘어가면 안 된다."""
    responses = [
        client.get("/api/state"),
        client.get("/api/review"),
        client.get("/api/chart/058610"),
        client.post(
            "/api/judge",
            json={
                "ticker": "058610",
                "order_type": "market",
                "amount_krw": 1_000_000,
                "is_split": False,
            },
        ),
        client.post(
            "/api/rebuttal",
            json={
                "ticker": "058610",
                "order_type": "market",
                "amount_krw": 1_000_000,
                "is_split": False,
                "text": "지금 안 사면 놓칠 것 같아서요",
                "violated_ids": ["no_chase"],
            },
        ),
    ]

    for res in responses:
        assert res.status_code == 200
        for label in rebuttal.ALL_LABELS:
            assert label not in res.text, f"{res.request.url.path}에 '{label}' 노출"


def test_월별_준수율에_해석_문구를_붙이지_않는다():
    """합성 데이터의 우상향을 '개선'으로 읽히게 하면 안 된다 (§7.2).

    월별 수치는 서버가 숫자만 내려주고 문구는 화면이 붙이므로, 여기서는
    화면 소스를 직접 본다. 추세선·해석어가 들어가면 발표에서 "우리 서비스를
    쓰니 준수율이 올랐다"로 읽히고, 합성 데이터로는 그 말을 지킬 수 없다.
    """
    d = client.get("/api/review").json()
    for month in d["months"]:
        # 서버는 비율과 건수만 준다. 해석은 어느 층에서도 만들지 않는다.
        assert set(month) >= {"label", "rate", "complied", "total"}

    app_js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    start = app_js.index("월별 준수율")
    section = app_js[start : start + 1200]

    for banned in ("개선", "향상", "좋아지고", "나아지고", "효과"):
        assert banned not in section, f"월별 준수율에 해석어 '{banned}'"
    assert "통계적으로" in section, "표본이 작다는 고지가 사라졌다"


def test_준수_판정에_종목명이_들어가지_않는다():
    """종목의 좋고 나쁨을 말하는 순간 투자자문이 된다 (자본시장법 경계)."""
    d = client.post(
        "/api/judge",
        json={
            "ticker": "035420",
            "order_type": "limit",
            "amount_krw": 1_000_000,
            "is_split": True,
        },
    ).json()

    complied = [v for v in d["verdicts"] if v["status"] == "complied"]
    assert complied, "준수 판정이 없다"
    for v in complied:
        assert "NAVER" not in v["label"] and "NAVER" not in (v["evidence"] or "")
        assert "035420" not in v["label"] and "035420" not in (v["evidence"] or "")


@pytest.mark.parametrize("ticker", [t.ticker for t in DEMO_TICKERS])
def test_모든_시연_종목이_예외없이_판정된다(ticker):
    for order_type in ("limit", "market"):
        res = client.post(
            "/api/judge",
            json={
                "ticker": ticker,
                "order_type": order_type,
                "amount_krw": 1_000_000,
                "is_split": False,
            },
        )

        assert res.status_code == 200, f"{ticker}/{order_type} 판정 실패"
        assert res.json()["verdicts"], f"{ticker}/{order_type} 판정 결과가 비었다"
