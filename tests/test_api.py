"""FastAPI 서버 통합 테스트 — §14 데모 시나리오와 원칙 편집 경로를 검증한다.

화면(web/) 쪽 불변식 중 서버가 강제할 수 있는 것만 여기서 잡는다.
버튼 순서·비활성화 금지 같은 프론트 전용 규칙은 web/app.js에 주석으로
남아 있고, 서버는 "체결을 어떤 경우에도 거부하지 않는다"로 뒷받침한다.

제출 체크리스트(§16)의 불변식은 tests/test_invariants.py에 따로 있다.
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

client = TestClient(server.app)


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    """테스트마다 상태를 새로 만들고, 반론 해석은 결정론적 폴백으로 고정한다.

    파일 쓰기 격리는 conftest.isolate_writable_data가 이미 맡는다.
    """
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    server.STATE = server.AppState()
    yield


def judge(ticker: str, order_type: str = "limit", split: bool = False) -> dict:
    res = client.post(
        "/api/judge",
        json={
            "ticker": ticker,
            "order_type": order_type,
            "amount_krw": 1_000_000,
            "is_split": split,
        },
    )
    assert res.status_code == 200
    return res.json()


# ------------------------------------------------------------- 기본 기동


def test_상태와_유니버스가_내려온다():
    d = client.get("/api/state").json()

    assert d["brand"] == "(KB) Dot."
    assert len(d["universe"]) == 6
    assert len(d["principles"]) >= 5
    assert d["cooldown_seconds"] >= 1


def test_빌트인_원칙마다_고유색이_내려온다():
    d = client.get("/api/state").json()
    colors = [p["color"] for p in d["principles"] if p["kind"] == "builtin"]

    assert len(set(colors)) == len(colors), "원칙 색이 겹친다"


def test_웹_셸이_서빙된다():
    res = client.get("/")

    assert res.status_code == 200
    assert "Dot" in res.text
    assert "tabbar" in res.text  # 하단 탭바 셸


# --------------------------------------------------- §14 데모 시나리오


def test_시나리오2_급등주_시장가_전량_매수는_위반():
    d = judge("058610", order_type="market")

    ids = [v["principle_id"] for v in d["violations"]]
    assert "no_chase" in ids
    assert "no_market_all" in ids

    chase = next(v for v in d["violations"] if v["principle_id"] == "no_chase")
    assert chase["figure"] == "+32.1%"          # 실데이터 근거
    assert "직전 5일 +32.1%" in chase["evidence"]
    assert chase["is_number"] is True


def test_시나리오6_대형주_지정가_분할은_준수():
    d = judge("035420", order_type="limit", split=True)

    assert d["violations"] == []
    assert d["verdicts"], "준수 판정이 비어 있다"


def test_준수_판정에_종목명이_없다():
    """§8.2 — '삼성전자, 원칙에 맞습니다'는 매수 추천으로 읽힌다."""
    d = judge("035420", order_type="limit", split=True)

    text = str(d["verdicts"])
    assert "NAVER" not in text
    assert "035420" not in text


def test_손실_보유종목_추가매수는_위반():
    d = judge("475150")

    down = next(
        v for v in d["violations"] if v["principle_id"] == "no_avg_down"
    )
    assert "-25.0%" in down["figure"]


def test_체결은_위반이_있어도_거부되지_않는다():
    """§1-2 — 개입은 마찰이지 차단이 아니다."""
    res = client.post(
        "/api/execute",
        json={
            "ticker": "058610",
            "order_type": "market",
            "amount_krw": 1_000_000,
            "is_split": False,
            "violated_ids": ["no_chase", "no_market_all"],
        },
    )

    assert res.status_code == 200
    assert "원칙과 다른 주문" in res.json()["notice"]


def test_시나리오3_반론_성공():
    res = client.post(
        "/api/rebuttal",
        json={
            "ticker": "058610",
            "order_type": "market",
            "amount_krw": 1_000_000,
            "is_split": False,
            "text": "저는 원래 모멘텀 전략을 씁니다",
            "violated_ids": ["no_chase"],
        },
    ).json()

    assert res["accepted"] is True
    assert res["message"] == rebuttal.MSG_PLANNED


def test_시나리오4_반론_실패시_편향_라벨이_노출되지_않는다():
    res = client.post(
        "/api/rebuttal",
        json={
            "ticker": "058610",
            "order_type": "market",
            "amount_krw": 1_000_000,
            "is_split": False,
            "text": "지금 안 사면 놓칠 것 같아서요",
            "violated_ids": ["no_chase"],
        },
    )
    d = res.json()

    assert d["accepted"] is False
    assert d["message"] == rebuttal.MSG_NOT_PLANNED
    for label in rebuttal.ALL_LABELS:
        assert label not in res.text  # 내부 라벨은 응답 어디에도 없다 (§6)


# ------------------------------------------------- 근거 (차트·보유)


def test_차트는_판정_구간과_함께_내려온다():
    d = client.get("/api/chart/058610").json()

    assert d["window"] == 5
    assert len(d["closes"]) > d["window"]
    assert len(d["dates"]) == len(d["closes"])


def test_보유_종목에_평가손익과_주문종목_표시가_있다():
    d = client.get("/api/holdings", params={"ticker": "475150"}).json()

    assert len(d["rows"]) == 6
    here = [r for r in d["rows"] if r["here"]]
    assert len(here) == 1 and here[0]["ticker"] == "475150"
    assert any(abs(r["pnl_pct"] + 25.0) < 0.05 for r in d["rows"])  # -25.0%


# ------------------------------------------------- 돌아보기 (§8.3, §7.2)


def test_돌아보기는_월별_건수를_함께_내려준다():
    d = client.get("/api/review").json()

    # 합성 데이터 3개월. 데모 중 체결한 이번 달 거래가 뒤에 붙을 수 있어
    # 앞 3개 버킷만 고정값으로 본다.
    pairs = [(m["complied"], m["total"]) for m in d["months"]]
    assert pairs[:3] == [(9, 15), (12, 17), (10, 13)]


def test_표본_30건_미만이면_수익률_비교를_내리지_않는다():
    d = client.get("/api/review").json()

    assert d["excess"]["available"] is False
    assert "30건 이상" in d["excess"]["notice"]
    assert "complied_mean_excess" not in d["excess"]


# ------------------------------------------------- 원칙 편집·자가수정 (§6.4)


def test_기준값을_바꾸면_원칙_문장이_따라온다():
    d = client.patch(
        "/api/principles/cap_weight", json={"params": {"threshold_pct": 30}}
    ).json()

    assert d["label"] == "한 종목 비중을 30%를 넘기지 않는다"


def test_시나리오5_2회_해제하면_자가수정_후보가_뜬다():
    server.STATE.override_history["no_chase"] = [True, False, True]

    d = client.get("/api/state").json()
    cands = d["self_correction"]["candidates"]

    assert [c["id"] for c in cands] == ["no_chase"]
    assert cands[0]["recent"] == [True, False, True]


def test_자가수정_해제_버튼이_원칙을_끈다():
    server.STATE.override_history["no_chase"] = [True, False, True]

    res = client.post("/api/self_correction/no_chase/off").json()

    assert res["ok"] is True
    d = client.get("/api/state").json()
    no_chase = next(p for p in d["principles"] if p["id"] == "no_chase")
    assert no_chase["enabled"] is False
    assert d["self_correction"]["candidates"] == []


def test_자유_원칙은_시그널_매핑을_시도하고_판정에_반영된다():
    client.post(
        "/api/principles",
        json={"text": "실적 발표 당일에는 매수하지 않는다"},
    )

    d = judge("035420", order_type="limit", split=True)

    assert any(
        "실적 발표" in r["label"] for r in d["reminders"]
    ) or any("실적 발표" in v["label"] for v in d["verdicts"])


# ------------------------------------------------- 원칙 추가/삭제 (GenUI)


def test_자유_원칙에서_기준값을_추출해_구조화한다():
    """폴백 경로 — 키워드 매핑 + 숫자 정규식. LLM 없이도 동작해야 한다."""
    r = client.post(
        "/api/principles",
        json={"text": "15% 넘게 손실 중인 종목에는 물타기하지 않는다"},
    ).json()

    assert r["understood"]["signal"] == "unrealized_pnl"
    assert r["principle"]["params"]["threshold_pct"] == -15.0  # 손실은 음수
    assert r["principle"]["enabled"] is True
    assert r["principle"]["id"].startswith("custom_")


def test_커스텀_원칙은_판정에_실제로_걸린다():
    """GenUI로 만든 원칙이 룰 엔진 판정까지 이어지는지 — 끝까지 확인한다."""
    client.post(
        "/api/principles",
        json={"text": "5% 넘게 손실 중인 종목에는 물타기하지 않는다"},
    )
    # SK이터닉스는 -25% 손실 보유 종목 — 새 원칙(기본 no_avg_down과 별개)도 걸린다.
    d = judge("475150")

    customs = [
        v for v in d["violations"] if v["principle_id"].startswith("custom_")
    ]
    assert customs, "커스텀 원칙이 판정에 반영되지 않았다"
    assert "-25.0%" in customs[0]["figure"]


def test_커스텀_원칙마다_고유색이_배정된다():
    r1 = client.post(
        "/api/principles", json={"text": "3일간 40% 오른 종목은 사지 않는다"}
    ).json()
    r2 = client.post("/api/principles", json={"text": "하루 5회 이상 매매 금지"}).json()

    c1, c2 = r1["principle"]["color"], r2["principle"]["color"]
    assert c1 != "#8C837A" and c2 != "#8C837A"  # 회색 일괄 배정이 아니다


def test_빌트인을_삭제하면_프리셋으로_복구할_수_있다():
    res = client.delete("/api/principles/no_market_all")
    assert res.status_code == 200

    d = client.get("/api/state").json()
    assert find_p(d, "no_market_all") is None
    assert "no_market_all" in [p["id"] for p in d["available_presets"]]

    client.post("/api/principles/preset/no_market_all")
    d = client.get("/api/state").json()
    restored = find_p(d, "no_market_all")
    assert restored is not None
    assert restored["label"] == "시장가 전량 주문을 쓰지 않는다"


def test_삭제된_원칙도_돌아보기에서_라벨이_유지된다():
    """과거 거래의 violated_ids가 참조하는 원칙은 라벨을 보관한다."""
    before = client.get("/api/review").json()
    target = before["bars"][0]  # 가장 자주 어긴 원칙 (거래가 참조 중)

    client.delete(f"/api/principles/{target['id']}")

    after = client.get("/api/review").json()
    bar = next(b for b in after["bars"] if b["id"] == target["id"])
    assert bar["label"] == target["label"]  # id가 아니라 문장이 남는다
    assert bar["deleted"] is True


def test_삭제된_커스텀_번호는_재사용되지_않는다():
    """id를 재사용하면 과거 기록이 다른 원칙을 가리키게 된다."""
    r1 = client.post(
        "/api/principles", json={"text": "3일간 40% 오른 종목은 사지 않는다"}
    ).json()
    id1 = r1["principle"]["id"]
    # 거래가 참조하도록 만든 뒤 삭제 → 보관 경로를 태운다
    client.post(
        "/api/execute",
        json={
            "ticker": "058610", "order_type": "market", "amount_krw": 1_000_000,
            "is_split": False, "violated_ids": [id1],
        },
    )
    client.delete(f"/api/principles/{id1}")

    r2 = client.post("/api/principles", json={"text": "하루 7회 매매 금지"}).json()

    assert r2["principle"]["id"] != id1


# ------------------------------------------ 슬라이더 사양 (서버가 유일한 출처)


def test_슬라이더_사양이_시그널별로_내려온다():
    """web/app.js는 이 사양으로 설정 카드를 그린다 — 값을 양쪽에 적지 않는다."""
    specs = client.get("/api/state").json()["signal_specs"]

    assert set(specs) == set(rebuttal.SIGNAL_PARAM_SPECS)
    for signal, rows in specs.items():
        expected = rebuttal.SIGNAL_PARAM_SPECS[signal]
        assert [r["key"] for r in rows] == [s.key for s in expected]
        for row, spec in zip(rows, expected):
            assert (row["min"], row["max"], row["default"]) == (
                spec.min, spec.max, spec.default
            )
            # 화면이 표시 문자열을 만들려면 이 둘이 필요하다
            assert row["unit"] and isinstance(row["is_int"], bool)


def test_기준값이_없는_시그널은_빈_사양을_내려준다():
    specs = client.get("/api/state").json()["signal_specs"]

    assert specs["order_style"] == []


def test_시그널_이름이_내려온다():
    d = client.get("/api/state").json()

    assert d["signal_names"]["position_weight"] == "단일 종목 비중"


# --------------------------------------------------- 문장과 기준값의 어긋남


def test_문장_속_숫자와_기준값이_어긋나면_현재_기준을_알린다():
    r = client.post(
        "/api/principles", json={"text": "한 종목에 30% 넘게 담지 않는다"}
    ).json()
    pid = r["principle"]["id"]
    assert r["principle"]["applied_note"] is None  # 방금 만든 건 일치한다

    client.patch(f"/api/principles/{pid}", json={"params": {"threshold_pct": 10}})
    d = client.get("/api/state").json()
    moved = find_p(d, pid)

    # 사용자가 쓴 문장은 그대로 두고, 어긋남만 따로 알린다
    assert "30%" in moved["label"]
    assert moved["applied_note"] == "현재 적용 기준은 10%입니다"


def test_문장에_숫자가_없으면_알림도_없다():
    r = client.post(
        "/api/principles", json={"text": "한 종목에 45% 넘게 담지 않는다"}
    ).json()
    pid = r["principle"]["id"]

    client.patch(f"/api/principles/{pid}", json={"params": {"threshold_pct": 45}})
    moved = find_p(client.get("/api/state").json(), pid)

    assert moved["applied_note"] is None


def test_빌트인은_라벨이_따라오므로_알림이_뜨지_않는다():
    """test_기준값을_바꾸면_원칙_문장이_따라온다와 짝을 이룬다."""
    d = client.patch(
        "/api/principles/cap_weight", json={"params": {"threshold_pct": 35}}
    ).json()

    assert d["label"] == "한 종목 비중을 35%를 넘기지 않는다"
    assert d["applied_note"] is None


# --------------------------------------- 저장 전 확인 ("이렇게 이해했습니다")


def count_principles() -> int:
    return len(client.get("/api/state").json()["principles"])


def test_미리보기는_해석만_하고_저장하지_않는다():
    before = count_principles()

    r = client.post(
        "/api/principles/preview",
        json={"text": "3일 동안 20% 넘게 오른 종목은 안 산다"},
    ).json()

    assert r["signal"] == "ret_n_days"
    assert r["params"]["window_days"] == 3
    assert count_principles() == before, "확인 단계에서 이미 저장됐다"


def test_미리보기가_언제_알려주는지를_문장으로_준다():
    r = client.post(
        "/api/principles/preview",
        json={"text": "3일 동안 20% 넘게 오른 종목은 안 산다"},
    ).json()

    assert r["condition"] == rebuttal.condition_sentence(r["signal"], r["params"])
    assert r["condition"] == "직전 3영업일에 20% 이상 오른 종목을 사시면 알려드릴게요"


def test_매핑되지_않으면_알려줄_조건도_없다():
    r = client.post(
        "/api/principles/preview",
        json={"text": "실적 발표 당일에는 매수하지 않는다"},
    ).json()

    assert r["signal"] is None
    assert r["condition"] is None


def test_빈_문장은_미리보기도_거부한다():
    assert client.post("/api/principles/preview", json={"text": "   "}).status_code == 400


def test_확인을_거친_저장은_문장을_다시_해석하지_않는다(monkeypatch):
    """두 번 부르면 사용자가 확인한 해석과 저장되는 해석이 달라질 수 있다."""
    calls = []
    monkeypatch.setattr(
        server.rebuttal,
        "parse_principle",
        lambda text: calls.append(text) or pytest.fail("재해석이 일어났다"),
    )

    r = client.post(
        "/api/principles",
        json={
            "text": "3일 동안 20% 넘게 오른 종목은 안 산다",
            "parsed": True,
            "signal": "ret_n_days",
            "label": "직전 3영업일간 20% 이상 오른 종목은 사지 않는다",
            "params": {"window_days": 3, "threshold_pct": 20.0},
        },
    ).json()

    assert calls == []
    assert r["principle"]["signal"] == "ret_n_days"
    assert r["principle"]["params"]["window_days"] == 3


def test_확인_단계에서_조정한_기준값이_저장된다():
    """미리보기는 3일이었지만 사용자가 10일로 옮겼다."""
    preview = client.post(
        "/api/principles/preview",
        json={"text": "3일 동안 20% 넘게 오른 종목은 안 산다"},
    ).json()
    preview["params"]["window_days"] = 10

    r = client.post(
        "/api/principles",
        json={"text": preview["text"], "parsed": True, "signal": preview["signal"],
              "label": preview["label"], "params": preview["params"]},
    ).json()

    assert r["principle"]["params"]["window_days"] == 10
    assert r["understood"]["condition"].startswith("직전 10영업일에")


def test_화면이_보낸_기준값도_사양_범위로_눌러_담는다():
    r = client.post(
        "/api/principles",
        json={"text": "한 종목에 몰빵하지 않는다", "parsed": True,
              "signal": "position_weight", "label": "한 종목에 몰빵하지 않는다",
              "params": {"threshold_pct": 999}},
    ).json()

    spec = rebuttal.SIGNAL_PARAM_SPECS["position_weight"][0]
    assert r["principle"]["params"]["threshold_pct"] == spec.max


def test_알_수_없는_시그널을_보내면_상기_전용으로_저장한다():
    r = client.post(
        "/api/principles",
        json={"text": "아무 원칙", "parsed": True, "signal": "존재하지_않음",
              "label": "아무 원칙", "params": {}},
    ).json()

    assert r["principle"]["signal"] is None
    assert r["principle"]["params"] == {}


def test_text만_보내는_기존_호출은_그대로_동작한다():
    """확인 단계를 거치지 않는 경로(기존 클라이언트·스크립트)를 지킨다."""
    r = client.post(
        "/api/principles",
        json={"text": "25% 넘게 손실 중인 종목에는 물타기하지 않는다"},
    ).json()

    assert r["principle"]["signal"] == "unrealized_pnl"
    assert r["principle"]["params"]["threshold_pct"] == -25.0


# ------------------------------------------------------------- 중복 방지


def test_같은_문장을_두_번_저장하지_않는다():
    """해석을 기다리는 동안 두 번 눌리면 같은 원칙이 두 개 생겼다."""
    body = {"text": "배당주만 사고 테마주는 안 산다"}
    first = client.post("/api/principles", json=body)
    second = client.post("/api/principles", json=body)

    assert first.status_code == 200
    assert second.status_code == 409
    assert "이미 같은 원칙이 있습니다" in second.json()["detail"]


def test_문장이_달라도_판정이_같으면_중복이다():
    """알림이 두 번 뜬다 — 사용자에게는 한 번만 보여야 한다."""
    client.post(
        "/api/principles",
        json={"text": "한 종목에 45% 넘게 담지 않는다"},
    )
    res = client.post(
        "/api/principles",
        json={"text": "단일 종목 비중 45% 상한", "parsed": True,
              "signal": "position_weight", "label": "단일 종목 비중 45% 상한",
              "params": {"threshold_pct": 45.0}},
    )

    assert res.status_code == 409


def test_기준값이_다르면_중복이_아니다():
    client.post("/api/principles", json={"text": "한 종목에 45% 넘게 담지 않는다"})
    res = client.post("/api/principles", json={"text": "한 종목에 55% 넘게 담지 않는다"})

    assert res.status_code == 200


def test_띄어쓰기와_마침표_차이는_같은_문장으로_본다():
    client.post("/api/principles", json={"text": "실적 발표일에는 사지 않는다"})
    res = client.post("/api/principles", json={"text": "실적발표일에는 사지않는다."})

    assert res.status_code == 409


def test_미리보기가_중복을_미리_알려준다():
    """저장 버튼을 누르기 전에 화면이 멈출 수 있어야 한다."""
    client.post("/api/principles", json={"text": "한 종목에 45% 넘게 담지 않는다"})

    r = client.post(
        "/api/principles/preview",
        json={"text": "한 종목에 45% 넘게 담지 않는다"},
    ).json()

    assert r["duplicate_of"]["label"] == "한 종목에 45% 넘게 담지 않는다"


def test_방금_만든_원칙을_자기_중복으로_지목하지_않는다():
    r = client.post(
        "/api/principles", json={"text": "테마주는 쳐다보지도 않는다"}
    ).json()

    assert r["understood"]["duplicate_of"] is None


def test_중복이_아니면_미리보기가_조용하다():
    r = client.post(
        "/api/principles/preview", json={"text": "한 종목에 55% 넘게 담지 않는다"}
    ).json()

    assert r["duplicate_of"] is None


def test_같은_판정의_커스텀이_있으면_프리셋도_복구하지_않는다():
    client.delete("/api/principles/cap_weight")
    client.post(
        "/api/principles",
        json={"text": "한 종목 비중 20% 상한", "parsed": True,
              "signal": "position_weight", "label": "한 종목 비중 20% 상한",
              "params": {"threshold_pct": 20.0}},
    )

    res = client.post("/api/principles/preset/cap_weight")

    assert res.status_code == 409


# --------------------------------------------- 부호가 뒤집힌 매핑은 버린다


def test_상승률_시그널에_음수가_오면_매핑을_포기한다():
    """'20% 하락'이 클램프를 거쳐 '5% 상승'으로 뒤집히던 자리다."""
    res = client.post(
        "/api/principles",
        json={"text": "최근 5일간 20% 떨어진 종목은 사지 않는다", "parsed": True,
              "signal": "ret_n_days", "label": "최근 5일간 20% 하락한 종목은 사지 않는다",
              "params": {"window_days": 5, "threshold_pct": -20.0}},
    )

    assert res.status_code == 200
    p = res.json()["principle"]
    # 조용히 반대로 판정하느니 상기 전용으로 둔다
    assert p["params"].get("threshold_pct") != 5.0


def test_조건_문장_템플릿이_내려온다():
    d = client.get("/api/state").json()

    assert set(d["signal_conditions"]) == set(rebuttal.SIGNAL_PARAM_SPECS)
    assert "{window_days}" in d["signal_conditions"]["ret_n_days"]


def find_p(state: dict, pid: str) -> dict | None:
    return next((p for p in state["principles"] if p["id"] == pid), None)
