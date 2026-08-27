"""LLM 경로의 요청/응답 형태 테스트 (설계서 §6.5).

⚠️ 이 테스트는 **네트워크를 타지 않는다.** google-genai 클라이언트를 가짜로
바꿔 요청 파라미터와 응답 파싱, 실패 시 폴백 전환만 검증한다.
실제 API 호출 검증은 `python scripts/eval_rebuttal.py`로 한다 (키 필요).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import rebuttal  # noqa: E402


class FakeResponse:
    """genai 응답에서 이 코드가 만지는 건 `.text` 하나뿐이다."""

    def __init__(self, text: str) -> None:
        self.text = text


class FakeModels:
    def __init__(self, text: str | None, raises: Exception | None) -> None:
        self.text = text
        self.raises = raises
        self.captured: dict | None = None

    def generate_content(self, **kwargs):
        self.captured = kwargs
        if self.raises is not None:
            raise self.raises
        return FakeResponse(self.text)


class FakeClient:
    last: "FakeClient | None" = None

    def __init__(self, text=None, raises=None, **_kwargs) -> None:
        self.init_kwargs = _kwargs
        self.models = FakeModels(text, raises)
        FakeClient.last = self


def install_fake(monkeypatch, payload=None, raises=None, text=None) -> None:
    from google import genai

    if text is None and payload is not None:
        text = json.dumps(payload, ensure_ascii=False)

    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
    monkeypatch.setattr(
        genai,
        "Client",
        lambda **kw: FakeClient(text=text, raises=raises, **kw),
    )


# ------------------------------------------------------------- 요청 파라미터


def test_요청_파라미터가_설계서_6_5와_일치한다(monkeypatch):
    install_fake(
        monkeypatch,
        payload={"is_planned": True, "label": "planned", "confidence": 0.9},
    )

    rebuttal.classify_llm("원래 분할매수 계획이었어요")
    sent = FakeClient.last.models.captured
    config = sent["config"]

    assert sent["model"] == "gemini-3.5-flash-lite"
    assert config["max_output_tokens"] == 512
    assert config["thinking_config"]["thinking_level"] == "MINIMAL"
    # 2000ms는 Gemini가 거부한다 (최소 10s). 서버 최소값으로 고정한다.
    assert FakeClient.last.init_kwargs["http_options"]["timeout"] == 10000
    assert FakeClient.last.init_kwargs["http_options"]["retry_options"]["attempts"] == 1


def test_temperature를_보내지_않는다(monkeypatch):
    """Gemini 3.5부터 폐기된 파라미터다. 다음 세대에서는 400을 반환한다."""
    install_fake(
        monkeypatch,
        payload={"is_planned": True, "label": "planned", "confidence": 0.9},
    )

    rebuttal.classify_llm("원래 계획이었어요")
    config = FakeClient.last.models.captured["config"]

    assert "temperature" not in config
    assert "top_p" not in config
    assert "top_k" not in config


def test_출력을_json_스키마로_고정한다(monkeypatch):
    install_fake(
        monkeypatch,
        payload={"is_planned": False, "label": "chasing", "confidence": 0.9},
    )

    rebuttal.classify_llm("놓칠 것 같아서요")
    config = FakeClient.last.models.captured["config"]
    schema = config["response_json_schema"]

    assert config["response_mime_type"] == "application/json"
    assert set(schema["required"]) == {"is_planned", "label", "confidence"}
    assert schema["properties"]["label"]["enum"] == rebuttal.ALL_LABELS


def test_fewshot이_대화로_펼쳐지고_마지막은_사용자_턴이다(monkeypatch):
    install_fake(
        monkeypatch,
        payload={"is_planned": True, "label": "planned", "confidence": 0.9},
    )

    rebuttal.classify_llm("제 기준에 맞습니다")
    contents = FakeClient.last.models.captured["contents"]

    assert len(contents) == 20 * 2 + 1  # fewshot 20건 × (user, model) + 입력
    assert contents[-1]["role"] == "user"
    assert contents[-1]["parts"][0]["text"] == "제 기준에 맞습니다"
    # 마지막이 model 턴이면 prefill로 간주돼 일부 모델에서 400이 난다
    assert contents[0]["role"] == "user"
    # Gemini의 응답 측 role은 'assistant'가 아니라 'model'이다
    assert contents[1]["role"] == "model"


def test_시스템_프롬프트는_system_instruction으로_간다(monkeypatch):
    install_fake(
        monkeypatch,
        payload={"is_planned": True, "label": "planned", "confidence": 0.9},
    )

    rebuttal.classify_llm("원래 계획이었어요")
    sent = FakeClient.last.models.captured

    assert sent["config"]["system_instruction"] == rebuttal._SYSTEM_PROMPT
    # 시스템 프롬프트가 대화 턴으로 섞여 들어가면 안 된다
    assert all(c["role"] in ("user", "model") for c in sent["contents"])


# ---------------------------------------------------------------- 응답 파싱


def test_정상_응답을_파싱한다(monkeypatch):
    install_fake(
        monkeypatch,
        payload={"is_planned": True, "label": "planned", "confidence": 0.87},
    )

    result = rebuttal.classify_llm("원래 계획이었어요")

    assert result.is_planned is True
    assert result.internal_label == "planned"
    assert result.confidence == pytest.approx(0.87)
    assert result.source == "llm"
    assert result.user_message == rebuttal.MSG_PLANNED


def test_LLM이_준_라벨도_사용자에게_노출되지_않는다(monkeypatch):
    install_fake(
        monkeypatch,
        payload={"is_planned": False, "label": "herding", "confidence": 0.9},
    )

    result = rebuttal.classify_llm("카톡방에서 다들 산대요")

    assert result.internal_label == "herding"
    assert result.user_message == rebuttal.MSG_NOT_PLANNED
    for label in rebuttal.ALL_LABELS:
        assert label not in result.user_message


def test_모르는_라벨이_와도_망가지지_않는다(monkeypatch):
    install_fake(
        monkeypatch,
        payload={"is_planned": False, "label": "무언가이상한값", "confidence": 0.5},
    )

    result = rebuttal.classify_llm("음")

    assert result.internal_label in rebuttal.ALL_LABELS


def test_사고에_한도를_다_써서_본문이_비면_None을_반환한다(monkeypatch):
    """MAX_TOKENS로 끊기면 genai는 .text를 None 또는 빈 문자열로 준다."""
    install_fake(monkeypatch, text=None)

    assert rebuttal.classify_llm("아무 문장") is None


# ------------------------------------------------------- 실패 시 폴백 전환


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("2초 초과"),
        ConnectionError("네트워크 없음"),
        RuntimeError("알 수 없는 오류"),
    ],
)
def test_어떤_예외든_None을_반환하고_앱을_멈추지_않는다(monkeypatch, error):
    install_fake(monkeypatch, raises=error)

    assert rebuttal.classify_llm("아무 문장") is None


def test_깨진_JSON이_와도_None을_반환한다(monkeypatch):
    install_fake(monkeypatch, text="{ 이건 JSON이 아님")

    assert rebuttal.classify_llm("아무 문장") is None


def test_LLM_실패시_interpret은_폴백_결과를_돌려준다(monkeypatch):
    install_fake(monkeypatch, raises=TimeoutError("2초 초과"))

    result = rebuttal.interpret("저는 원래 모멘텀 전략을 씁니다")

    assert result.source == "fallback"
    assert result.is_planned is True


# ------------------------------------------------------- 자유 원칙 시그널 매핑


def test_자유원칙_매핑_성공(monkeypatch):
    install_fake(monkeypatch, payload={"signal": "ret_n_days"})

    assert rebuttal.map_signal("급등한 종목은 사지 않는다") == "ret_n_days"


def test_자유원칙_매핑_실패시_none이면_판정하지_않는다(monkeypatch):
    """enum에 null을 넣을 수 없어 "none" 문자열로 받는다."""
    install_fake(monkeypatch, payload={"signal": "none"})

    assert rebuttal.map_signal("실적 발표 당일에는 매수하지 않는다") is None


def test_시그널_스키마의_enum에_none이_후보로_들어간다(monkeypatch):
    install_fake(monkeypatch, payload={"signal": "none"})

    rebuttal.map_signal("아무 원칙")
    schema = FakeClient.last.models.captured["config"]["response_json_schema"]

    assert "none" in schema["properties"]["signal"]["enum"]
    assert None not in schema["properties"]["signal"]["enum"]


def test_자유원칙_매핑도_LLM_실패시_키워드_폴백을_쓴다(monkeypatch):
    install_fake(monkeypatch, raises=TimeoutError("2초 초과"))

    assert rebuttal.map_signal("손실 중인 종목은 물타지 않는다") == "unrealized_pnl"


def test_키가_없으면_키워드_폴백만_쓴다(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    assert rebuttal.map_signal("시장가로 전량 사지 않는다") == "order_style"
    assert rebuttal.map_signal("완전히 관계없는 문장") is None


# --------------------------------------------- LLM이 놓친 문장의 키워드 구제


def test_LLM이_none이어도_키워드가_확실하면_구제한다(monkeypatch):
    """매핑 실패는 곧 설정 카드가 안 만들어진다는 뜻이다 — 명백한 누락은 건진다."""
    install_fake(
        monkeypatch,
        payload={"signal": "none", "label": "10% 넘게 빠진 종목은 물타기하지 않는다"},
    )

    parsed = rebuttal.parse_principle("10% 넘게 빠진 종목은 물타기하지 않는다")

    assert parsed.signal == "unrealized_pnl"  # "빠지"·"물타" 2히트
    # 구제 경로에서는 LLM이 기준값도 안 줬다 — 정규식이 문장에서 뽑아낸다
    assert parsed.params["threshold_pct"] == -10.0


def test_LLM이_none이고_키워드도_약하면_매핑하지_않는다(monkeypatch):
    """1히트로 뒤집으면 '하루'에 매매 횟수 원칙이 붙는다."""
    install_fake(
        monkeypatch,
        payload={"signal": "none", "label": "하루가 다르게 가는 종목은 피한다"},
    )

    parsed = rebuttal.parse_principle("하루가 다르게 가는 종목은 피한다")

    assert parsed.signal is None
    assert parsed.params == {}


def test_LLM이_none이고_해당_없는_문장은_그대로_상기_전용이다(monkeypatch):
    install_fake(
        monkeypatch,
        payload={"signal": "none", "label": "실적 발표 당일에는 매수하지 않는다"},
    )

    assert rebuttal.map_signal("실적 발표 당일에는 매수하지 않는다") is None


def test_LLM이_고른_기준값은_구제_정규식보다_우선한다(monkeypatch):
    install_fake(
        monkeypatch,
        payload={
            "signal": "none",
            "label": "손실 종목 물타기 금지",
            "threshold_pct": -25,
        },
    )

    parsed = rebuttal.parse_principle("10% 넘게 빠진 종목은 물타기하지 않는다")

    assert parsed.signal == "unrealized_pnl"
    assert parsed.params["threshold_pct"] == -25.0


def test_원칙_구조화도_fewshot을_대화로_붙인다(monkeypatch):
    install_fake(monkeypatch, payload={"signal": "ret_n_days", "label": "급등 금지"})

    rebuttal.parse_principle("고점에서 따라 사지 말자")
    contents = FakeClient.last.models.captured["contents"]
    fewshot = json.loads(
        rebuttal.FEWSHOT_PRINCIPLE_PATH.read_text(encoding="utf-8")
    )

    assert len(contents) == len(fewshot) * 2 + 1
    assert contents[0]["role"] == "user"
    assert contents[1]["role"] == "model"
    # 마지막이 model 턴이면 prefill로 간주돼 일부 모델에서 400이 난다
    assert contents[-1]["role"] == "user"
    assert contents[-1]["parts"][0]["text"] == "고점에서 따라 사지 말자"


def test_반론_분류의_fewshot과_섞이지_않는다(monkeypatch):
    """두 태스크는 출력 스키마가 다르다 — 예시가 섞이면 파싱이 무너진다."""
    install_fake(monkeypatch, payload={"signal": "none", "label": "무언가"})

    rebuttal.parse_principle("아무 원칙")
    turns = FakeClient.last.models.captured["contents"]

    assert all("is_planned" not in t["parts"][0]["text"] for t in turns)
