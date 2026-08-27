"""「(KB) Dot.」 FastAPI 서버 — core/ 판정 로직의 JSON API + web/ 정적 서빙.

이 앱의 유일한 진입점이다. 판정·시세·반론 해석은 전부 core/를 그대로
쓰고, 여기서는 직렬화만 한다. 화면은 web/이 받아 그린다.

실행:  python server.py   →  http://localhost:8600

단일 사용자 데모 서버라 상태는 모듈 전역 하나다(STATE). 영속화는
core.store·core.principles가 파일로 맡으므로 서버를 다시 띄워도
원칙과 거래 이력이 이어진다.
"""

from __future__ import annotations

import datetime
import os
from dataclasses import asdict
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core import engine, rebuttal, review
from core.market import MarketAdapter, MarketDataError
from core.models import (
    STATUS_REMINDER,
    Order,
    Principle,
    Trade,
    Verdict,
)
from core.principles import (
    SELF_CORRECT_THRESHOLD,
    SELF_CORRECT_WINDOW,
    applied_note,
    archive_label,
    default_principles,
    find,
    find_duplicate,
    load_archived_labels,
    load_principles,
    next_custom_id,
    record_override,
    relabel_for_params,
    save_principles,
    self_correction_candidates,
)
from core.rebuttal import (
    SIGNAL_CONDITION_TEMPLATES,
    SIGNAL_NAMES,
    SIGNAL_PARAM_SPECS,
)
from core.store import append_trade, load_holdings, load_trades
from core.theme import CUSTOM_COLOR, PRINCIPLE_COLORS, principle_color
from core.universe import DEMO_TICKERS

ROOT = Path(__file__).resolve().parent

COOLDOWN_SECONDS = int(os.environ.get("KBDOT_COOLDOWN_SECONDS", "600"))

AMOUNT_PRESETS = [500_000, 1_000_000, 3_000_000, 5_000_000, 10_000_000]
CHART_DAYS = 60


# ─────────────────────────────────────────────────────────── 상태

class AppState:
    def __init__(self) -> None:
        self.principles, self.override_history = load_principles()
        self.archived_labels = load_archived_labels()
        self.holdings = load_holdings()
        self.trades = load_trades()
        self.market = MarketAdapter()


STATE = AppState()


def _persist() -> None:
    save_principles(STATE.principles, STATE.override_history)


# ─────────────────────────────────────────────────────────── 직렬화

def _principle_dict(p: Principle) -> dict:
    return {
        "id": p.id,
        "kind": p.kind,
        "label": p.label,
        "enabled": p.enabled,
        "signal": p.signal,
        "signal_name": SIGNAL_NAMES.get(p.signal) if p.signal else None,
        "params": p.params,
        "raw_text": p.raw_text,
        "color": principle_color(p.id),
        # 문장 속 숫자와 실제 기준이 어긋날 때만 채워진다 (보통 None).
        "applied_note": applied_note(p),
    }


def _figure(verdict: Verdict) -> tuple[str, bool]:
    """판정 근거를 한 덩어리로 압축한다. (표시 문자열, 숫자인가)"""
    principle = find(STATE.principles, verdict.principle_id)
    signal = principle.signal if principle else None
    metric = verdict.metric

    if metric is not None:
        if signal in ("ret_n_days", "unrealized_pnl"):
            return f"{metric:+.1f}%", True
        if signal == "position_weight":
            return f"{metric:.1f}%", True
        if signal == "trade_count_today":
            return f"{int(metric)}회", True

    # 숫자가 없는 근거(예: 시장가 · 분할 없음)는 근거 문장이 헤드라인이다.
    return verdict.evidence, False


def _verdict_dict(v: Verdict) -> dict:
    figure, is_number = _figure(v)
    return {
        "principle_id": v.principle_id,
        "label": v.label,
        "status": v.status,
        "evidence": v.evidence,
        "metric": v.metric,
        "figure": figure,
        "is_number": is_number,
        "color": principle_color(v.principle_id),
    }


def _order_from(req: "OrderReq") -> Order:
    demo = next((t for t in DEMO_TICKERS if t.ticker == req.ticker), None)
    if demo is None:
        raise HTTPException(404, f"시연 종목이 아닙니다: {req.ticker}")
    return Order(
        ticker=demo.ticker,
        name=demo.name,
        side="buy",
        order_type=req.order_type,
        amount_krw=req.amount_krw,
        is_split=req.is_split,
        date=datetime.date.today(),
    )


# ─────────────────────────────────────────────────────────── 요청 모델

class OrderReq(BaseModel):
    ticker: str
    order_type: str = "limit"  # "market" | "limit"
    amount_krw: int = 1_000_000
    is_split: bool = False


class ExecuteReq(OrderReq):
    violated_ids: list[str] = []


class RebuttalReq(OrderReq):
    text: str
    violated_ids: list[str] = []


class PrincipleReq(BaseModel):
    enabled: bool | None = None
    params: dict | None = None


class CustomReq(BaseModel):
    text: str
    # 확인 단계(POST /api/principles/preview)를 거친 뒤 저장할 때 쓴다.
    # parsed=True면 아래 값을 그대로 믿고 LLM을 다시 부르지 않는다 — 두 번
    # 부르면 사용자가 확인한 해석과 저장되는 해석이 달라질 수 있다.
    # 별도 플래그가 필요한 이유: signal=None이 "매핑 실패"인지 "안 보냄"인지
    # 구분해야 한다.
    parsed: bool = False
    signal: str | None = None
    label: str | None = None
    params: dict | None = None


app = FastAPI(title="(KB) Dot.")


# ─────────────────────────────────────────────────────────── 부트스트랩

@app.get("/api/state")
def get_state() -> dict:
    candidates = self_correction_candidates(STATE.principles, STATE.override_history)
    return {
        "brand": "(KB) Dot.",
        "cooldown_seconds": COOLDOWN_SECONDS,
        "amount_presets": AMOUNT_PRESETS,
        "universe": [
            {"ticker": t.ticker, "name": t.name, "role": t.role}
            for t in DEMO_TICKERS
        ],
        "principles": [_principle_dict(p) for p in STATE.principles],
        "active_count": sum(1 for p in STATE.principles if p.enabled),
        # 삭제된 빌트인은 '원칙 추가'에서 프리셋으로 복구할 수 있다.
        "available_presets": [
            {"id": d.id, "label": d.label, "color": principle_color(d.id)}
            for d in default_principles()
            if find(STATE.principles, d.id) is None
        ],
        "self_correction": {
            "window": SELF_CORRECT_WINDOW,
            "threshold": SELF_CORRECT_THRESHOLD,
            "candidates": [
                {
                    "id": p.id,
                    "label": p.label,
                    "color": principle_color(p.id),
                    "recent": STATE.override_history.get(p.id, [])[
                        -SELF_CORRECT_WINDOW:
                    ],
                }
                for p in candidates
            ],
        },
        "colors": {**PRINCIPLE_COLORS, "custom": CUSTOM_COLOR},
        # 슬라이더 사양의 유일한 출처. 웹은 이걸 받아 설정 카드를 그리므로
        # core/rebuttal.py의 표를 고치면 화면이 따라온다 (이중 관리 제거).
        "signal_specs": {
            signal: [asdict(spec) for spec in specs]
            for signal, specs in SIGNAL_PARAM_SPECS.items()
        },
        "signal_names": SIGNAL_NAMES,
        # 조건 문장 템플릿. 값이 아니라 템플릿을 내려보내므로, 화면이 슬라이더를
        # 움직이는 동안 서버에 되묻지 않고도 문구의 출처는 하나로 남는다.
        "signal_conditions": SIGNAL_CONDITION_TEMPLATES,
    }


# ─────────────────────────────────────────────────────────── 원칙 (온보딩)

@app.patch("/api/principles/{principle_id}")
def patch_principle(principle_id: str, req: PrincipleReq) -> dict:
    p = find(STATE.principles, principle_id)
    if p is None:
        raise HTTPException(404, "없는 원칙입니다.")

    if req.enabled is not None:
        p.enabled = req.enabled
    if req.params is not None:
        p.params.update(req.params)
        # 기준값이 문장에 들어가는 빌트인 원칙은 라벨을 다시 만든다.
        # 커스텀 원칙의 문장은 건드리지 않는다 (applied_note가 대신 알린다).
        relabel_for_params(p)

    _persist()
    return _principle_dict(p)


def _understood(
    signal: str | None,
    label: str,
    params: dict,
    source: str,
    text: str,
    exclude_id: str | None = None,
) -> dict:
    """해석 결과를 화면이 되읽어줄 형태로 싼다.

    `condition`이 핵심이다 — "무엇으로 판정하는지"(signal_name)만으로는
    사용자가 언제 알림을 받는지 알 수 없다.

    저장 직후에 부를 때는 `exclude_id`로 방금 만든 원칙을 빼야 한다.
    그러지 않으면 자기 자신을 중복으로 지목한다.
    """
    dup = find_duplicate(
        STATE.principles,
        label=label,
        raw_text=text,
        signal=signal,
        params=params,
        exclude_id=exclude_id,
    )
    return {
        "text": text,
        "signal": signal,
        "signal_name": SIGNAL_NAMES.get(signal) if signal else None,
        "label": label,
        "params": params,
        "condition": rebuttal.condition_sentence(signal, params),
        "source": source,
        # 이미 같은 원칙이 있으면 확인 단계에서 미리 알린다 (저장 전에 멈춘다).
        "duplicate_of": (
            {"id": dup.id, "label": dup.label} if dup is not None else None
        ),
    }


@app.post("/api/principles/preview")
def preview_principle(req: CustomReq) -> dict:
    """자유 입력 원칙을 해석만 한다 — **저장하지 않는다**.

    화면은 이 결과를 "이렇게 이해했습니다"로 되읽어주고, 사용자가 기준값을
    조정하거나 문장을 다시 쓸 기회를 준 뒤에야 POST /api/principles로 확정한다.
    """
    cleaned = req.text.strip()
    if not cleaned:
        raise HTTPException(400, "원칙 문장이 비어 있습니다.")

    parsed = rebuttal.parse_principle(cleaned)
    return _understood(
        parsed.signal, parsed.label or cleaned, parsed.params, parsed.source, cleaned
    )


@app.post("/api/principles")
def create_principle(req: CustomReq) -> dict:
    """자유 입력 원칙 생성 (GenUI, §8.1 확장).

    문장을 LLM(폴백: 키워드+정규식)으로 구조화해 시그널·기준값·정제 문장을
    뽑고, 그 구조에 맞는 설정 카드가 화면에 생성된다. 판정 자체는 여전히
    룰 엔진이 한다 — LLM은 원칙을 '만들' 뿐 '판정'하지 않는다 (§1-1).

    확인 단계를 거쳤다면(`parsed=True`) 해석은 이미 끝났으므로 그대로 저장한다.
    """
    cleaned = req.text.strip()
    if not cleaned:
        raise HTTPException(400, "원칙 문장이 비어 있습니다.")

    if req.parsed:
        signal = req.signal if req.signal in SIGNAL_PARAM_SPECS else None
        label = (req.label or "").strip() or cleaned
        # 클라이언트가 보낸 기준값도 믿지 않는다. 부호가 사양과 반대면 클램프가
        # 의미를 뒤집으므로(20% 하락 → 5% 상승) 매핑 자체를 버린다.
        if signal and rebuttal.has_sign_conflict(signal, req.params or {}):
            signal = None
        params = rebuttal.clamp_params(signal, req.params or {}) if signal else {}
        source = "confirmed"
    else:
        parsed = rebuttal.parse_principle(cleaned)
        signal, label = parsed.signal, parsed.label or cleaned
        params, source = parsed.params, parsed.source

    # 같은 원칙을 두 번 만들지 않는다. 화면이 확인 단계에서 이미 걸러주지만,
    # 응답을 기다리는 동안 두 번 눌리는 경우가 있어 서버가 마지막으로 막는다.
    dup = find_duplicate(
        STATE.principles, label=label, raw_text=cleaned, signal=signal, params=params
    )
    if dup is not None:
        raise HTTPException(409, f"이미 같은 원칙이 있습니다 — “{dup.label}”")

    created = Principle(
        id=next_custom_id(STATE.principles, list(STATE.archived_labels)),
        kind="custom",
        label=label,
        enabled=True,
        signal=signal,
        params=params,
        raw_text=cleaned,
    )
    STATE.principles.append(created)
    _persist()
    return {
        "principle": _principle_dict(created),
        "understood": _understood(
            signal, label, params, source, cleaned, exclude_id=created.id
        ),
    }


@app.post("/api/principles/preset/{principle_id}")
def restore_preset(principle_id: str) -> dict:
    """삭제한 빌트인 원칙을 기본값으로 복구한다."""
    if find(STATE.principles, principle_id) is not None:
        raise HTTPException(409, "이미 있는 원칙입니다.")
    preset = next(
        (d for d in default_principles() if d.id == principle_id), None
    )
    if preset is None:
        raise HTTPException(404, "없는 프리셋입니다.")

    # 같은 판정을 하는 커스텀 원칙을 이미 만들어 뒀을 수 있다.
    dup = find_duplicate(
        STATE.principles,
        label=preset.label,
        signal=preset.signal,
        params=preset.params,
    )
    if dup is not None:
        raise HTTPException(409, f"이미 같은 원칙이 있습니다 — “{dup.label}”")

    STATE.principles.append(preset)
    STATE.archived_labels.pop(principle_id, None)
    _persist()
    return _principle_dict(preset)


@app.delete("/api/principles/{principle_id}")
def delete_principle(principle_id: str) -> dict:
    """원칙 삭제. 과거 거래가 참조할 수 있어 라벨은 보관한다(돌아보기 표시용)."""
    p = find(STATE.principles, principle_id)
    if p is None:
        raise HTTPException(404, "없는 원칙입니다.")

    if any(principle_id in t.violated_ids for t in STATE.trades):
        archive_label(principle_id, p.label)
        STATE.archived_labels[principle_id] = p.label

    STATE.principles = [x for x in STATE.principles if x.id != principle_id]
    STATE.override_history.pop(principle_id, None)
    _persist()
    return {"ok": True}


@app.post("/api/self_correction/{principle_id}/{action}")
def self_correct(principle_id: str, action: str) -> dict:
    """자가수정 배너의 세 버튼 (§6.4). adjust | off | keep."""
    p = find(STATE.principles, principle_id)
    if p is None:
        raise HTTPException(404, "없는 원칙입니다.")
    if action not in ("adjust", "off", "keep"):
        raise HTTPException(400, "adjust | off | keep 중 하나여야 합니다.")

    if action == "off":
        p.enabled = False
    STATE.override_history[principle_id] = []
    _persist()
    return {"ok": True, "expand": action == "adjust"}


# ─────────────────────────────────────────────────────────── 주문 판정

@app.post("/api/judge")
def judge(req: OrderReq) -> dict:
    """입력이 바뀔 때마다 버튼 없이 즉시 호출된다 (§8.2)."""
    order = _order_from(req)

    verdicts = engine.judge(
        order, STATE.principles, STATE.holdings, STATE.trades, STATE.market
    )
    shown = engine.displayable(verdicts)
    violations = engine.violated(verdicts)
    reminders = [v for v in shown if v.status == STATUS_REMINDER]

    # 주문 정보 — 전부 실가격에서 계산한다.
    facts = None
    try:
        price = STATE.market.get_close(order.ticker)
        if price > 0:
            quantity = int(order.amount_krw // price)
            facts = {
                "price": price,
                "quantity": quantity,
                "est_total": quantity * price,
            }
    except MarketDataError:
        pass

    today = datetime.date.today()
    month = [
        t
        for t in STATE.trades
        if t.date.year == today.year and t.date.month == today.month
    ]

    return {
        "verdicts": [
            _verdict_dict(v) for v in shown if v.status != STATUS_REMINDER
        ],
        "violations": [_verdict_dict(v) for v in violations],
        "reminders": [{"label": v.label} for v in reminders],
        "facts": facts,
        "month": {
            "complied": sum(1 for t in month if t.complied),
            "total": len(month),
        },
    }


@app.get("/api/chart/{ticker}")
def chart(ticker: str) -> dict:
    """최근 종가 + 판정에 쓰인 구간. 투자의견성 요소는 넣지 않는다 (§11)."""
    try:
        ohlcv = STATE.market.get_ohlcv(ticker, days=CHART_DAYS)
    except MarketDataError as exc:
        raise HTTPException(503, str(exc)) from exc

    df = ohlcv.reset_index()[["Date", "Close"]].dropna()
    if len(df) < 2:
        raise HTTPException(503, "시세 데이터가 부족합니다.")

    p = find(STATE.principles, "no_chase")
    window = int(p.params.get("window_days", 5)) if p and p.params else 5
    window = min(window, len(df) - 1)

    return {
        "dates": [d.strftime("%m/%d") for d in df["Date"]],
        "closes": [float(c) for c in df["Close"]],
        "window": window,
    }


@app.get("/api/holdings")
def holdings(ticker: str | None = None) -> dict:
    """보유 종목 — 손실 추가매수·비중 판정의 근거 (가상 샘플 + 실시세)."""
    priced = []
    total = 0.0
    for h in STATE.holdings:
        try:
            price = STATE.market.get_close(h.ticker)
        except MarketDataError:
            continue
        value = h.quantity * price
        total += value
        priced.append((h, price, value))

    if not priced or total <= 0:
        return {"rows": [], "total": 0}

    rows = []
    for h, price, value in sorted(priced, key=lambda t: -t[2]):
        pnl = (price / h.avg_price - 1.0) * 100.0 if h.avg_price else 0.0
        rows.append(
            {
                "ticker": h.ticker,
                "name": h.name,
                "quantity": h.quantity,
                "avg_price": h.avg_price,
                "price": price,
                "pnl_pct": pnl,
                "weight_pct": value / total * 100.0,
                "here": h.ticker == ticker,
            }
        )
    return {"rows": rows, "total": total}


@app.post("/api/execute")
def execute(req: ExecuteReq) -> dict:
    """체결 기록. 어떤 경우에도 거부하지 않는다 — 개입은 마찰이지 차단이 아니다 (§1-2)."""
    order = _order_from(req)
    trade = Trade(
        date=order.date,
        ticker=order.ticker,
        name=order.name,
        side=order.side,
        order_type=order.order_type,
        amount_krw=order.amount_krw,
        complied=not req.violated_ids,
        violated_ids=req.violated_ids,
    )
    append_trade(trade)
    STATE.trades.append(trade)
    return {
        "notice": "체결 처리했습니다. 이 주문은 기록에 남습니다."
        if not req.violated_ids
        else "체결 처리했습니다. 원칙과 다른 주문으로 기록됩니다."
    }


@app.post("/api/rebuttal")
def rebut(req: RebuttalReq) -> dict:
    """반론 해석 (§6.3). 내부 편향 라벨은 응답에 싣지 않는다 (§6)."""
    labels = []
    for pid in req.violated_ids:
        p = find(STATE.principles, pid)
        if p:
            labels.append(p.label)

    result = rebuttal.interpret(req.text, labels)

    for pid in req.violated_ids:
        record_override(STATE.override_history, pid, result.is_planned)
    _persist()

    return {"accepted": result.is_planned, "message": result.user_message}


# ─────────────────────────────────────────────────────────── 돌아보기

@app.get("/api/review")
def get_review() -> dict:
    trades = STATE.trades
    summary = review.summarize(trades)

    bars = []
    if summary.violation_counts:
        ranked = sorted(
            summary.violation_counts.items(), key=lambda kv: (-kv[1], kv[0])
        )
        for pid, count in ranked:
            p = find(STATE.principles, pid)
            # 삭제된 원칙도 기록은 남는다 — 보관된 라벨로 표시한다.
            label = p.label if p else STATE.archived_labels.get(pid, pid)
            bars.append(
                {
                    "id": pid,
                    "label": label,
                    "count": count,
                    "color": principle_color(pid),
                    "deleted": p is None,
                }
            )

    months = [
        {
            "label": m.month_label,
            "complied": m.complied,
            "total": m.total,
            "rate": m.rate,
        }
        for m in review.monthly_compliance(trades)
    ]

    comparison = review.excess_returns(trades, STATE.market)
    excess = {
        "available": comparison.available,
        "reason": comparison.reason,
        "notice": review.SAMPLE_NOTICE,
        "disclaimer": review.CORRELATION_DISCLAIMER,
    }
    if comparison.available:
        excess.update(
            {
                "complied_n": comparison.complied_n,
                "violated_n": comparison.violated_n,
                "complied_mean_excess": comparison.complied_mean_excess,
                "violated_mean_excess": comparison.violated_mean_excess,
            }
        )

    return {
        "summary": {
            "total": summary.total,
            "complied": summary.complied,
            "violated": summary.violated,
            "rate": summary.compliance_rate,
            "period_start": str(summary.period_start) if summary.period_start else None,
            "period_end": str(summary.period_end) if summary.period_end else None,
        },
        "bars": bars,
        "months": months,
        "excess": excess,
    }


# ─────────────────────────────────────────────────────────── 정적 서빙

app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
app.mount("/web", StaticFiles(directory=ROOT / "web"), name="web")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(ROOT / "web" / "index.html")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8600)
