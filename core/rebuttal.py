"""반론 해석 (설계서 §6).

⚠️ 이 모듈이 이 프로젝트의 컨셉을 무너뜨리기 가장 쉬운 지점이다.

서비스의 주장은 "무엇이 옳은지 말하지 않는다"이다. 그런데 사용자 문장에
"추격매수입니다" "군중추종입니다" 같은 라벨을 붙여 보여주면 그 주장이 즉시
무효화된다. `internal_label`은 **로깅·평가 전용**이며 UI에 절대 노출하지 않는다.

폴백(규칙 기반)이 1차 경로다. LLM은 그 위에 얹는다 — 데모 중 네트워크가 죽어도
앱이 멈추면 안 된다.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from core.models import RebuttalResult

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
FEWSHOT_PATH = DATA_DIR / "fewshot.json"
# 자유 입력 원칙 구조화용 few-shot. 반론 분류용과 태스크가 달라 파일을 나눈다.
FEWSHOT_PRINCIPLE_PATH = DATA_DIR / "fewshot_principle.json"

# 내부 라벨 (§6.2). `planned`가 정상군이다 — 정상군 없이 프롬프팅하면
# 모든 반론을 편향으로 분류하게 된다.
LABEL_PLANNED = "planned"
LABEL_CHASING = "chasing"
LABEL_LOSS_AVERSE = "loss_averse"
LABEL_HERDING = "herding"
LABEL_NO_BASIS = "no_basis"

ALL_LABELS = [
    LABEL_PLANNED,
    LABEL_CHASING,
    LABEL_LOSS_AVERSE,
    LABEL_HERDING,
    LABEL_NO_BASIS,
]

# 사용자에게 보이는 문구 (§6.3). 라벨은 여기에 절대 등장하지 않는다.
MSG_PLANNED = "사전에 세운 기준에 따른 매매로 보입니다."
MSG_NOT_PLANNED = (
    "입력하신 내용에서 사전 기준을 확인하지 못했습니다. 판단은 본인의 몫입니다."
)

# §6.6 키워드 규칙 기반 분류기
PLANNED_MARKERS = [
    "원래",
    "전략",
    "목표가",
    "분할",
    "계획",
    "기준",
    "손절선",
    "리밸런싱",
]
IMPULSE_MARKERS = [
    "놓칠",
    "지금 아니면",
    "다들",
    "카톡방",
    "유튜브",
    "느낌",
    "감으로",
    "급등",
]

# 폴백이 내부 라벨을 고를 때 쓰는 보조 사전 (판정에는 영향 없음).
_HERDING_MARKERS = ["다들", "카톡방", "유튜브", "리딩방", "남들", "커뮤니티"]
_CHASING_MARKERS = ["놓칠", "지금 아니면", "급등", "더 오를", "막차"]
_LOSS_AVERSE_MARKERS = ["물타기", "본전", "손실", "물렸", "평단", "빠졌"]

# LLM 설정 (§6.5). 설계서는 claude-sonnet-4-6을 제시했으나, 이진 분류
# 태스크에 더 적합하고 저렴·빠른 flash-lite 등급으로 확정했다 (README 참조).
LLM_MODEL = "gemini-3.5-flash-lite"

# Gemini 3.x는 사고(thinking)를 끌 수 없다. MINIMAL이 최저 단계이며,
# 이 등급에서도 사고 토큰이 max_output_tokens를 함께 소모한다. 200으로 두면
# 사고가 한도를 다 먹고 본문 JSON이 잘려 파싱에 실패한다 — 여유를 준다.
LLM_THINKING_LEVEL = "MINIMAL"
LLM_MAX_TOKENS = 512

# Gemini 3.5부터 temperature·top_p·top_k는 폐기됐다. 지금은 무시되지만
# 다음 세대에서는 400을 반환하므로 아예 보내지 않는다.

# google-genai의 http_options.timeout은 밀리초 단위다.
# 설계서 §6.5는 2초를 제시했으나 Gemini가 거부한다 —
# "Manually set deadline 2s is too short. Minimum allowed deadline is 10s."
# 서버 최소값인 10초를 쓴다. 폴백은 예외(타임아웃 포함)가 났을 때 작동한다.
LLM_TIMEOUT_MS = 10000

_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "is_planned": {"type": "boolean"},
        "label": {"type": "string", "enum": ALL_LABELS},
        "confidence": {"type": "number"},
    },
    "required": ["is_planned", "label", "confidence"],
    "additionalProperties": False,
}

_SYSTEM_PROMPT = """너는 투자자가 자기 매매 원칙을 어겼을 때 남긴 해명 문장을 읽고, 그 문장이 **사전에 세워둔 기준에 근거한 매매인지** 판단한다.

판단 기준:
- is_planned=true: 매매 이전부터 존재하던 기준·전략·계획을 근거로 든 경우.
  (예: 정해둔 분할 매수 계획, 원래 쓰던 전략, 미리 정한 목표가/손절선, 리밸런싱 규칙)
- is_planned=false: 사전 기준이 확인되지 않는 경우.
  (예: 지금 놓칠 것 같아서, 남들이 사서, 느낌상, 물타서 본전 찾으려고, 이유 없음)

label은 다음 중 하나다:
- planned: 사전 계획에 근거 (정상군)
- chasing: 상승을 뒤따라가려는 조급함
- loss_averse: 손실 회피·본전 심리
- herding: 타인·커뮤니티를 따라감
- no_basis: 근거가 제시되지 않음

종목의 좋고 나쁨은 판단하지 않는다. 오직 문장에 사전 기준이 있는지만 본다.
JSON만 출력한다."""


# --------------------------------------------------------------------- 폴백


def _count_markers(text: str, markers: list[str]) -> int:
    return sum(1 for m in markers if m in text)


def _fallback_label(text: str) -> str:
    """폴백이 고르는 내부 라벨. 로깅 전용이며 사용자 판정에 영향을 주지 않는다."""
    scores = {
        LABEL_HERDING: _count_markers(text, _HERDING_MARKERS),
        LABEL_CHASING: _count_markers(text, _CHASING_MARKERS),
        LABEL_LOSS_AVERSE: _count_markers(text, _LOSS_AVERSE_MARKERS),
    }
    best = max(scores, key=lambda k: scores[k])
    return best if scores[best] > 0 else LABEL_NO_BASIS


def classify_fallback(text: str) -> RebuttalResult:
    """키워드 규칙 기반 분류기 (§6.6).

    API 키가 없거나 LLM 호출이 실패해도 이 경로만으로 전체 플로우가 완결된다.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return RebuttalResult(
            is_planned=False,
            confidence=0.5,
            internal_label=LABEL_NO_BASIS,
            user_message=MSG_NOT_PLANNED,
            source="fallback",
        )

    planned_hits = _count_markers(cleaned, PLANNED_MARKERS)
    impulse_hits = _count_markers(cleaned, IMPULSE_MARKERS)

    is_planned = planned_hits > impulse_hits
    margin = abs(planned_hits - impulse_hits)
    confidence = min(0.95, 0.5 + 0.15 * margin)

    label = LABEL_PLANNED if is_planned else _fallback_label(cleaned)

    return RebuttalResult(
        is_planned=is_planned,
        confidence=confidence,
        internal_label=label,
        user_message=MSG_PLANNED if is_planned else MSG_NOT_PLANNED,
        source="fallback",
    )


# ----------------------------------------------------------------------- LLM


def _load_fewshot(path: Path | None = None) -> list[dict]:
    try:
        return json.loads((path or FEWSHOT_PATH).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []


def _turn(role: str, text: str) -> dict:
    """Gemini contents 한 턴. 응답 측 role은 'assistant'가 아니라 'model'이다."""
    return {"role": role, "parts": [{"text": text}]}


def _fewshot_messages(path: Path | None = None) -> list[dict]:
    """few-shot 예시를 대화 형태로 펼친다 (§6.5).

    각 행은 `{"text": 입력, "out": {모델이 낼 JSON}}` 꼴이다. `out`이 없으면
    `text`를 뺀 나머지 키가 곧 출력이다 — 반론 분류용 fewshot.json이 그 형태다.
    """
    messages: list[dict] = []
    for row in _load_fewshot(path):
        out = row.get("out")
        if out is None:
            out = {k: v for k, v in row.items() if k != "text"}
            out.setdefault("confidence", 0.9)
        messages.append(_turn("user", row["text"]))
        messages.append(_turn("model", json.dumps(out, ensure_ascii=False)))
    return messages


def has_api_key() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY", "").strip())


def _llm_config(system_prompt: str, schema: dict) -> dict:
    """두 호출이 공유하는 생성 설정. temperature는 의도적으로 빠져 있다."""
    return {
        "system_instruction": system_prompt,
        "max_output_tokens": LLM_MAX_TOKENS,
        "thinking_config": {"thinking_level": LLM_THINKING_LEVEL},
        "response_mime_type": "application/json",
        "response_json_schema": schema,
    }


def _client():
    """GEMINI_API_KEY를 환경에서 자동으로 읽는다."""
    from google import genai

    return genai.Client(http_options={"timeout": LLM_TIMEOUT_MS, "retry_options": {"attempts": 1}})


def classify_llm(text: str) -> RebuttalResult | None:
    """LLM few-shot 분류 (§6.5).

    키가 없거나, 타임아웃이거나, 어떤 예외든 발생하면 None을 반환한다.
    호출부는 폴백으로 전환한다 — **앱은 절대 멈추지 않는다** (§6.6).
    """
    if not has_api_key():
        return None

    cleaned = (text or "").strip()
    if not cleaned:
        return None

    try:
        # ⚠️ 클라이언트를 변수에 붙잡아둔다. `_client().models.generate_content(…)`로
        # 체이닝하면 Client가 임시 객체라 호출 도중 GC되고, 소멸자가 내부 HTTP
        # 연결을 닫아 "client has been closed"로 실패한다.
        client = _client()
        response = client.models.generate_content(
            model=LLM_MODEL,
            contents=[*_fewshot_messages(), _turn("user", cleaned)],
            config=_llm_config(_SYSTEM_PROMPT, _OUTPUT_SCHEMA),
        )

        text = response.text
        if not text:
            return None
        payload = json.loads(text)

        label = payload.get("label")
        if label not in ALL_LABELS:
            label = LABEL_PLANNED if payload["is_planned"] else LABEL_NO_BASIS

        is_planned = bool(payload["is_planned"])
        return RebuttalResult(
            is_planned=is_planned,
            confidence=float(payload.get("confidence", 0.9)),
            internal_label=label,
            user_message=MSG_PLANNED if is_planned else MSG_NOT_PLANNED,
            source="llm",
        )
    except Exception:  # noqa: BLE001 — 어떤 실패도 폴백으로 흡수한다
        return None


# ------------------------------------------------------------------ 공개 API


# 시그널별 표시 이름. 화면이 "무엇으로 판정하는지"를 밝힐 때 쓴다.
SIGNAL_NAMES: dict[str, str] = {
    "ret_n_days": "급등 종목 추격 매수",
    "unrealized_pnl": "손실 종목 추가 매수",
    "order_style": "시장가 전량 주문",
    "position_weight": "단일 종목 비중",
    "trade_count_today": "당일 매매 횟수",
}

# 키워드 폴백 사전.
#
# ⚠️ 여기에 "매수"·"당일"·"손절"을 넣지 않는다.
#   - "매수"/"당일": "실적 발표 당일에는 매수하지 않는다"처럼 다섯 시그널
#     어디에도 속하지 않는 문장이 통째로 끌려온다.
#   - "손절": 매도 행위라 시그널이 없는데 unrealized_pnl로 오인된다.
#
# 같은 자리를 두 키워드가 함께 집으면 점수가 부풀어 동점 판정이 망가진다.
# 공백 변형("한 종목"/"한종목")은 아래 정규화 매칭이 흡수하므로 하나만 적고,
# 서로 부분 문자열인 짝("평단"/"평단가")도 짧은 쪽만 남긴다.
#
# 반면 활용형("빠지"/"빠진"/"빠졌")은 **전부** 적어야 한다. 한글은 음절 단위라
# "빠진"이 "빠지"를 포함하지 않으므로, 한 형태만 두면 나머지를 통째로 놓친다.
_SIGNAL_KEYWORDS: dict[str, list[str]] = {
    "ret_n_days": [
        "급등", "오른", "오름", "올랐", "상승", "뒤따", "추격", "폭등",
        "치솟", "신고가", "고점", "불타기", "따라사", "급등주",
    ],
    "unrealized_pnl": [
        "손실", "물타", "평단", "손해", "마이너스",
        "빠지", "빠진", "빠졌", "떨어지", "떨어진", "떨어졌",
        "물린", "물렸", "추가매수", "추매", "본전", "낮추",
    ],
    "order_style": [
        "시장가", "전량", "분할", "한번에", "몰아", "지정가",
        "풀매수", "일괄", "나눠",
    ],
    "position_weight": [
        "비중", "몰빵", "집중", "한종목", "단일종목", "한개종목", "올인",
    ],
    "trade_count_today": [
        "횟수", "하루", "자주", "잦은", "단타", "회이상",
        "일일", "번이상", "데이트레이딩", "회전", "사고팔",
    ],
}

# Gemini의 JSON 스키마에서 enum은 문자열·숫자만 받는다. null을 후보로 넣을 수
# 없어 "none" 문자열로 대신하고, 파싱 단계에서 None으로 되돌린다.
_SIGNAL_NONE = "none"

# LLM이 "none"을 골랐을 때 키워드가 뒤집으려면 이만큼은 확실해야 한다.
# 1히트로 뒤집으면 "하루가 다르게 오르는 종목"의 "하루" 하나에 매매 횟수
# 원칙이 붙는다. 2히트 + 단독 1위여야 채택한다.
_RESCUE_MIN_HITS = 2


def _keyword_scores(text: str) -> dict[str, int]:
    """시그널별 키워드 히트 수. 띄어쓰기 흔들림을 흡수한다.

    원문과 공백 제거본 중 어느 쪽에 걸려도 **한 번만** 센다 — or로 묶지 않으면
    "한 종목"이 두 경로 모두에 걸려 점수가 두 배가 된다.
    """
    squashed = re.sub(r"\s+", "", text)
    return {
        signal: sum(
            1 for kw in words if kw in text or kw.replace(" ", "") in squashed
        )
        for signal, words in _SIGNAL_KEYWORDS.items()
    }


def map_signal_fallback(text: str, *, min_hits: int = 1) -> str | None:
    """키워드로 시그널을 추정한다. 확신이 없으면 None (§8.1).

    최고 점수 시그널이 둘 이상이면 None을 돌려준다. 예전에는 max()가 dict
    순서상 앞선 시그널을 조용히 골랐는데, 그건 "억지로 끼워 맞추지 않는다"는
    이 함수의 약속을 어기는 것이었다.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return None

    scores = _keyword_scores(cleaned)
    best = max(scores.values(), default=0)
    if best < min_hits:
        return None

    winners = [signal for signal, hits in scores.items() if hits == best]
    return winners[0] if len(winners) == 1 else None


def map_signal(text: str) -> str | None:
    """자유 입력 원칙을 기존 시그널에 매핑한다 (§8.1).

    `parse_principle`의 얇은 래퍼다 — 프롬프트를 한 벌만 유지하기 위해서다.
    매핑에 실패하면 None이고, 호출부는 signal=None으로 저장해 판정 없이
    상기 문구로만 표시한다.
    """
    return parse_principle(text).signal


# ------------------------------------------------------- 원칙 구조화 (GenUI)

@dataclass(frozen=True)
class ParamSpec:
    """시그널 하나가 받는 기준값 하나의 사양.

    범위뿐 아니라 라벨·단위까지 담는다. 이 표가 **유일한 출처**이고,
    화면 슬라이더(/api/state → web/app.js)와 `clamp_params`가 모두 여기서
    값을 받아 간다. 예전에는 같은 숫자가 파이썬과 자바스크립트에 따로
    적혀 있어 한쪽만 고치면 조용히 어긋났다.
    """

    key: str
    default: float
    min: float
    max: float
    step: float
    label: str
    unit: str
    is_int: bool
    # 확인 카드처럼 좁은 자리에 쓰는 이름. 옆의 조건 문장이 맥락을 이미
    # 설명하므로 "몇 % 이상 오르면 급등으로 볼까요" 대신 "상승률"이면 된다.
    short_label: str

    def format(self, value: float) -> str:
        """슬라이더 옆에 띄우는 표시 문자열. web/app.js의 fmtSpec과 같은 규칙."""
        return f"{int(value)}{self.unit}" if self.is_int else f"{round(value)}{self.unit}"

    def quantize(self, value: float) -> int:
        """조건 문장에 박아 넣을 숫자. 단위는 문장이 이미 갖고 있다.

        부호는 버린다 — 손실 원칙의 params는 -15지만 문장은 "15% 이상 손실"로
        읽혀야 하고, 나머지 시그널은 원래 양수라 영향이 없다.
        """
        return abs(int(value)) if self.is_int else abs(round(value))


SIGNAL_PARAM_SPECS: dict[str, list[ParamSpec]] = {
    "ret_n_days": [
        ParamSpec(
            "window_days", 5, 3, 20, 1,
            "며칠 기준으로 볼까요", "영업일", True, "기간",
        ),
        ParamSpec(
            "threshold_pct", 20.0, 5.0, 50.0, 1,
            "몇 % 이상 오르면 급등으로 볼까요", "%", False, "상승률",
        ),
    ],
    "unrealized_pnl": [
        ParamSpec(
            "threshold_pct", -10.0, -40.0, -1.0, 1,
            "몇 % 손실부터 추가 매수를 멈출까요", "%", False, "손실 기준",
        ),
    ],
    "order_style": [],
    "position_weight": [
        ParamSpec(
            "threshold_pct", 20.0, 5.0, 60.0, 1,
            "한 종목 최대 비중", "%", False, "비중 한도",
        ),
    ],
    "trade_count_today": [
        ParamSpec(
            "threshold_count", 3, 2, 20, 1,
            "하루 최대 매매 횟수", "회", True, "횟수",
        ),
    ],
}

# 판정 조건을 "언제 알려주는지"로 되읽어주는 문장.
#
# ⚠️ core/signals.py의 실제 비교 연산과 정확히 일치해야 한다. 여기서 어긋나면
# "이렇게 이해했습니다"가 거짓말이 된다 — 각 줄의 근거를 함께 적어둔다.
# 자리표시자는 `{param_key}` 하나뿐이고 값은 ParamSpec.quantize를 거친다.
# 단위는 문장이 직접 갖고 있다 (web/app.js의 conditionOf가 같은 규칙).
SIGNAL_CONDITION_TEMPLATES: dict[str, str] = {
    # signals.ret_n_days: violated if ret >= threshold_pct
    "ret_n_days": "직전 {window_days}영업일에 {threshold_pct}% 이상 오른 종목을 "
                  "사시면 알려드릴게요",
    # signals.unrealized_pnl: violated if pnl <= threshold_pct (threshold는 음수)
    "unrealized_pnl": "{threshold_pct}% 이상 손실 중인 종목을 더 사시면 알려드릴게요",
    # signals.order_style: violated if order_type == "market" and not is_split
    "order_style": "시장가로 한 번에 전량 주문하시면 알려드릴게요",
    # signals.position_weight: violated if weight > threshold_pct (초과)
    "position_weight": "한 종목 비중이 {threshold_pct}%를 넘게 되면 알려드릴게요",
    # signals.trade_count_today: violated if n >= threshold_count
    "trade_count_today": "오늘 {threshold_count}번째 매매부터 알려드릴게요",
}


def condition_sentence(signal: str | None, params: dict | None = None) -> str | None:
    """시그널과 기준값을 '언제 알려주는지'로 풀어 쓴다.

    매핑되지 않은 원칙은 알려줄 조건 자체가 없으므로 None이다.
    params에 없는 키는 사양의 기본값으로 채운다 — 화면이 보여주는 값과
    core/engine.py가 실제로 쓰는 값이 같아야 한다.
    """
    template = SIGNAL_CONDITION_TEMPLATES.get(signal or "")
    if template is None:
        return None

    values = params or {}
    filled = {
        spec.key: spec.quantize(values.get(spec.key, spec.default))
        for spec in SIGNAL_PARAM_SPECS.get(signal or "", [])
    }
    return template.format(**filled)

_PARSE_SYSTEM = """사용자가 직접 적은 매매 원칙 문장을 구조화한다.

1) signal — 아래 다섯 개 중 어디에 해당하는지 고른다. 명확하지 않으면 "none".
   - ret_n_days: 최근 며칠간 급등한 종목을 뒤따라 사지 않겠다는 취지
   - unrealized_pnl: 손실 중인 보유 종목에 추가 매수하지 않겠다는 취지
   - order_style: 시장가·전량 주문을 피하고 분할/지정가로 하겠다는 취지
   - position_weight: 한 종목 비중을 일정 수준 이하로 두겠다는 취지
   - trade_count_today: 하루 매매 횟수를 제한하겠다는 취지
2) label — 원칙을 "~하지 않는다" 꼴의 간결한 한 문장으로 정제한다.
   사용자가 쓴 기준값이 있으면 문장에 살린다.
3) 기준값 — 문장에 명시된 숫자만 추출한다. 없으면 필드를 생략한다.
   - window_days: 며칠 기준인지 (일)
   - threshold_pct: 몇 %인지. unrealized_pnl(손실)이면 음수로 적는다.
   - threshold_count: 하루 몇 회인지

억지로 끼워 맞추지 않는다. JSON만 출력한다."""

_PARSE_SCHEMA = {
    "type": "object",
    "properties": {
        "signal": {
            "type": "string",
            "enum": [*_SIGNAL_KEYWORDS.keys(), _SIGNAL_NONE],
        },
        "label": {"type": "string"},
        "window_days": {"type": "integer"},
        "threshold_pct": {"type": "number"},
        "threshold_count": {"type": "integer"},
    },
    "required": ["signal", "label"],
    "additionalProperties": False,
}


@dataclass
class ParsedPrinciple:
    """자유 입력 원칙의 구조화 결과 (§8.1 확장).

    signal이 None이면 판정 불가 — 호출부는 상기 전용으로 저장한다.
    """

    signal: str | None
    label: str
    params: dict
    source: str  # "llm" | "fallback" — 로깅·표시용


def clamp_params(signal: str, raw: dict) -> dict:
    """기준값을 시그널 사양의 범위로 눌러 담는다. 없는 값은 기본값.

    LLM/정규식이 뽑은 값에도, 화면이 보내온 값에도 똑같이 쓴다 — 어느 쪽도
    사양 범위를 지킨다고 믿지 않는다.
    """
    params: dict = {}
    for spec in SIGNAL_PARAM_SPECS.get(signal, []):
        value = raw.get(spec.key, spec.default)
        try:
            value = float(value)
        except (TypeError, ValueError):
            value = spec.default
        value = max(spec.min, min(spec.max, value))
        params[spec.key] = int(value) if spec.is_int else value
    return params


def extract_params_from_text(signal: str, text: str) -> dict:
    """정규식으로 문장 속 숫자를 기준값으로 추정한다.

    LLM 폴백 경로가 쓰고, `core.principles.applied_note`도 원칙 **라벨**에서
    같은 방식으로 숫자를 뽑아 실제 기준값과 대조하는 데 쓴다.
    """
    raw: dict = {}
    pct = re.search(r"(\d+(?:\.\d+)?)\s*%", text)
    if pct:
        value = float(pct.group(1))
        # 손실 원칙의 %는 손실 폭이다 — 부호를 뒤집는다.
        raw["threshold_pct"] = -value if signal == "unrealized_pnl" else value
    days = re.search(r"(\d+)\s*(?:영업일|일)", text)
    if days:
        raw["window_days"] = int(days.group(1))
    count = re.search(r"(\d+)\s*(?:회|번)", text)
    if count:
        raw["threshold_count"] = int(count.group(1))
    return raw


def has_sign_conflict(signal: str | None, raw: dict) -> bool:
    """추출된 기준값이 사양과 부호가 반대인가.

    "최근 5일간 20% 떨어진 종목은 사지 않는다"를 LLM이 ret_n_days(상승률)에
    붙이면서 threshold_pct=-20을 내면, clamp_params가 허용 범위 [5, 50]으로
    눌러 담아 **5.0**이 된다. 그 순간 "20% 하락"이 "5% 상승"으로 뒤집히고,
    사용자는 정반대로 판정하는 원칙을 갖게 된다.

    부호가 반대라는 건 시그널을 잘못 골랐다는 신호다. 조용히 뒤집힌 값으로
    판정하느니 매핑을 포기하고 상기 전용으로 두는 편이 정직하다.
    """
    for spec in SIGNAL_PARAM_SPECS.get(signal or "", []):
        if spec.key not in raw:
            continue
        try:
            value = float(raw[spec.key])
        except (TypeError, ValueError):
            continue
        if value == 0:
            continue
        # 사양 범위가 한쪽 부호로만 이루어져 있는데 값이 반대편이다.
        if (spec.min > 0 and value < 0) or (spec.max < 0 and value > 0):
            return True
    return False


def parse_principle(text: str) -> ParsedPrinciple:
    """자유 입력 원칙을 시그널·기준값·정제 문장으로 구조화한다.

    LLM을 1회 시도하고 실패하면 키워드 매핑 + 숫자 정규식 폴백으로 전환한다.
    어느 경로든 앱은 멈추지 않는다 (§6.6과 같은 원칙).
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return ParsedPrinciple(signal=None, label="", params={}, source="fallback")

    if has_api_key():
        try:
            client = _client()  # 체이닝 금지 — classify_llm의 주석 참조
            response = client.models.generate_content(
                model=LLM_MODEL,
                contents=[
                    *_fewshot_messages(FEWSHOT_PRINCIPLE_PATH),
                    _turn("user", cleaned),
                ],
                config=_llm_config(_PARSE_SYSTEM, _PARSE_SCHEMA),
            )
            body = response.text
            if body:
                payload = json.loads(body)
                signal = payload.get("signal")
                rescued = False
                if signal not in _SIGNAL_KEYWORDS:
                    # LLM이 못 고른 문장이라도 키워드가 확실히 잡히면 구제한다.
                    # 매핑 실패는 곧 설정 카드가 안 만들어진다는 뜻이라,
                    # 명백한 누락까지 흘려보내면 화면이 비어 보인다.
                    signal = map_signal_fallback(cleaned, min_hits=_RESCUE_MIN_HITS)
                    rescued = signal is not None
                label = (payload.get("label") or "").strip() or cleaned
                if signal:
                    # 구제된 경우 LLM은 기준값도 안 줬을 가능성이 크다.
                    # 정규식으로 바닥을 깔고, LLM이 준 값이 있으면 그쪽이 이긴다.
                    raw = (
                        {**extract_params_from_text(signal, cleaned), **payload}
                        if rescued
                        else payload
                    )
                    if has_sign_conflict(signal, raw):
                        signal, params = None, {}  # 뒤집힌 채 판정하느니 상기 전용
                    else:
                        params = clamp_params(signal, raw)
                else:
                    params = {}
                return ParsedPrinciple(
                    signal=signal, label=label, params=params, source="llm"
                )
        except Exception:  # noqa: BLE001 — 폴백으로 흡수
            pass

    signal = map_signal_fallback(cleaned)
    params = {}
    if signal:
        raw = extract_params_from_text(signal, cleaned)
        if has_sign_conflict(signal, raw):
            signal = None  # LLM 경로와 같은 이유 — 뒤집힌 채 판정하지 않는다
        else:
            params = clamp_params(signal, raw)
    return ParsedPrinciple(
        signal=signal, label=cleaned, params=params, source="fallback"
    )


def interpret(text: str, violated_labels: list[str] | None = None) -> RebuttalResult:
    """반론 문장을 해석한다 (§6.1).

    LLM을 먼저 시도하고, 실패하면 규칙 기반 폴백으로 자동 전환한다.
    `violated_labels`는 현재 위반된 원칙 문장들로, 로깅 맥락에만 쓴다.
    """
    result = classify_llm(text)
    if result is not None:
        return result
    return classify_fallback(text)
