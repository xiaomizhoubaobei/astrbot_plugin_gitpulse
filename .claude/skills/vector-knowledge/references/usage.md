# vector_ingest.py 使用参考

把 Markdown / 文本 / JSONL 知识文档切片，调用百炼 `text-embedding-v4` 生成向量，
再通过 **OSS V4 签名 API** 写入阿里云 OSS 向量 Bucket；也可用 `--query` 做语义检索。

脚本只依赖 Python 标准库：运行镜像未安装 OSS / 百炼 SDK 时也能直接执行，
V4 签名（`OSS4-HMAC-SHA256`）由脚本内部实现。

> 下文命令均在**仓库根目录**执行；脚本随 skill 一起分发，路径固定为
> `.claude/skills/vector-knowledge/scripts/vector_ingest.py`。
> `vector_ingest.py` 是薄入口，依赖同目录的 `vector_knowledge/` 包；
> 复制到其他仓库时必须整个 `scripts/` 目录一起带走。

## 前提

1. 已创建 OSS 向量 Bucket 与索引，且索引维度与 `--dimension` 一致；
   写入时脚本会调用 `GetVectorIndex` 预检（需要 `oss:GetVectorIndex` 权限，
   缺失时仅告警不阻断）；
2. 环境变量已注入凭证（不会写入命令行，避免出现在进程列表）：

```bash
export DASHSCOPE_API_KEY="sk-..."                       # 百炼嵌入模型
export ALIBABA_CLOUD_ACCESS_KEY_ID="..."                # OSS V4 签名
export ALIBABA_CLOUD_ACCESS_KEY_SECRET="..."
export OSS_VECTOR_ACCOUNT_ID="<阿里云账号 ID>"           # 也可用 --account-id
```

`OSS_VECTOR_ACCOUNT_ID` 未设置时回落到 `ALIBABA_CLOUD_ACCOUNT_ID`（CNB 开发容器
会注入该变量），两者都没有时必须显式传 `--account-id`。

可选环境变量：`OSS_VECTOR_BUCKET`、`OSS_VECTOR_INDEX`、`OSS_VECTOR_REGION`、
`OSS_VECTOR_ENDPOINT`；命令行参数优先级更高。

## 基本用法

```bash
# 1. 先看切片计划，不调用任何 API、不消耗额度
python .claude/skills/vector-knowledge/scripts/vector_ingest.py --dry-run <文件或目录>

# 2. 导入单个 Markdown / 文本文件
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --kind pitfall --tag cnb --tag gpg <文件>

# 3. 递归导入目录
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --kind knowledge --tag cnb <目录>

# 4. 使用内网 Endpoint（与 OSS 同地域的 ECS 上运行时）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py --internal <目录>

# 5. 自定义切片大小与批次
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --chunk-size 800 --chunk-overlap 100 \
  --embed-batch-size 10 --vector-batch-size 100 \
  <目录>
```

## 索引检查

```bash
# 查看索引配置与状态（只读，不消耗嵌入额度）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py --index-info

# 机器可读输出
python .claude/skills/vector-knowledge/scripts/vector_ingest.py --index-info --json
```

写入模式在调用百炼嵌入前会自动执行一次 `GetVectorIndex` 预检：

| 预检结果 | 行为 |
| --- | --- |
| 维度匹配且 `status == enable` | 正常写入 |
| 索引不存在（404 `NoSuchVectorIndex`） | 直接退出，提示先创建索引 |
| 维度与 `--dimension` 不一致 | 直接退出，避免写入后被检索忽略 |
| `status` 为 `creating` / `deleting` | 直接退出，等待索引可用 |
| 403 `AccessDenied` 或网络异常 | 仅告警，继续写入 |

最后一行是有意设计：只具备数据面权限的凭证不能调用 `GetVectorIndex`，
但不能因此阻断导入。`--dry-run` 不触发预检，也不调用任何 API。

## 按主键读取向量

```bash
# 按主键读取元数据（只读，不消耗嵌入额度）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --show-vectors "cnb:<仓库哈希>:<来源哈希>:0000" "cnb:<仓库哈希>:bailian-<id>"

# 同时取回向量数据（1024 维浮点数组很大，默认不返回）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --show-vectors <key> --with-data

# 机器可读输出：{"vectors": [...], "missing": [...]}
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --show-vectors <key> --json
```

- 单批最多 100 个 key，脚本自动分批；
- **不存在的 key 不会报错，服务端会静默省略**；脚本会把它们列在 `[missing]` / JSON 的
  `missing` 字段里，调用方不能只看返回条数；
- 只读模式只需要 OSS 凭证，不要求 `DASHSCOPE_API_KEY`；
- 与写入、`--query`、`--index-info`、`--list-repos`、`--delete` 互斥，也不接受 `--repo`。

## 按仓库列出条目

```bash
# 列出某仓库的全部向量（key / title / source / kind / chunk）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --list-vectors --repo <仓库标识>

# 同时输出 metadata.text（检索即得的原文）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --list-vectors --repo <仓库标识> --with-text

# 机器可读输出（原始 vectors 数组，包含 metadata）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --list-vectors --repo <仓库标识> --json
```

- 只读，只需要 OSS 凭证，不要求 `DASHSCOPE_API_KEY`；
- `--repo` 必填，避免无意拉取全组织条目；
- 按 `source` / `chunk` / `key` 排序，便于逐条比对与查找遗漏；
- `--json` 输出原始 vectors（metadata 含 `text`）；`--with-text` 只影响人类可读输出；
- 与 `--list-repos`、`--delete`、`--query`、`--index-info`、`--show-vectors` 及写入模式互斥。

## 仓库隔离

每个仓库的知识通过 `repo` metadata 隔离，检索时由服务端过滤，不会召回其他仓库的内容：

- `--repo` 未传时自动从 `git remote get-url origin` 识别；
- 写入时主键为 `cnb:<仓库哈希>:<来源哈希>:<切片号>`，不同仓库的同名文件不会互相覆盖；
- 元数据写入 `repo` 与 `group`（CNB 三级路径取第二段，GitHub 两级路径取 owner）；
- 检索默认只查当前仓库，`--all-repos` 可跨仓库检索（仅检索模式）；
- **当前知识库只收纳 `XMZZUZHI/Astrbot/*` 子组织**；其他子组织不写入。

```bash
# 显式指定仓库（自动识别失败时使用）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --repo <owner>/<repo> <目录>

# 只检索当前仓库
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --repo <owner>/<repo> \
  --query "GPG unknown_key" --top-k 5

# 跨仓库检索
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --all-repos --query "GPG unknown_key" --top-k 5
```

> 组织仓库数量已超过 OSS 单桶 100 个索引的上限，因此不要按仓库建索引；
> 统一使用 metadata 隔离，未来需要物理拆分时可按仓库哈希迁移。

## 按主键删除向量

```bash
# 预览将删除的 key（不调用 API）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --delete-keys "<key1>" "<key2>" --dry-run

# 确认后删除（不可恢复）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --delete-keys "<key1>" "<key2>"
```

- 自动去重，按 500 条分批；key 长度 1~1024；
- 服务端对不存在的 key 静默成功，输出只报告**提交的 key 数**，不代表实际删除了多少；
- 只需要 OSS 凭证，不要求 `DASHSCOPE_API_KEY`；
- 与写入、`--query`、`--list-repos`、`--list-vectors`、`--index-info`、
  `--show-vectors`、`--repo` 互斥；
- `--delete-keys` 会接收其后的所有位置参数，命令里请把它放在末尾；
- 删除不可恢复：建议先用 `--list-vectors --repo` 确认 key，再加 `--dry-run` 预览。

## 仓库审计与清理

```bash
# 列出各仓库的向量数量
python .claude/skills/vector-knowledge/scripts/vector_ingest.py --list-repos

# 机器可读输出
python .claude/skills/vector-knowledge/scripts/vector_ingest.py --list-repos --json

# 预览某仓库将被删除的向量数量（不实际删除）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --delete --repo <仓库标识> --dry-run

# 删除某仓库的全部向量（不可恢复）
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --delete --repo <仓库标识>
```

- `--list-repos` 只需要 OSS 凭证，不要求 `DASHSCOPE_API_KEY`；
- `--delete` 必须显式提供 `--repo`，不能与 `--all-repos` 或输入文件混用；
- 删除前建议先加 `--dry-run` 核对数量。

## 检索

```bash
# 语义检索，输出 key、distance 与 repo/source/title/kind 等元数据
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --query "GPG 签名 unknown_key 怎么修" --top-k 5

# 机器可读输出
python .claude/skills/vector-knowledge/scripts/vector_ingest.py \
  --query "端口被占用" --top-k 3 --json
```

> `PutVectors` 写入后约 2~3 秒即可检索到；索引刚创建后的 30 秒内召回率较低。
> 检索模式与写入模式互斥，不能同时传 `--query` 和输入文件。

## 输入格式

- `.md` / `.markdown` / `.txt`：按 `--chunk-size` 切片，优先在段落/句子边界断开，
  保留 `--chunk-overlap` 字符重叠；Markdown 首个 `# ` 标题会写入 metadata。
- `.jsonl`：每行一个 JSON 对象，支持以下字段：

```json
{"text": "正文", "metadata": {"repo": "owner/repo"}, "key": "可选自定义主键"}
{"content": "与 text 等价", "metadata": {"kind": "pitfall"}}
```

`record.text` 是**被嵌入的内容**；`metadata.text` 是**检索时可回读的原文**，
两者互不影响。需要「检索即得原文」时两个都写：

```json
{"text": "≤600 字的结论", "metadata": {"title": "...", "kind": "pitfall", "text": "完整原文"}}
```

## 原文回读

向量桶只存 `key` + 向量 + metadata，**不存正文**，embedding 不可逆，无法从向量反推文本。
检索结果里的 `metadata.text` 是唯一的原文来源：

- 写入时在 JSONL 的 `metadata.text` 里带原文，`--query --json` 就能直接拿到；
- 可过滤 metadata 上限为 **2KB**（服务端 `VectorIndexParameterInvalid`）；
  当前索引未配置不可过滤字段，`text` 也计入可过滤部分，中文按 UTF-8 约 3 字节/字，
  正文建议控制在 600 字以内；脚本会在嵌入前按 2KB 保守校验；
- 已有条目没有 `text` 时，用**相同 `key`** 重新导入一份带 `metadata.text` 的 JSONL 即可覆盖补全，
  不会产生重复条目（`--kind` 会被记录里的 `metadata.kind` 覆盖）；
- 没有 `text` 且 `source` 指向仓库文件时，回到源仓库读文件，或用**相同**
  `--chunk-size` / `--chunk-overlap` 重新切片后取 `metadata.chunk` 对应那片。

## 主键与幂等

文本文件的向量主键为 `cnb:<仓库哈希>:<来源路径哈希>:<切片序号>`。对同一仓库、
同一来源重复导入会**覆盖**相同序号的向量；若文件变短导致切片数减少，旧的多余
切片不会自动删除，需要按主键另行清理。JSONL 的 `key` 字段会被自动加上仓库
命名空间前缀，避免跨仓库覆盖。

## 限制

- 单次嵌入请求最多 10 条文本（脚本会分批，超过上限直接报错）；
- 单次 `PutVectors` 最多 500 条向量；
- 单次 `QueryVectors` 的 `--top-k` 范围为 1~500；
- 单次 `GetVectors` 最多 100 个 key（`--show-vectors` 会自动分批）；
- `text-embedding-v4` 的 `dimension` 必须与索引维度一致（默认 1024）；
- 单条向量的 `key` 为 1~1024 字符；同一次导入内 `key` 不得重复，否则同一批次
  会整批写入失败；
- 可过滤 metadata 不超过 **2KB**（总 metadata 上限 200KB，但当前索引未配置
  不可过滤字段，全部计入）；脚本在嵌入前按 2KB 保守校验；
- 网络失败、429/5xx 会按指数退避重试，其余错误直接退出并打印响应体。
