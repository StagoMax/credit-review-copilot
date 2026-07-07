from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path

from .milvus_store import MilvusStoreError, milvus_status, search_milvus

CORPUS_PATH = Path(__file__).resolve().parents[2] / "data" / "rag_corpus" / "credit_policy_corpus.jsonl"
USE_MILVUS = os.getenv("USE_MILVUS_RAG", "1") != "0"


@lru_cache(maxsize=1)
def load_policy_corpus() -> list[dict]:
    policies: list[dict] = []
    if CORPUS_PATH.exists():
        with CORPUS_PATH.open("r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    policies.append(json.loads(line))
    return policies


def _tokenize_query(query: str) -> set[str]:
    words = set(re.findall(r"[A-Za-z_]+", query.lower()))
    chinese_terms = [
        "收入", "工资", "流水", "征信", "查询", "多头", "负债", "用途", "装修", "经营", "进货",
        "证券", "投资", "消费金融", "补件", "材料", "证据", "报告", "电话", "核验", "社保",
        "公积金", "个税", "房产", "车辆", "担保", "抵押", "贷后", "预警", "知识库", "版本",
        "人工", "审批", "拒绝", "放款", "SOP", "RAG", "快进快出", "刷流水",
    ]
    for term in chinese_terms:
        if term in query:
            words.add(term.lower())
    return words


def retrieve_policies_from_json(tags: list[str], query: str | None = None, limit: int = 8) -> list[dict]:
    policies = load_policy_corpus()
    tag_set = set(tags)
    query_terms = _tokenize_query(query or "")
    scored: list[tuple[int, dict]] = []
    for policy in policies:
        policy_tags = set(policy["tags"])
        score = len(tag_set.intersection(policy_tags)) * 4
        haystack = " ".join([
            str(policy.get("policy_id", "")),
            str(policy.get("source_id", "")),
            str(policy.get("source", "")),
            str(policy.get("title", "")),
            str(policy.get("text", "")),
            " ".join(policy.get("tags", [])),
        ]).lower()
        score += sum(2 for term in query_terms if term and term in haystack)
        # Prefer SOP chunks for operational questions and public regulations for broad policy questions.
        if query and any(term in query for term in ["怎么", "如何", "应该", "补件", "核验", "报告"]):
            if policy.get("source_type") == "synthetic_internal_sop":
                score += 1
        if query and any(term in query for term in ["来自哪里", "监管", "办法", "要求"]):
            if str(policy.get("source_type", "")).startswith("public"):
                score += 1
        if score:
            scored.append((score, policy))
    return [policy for _, policy in sorted(scored, key=lambda item: item[0], reverse=True)[:limit]]


def retrieve_policies(tags: list[str], query: str | None = None, limit: int = 8) -> list[dict]:
    if USE_MILVUS:
        status = milvus_status()
        if status.get("connected") and status.get("collection_exists") and status.get("row_count", 0) > 0:
            try:
                hits = search_milvus(query=query or " ".join(tags), tags=tags, limit=limit)
                for hit in hits:
                    hit["_retrieval_backend"] = "milvus"
                return hits
            except MilvusStoreError as exc:
                fallback = retrieve_policies_from_json(tags, query=query, limit=limit)
                for hit in fallback:
                    hit["_retrieval_backend"] = "jsonl_fallback"
                    hit["_retrieval_error"] = str(exc)
                return fallback
                pass
    fallback = retrieve_policies_from_json(tags, query=query, limit=limit)
    for hit in fallback:
        hit["_retrieval_backend"] = "jsonl_fallback"
    return fallback


def list_policies() -> list[dict]:
    return load_policy_corpus()


def retrieval_backend_status() -> dict:
    status = milvus_status() if USE_MILVUS else {
        "enabled": False,
        "connected": False,
        "collection_exists": False,
        "row_count": 0,
        "message": "USE_MILVUS_RAG=0, JSONL fallback is active.",
    }
    fallback_count = len(load_policy_corpus())
    active = (
        "milvus"
        if status.get("connected") and status.get("collection_exists") and status.get("row_count", 0) > 0
        else "jsonl_fallback"
    )
    return {
        **status,
        "active_backend": active,
        "jsonl_fallback_chunks": fallback_count,
    }


def explain_policy_match(risk: object, policy: dict) -> str:
    category = getattr(risk, "category", "")
    title = getattr(risk, "title", "")
    risk_code = getattr(risk, "risk_code", "")
    rule_id = getattr(risk, "rule_id", "")
    feature_values = getattr(risk, "feature_values", {}) or {}
    tags = set(policy.get("tags", []))
    reasons = []
    if risk_code:
        reasons.append(f"风险码 `{risk_code}` 触发政策 taxonomy 检索")
    if rule_id:
        reasons.append(f"规则 `{rule_id}` 命中后进入政策匹配")
    if feature_values:
        compact_features = {
            key: value for key, value in feature_values.items()
            if key not in {"threshold", "suspicious_terms"}
        }
        if compact_features:
            reasons.append(f"命中特征 {compact_features}")
    category_terms = set(str(category).split("_"))
    if category_terms & tags:
        reasons.append(f"风险类别 `{category}` 与政策标签 {sorted(category_terms & tags)} 匹配")
    if category == "income_consistency" and {"income", "statement"} & tags:
        reasons.append("条款覆盖收入证明、工资流水和还款能力核验")
    if category == "cashflow_anomaly" and {"statement", "fraud", "fast_in_fast_out"} & tags:
        reasons.append("条款覆盖银行流水异常、快进快出或贷前反欺诈核验")
    if category == "credit_pressure" and {"credit_report", "debt", "inquiry"} & tags:
        reasons.append("条款覆盖征信查询、负债压力或多头借贷")
    if category == "purpose_mismatch" and {"purpose", "fund_flow", "sme"} & tags:
        reasons.append("条款覆盖贷款用途、资金流向或小微经营真实性")
    if not reasons:
        reasons.append(f"与风险点 `{title}` 的审核语义相近，供人工复核参考")
    score_parts = []
    if "_score" in policy:
        score_parts.append(f"vector={float(policy['_score']):.3f}")
    if "_rerank_score" in policy:
        score_parts.append(f"rerank={float(policy['_rerank_score']):.3f}")
    if score_parts:
        reasons.append("检索分数 " + ", ".join(score_parts))
    return "；".join(reasons)
