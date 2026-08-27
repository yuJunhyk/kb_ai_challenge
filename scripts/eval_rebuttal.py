"""반론 해석 성능 측정 (설계서 §13).

`data/validation.jsonl`(수작업 라벨)에 대해 `is_planned` 이진 정확도와
혼동행렬을 출력한다. **LLM few-shot과 규칙 폴백 두 경로를 모두 측정한다** —
폴백이 크게 뒤지지 않는다는 사실 자체가 기술 선택의 근거가 된다.

    python scripts/eval_rebuttal.py           # 두 경로 (키 없으면 폴백만)
    python scripts/eval_rebuttal.py --fallback-only
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import rebuttal  # noqa: E402

VALIDATION_PATH = Path(__file__).resolve().parent.parent / "data" / "validation.jsonl"


def load_validation() -> list[dict]:
    rows = []
    with VALIDATION_PATH.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def evaluate(rows: list[dict], classify) -> dict:
    """is_planned 이진 분류 성능. classify가 None을 주면 미측정으로 센다."""
    tp = tn = fp = fn = skipped = 0
    label_hits = 0
    label_total = 0

    for row in rows:
        result = classify(row["text"])
        if result is None:
            skipped += 1
            continue

        actual = bool(row["is_planned"])
        predicted = bool(result.is_planned)

        if actual and predicted:
            tp += 1
        elif not actual and not predicted:
            tn += 1
        elif not actual and predicted:
            fp += 1
        else:
            fn += 1

        label_total += 1
        if result.internal_label == row["label"]:
            label_hits += 1

    scored = tp + tn + fp + fn
    accuracy = (tp + tn) / scored if scored else 0.0
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if (precision + recall)
        else 0.0
    )

    return {
        "tp": tp,
        "tn": tn,
        "fp": fp,
        "fn": fn,
        "skipped": skipped,
        "n": scored,
        "accuracy": accuracy,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "label_accuracy": label_hits / label_total if label_total else 0.0,
    }


def report(title: str, m: dict) -> None:
    print(f"\n{'=' * 56}")
    print(f" {title}")
    print("=" * 56)
    if m["n"] == 0:
        print(f"  측정 불가 (건너뜀 {m['skipped']}건)")
        return

    print(f"  표본            {m['n']}건" + (f" (건너뜀 {m['skipped']})" if m["skipped"] else ""))
    print(f"  이진 정확도     {m['accuracy']:.1%}")
    print(f"  정밀도(planned) {m['precision']:.1%}")
    print(f"  재현율(planned) {m['recall']:.1%}")
    print(f"  F1              {m['f1']:.1%}")
    print(f"  내부 라벨 정확도 {m['label_accuracy']:.1%}  (로깅 전용 지표)")
    print()
    print("  혼동행렬 (is_planned)")
    print("                  예측 True   예측 False")
    print(f"    실제 True   {m['tp']:>9}   {m['fn']:>10}")
    print(f"    실제 False  {m['fp']:>9}   {m['tn']:>10}")


def markdown_row(name: str, m: dict) -> str:
    if m["n"] == 0:
        return f"| {name} | 미측정 | - | - | - |"
    return (
        f"| {name} | {m['accuracy']:.1%} | {m['precision']:.1%} "
        f"| {m['recall']:.1%} | {m['f1']:.1%} |"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fallback-only", action="store_true")
    args = parser.parse_args()

    rows = load_validation()
    print(f"검증셋 {len(rows)}건 ({VALIDATION_PATH.name})")

    fallback = evaluate(rows, rebuttal.classify_fallback)
    report("규칙 기반 폴백 (§6.6)", fallback)

    llm = {"n": 0, "skipped": len(rows)}
    if not args.fallback_only:
        if rebuttal.has_api_key():
            print(f"\nLLM 호출 중... ({rebuttal.LLM_MODEL}, {len(rows)}건)")
            llm = evaluate(rows, rebuttal.classify_llm)
            report(f"LLM few-shot ({rebuttal.LLM_MODEL})", llm)
        else:
            print("\nGEMINI_API_KEY 없음 — LLM 경로는 건너뜁니다.")
            print("(키가 없어도 앱은 폴백만으로 전체 플로우가 동작합니다.)")

    print("\n\n--- README 붙여넣기용 ---\n")
    print("| 경로 | 이진 정확도 | 정밀도 | 재현율 | F1 |")
    print("| --- | --- | --- | --- | --- |")
    print(markdown_row(f"LLM few-shot (`{rebuttal.LLM_MODEL}`)", llm))
    print(markdown_row("규칙 기반 폴백", fallback))
    print(f"\n검증셋 {len(rows)}건, 수작업 라벨. `is_planned` 이진 분류 기준.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
