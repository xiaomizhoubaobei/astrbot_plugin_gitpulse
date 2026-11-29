#!/usr/bin/env python3
"""把知识文档写入阿里云 OSS 向量 Bucket（纯标准库实现，无需 SDK/ossutil）.

流程：
1. 将 Markdown / 文本 / JSONL 文档切片；
2. 调用百炼 ``text-embedding-v4`` HTTP API 生成向量；
3. 按 OSS V4（``OSS4-HMAC-SHA256``）自行签名，调用 ``PutVectors`` HTTP API 写入；
   写入前用 ``GetVectorIndex`` 预检索引维度与状态，避免先消耗嵌入额度。

之所以手写签名：运行镜像未安装 OSS/百炼 SDK，且不希望为一次性导入引入额外依赖。
凭证只从环境变量读取，不写入命令行参数，避免出现在进程列表中。

实现按职责拆在 ``vector_knowledge`` 包内，本文件只保留可执行入口：

- ``oss.py``：V4 签名与 HTTP 传输
- ``vectors.py``：OSS 向量数据面 API
- ``embedding.py``：百炼嵌入
- ``chunking.py``：切片与仓库标识
- ``ingest.py``：写入编排与索引预检
- ``cli.py``：参数解析与模式编排
"""

from __future__ import annotations

import sys

from vector_knowledge.cli import main

if __name__ == "__main__":
    sys.exit(main())
