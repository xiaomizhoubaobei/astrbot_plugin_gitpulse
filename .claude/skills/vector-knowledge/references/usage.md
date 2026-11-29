# vector_ingest.py 使用参考

把 Markdown / 文本 / JSONL 知识文档切片，调用百炼 `text-embedding-v4` 生成向量，
再通过 **OSS V4 签名 API** 写入阿里云 OSS 向量 Bucket；也可用 `--query` 做语义检索。

脚本只依赖 Python 标准库：运行镜像未安装 OSS / 百炼 SDK 时也能直接执行，
V4 签名（`OSS4-HMAC-SHA256`）由脚本内部实现。

> 下文命令均在**仓库根目录**执行；脚本随 skill 一起分发，路径固定为
> `.claude/skills/vector-knowledge/scripts/vector_ingest.py`。

## 前提

1. 已创建 OSS 向量 Bucket 与索引，且索引维度与 `--dimension` 一致；
2. 环境变量已注入凭证（不会写入命令行，避免出现在进程列表）：

```bash
export DASHSCOPE_API_KEY="sk-..."                       # 百炼嵌入模型
export ALIBABA_CLOUD_ACCESS_KEY_ID="..."                # OSS V4 签名
export ALIBABA_CLOUD_ACCESS_KEY_SECRET="..."
export OSS_VECTOR_ACCOUNT_ID="<阿里云账号 ID>"           # 也可用 --account-id
```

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

> 向量写入后索引更新有短暂延迟（约数十秒），刚写入的内容可能暂时检索不到。
> 检索模式与写入模式互斥，不能同时传 `--query` 和输入文件。

## 输入格式

- `.md` / `.markdown` / `.txt`：按 `--chunk-size` 切片，优先在段落/句子边界断开，
  保留 `--chunk-overlap` 字符重叠；Markdown 首个 `# ` 标题会写入 metadata。
- `.jsonl`：每行一个 JSON 对象，支持以下字段：

```json
{"text": "正文", "metadata": {"repo": "owner/repo"}, "key": "可选自定义主键"}
{"content": "与 text 等价", "metadata": {"kind": "pitfall"}}
```

## 主键与幂等

文本文件的向量主键为 `cnb:<仓库哈希>:<来源路径哈希>:<切片序号>`。对同一仓库、
同一来源重复导入会**覆盖**相同序号的向量；若文件变短导致切片数减少，旧的多余
切片不会自动删除，需要按主键另行清理。JSONL 的 `key` 字段会被自动加上仓库
命名空间前缀，避免跨仓库覆盖。

## 限制

- 单次嵌入请求最多 10 条文本（脚本会分批，超过上限直接报错）；
- 单次 `PutVectors` 最多 500 条向量；
- 单次 `QueryVectors` 的 `--top-k` 范围为 1~500；
- `text-embedding-v4` 的 `dimension` 必须与索引维度一致（默认 1024）；
- 网络失败、429/5xx 会按指数退避重试，其余错误直接退出并打印响应体。
