"""원칙 스키마·기본값·저장/로드 (설계서 §4.2, §6.4).

원칙 자체와 "해제 이력"을 같은 JSON에 담는다. 해제 이력은 §6.4의 원칙
자가수정 배너를 판단하는 데 쓰인다.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from pathlib import Path

from core.models import Principle

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
PRINCIPLES_PATH = DATA_DIR / "principles.json"

# §6.4 — 동일 원칙에 대해 최근 N회 중 M회 이상 해제되면 배너를 띄운다.
SELF_CORRECT_WINDOW = 3
SELF_CORRECT_THRESHOLD = 2
# 이력은 이만큼만 보관한다 (무한 증가 방지).
HISTORY_MAX = 20

CUSTOM_ID_PREFIX = "custom_"


def next_custom_id(
    principles: list[Principle], extra_ids: tuple[str, ...] | list[str] = ()
) -> str:
    """새 커스텀 원칙의 id를 발급한다. custom_1, custom_2, … 순번이다.

    삭제된 원칙의 번호를 재사용하면 과거 거래의 violated_ids가 다른 원칙을
    가리키게 되므로, 삭제 보관분(`extra_ids` — archived_labels의 키)까지
    포함한 최대 번호 +1로 만든다.
    """
    candidates = [p.id for p in principles] + list(extra_ids)
    used = [
        int(cid[len(CUSTOM_ID_PREFIX):])
        for cid in candidates
        if cid.startswith(CUSTOM_ID_PREFIX)
        and cid[len(CUSTOM_ID_PREFIX):].isdigit()
    ]
    return f"{CUSTOM_ID_PREFIX}{max(used, default=0) + 1}"


def default_principles() -> list[Principle]:
    """빌트인 원칙 5종과 기본값 (§4.2).

    기본값은 참고치이며 UI 슬라이더로 조정 가능하다.
    """
    return [
        Principle(
            id="no_chase",
            kind="builtin",
            label="급등한 종목은 뒤따라 사지 않는다",
            enabled=True,
            signal="ret_n_days",
            params={"window_days": 5, "threshold_pct": 20.0},
        ),
        Principle(
            id="no_avg_down",
            kind="builtin",
            label="손실 중인 종목에 추가 매수하지 않는다",
            enabled=True,
            signal="unrealized_pnl",
            params={"threshold_pct": -10.0},
        ),
        Principle(
            id="no_market_all",
            kind="builtin",
            label="시장가 전량 주문을 쓰지 않는다",
            enabled=True,
            signal="order_style",
            params={},
        ),
        Principle(
            id="cap_weight",
            kind="builtin",
            label="한 종목 비중을 20%를 넘기지 않는다",
            enabled=False,
            signal="position_weight",
            params={"threshold_pct": 20.0},
        ),
        Principle(
            id="cap_frequency",
            kind="builtin",
            label="하루 3회 이상 매매하지 않는다",
            enabled=False,
            signal="trade_count_today",
            params={"threshold_count": 3},
        ),
    ]


def cap_weight_label(threshold_pct: float) -> str:
    return f"한 종목 비중을 {threshold_pct:.0f}%를 넘기지 않는다"


def cap_frequency_label(threshold_count: int) -> str:
    return f"하루 {threshold_count}회 이상 매매하지 않는다"


def _normalized(text: str | None) -> str:
    """문장 비교용 정규화. 띄어쓰기와 문장부호는 무시한다.

    "급락한 종목은 사지 않는다."와 "급락한 종목은 사지않는다"는 같은 원칙이다.
    """
    return re.sub(r"[\s.,·…!?~\"'“”‘’]", "", text or "")


def find_duplicate(
    principles: list[Principle],
    *,
    label: str,
    raw_text: str | None = None,
    signal: str | None = None,
    params: dict | None = None,
    exclude_id: str | None = None,
) -> Principle | None:
    """이미 같은 원칙이 있으면 그것을 돌려준다.

    두 가지를 같다고 본다:
      · **문장이 같다** — 라벨끼리든 원문끼리든 겹치면 같은 말이다.
      · **판정이 같다** — 같은 시그널에 같은 기준값이면 주문 화면에서 알림이
        두 번 뜬다. 문장이 달라도 사용자에게는 한 번만 보여야 한다.

    시그널이 없는(상기 전용) 원칙끼리는 비교할 기준값이 없으므로 문장만 본다.
    """
    mine = {_normalized(label), _normalized(raw_text)} - {""}

    for p in principles:
        if p.id == exclude_id:
            continue
        theirs = {_normalized(p.label), _normalized(p.raw_text)} - {""}
        if mine & theirs:
            return p
        if signal and p.signal == signal and (p.params or {}) == (params or {}):
            return p
    return None


def relabel_for_params(p: Principle) -> None:
    """기준값이 문장 안에 들어가는 빌트인 원칙의 라벨을 다시 만든다 (제자리 수정).

    커스텀 원칙은 대상이 아니다 — 사용자가 직접 쓴 문장을 앱이 덮어쓰지 않는다.
    대신 값이 문장과 어긋나면 `applied_note()`가 현재 기준을 알린다.
    """
    if p.id == "cap_weight" and "threshold_pct" in p.params:
        p.label = cap_weight_label(float(p.params["threshold_pct"]))
    elif p.id == "cap_frequency" and "threshold_count" in p.params:
        p.label = cap_frequency_label(int(p.params["threshold_count"]))


def applied_note(p: Principle) -> str | None:
    """문장 속 숫자와 실제 기준값이 어긋날 때 현재 기준을 알리는 문구.

    "한 종목에 30% 넘게 안 담는다"로 만든 원칙의 슬라이더를 10%로 내리면
    문장은 30%인 채 판정은 10%로 돈다. 문장을 고쳐 쓰는 대신 이 한 줄을
    카드에 덧붙여 어긋남을 드러낸다.

    어긋나지 않거나 문장에 기준값이 아예 없으면 None이다 — 조용히 있는 게
    기본이고, 말할 것이 있을 때만 말한다.
    """
    # 지연 import — core.rebuttal은 이 모듈을 쓰지 않으므로 순환은 없지만,
    # 원칙 저장/로드가 LLM 모듈을 항상 끌고 다닐 이유도 없다.
    from core.rebuttal import SIGNAL_PARAM_SPECS, extract_params_from_text

    specs = SIGNAL_PARAM_SPECS.get(p.signal or "", [])
    if not specs:
        return None

    in_label = extract_params_from_text(p.signal, p.label)
    current = {s.key: float(p.params.get(s.key, s.default)) for s in specs}

    # 문장이 언급하지 않은 기준은 어긋날 수가 없다. 손실 원칙은 params가
    # 음수(-15)인데 문장은 양수("15% 빠지면")로 쓰므로 절댓값으로 견준다.
    mismatched = any(
        s.key in in_label and abs(float(in_label[s.key])) != abs(current[s.key])
        for s in specs
    )
    if not mismatched:
        return None

    values = " · ".join(s.format(current[s.key]) for s in specs)
    return f"현재 적용 기준은 {values}입니다"


def _to_dict(principles: list[Principle], history: dict[str, list[bool]]) -> dict:
    return {
        "principles": [asdict(p) for p in principles],
        "override_history": {k: list(v) for k, v in history.items()},
    }


def load_archived_labels(path: Path | None = None) -> dict[str, str]:
    """삭제된 원칙의 {id: 라벨} 보관분.

    과거 거래의 violated_ids가 삭제된 원칙을 가리킬 수 있어, 돌아보기
    화면이 라벨을 계속 표시하려면 삭제 시점의 문장을 남겨둬야 한다.
    """
    target = path or PRINCIPLES_PATH
    if not target.exists():
        return {}
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
        return {
            str(k): str(v)
            for k, v in payload.get("archived_labels", {}).items()
        }
    except (json.JSONDecodeError, TypeError, ValueError, OSError):
        return {}


def archive_label(principle_id: str, label: str, path: Path | None = None) -> None:
    """원칙 삭제 시 라벨을 보관한다. 다음 save_principles가 보존한다."""
    target = path or PRINCIPLES_PATH
    archived = load_archived_labels(target)
    archived[principle_id] = label
    if target.exists():
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            payload = {}
    else:
        payload = {}
    payload["archived_labels"] = archived
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def save_principles(
    principles: list[Principle],
    history: dict[str, list[bool]] | None = None,
    path: Path | None = None,
) -> None:
    """원칙과 해제 이력을 JSON으로 저장한다. 삭제 라벨 보관분은 보존한다."""
    target = path or PRINCIPLES_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = _to_dict(principles, history or {})
    archived = load_archived_labels(target)
    if archived:
        payload["archived_labels"] = archived
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def load_principles(
    path: Path | None = None,
) -> tuple[list[Principle], dict[str, list[bool]]]:
    """원칙과 해제 이력을 읽는다.

    파일이 없거나 손상됐으면 기본값으로 돌아간다 — 데모 중 앱이 멈추면 안 된다.
    """
    target = path or PRINCIPLES_PATH
    if not target.exists():
        return default_principles(), {}

    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
        principles = [Principle(**row) for row in payload.get("principles", [])]
        history = {
            k: [bool(x) for x in v]
            for k, v in payload.get("override_history", {}).items()
        }
        if not principles:
            return default_principles(), history
        return principles, history
    except (json.JSONDecodeError, TypeError, ValueError, OSError):
        return default_principles(), {}


def record_override(
    history: dict[str, list[bool]], principle_id: str, is_planned: bool
) -> dict[str, list[bool]]:
    """반론 해석 결과를 해당 원칙의 이력에 추가한다 (§6.3 해제 카운터)."""
    entries = list(history.get(principle_id, []))
    entries.append(bool(is_planned))
    history[principle_id] = entries[-HISTORY_MAX:]
    return history


def needs_self_correction(
    history: dict[str, list[bool]], principle_id: str
) -> bool:
    """최근 3회 중 2회 이상 해제됐는지 판단한다 (§6.4)."""
    recent = history.get(principle_id, [])[-SELF_CORRECT_WINDOW:]
    if len(recent) < SELF_CORRECT_WINDOW:
        return False
    return sum(1 for x in recent if x) >= SELF_CORRECT_THRESHOLD


def self_correction_candidates(
    principles: list[Principle], history: dict[str, list[bool]]
) -> list[Principle]:
    """자가수정 배너를 띄울 원칙 목록 (활성 원칙만)."""
    return [
        p
        for p in principles
        if p.enabled and needs_self_correction(history, p.id)
    ]


def find(principles: list[Principle], principle_id: str) -> Principle | None:
    for p in principles:
        if p.id == principle_id:
            return p
    return None
