from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
from uuid import uuid4

CASE_DIR = Path("data/synthetic_cases")
IMPORTED_CASE_DIR = Path("data/imported_cases")
SAMPLE_OBSERVATIONS_PATH = Path("data/poc_eval/sample_observations.jsonl")
FAILURE_REPAIRS_PATH = Path("data/poc_eval/failure_repairs.jsonl")
RAG_REPORT_PATH = Path("data/rag_corpus/risk_signal_rag_eval.json")
POC_EVAL_DIR = Path("workspace/poc_eval")
OBSERVATIONS_PATH = POC_EVAL_DIR / "review_observations.jsonl"

MODES = {
    "human_baseline": "人工基线",
    "copilot_assisted": "Copilot 辅助",
}


def record_observation(payload: dict, path: Path | None = None) -> dict:
    record = normalize_observation(payload)
    target = path or OBSERVATIONS_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def normalize_observation(payload: dict) -> dict:
    case_id = str(payload.get("case_id") or "").strip()
    if not case_id:
        raise ValueError("case_id is required")

    mode = str(payload.get("mode") or "").strip()
    if mode not in MODES:
        raise ValueError(f"mode must be one of {sorted(MODES)}")

    elapsed_seconds = _coerce_float(payload.get("elapsed_seconds"), default=0)
    if elapsed_seconds < 0:
        raise ValueError("elapsed_seconds must be >= 0")

    evidence_correct_count = _coerce_int(payload.get("evidence_correct_count"), default=0)
    evidence_total_count = _coerce_int(payload.get("evidence_total_count"), default=0)
    if evidence_correct_count < 0 or evidence_total_count < 0:
        raise ValueError("evidence counts must be >= 0")
    if evidence_correct_count > evidence_total_count:
        raise ValueError("evidence_correct_count cannot exceed evidence_total_count")

    report_edit_ratio = _coerce_float(payload.get("report_edit_ratio"), default=0)
    report_edit_ratio = min(max(report_edit_ratio, 0), 1)

    report_generation_seconds = _coerce_float(payload.get("report_generation_seconds"), default=0)
    if report_generation_seconds < 0:
        raise ValueError("report_generation_seconds must be >= 0")

    accepted_risk_count = _coerce_int(payload.get("accepted_risk_count"), default=0)
    total_risk_count = _coerce_int(payload.get("total_risk_count"), default=0)
    if accepted_risk_count < 0 or total_risk_count < 0:
        raise ValueError("risk acceptance counts must be >= 0")
    if accepted_risk_count > total_risk_count:
        raise ValueError("accepted_risk_count cannot exceed total_risk_count")

    detected_categories = payload.get("detected_categories") or []
    if not isinstance(detected_categories, list):
        raise ValueError("detected_categories must be a list")

    now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    return {
        "observation_id": str(payload.get("observation_id") or f"poc_obs_{uuid4().hex[:12]}"),
        "case_id": case_id,
        "mode": mode,
        "mode_label": MODES[mode],
        "reviewer": str(payload.get("reviewer") or "demo_reviewer"),
        "elapsed_seconds": round(elapsed_seconds, 2),
        "detected_categories": sorted({str(item) for item in detected_categories if str(item).strip()}),
        "evidence_correct_count": evidence_correct_count,
        "evidence_total_count": evidence_total_count,
        "report_edit_ratio": round(report_edit_ratio, 4),
        "report_generation_seconds": round(report_generation_seconds, 2),
        "accepted_risk_count": accepted_risk_count,
        "total_risk_count": total_risk_count,
        "source": str(payload.get("source") or "manual_poc"),
        "created_at": str(payload.get("created_at") or now),
        "note": str(payload.get("note") or ""),
    }


def load_observations(include_sample: bool = True) -> list[dict]:
    observations: list[dict] = []
    if include_sample:
        observations.extend(_read_jsonl(SAMPLE_OBSERVATIONS_PATH, is_sample=True))
    observations.extend(_read_jsonl(OBSERVATIONS_PATH, is_sample=False))
    return [enrich_observation(item) for item in observations]


def summarize_poc_eval(include_sample: bool = True) -> dict:
    observations = load_observations(include_sample=include_sample)
    case_truth = load_case_truth()
    enriched = [enrich_observation(item, case_truth=case_truth) for item in observations]
    by_mode = {mode: [item for item in enriched if item.get("mode") == mode] for mode in MODES}
    mode_summary = {mode: _summarize_mode(rows) for mode, rows in by_mode.items()}
    comparison = _compare_modes(mode_summary.get("human_baseline") or {}, mode_summary.get("copilot_assisted") or {})
    failure_repair = summarize_failure_repairs()
    return {
        "observation_count": len(enriched),
        "sample_observation_count": len([item for item in enriched if item.get("is_sample")]),
        "manual_observation_count": len([item for item in enriched if not item.get("is_sample")]),
        "case_count": len({item.get("case_id") for item in enriched}),
        "modes": mode_summary,
        "comparison": comparison,
        "rag_topk": load_rag_topk_metrics(),
        "failure_repair": failure_repair,
        "case_rows": _case_rows(enriched),
        "failure_rows": failure_repair["rows"],
        "observations": sorted(enriched, key=lambda item: item.get("created_at", ""), reverse=True),
        "note": (
            "POC 评测用于演示人工 baseline 与 Copilot 辅助的对比方法。"
            "样例数据不代表真实生产效果；正式结论需要脱敏历史案件和人工质检标签。"
        ),
    }


def enrich_observation(record: dict, case_truth: dict[str, set[str]] | None = None) -> dict:
    case_truth = case_truth or load_case_truth()
    expected = case_truth.get(record.get("case_id"), set())
    predicted = set(record.get("detected_categories") or [])
    metrics = _risk_metrics(expected, predicted)
    evidence_total = int(record.get("evidence_total_count") or 0)
    evidence_accuracy = (
        int(record.get("evidence_correct_count") or 0) / evidence_total
        if evidence_total
        else None
    )
    total_risk_count = int(record.get("total_risk_count") or 0)
    acceptance_rate = (
        int(record.get("accepted_risk_count") or 0) / total_risk_count
        if total_risk_count
        else None
    )
    return {
        **record,
        "expected_categories": sorted(expected),
        "precision": metrics["precision"],
        "recall": metrics["recall"],
        "f1": metrics["f1"],
        "false_negative": metrics["false_negative"],
        "false_positive": metrics["false_positive"],
        "evidence_accuracy": evidence_accuracy,
        "acceptance_rate": acceptance_rate,
    }


def load_case_truth(case_dirs: tuple[Path, ...] = (CASE_DIR, IMPORTED_CASE_DIR)) -> dict[str, set[str]]:
    truth: dict[str, set[str]] = {}
    for case_dir in case_dirs:
        if not case_dir.exists():
            continue
        for path in sorted(case_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            case_id = data.get("case_id") or path.stem
            expected = data.get("ground_truth", {}).get("expected_categories", [])
            truth[str(case_id)] = {str(item) for item in expected}
    return truth


def load_rag_topk_metrics(path: Path = RAG_REPORT_PATH) -> dict:
    if not path.exists():
        return {"available": False, "message": "RAG eval report not found."}
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {"available": False, "message": f"RAG eval report is invalid: {exc}"}
    structured = report.get("strategies", {}).get("structured_signal_taxonomy", {})
    baseline = report.get("strategies", {}).get("text_only_baseline", {})
    return {
        "available": True,
        "case_count": structured.get("cases") or report.get("case_count"),
        "recall_at_1": structured.get("recall_at_1"),
        "recall_at_3": structured.get("recall_at_3"),
        "recall_at_5": structured.get("recall_at_5"),
        "mrr": structured.get("mrr"),
        "baseline_recall_at_3": baseline.get("recall_at_3"),
        "baseline_mrr": baseline.get("mrr"),
        "lift_recall_at_3": report.get("lift", {}).get("recall_at_3"),
        "backend": report.get("backend", {}).get("active_backend"),
    }


def summarize_failure_repairs(path: Path = FAILURE_REPAIRS_PATH) -> dict:
    rows = _read_jsonl(path, is_sample=True)
    if not rows:
        return {
            "failure_case_count": 0,
            "repaired_case_count": 0,
            "before": {},
            "after": {},
            "lift": {},
            "rows": [],
        }
    before = [_metrics_block(item.get("before_metrics") or {}) for item in rows]
    after = [_metrics_block(item.get("after_metrics") or {}) for item in rows]
    before_summary = _summarize_metric_blocks(before)
    after_summary = _summarize_metric_blocks(after)
    return {
        "failure_case_count": len(rows),
        "repaired_case_count": len([item for item in rows if item.get("repair_status") == "fixed"]),
        "before": before_summary,
        "after": after_summary,
        "lift": {
            "recall": _lift(after_summary.get("recall"), before_summary.get("recall")),
            "precision": _lift(after_summary.get("precision"), before_summary.get("precision")),
            "evidence_accuracy": _lift(after_summary.get("evidence_accuracy"), before_summary.get("evidence_accuracy")),
            "rag_recall_at_3": _lift(after_summary.get("rag_recall_at_3"), before_summary.get("rag_recall_at_3")),
            "guardrail_failure_reduction": _lift(before_summary.get("guardrail_failures"), after_summary.get("guardrail_failures")),
        },
        "rows": rows,
    }


def _summarize_mode(rows: list[dict]) -> dict:
    if not rows:
        return {
            "label": "",
            "observation_count": 0,
            "case_count": 0,
            "avg_elapsed_seconds": None,
            "avg_precision": None,
            "avg_recall": None,
            "avg_f1": None,
            "avg_evidence_accuracy": None,
            "avg_report_edit_ratio": None,
            "avg_report_generation_seconds": None,
            "avg_acceptance_rate": None,
            "avg_false_negative_count": None,
        }
    return {
        "label": MODES.get(rows[0].get("mode"), rows[0].get("mode")),
        "observation_count": len(rows),
        "case_count": len({item.get("case_id") for item in rows}),
        "avg_elapsed_seconds": _round(mean(float(item.get("elapsed_seconds") or 0) for item in rows)),
        "avg_precision": _round(mean(float(item.get("precision") or 0) for item in rows)),
        "avg_recall": _round(mean(float(item.get("recall") or 0) for item in rows)),
        "avg_f1": _round(mean(float(item.get("f1") or 0) for item in rows)),
        "avg_evidence_accuracy": _round(_mean_optional(item.get("evidence_accuracy") for item in rows)),
        "avg_report_edit_ratio": _round(mean(float(item.get("report_edit_ratio") or 0) for item in rows)),
        "avg_report_generation_seconds": _round(mean(float(item.get("report_generation_seconds") or 0) for item in rows)),
        "avg_acceptance_rate": _round(_mean_optional(item.get("acceptance_rate") for item in rows)),
        "avg_false_negative_count": _round(mean(len(item.get("false_negative") or []) for item in rows)),
    }


def _compare_modes(human: dict, copilot: dict) -> dict:
    human_time = human.get("avg_elapsed_seconds")
    copilot_time = copilot.get("avg_elapsed_seconds")
    if human_time and copilot_time:
        time_saved_seconds = human_time - copilot_time
        time_saved_rate = time_saved_seconds / human_time if human_time else None
        speedup = human_time / copilot_time if copilot_time else None
    else:
        time_saved_seconds = time_saved_rate = speedup = None
    return {
        "time_saved_seconds": _round(time_saved_seconds),
        "time_saved_rate": _round(time_saved_rate),
        "speedup": _round(speedup),
        "report_generation_saved_seconds": _time_diff(human.get("avg_report_generation_seconds"), copilot.get("avg_report_generation_seconds")),
        "report_generation_saved_rate": _rate_diff(human.get("avg_report_generation_seconds"), copilot.get("avg_report_generation_seconds")),
        "report_generation_speedup": _speedup(human.get("avg_report_generation_seconds"), copilot.get("avg_report_generation_seconds")),
        "recall_lift": _lift(copilot.get("avg_recall"), human.get("avg_recall")),
        "precision_lift": _lift(copilot.get("avg_precision"), human.get("avg_precision")),
        "f1_lift": _lift(copilot.get("avg_f1"), human.get("avg_f1")),
        "evidence_accuracy_lift": _lift(copilot.get("avg_evidence_accuracy"), human.get("avg_evidence_accuracy")),
        "report_edit_reduction": _lift(human.get("avg_report_edit_ratio"), copilot.get("avg_report_edit_ratio")),
        "copilot_acceptance_rate": copilot.get("avg_acceptance_rate"),
    }


def _case_rows(observations: list[dict]) -> list[dict]:
    rows: dict[str, dict] = {}
    for item in observations:
        case_id = item.get("case_id")
        row = rows.setdefault(
            case_id,
            {
                "case_id": case_id,
                "expected_categories": item.get("expected_categories", []),
                "human_baseline": None,
                "copilot_assisted": None,
            },
        )
        row[item.get("mode")] = {
            "elapsed_seconds": item.get("elapsed_seconds"),
            "report_generation_seconds": item.get("report_generation_seconds"),
            "precision": item.get("precision"),
            "recall": item.get("recall"),
            "f1": item.get("f1"),
            "evidence_accuracy": item.get("evidence_accuracy"),
            "acceptance_rate": item.get("acceptance_rate"),
            "detected_categories": item.get("detected_categories", []),
            "false_negative": item.get("false_negative", []),
            "false_positive": item.get("false_positive", []),
            "is_sample": item.get("is_sample", False),
        }
    return sorted(rows.values(), key=lambda item: item["case_id"])


def _risk_metrics(expected: set[str], predicted: set[str]) -> dict:
    tp = expected & predicted
    precision = len(tp) / len(predicted) if predicted else (1.0 if not expected else 0.0)
    recall = len(tp) / len(expected) if expected else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "precision": _round(precision),
        "recall": _round(recall),
        "f1": _round(f1),
        "false_negative": sorted(expected - predicted),
        "false_positive": sorted(predicted - expected),
    }


def _read_jsonl(path: Path, is_sample: bool) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        data = json.loads(line)
        data["is_sample"] = is_sample
        rows.append(data)
    return rows


def _coerce_float(value: object, default: float) -> float:
    if value is None or value == "":
        return default
    return float(value)


def _coerce_int(value: object, default: int) -> int:
    if value is None or value == "":
        return default
    return int(value)


def _mean_optional(values: object) -> float | None:
    cleaned = [float(value) for value in values if value is not None]  # type: ignore[arg-type]
    return mean(cleaned) if cleaned else None


def _metrics_block(metrics: dict) -> dict:
    keys = ["precision", "recall", "f1", "evidence_accuracy", "rag_recall_at_3", "guardrail_failures"]
    return {key: metrics.get(key) for key in keys if metrics.get(key) is not None}


def _summarize_metric_blocks(blocks: list[dict]) -> dict:
    keys = sorted({key for block in blocks for key in block})
    return {key: _round(_mean_optional(block.get(key) for block in blocks)) for key in keys}


def _lift(left: object, right: object) -> float | None:
    if left is None or right is None:
        return None
    return _round(float(left) - float(right))


def _time_diff(left: object, right: object) -> float | None:
    if left is None or right is None:
        return None
    return _round(float(left) - float(right))


def _rate_diff(left: object, right: object) -> float | None:
    if left is None or right is None or float(left) == 0:
        return None
    return _round((float(left) - float(right)) / float(left))


def _speedup(left: object, right: object) -> float | None:
    if left is None or right is None or float(right) == 0:
        return None
    return _round(float(left) / float(right))


def _round(value: object) -> float | None:
    if value is None:
        return None
    return round(float(value), 4)
