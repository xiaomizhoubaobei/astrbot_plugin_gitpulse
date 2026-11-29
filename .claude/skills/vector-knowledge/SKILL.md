---
name: vector-knowledge
description: 读写阿里云 OSS 向量知识库（按仓库隔离）。任务开始召回结论、收尾沉淀踩坑经验、检索或导入知识文档时使用。
---

# 向量知识库

阿里云上海 OSS 向量 Bucket 是组织级语义知识池，**按仓库隔离**：每条向量带 `repo` 元数据，检索时由服务端过滤，只召回当前仓库内容。只存结论性知识，不存任务流水、日志或密钥。

本 skill 自包含，可原样复制到 `XMZZUZHI/Astrbot/*` 下的其他仓库：

- `scripts/vector_ingest.py`：唯一入口（纯标准库，自实现百炼 embedding 与 OSS V4 签名）
- `scripts/vector_knowledge/`：按职责拆分的实现包（V4 签名与传输、向量 API、嵌入、切片、写入编排、CLI）
- `references/usage.md`：完整参数、批量导入、审计清理与故障排查

## 连接信息

- Bucket：`cnb-knowledge-base`
- 索引：`cnbknowledge`（`cn-shanghai`，1024 维 float32，cosine）
- 范围：**仅收纳 `XMZZUZHI/Astrbot/*` 子组织**；其他子组织不写入

## 何时用

- **任务开始**：先检索当前仓库，命中优先复用；空结果属正常，不重试。
- **任务收尾**：仅当产出跨仓库可复用结论（平台约定、踩坑解法、字段口径）时写入。
- **不要用**：一次性任务、只依赖当前上下文、未脱敏的敏感信息。

## 命令

以下命令均在**仓库根目录**执行。脚本路径固定为
`.claude/skills/vector-knowledge/scripts/vector_ingest.py`；仓库根不是当前目录时用绝对路径。

```bash
# 检索当前仓库（repo 默认从 origin 自动识别）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --query "<关键词或报错原文>" --top-k 5

# 显式指定仓库
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --repo "<owner>/<repo>" \
  --query "<关键词>" --top-k 5

# 写入单个文件或目录（--kind / --tag 可选）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --kind pitfall --tag cnb <文件或目录>

# 跨仓库检索（仅在明确需要组织级复用时使用）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --all-repos --query "<关键词>" --top-k 5

# 查看索引配置与状态（只读，写入前也会自动预检）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py --index-info

# 按主键读取向量与元数据（只读，缺失 key 会列在 missing 中）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --show-vectors "<key>" [--with-data] [--json]

# 按仓库列出全部条目（只读）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --list-vectors --repo "<仓库标识>" [--with-text] [--json]

# 按主键删除指定向量（不可恢复，建议先加 --dry-run）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --delete-keys "<key>" ["<key>" ...] [--dry-run]

# 仓库级审计 / 清理
python .claude/skills/vector-knowledge/scripts/vector_ingest.py --list-repos
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --delete --repo "<仓库标识>" --dry-run
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --delete --repo "<仓库标识>"
```

环境变量：`DASHSCOPE_API_KEY`、`ALIBABA_CLOUD_ACCESS_KEY_ID`、`ALIBABA_CLOUD_ACCESS_KEY_SECRET`、`OSS_VECTOR_ACCOUNT_ID`（缺省回落到 `ALIBABA_CLOUD_ACCOUNT_ID`）。

## 纪律

1. 写入必须落在具体仓库；`--all-repos` 只用于检索。
2. 同一仓库、同一来源重复写入会覆盖同序号切片；先检索查重。
3. 写入内容写清「结论 + 适用场景」，一条切片只讲一件事。
4. `PutVectors` 写入后约 2~3 秒可检索到；索引刚创建后的 30 秒内召回率较低。
5. 知识库是增强能力：调用失败只告警，不阻断主任务。
6. 仓库级清理使用 `--delete --repo`，删除前必须先跑 `--dry-run` 核对数量。
7. 向量桶不存正文，embedding 不可逆。需要「检索即得原文」时，在 JSONL 的 `metadata.text` 里带上原文（可过滤 metadata 有 2KB 上限，当前索引全部计入，中文约 600 字以内）；没有 `text` 的条目按 `source` 回源仓库取，或用相同切分参数重切片。
8. 详细参数、批量导入与故障排查见 `references/usage.md`。
