# RAG 检索升级说明

## 定位边界

RAG 在本项目里不是为了替代数据库，也不是为了把少量固定规则包装成复杂检索系统。它的合理位置是“规模化政策记忆与引用层”：

- 当核心政策和审核口径只有几十条、版本稳定、权限简单时，可以作为 policy pack 直接注入上下文。
- 当知识增长到多产品、多地区、多版本、多来源，或者包含培训材料、监管摘要、质检案例、补件话术和历史审核口径时，必须使用 RAG 做召回、重排、引用和版本追踪。
- 案件事实、流水交易、征信摘要、规则命中、人工复核记录等结构化数据不进入 RAG，应该进入 PostgreSQL 并由 SQL/ORM 工具查询。
- LangGraph workflow 中的典型顺序是：SQL 工具取事实，RAG 工具取政策依据，LLM 结合证据和政策生成风险解释与报告草稿。

因此，本项目保留 Milvus RAG，但把它放在政策/制度/口径引用层，而不是把整个信审系统做成“向量库问答”。

## 当前链路

```text
knowledge_sources/source_registry*.json
-> Markdown source docs
-> scripts/build_knowledge_base.py
-> data/rag_corpus/credit_policy_corpus.jsonl
-> data/rag_corpus/build_report.json
-> BAAI/bge-small-zh-v1.5 sentence-transformers embedding
-> Milvus collection credit_policy_chunks
-> vector topK retrieval
-> tag/keyword hybrid rank features
-> cross-encoder neural reranker
-> fused final rank score
-> risk-level policy citation explanation
```

## 已实现能力

- Source-driven chunking：知识源、来源类型、URL、产品范围、license note 和 chunk 元数据分离。
- Markdown cleaning：清理 BOM、HTML 注释、重复空行、行内 Markdown 标记和列表前缀。
- Heading/sentence chunking：按 Markdown 标题层级解析 section，再按句子窗口切 chunk；当前 `max_chars=420`、`overlap_sentences=1`。
- Dedup：对标准化文本计算 `content_hash`，构建时去除完全重复 chunk。
- Metadata enrichment：每个 chunk 带 `section_path`、`section_index`、`chunk_index`、`sentence_start/end`、`char_count`、`content_hash`。
- Metadata tagging：基于信审业务关键词生成 `income`、`statement`、`credit_report`、`purpose`、`fraud`、`manual_review` 等标签，并输出 `tag_reasons` 解释标签来源。
- Real embedding：默认使用 `BAAI/bge-small-zh-v1.5`，512 维中文语义向量。
- Vector store：Milvus `credit_policy_chunks` collection，当前 194 条 chunk。
- Hybrid retrieval：Milvus 向量召回后保留标签、关键词和业务元数据分数。
- Neural reranker：当前已启用 `BAAI/bge-reranker-base`；如果本地权重不可用，会启用已缓存的 `cross-encoder/ms-marco-MiniLM-L2-v2` 作为可运行神经重排兜底；最后才退回 lexical/tag reranker。
- Score fusion：输出 `vector_score`、`hybrid_score`、`rerank_score` 和 `final_rank_score`，便于定位召回问题或重排问题。
- Evaluation：`hit_rate`、`Recall@1/3/5/8`、`MRR`、`nDCG@5`、`wrong_source_top1_rate`。
- Risk signal eval：新增 `risk_code/rule_id/feature_values` 到政策引用的专项评测，对比结构化信号 taxonomy 检索和纯文本检索基线。
- Explainable citation：风险点报告中展示 policy chunk，并说明该政策为什么匹配当前风险点。

## 知识库构建质量

构建报告写入 `data/rag_corpus/build_report.json`：

```text
source_count: 26
chunk_count: 194
duplicate_chunks_removed: 0
chunking_strategy: markdown_heading_sentence_window
chunk_max_chars: 420
chunk_overlap_sentences: 1
min_chars: 29
max_chars: 87
avg_chars: 53.51
chunks_missing_tags: 0
chunks_missing_source_url: 0
chunks_missing_license_note: 0
```

每个 chunk 都可追溯到源文件、section path、chunk index 和 content hash。工作台 `/rag/search` 会返回 `section_path`、`content_hash` 和 `tag_reasons`，用于解释为什么某条政策进入候选集。

## 当前评测结果

最近一次基于 14 条中文信审检索问题的评测：

```text
hit_rate: 1.0
recall_at_1: 0.7857
recall_at_3: 1.0
recall_at_5: 1.0
recall_at_8: 1.0
mrr: 0.8929
ndcg_at_5: 0.8240
wrong_source_top1_rate: 0.2143
```

指标解读：

- `Recall@3/5/8=1.0` 说明政策召回基本够用，相关来源能稳定进入候选集。
- `Recall@1=0.7857` 和 `wrong_source_top1_rate=0.2143` 说明 BGE reranker 对中文信审问题的首位排序有明显改善。
- `nDCG@5=0.8240` 说明前 5 条排序质量仍可继续优化，尤其是补件、电话核验等语义接近的 SOP。
- 当前 reranker 已是中文 BGE cross-encoder；生产环境可继续评估 `BAAI/bge-reranker-v2-m3`、`Alibaba-NLP/gte-multilingual-reranker-base` 或企业内部 rerank 服务。

另有一组更贴近审核工作流的专项评测：

```powershell
python scripts/evaluate_risk_signal_rag.py
```

该脚本读取 `data/rag_eval/risk_signal_policy_eval.json`，同时评估两种策略：

- `structured_signal_taxonomy`：由 `risk_code / rule_id / feature_values / evidence summary` 经过 `policy_taxonomy.json` 生成受控 tags 和 query。
- `text_only_baseline`：只用风险标题、风险描述和证据摘要做文本检索。

输出写入 `data/rag_corpus/risk_signal_rag_eval.json`，工作台 RAG 页会展示 Recall@3、MRR 和相对纯文本基线的 lift。这个评测用于回答“为什么不是简单把风险描述丢给向量库”的问题。

## 性能评测

性能报告写入 `data/rag_corpus/rag_benchmark.json`。当前本机 CPU 结果：

```text
embedding_model: BAAI/bge-small-zh-v1.5
embedding_batch_size: 64
embedding_docs_per_second: 21.61
reranker_model: BAAI/bge-reranker-base
reranker_candidate_count: 40
reranker_latency_ms: 7892.51
reranker_pairs_per_second: 5.07
vector_recall_p50_ms: 50.58
vector_recall_p95_ms: 59.74
end_to_end_rag_p50_ms: 7026.51
end_to_end_rag_p95_ms: 7544.49
```

结论：Milvus 向量召回在当前规模下很快，主要耗时来自 CPU 上的 BGE cross-encoder rerank。生产化优化方向是减少 rerank 候选数、将 reranker 服务化、使用 GPU/ONNX/OpenVINO、缓存高频 query 和异步预取政策引用。

## 面试表达重点

这个 RAG 不是“把几条规则塞进 prompt”，而是一个可评测、可替换、可解释的政策检索服务。JSONL 是可审计中间产物，Milvus 是在线检索存储，embedding provider 和 reranker provider 都是可替换边界。

系统没有把政策引用当成最终审批结论，而是把政策 chunk、风险证据和匹配解释一起给信审员复核。报告里的每条政策引用都能追到 `policy_id`、来源、检索分数和匹配原因。

## 企业化升级方向

- 将本机兜底 reranker 替换为中文/多语言生产模型：`BAAI/bge-reranker-base`、`BAAI/bge-reranker-v2-m3`、`Alibaba-NLP/gte-multilingual-reranker-base` 或企业内部 rerank 服务。
- 增加 query rewriting：将风险点、材料类型、产品类型、复核动作改写为多路检索 query。
- 增加 source diversity rerank：避免 topK 被同一个 SOP source 占满。
- 增加 citation correctness 人工标注集，评估政策引用是否真正支持报告结论。
- 增加离线对照实验，对比 embedding-only、hybrid、cross-encoder、fusion 四种链路在准确率和延迟上的 trade-off。
