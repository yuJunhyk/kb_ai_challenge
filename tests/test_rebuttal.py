"""반론 해석 테스트 (설계서 §6).

가장 중요한 계약: **편향 라벨은 사용자에게 절대 노출되지 않는다.**
이 프로젝트에서 가장 자주 실수하는 지점이므로 테스트로 고정한다.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import rebuttal  # noqa: E402

VALIDATION_PATH = Path(__file__).resolve().parent.parent / "data" / "validation.jsonl"
FEWSHOT_PATH = Path(__file__).resolve().parent.parent / "data" / "fewshot.json"


# ------------------------------------------------- 라벨 비노출 (§6 핵심 계약)


def test_사용자_문구에_내부_라벨이_절대_들어가지_않는다():
    texts = [
        "저는 원래 모멘텀 전략을 씁니다",
        "지금 안 사면 놓칠 것 같아서요",
        "카톡방에서 다들 산다고 해서요",
        "물타기 해서 평단 낮추려구요",
        "그냥요",
        "",
    ]
    for text in texts:
        result = rebuttal.classify_fallback(text)
        for label in rebuttal.ALL_LABELS:
            assert label not in result.user_message


def test_사용자_문구는_두_가지뿐이다():
    """§6.3 — 분기별로 정해진 중립 문구만 쓴다."""
    allowed = {rebuttal.MSG_PLANNED, rebuttal.MSG_NOT_PLANNED}
    with VALIDATION_PATH.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                row = json.loads(line)
                assert rebuttal.classify_fallback(row["text"]).user_message in allowed


def test_해제되지_않은_경우_판단은_본인의_몫이라고만_말한다():
    result = rebuttal.classify_fallback("지금 안 사면 놓칠 것 같아서요")

    assert result.is_planned is False
    assert result.user_message == rebuttal.MSG_NOT_PLANNED
    assert "추격" not in result.user_message
    assert "편향" not in result.user_message


# ---------------------------------------------------------------- 폴백 동작


def test_데모_시나리오_반론_성공():
    """§14 시나리오 3 — '저는 원래 모멘텀 전략을 씁니다' → 알림 해제"""
    result = rebuttal.classify_fallback("저는 원래 모멘텀 전략을 씁니다")

    assert result.is_planned is True
    assert result.user_message == rebuttal.MSG_PLANNED


def test_데모_시나리오_반론_실패():
    """§14 시나리오 4 — '지금 안 사면 놓칠 것 같아서요' → 알림 유지"""
    result = rebuttal.classify_fallback("지금 안 사면 놓칠 것 같아서요")

    assert result.is_planned is False


def test_빈_입력은_해제하지_않는다():
    assert rebuttal.classify_fallback("").is_planned is False
    assert rebuttal.classify_fallback("   ").is_planned is False


def test_키가_없으면_LLM은_None을_반환하고_예외를_던지지_않는다(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    assert rebuttal.classify_llm("아무 문장") is None


def test_LLM이_실패해도_interpret은_폴백으로_완결된다(monkeypatch):
    monkeypatch.setattr(rebuttal, "classify_llm", lambda _t: None)

    result = rebuttal.interpret("저는 원래 분할매수 계획이 있었어요")

    assert result.is_planned is True
    assert result.source == "fallback"


# ------------------------------------------------------------------ 데이터셋


def test_fewshot에_정상군이_포함되어_있다():
    """정상군(planned) 없이 프롬프팅하면 모든 반론을 편향으로 분류하게 된다 (§6.2)."""
    rows = json.loads(FEWSHOT_PATH.read_text(encoding="utf-8"))
    labels = [r["label"] for r in rows]

    assert 16 <= len(rows) <= 20
    assert labels.count(rebuttal.LABEL_PLANNED) >= 3
    for label in rebuttal.ALL_LABELS:
        assert labels.count(label) >= 3


def test_검증셋과_fewshot은_겹치지_않는다():
    """겹치면 성능 측정이 오염된다."""
    fewshot = {r["text"] for r in json.loads(FEWSHOT_PATH.read_text(encoding="utf-8"))}
    with VALIDATION_PATH.open(encoding="utf-8") as fh:
        validation = {json.loads(l)["text"] for l in fh if l.strip()}

    assert 30 <= len(validation) <= 50
    assert fewshot & validation == set()


def test_검증셋_라벨은_모두_알려진_값이다():
    with VALIDATION_PATH.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                row = json.loads(line)
                assert row["label"] in rebuttal.ALL_LABELS
                assert isinstance(row["is_planned"], bool)
                # planned 라벨과 is_planned=True는 동치여야 한다
                assert row["is_planned"] == (row["label"] == rebuttal.LABEL_PLANNED)


# ------------------------------------------------- 자유 원칙 → 시그널 (키워드)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # 원래 사전에 없던 구어체 — 이걸 놓치면 설정 카드가 안 만들어진다
        ("고점에서 따라 사지 말자", "ret_n_days"),
        ("신고가 뚫은 종목은 쫓지 않는다", "ret_n_days"),
        ("물린 종목 평단 낮추려고 더 담지 않기", "unrealized_pnl"),
        ("떨어진 종목에 추매하지 않는다", "unrealized_pnl"),
        ("한 번에 풀매수하지 않는다", "order_style"),
        ("한 종목에 올인하지 않는다", "position_weight"),
        ("하루에 여러 번 사고팔지 않는다", "trade_count_today"),
        # 기존 사전으로도 잡히던 문장 — 회귀 방지
        ("손실 중인 종목은 물타지 않는다", "unrealized_pnl"),
        ("시장가로 전량 사지 않는다", "order_style"),
    ],
)
def test_키워드로_시그널을_찾는다(text, expected):
    assert rebuttal.map_signal_fallback(text) == expected


def test_띄어쓰기가_달라도_같은_시그널을_찾는다():
    assert (
        rebuttal.map_signal_fallback("한종목에 30% 넘게 안 담는다")
        == rebuttal.map_signal_fallback("한 종목에 30% 넘게 안 담는다")
        == "position_weight"
    )


@pytest.mark.parametrize(
    "text",
    [
        "완전히 관계없는 문장",
        # 다섯 시그널 어디에도 속하지 않는다 — 억지로 끼워 맞추면 안 된다
        "실적 발표 당일에는 매수하지 않는다",
        "배당주만 산다",
        # 손절은 매도 행위다. 손실 추가 매수(unrealized_pnl)와 다르다
        "손절선은 반드시 지킨다",
    ],
)
def test_확신이_없으면_매핑하지_않는다(text):
    assert rebuttal.map_signal_fallback(text) is None


def test_동점이면_어느_쪽도_고르지_않는다():
    """예전 max()는 dict 순서상 앞선 시그널을 조용히 골랐다."""
    # "비중"(position_weight)과 "나눠"(order_style)가 1점씩
    assert rebuttal.map_signal_fallback("비중을 나눠서 담는다") is None


def test_min_hits로_확신의_기준을_올릴_수_있다():
    """LLM이 none을 낸 뒤 이 함수가 뒤집으려면 2히트가 필요하다."""
    한_번 = "하루가 다르게 오르는 종목"  # trade_count_today "하루" 1히트
    assert rebuttal.map_signal_fallback(한_번, min_hits=1) is not None
    assert rebuttal.map_signal_fallback(한_번, min_hits=2) is None


# ------------------------------------------------- 자유 원칙 구조화 (폴백 경로)


def test_키가_없으면_폴백만으로_원칙을_구조화한다(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    parsed = rebuttal.parse_principle("10% 넘게 빠진 종목은 물타기하지 않는다")

    assert parsed.signal == "unrealized_pnl"
    assert parsed.params["threshold_pct"] == -10.0  # 손실은 음수
    assert parsed.source == "fallback"


def test_기준값이_사양_범위를_벗어나면_눌러_담는다(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    parsed = rebuttal.parse_principle("한 종목에 99% 넘게 몰빵하지 않는다")

    spec = rebuttal.SIGNAL_PARAM_SPECS["position_weight"][0]
    assert parsed.params["threshold_pct"] == spec.max


def test_기준값이_없으면_사양의_기본값을_쓴다(monkeypatch):
    """화면이 min을 보여주면 core/engine.py의 실제 판정값과 어긋난다."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    parsed = rebuttal.parse_principle("물린 종목에 추매하지 않는다")

    assert parsed.params["threshold_pct"] == -10.0


# ----------------------------------------------------------- 시그널 사양 (표)


def test_사양의_기본값은_모두_범위_안에_있다():
    for signal, specs in rebuttal.SIGNAL_PARAM_SPECS.items():
        for spec in specs:
            assert spec.min <= spec.default <= spec.max, f"{signal}.{spec.key}"


def test_모든_시그널에_이름과_사양이_있다():
    assert set(rebuttal.SIGNAL_NAMES) == set(rebuttal.SIGNAL_PARAM_SPECS)
    assert set(rebuttal.SIGNAL_NAMES) == set(rebuttal._SIGNAL_KEYWORDS)


# ------------------------------------------------- 조건 문장 (이렇게 이해했습니다)


@pytest.mark.parametrize(
    ("signal", "params", "expected"),
    [
        (
            "ret_n_days",
            {"window_days": 3, "threshold_pct": 20.0},
            "직전 3영업일에 20% 이상 오른 종목을 사시면 알려드릴게요",
        ),
        (
            "unrealized_pnl",
            {"threshold_pct": -15.0},
            "15% 이상 손실 중인 종목을 더 사시면 알려드릴게요",
        ),
        ("order_style", {}, "시장가로 한 번에 전량 주문하시면 알려드릴게요"),
        (
            "position_weight",
            {"threshold_pct": 30.0},
            "한 종목 비중이 30%를 넘게 되면 알려드릴게요",
        ),
        (
            "trade_count_today",
            {"threshold_count": 5},
            "오늘 5번째 매매부터 알려드릴게요",
        ),
    ],
)
def test_판정_조건을_문장으로_되읽어준다(signal, params, expected):
    assert rebuttal.condition_sentence(signal, params) == expected


def test_손실_기준은_문장에서_양수로_읽힌다():
    """params는 -15지만 사용자는 '15% 손실'로 말한다."""
    sentence = rebuttal.condition_sentence("unrealized_pnl", {"threshold_pct": -15.0})

    assert "15%" in sentence
    assert "-15" not in sentence


def test_기준값이_없으면_사양의_기본값으로_문장을_만든다():
    assert rebuttal.condition_sentence("ret_n_days", {}) == (
        "직전 5영업일에 20% 이상 오른 종목을 사시면 알려드릴게요"
    )


def test_매핑되지_않은_원칙은_알려줄_조건이_없다():
    assert rebuttal.condition_sentence(None, {}) is None
    assert rebuttal.condition_sentence("없는_시그널", {}) is None


def test_조건_문장의_자리표시자가_모두_실제_사양_키다():
    """오타가 나면 문장에 `{window_day}`가 그대로 새어 나간다."""
    import re

    for signal, template in rebuttal.SIGNAL_CONDITION_TEMPLATES.items():
        keys = {s.key for s in rebuttal.SIGNAL_PARAM_SPECS[signal]}
        for placeholder in re.findall(r"\{(\w+)\}", template):
            assert placeholder in keys, f"{signal}: 알 수 없는 자리표시자 {placeholder}"


def test_모든_시그널에_조건_문장이_있다():
    assert set(rebuttal.SIGNAL_CONDITION_TEMPLATES) == set(rebuttal.SIGNAL_PARAM_SPECS)


def test_완성된_조건_문장에_자리표시자가_남지_않는다():
    for signal, specs in rebuttal.SIGNAL_PARAM_SPECS.items():
        sentence = rebuttal.condition_sentence(signal, {})
        assert "{" not in sentence and "}" not in sentence, signal


# ----------------------------------------------- 부호가 뒤집힌 매핑은 버린다


def test_상승률_시그널에_음수가_오면_충돌로_본다():
    """clamp가 -20을 5.0으로 만들면 '20% 하락'이 '5% 상승'이 된다."""
    assert rebuttal.has_sign_conflict("ret_n_days", {"threshold_pct": -20.0}) is True


def test_손실_시그널에_양수가_오면_충돌로_본다():
    assert rebuttal.has_sign_conflict("unrealized_pnl", {"threshold_pct": 15.0}) is True


@pytest.mark.parametrize(
    ("signal", "raw"),
    [
        ("ret_n_days", {"threshold_pct": 20.0, "window_days": 5}),
        ("unrealized_pnl", {"threshold_pct": -15.0}),
        ("position_weight", {"threshold_pct": 30.0}),
        ("trade_count_today", {"threshold_count": 5}),
        ("order_style", {}),
        ("ret_n_days", {}),                      # 값이 없으면 충돌도 없다
        ("ret_n_days", {"threshold_pct": 0}),    # 0은 부호가 없다
    ],
)
def test_부호가_맞으면_충돌이_아니다(signal, raw):
    assert rebuttal.has_sign_conflict(signal, raw) is False


def test_부호가_뒤집히면_시그널을_떼고_상기_전용으로_둔다(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # "떨어진"이 unrealized_pnl로 가지만, 폴백 정규식이 부호를 맞춰 주므로
    # 충돌이 아니다. 충돌 경로는 LLM이 상승률 시그널에 음수를 낼 때 생긴다.
    parsed = rebuttal.parse_principle("최근 5일간 20% 떨어진 종목은 사지 않는다")

    assert parsed.params.get("threshold_pct") != 5.0, "하락이 상승으로 뒤집혔다"


def test_모든_사양에_짧은_라벨이_있다():
    """확인 카드는 좁아 '몇 % 이상 오르면 급등으로 볼까요'가 들어가지 않는다."""
    for signal, specs in rebuttal.SIGNAL_PARAM_SPECS.items():
        for spec in specs:
            assert spec.short_label, f"{signal}.{spec.key}"
            assert len(spec.short_label) <= len(spec.label)


def test_원칙_fewshot에_매핑하지_않는_예시가_들어_있다():
    """'none' 예시가 없으면 모든 문장을 억지로 다섯 시그널에 끼워 맞춘다."""
    rows = json.loads(
        rebuttal.FEWSHOT_PRINCIPLE_PATH.read_text(encoding="utf-8")
    )
    signals = [r["out"]["signal"] for r in rows]

    assert signals.count("none") >= 2
    for signal in rebuttal.SIGNAL_PARAM_SPECS:
        assert signal in signals, f"{signal} 예시가 없다"
