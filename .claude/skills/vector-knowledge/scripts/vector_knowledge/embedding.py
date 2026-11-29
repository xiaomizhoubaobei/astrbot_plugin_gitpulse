"""调用百炼 ``text-embedding-v4`` 生成向量."""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Sequence

from . import oss
from .errors import IngestError
from .models import IngestOptions

DASHSCOPE_EMBED_ENDPOINT = (
    "https://dashscope.aliyuncs.com/api/v1/services/embeddings/"
    "text-embedding/text-embedding"
)

MAX_EMBED_BATCH_SIZE = 10


def embed_texts(options: IngestOptions, texts: Sequence[str]) -> list[list[float]]:
    """调用百炼 ``text-embedding-v4`` 生成向量，返回与输入同序的向量列表."""
    if not texts:
        return []
    if len(texts) > MAX_EMBED_BATCH_SIZE:
        raise IngestError(f"单批文本数 {len(texts)} 超过上限 {MAX_EMBED_BATCH_SIZE}")

    payload = json.dumps(
        {
            "model": options.model,
            "input": {"texts": list(texts)},
            "parameters": {
                "dimension": options.dimension,
                "output_type": "dense",
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        DASHSCOPE_EMBED_ENDPOINT,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {options.dashscope_api_key}",
            "Content-Type": "application/json",
        },
    )
    raw = oss._http_request(request, options.oss.timeout, options.oss.retries)
    try:
        response = json.loads(raw)
        items = response["output"]["embeddings"]
        ordered = sorted(items, key=lambda item: int(item.get("index", 0)))
        vectors = [item["embedding"] for item in ordered]
    except (KeyError, TypeError, ValueError) as error:
        preview = raw.decode("utf-8", errors="replace")[:500]
        raise IngestError(f"百炼响应解析失败: {error}; 响应: {preview}") from error

    if len(vectors) != len(texts):
        raise IngestError(
            f"百炼返回向量数 {len(vectors)} 与输入文本数 {len(texts)} 不一致"
        )
    for vector in vectors:
        if len(vector) != options.dimension:
            raise IngestError(
                f"向量维度 {len(vector)} 与配置的 {options.dimension} 不一致"
            )
    return vectors
