from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

REGISTRY_DIR = Path("data/knowledge_sources")
OUT = Path("data/rag_corpus/credit_policy_corpus.jsonl")
REPORT_OUT = Path("data/rag_corpus/build_report.json")

CHUNK_MAX_CHARS = 420
CHUNK_OVERLAP_SENTENCES = 1
MIN_CHUNK_CHARS = 20

TAG_HINTS = {
    "收入": "income",
    "工资": "income",
    "偿债": "repayment_capacity",
    "还款": "repayment_capacity",
    "流水": "statement",
    "快进快出": "fast_in_fast_out",
    "循环转账": "circular_transfer",
    "征信": "credit_report",
    "逾期": "overdue",
    "查询": "inquiry",
    "多头": "multi_borrowing",
    "负债": "debt",
    "用途": "purpose",
    "装修": "renovation",
    "经营": "sme",
    "小微": "sme",
    "反欺诈": "fraud",
    "包装": "fraud",
    "补件": "supplement",
    "材料": "material",
    "人工": "manual_review",
    "电话": "phone_verification",
    "话术": "phone_verification",
    "交易对手": "counterparty",
    "证据": "evidence",
    "报告": "report",
    "模型": "model_governance",
    "AI": "ai_boundary",
    "社保": "social_security",
    "公积金": "housing_fund",
    "个税": "tax",
    "资产": "asset",
    "抵押": "collateral",
    "担保": "guarantee",
    "贷后": "post_loan",
    "预警": "warning",
    "知识库": "rag",
    "版本": "version",
    "来源": "source",
}


@dataclass(frozen=True)
class Section:
    title: str
    section_path: list[str]
    text: str
    ordinal: int


def slug(text: str, length: int = 10) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:length]


def content_hash(text: str) -> str:
    normalized = normalize_for_hash(text)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def clean_markdown(markdown: str) -> str:
    text = markdown.replace("\ufeff", "")
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_for_hash(text: str) -> str:
    text = re.sub(r"\s+", "", text)
    return text.lower()


def split_sections(markdown: str) -> tuple[str, list[Section]]:
    lines = clean_markdown(markdown).splitlines()
    document_title = "文档"
    heading_stack: list[tuple[int, str]] = []
    sections: list[Section] = []
    current_lines: list[str] = []
    current_path: list[str] = []

    def flush() -> None:
        nonlocal current_lines, current_path
        body = "\n".join(line.strip() for line in current_lines if line.strip())
        if current_path and body:
            sections.append(Section(
                title=" / ".join(current_path),
                section_path=list(current_path),
                text=body,
                ordinal=len(sections) + 1,
            ))
        current_lines = []

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        match = re.match(r"^(#{1,4})\s+(.+)$", line)
        if match:
            level = len(match.group(1))
            heading = match.group(2).strip()
            if level == 1:
                document_title = heading
                continue
            flush()
            heading_stack = [(lvl, name) for lvl, name in heading_stack if lvl < level]
            heading_stack.append((level, heading))
            current_path = [document_title] + [name for _, name in heading_stack]
            continue
        current_lines.append(strip_markdown_inline(line))
    flush()
    return document_title, sections


def strip_markdown_inline(line: str) -> str:
    line = re.sub(r"!\[[^\]]*]\([^)]+\)", "", line)
    line = re.sub(r"\[([^\]]+)]\([^)]+\)", r"\1", line)
    line = re.sub(r"`([^`]+)`", r"\1", line)
    line = re.sub(r"^\s*[-*+]\s+", "", line)
    line = re.sub(r"^\s*\d+[.)]\s+", "", line)
    return line.strip()


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[。！？；;.!?])\s*", text)
    sentences = [part.strip() for part in parts if part.strip()]
    if not sentences and text.strip():
        sentences = [text.strip()]
    return sentences


def chunk_text(text: str, max_chars: int = CHUNK_MAX_CHARS) -> list[dict]:
    sentences = split_sentences(text)
    chunks: list[dict] = []
    current: list[str] = []
    start_sentence = 0

    for idx, sentence in enumerate(sentences):
        current_len = sum(len(item) for item in current)
        if current and current_len + len(sentence) > max_chars:
            chunk = "".join(current).strip()
            if len(chunk) >= MIN_CHUNK_CHARS:
                chunks.append({
                    "text": chunk,
                    "sentence_start": start_sentence,
                    "sentence_end": idx - 1,
                })
            overlap = current[-CHUNK_OVERLAP_SENTENCES:] if CHUNK_OVERLAP_SENTENCES else []
            current = list(overlap)
            start_sentence = max(0, idx - len(current))
        current.append(sentence)

    chunk = "".join(current).strip()
    if len(chunk) >= MIN_CHUNK_CHARS:
        chunks.append({
            "text": chunk,
            "sentence_start": start_sentence,
            "sentence_end": len(sentences) - 1,
        })
    return chunks


def infer_tags(text: str, product_scope: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    tags = set(product_scope)
    reasons: dict[str, list[str]] = defaultdict(list)
    for product in product_scope:
        reasons[product].append("product_scope")
    for needle, tag in TAG_HINTS.items():
        if needle in text:
            tags.add(tag)
            reasons[tag].append(needle)
    return sorted(tags), {tag: sorted(set(values)) for tag, values in reasons.items()}


def load_registry() -> list[dict]:
    registry: list[dict] = []
    for registry_path in sorted(REGISTRY_DIR.glob("source_registry*.json")):
        registry.extend(json.loads(registry_path.read_text(encoding="utf-8")))
    return registry


def build() -> tuple[list[dict], dict]:
    registry = load_registry()
    rows: list[dict] = []
    seen_hashes: dict[str, str] = {}
    duplicates: list[dict] = []
    source_counts = Counter()
    source_type_counts = Counter()
    tag_counts = Counter()

    for source in registry:
        source_path = Path(source["file"])
        markdown = source_path.read_text(encoding="utf-8")
        document_title, sections = split_sections(markdown)
        for section in sections:
            chunks = chunk_text(section.text)
            for chunk_idx, chunk in enumerate(chunks, start=1):
                chunk_text_value = chunk["text"]
                digest = content_hash(chunk_text_value)
                if digest in seen_hashes:
                    duplicates.append({
                        "source_id": source["source_id"],
                        "duplicate_of": seen_hashes[digest],
                        "content_hash": digest,
                    })
                    continue
                key = f"{source['source_id']}:{section.ordinal}:{chunk_idx}:{digest}"
                policy_id = f"{source['source_id']}_{section.ordinal:02d}_{chunk_idx:02d}_{slug(key)}"
                seen_hashes[digest] = policy_id
                tags, tag_reasons = infer_tags(
                    section.title + "\n" + chunk_text_value,
                    source.get("product_scope", []),
                )
                row = {
                    "policy_id": policy_id,
                    "source_id": source["source_id"],
                    "source": source["title"],
                    "source_type": source["source_type"],
                    "source_url": source["source_url"],
                    "source_file": str(source_path),
                    "document_title": document_title,
                    "title": section.title,
                    "section_path": section.section_path,
                    "section_index": section.ordinal,
                    "chunk_index": chunk_idx,
                    "sentence_start": chunk["sentence_start"],
                    "sentence_end": chunk["sentence_end"],
                    "text": chunk_text_value,
                    "char_count": len(chunk_text_value),
                    "content_hash": digest,
                    "tags": tags,
                    "tag_reasons": tag_reasons,
                    "product_scope": source.get("product_scope", []),
                    "license_note": source.get("license_note", ""),
                    "chunking": {
                        "strategy": "markdown_heading_sentence_window",
                        "max_chars": CHUNK_MAX_CHARS,
                        "overlap_sentences": CHUNK_OVERLAP_SENTENCES,
                    },
                }
                rows.append(row)
                source_counts[source["source_id"]] += 1
                source_type_counts[source["source_type"]] += 1
                tag_counts.update(tags)

    report = build_report(rows, registry, duplicates, source_counts, source_type_counts, tag_counts)
    return rows, report


def build_report(
    rows: list[dict],
    registry: list[dict],
    duplicates: list[dict],
    source_counts: Counter,
    source_type_counts: Counter,
    tag_counts: Counter,
) -> dict:
    lengths = [row["char_count"] for row in rows]
    return {
        "build": {
            "source_registry_files": [str(path) for path in sorted(REGISTRY_DIR.glob("source_registry*.json"))],
            "source_count": len(registry),
            "chunk_count": len(rows),
            "duplicate_chunks_removed": len(duplicates),
            "chunking_strategy": "markdown_heading_sentence_window",
            "chunk_max_chars": CHUNK_MAX_CHARS,
            "chunk_overlap_sentences": CHUNK_OVERLAP_SENTENCES,
            "min_chunk_chars": MIN_CHUNK_CHARS,
        },
        "quality": {
            "min_chars": min(lengths) if lengths else 0,
            "max_chars": max(lengths) if lengths else 0,
            "avg_chars": round(sum(lengths) / len(lengths), 2) if lengths else 0,
            "chunks_missing_tags": sum(1 for row in rows if not row["tags"]),
            "chunks_missing_source_url": sum(1 for row in rows if not row["source_url"]),
            "chunks_missing_license_note": sum(1 for row in rows if not row["license_note"]),
        },
        "by_source": dict(sorted(source_counts.items())),
        "by_source_type": dict(sorted(source_type_counts.items())),
        "top_tags": tag_counts.most_common(30),
        "duplicates_sample": duplicates[:20],
    }


def main() -> None:
    rows, report = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows), encoding="utf-8")
    REPORT_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"built {len(rows)} chunks -> {OUT}")
    print(f"wrote build report -> {REPORT_OUT}")


if __name__ == "__main__":
    main()
