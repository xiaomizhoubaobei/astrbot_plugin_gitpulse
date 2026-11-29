"""OSS 向量数据面 API：写入、检索、列举与删除."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from . import oss
from .errors import IngestError
from .models import OssConfig

MAX_VECTOR_BATCH_SIZE = 500
MAX_GET_VECTORS_BATCH = 100
MAX_VECTOR_KEY_LENGTH = 1024
MAX_FILTERABLE_METADATA_BYTES = 2048
MAX_TOP_K = 500
MAX_LIST_PAGE_SIZE = 1000
MAX_DELETE_BATCH = 500


def get_vector_index(config: OssConfig, index: str) -> dict[str, Any]:
    """调用 ``GetVectorIndex`` 读取索引配置与状态（只读）."""
    return oss._oss_vector_request(config, "getVectorIndex", {"indexName": index})


def index_container(response: dict[str, Any]) -> dict[str, Any]:
    """兼容文档中的 ``index`` 容器与接口实际返回的扁平结构."""
    container = response.get("index")
    return container if isinstance(container, dict) else response


def get_vectors(
    config: OssConfig,
    index: str,
    keys: Sequence[str],
    *,
    return_data: bool = False,
    return_metadata: bool = True,
) -> list[dict[str, Any]]:
    """调用 ``GetVectors`` 按主键精确读取向量（每批最多 100 个 key）.

    ``GetVectors`` 对不存在的 key 静默省略，调用方需要自行比对请求与返回。
    """
    unique_keys = list(dict.fromkeys(key for key in keys if key))
    if not unique_keys:
        raise IngestError("至少需要一个向量主键")
    for key in unique_keys:
        if not 1 <= len(key) <= MAX_VECTOR_KEY_LENGTH:
            raise IngestError(
                f"主键长度 {len(key)} 超出 1~{MAX_VECTOR_KEY_LENGTH} 字符: "
                f"{key[:80]}"
            )

    results: list[dict[str, Any]] = []
    for start in range(0, len(unique_keys), MAX_GET_VECTORS_BATCH):
        batch = unique_keys[start : start + MAX_GET_VECTORS_BATCH]
        body: dict[str, Any] = {
            "indexName": index,
            "keys": batch,
            "returnData": return_data,
            "returnMetadata": return_metadata,
        }
        response = oss._oss_vector_request(config, "getVectors", body)
        page = response.get("vectors", [])
        if not isinstance(page, list):
            raise IngestError("GetVectors 响应缺少 vectors 列表")
        results.extend(page)
    return results


def put_vectors(
    config: OssConfig, index: str, vectors: Sequence[dict[str, Any]]
) -> None:
    """调用 ``PutVectors`` 写入一批向量（单批最多 500 条）."""
    if not vectors:
        return
    if len(vectors) > MAX_VECTOR_BATCH_SIZE:
        raise IngestError(f"单批向量数 {len(vectors)} 超过上限 {MAX_VECTOR_BATCH_SIZE}")

    oss._oss_vector_request(
        config, "putVectors", {"indexName": index, "vectors": list(vectors)}
    )


def query_vectors(
    config: OssConfig,
    index: str,
    vector: Sequence[float],
    top_k: int,
    repo: str | None = None,
) -> list[dict[str, Any]]:
    """调用 ``QueryVectors`` 做近似最近邻检索，返回匹配向量列表.

    传入 ``repo`` 时使用服务端 metadata filter 只召回该仓库的向量，
    实现仓库级检索隔离；``repo=None`` 表示跨仓库检索。
    """
    if not 0 < top_k <= MAX_TOP_K:
        raise IngestError(f"top_k 必须在 1~{MAX_TOP_K} 之间")

    body: dict[str, Any] = {
        "indexName": index,
        "queryVector": {"float32": list(vector)},
        "topK": top_k,
        "returnDistance": True,
        "returnMetadata": True,
    }
    if repo:
        body["filter"] = {"repo": {"$eq": repo}}

    response = oss._oss_vector_request(config, "queryVectors", body)
    vectors = response.get("vectors", [])
    if not isinstance(vectors, list):
        raise IngestError("QueryVectors 响应缺少 vectors 列表")
    return vectors


def list_vectors(
    config: OssConfig, index: str, repo: str | None = None
) -> list[dict[str, Any]]:
    """分页列出索引中的向量（含 metadata）；可按仓库过滤."""
    results: list[dict[str, Any]] = []
    next_token = ""
    seen_tokens: set[str] = set()
    for _ in range(1000):  # 防御异常 nextToken 导致死循环
        body: dict[str, Any] = {
            "indexName": index,
            "maxResults": MAX_LIST_PAGE_SIZE,
            "returnMetadata": True,
        }
        if repo:
            body["filter"] = {"repo": {"$eq": repo}}
        if next_token:
            body["nextToken"] = next_token

        response = oss._oss_vector_request(config, "listVectors", body)
        page = response.get("vectors", [])
        if not isinstance(page, list):
            raise IngestError("ListVectors 响应缺少 vectors 列表")
        results.extend(page)

        next_token = str(response.get("nextToken") or "")
        if not next_token:
            return results
        if next_token in seen_tokens:
            raise IngestError("ListVectors 返回了重复的 nextToken，已中止")
        seen_tokens.add(next_token)
    raise IngestError("ListVectors 分页次数超过上限，已中止")


def list_repo_counts(config: OssConfig, index: str) -> dict[str, int]:
    """统计各仓库的向量数量；缺少 repo metadata 的归入 (unassigned)."""
    counts: dict[str, int] = {}
    for vector in list_vectors(config, index):
        metadata = vector.get("metadata")
        repo = ""
        if isinstance(metadata, dict):
            value = metadata.get("repo")
            if isinstance(value, str):
                repo = value
        key = repo or "(unassigned)"
        counts[key] = counts.get(key, 0) + 1
    return counts


def delete_vectors(config: OssConfig, index: str, keys: Sequence[str]) -> int:
    """按主键批量删除向量（单批最多 500 条）."""
    unique_keys = list(dict.fromkeys(key for key in keys if key))
    for key in unique_keys:
        if not 1 <= len(key) <= MAX_VECTOR_KEY_LENGTH:
            raise IngestError(
                f"主键长度 {len(key)} 超出 1~{MAX_VECTOR_KEY_LENGTH} 字符: "
                f"{key[:80]}"
            )
    for start in range(0, len(unique_keys), MAX_DELETE_BATCH):
        batch = unique_keys[start : start + MAX_DELETE_BATCH]
        oss._oss_vector_request(
            config, "deleteVectors", {"indexName": index, "keys": batch}
        )
    return len(unique_keys)


def delete_repo(config: OssConfig, index: str, repo: str, dry_run: bool = False) -> int:
    """删除指定仓库的全部向量；``dry_run`` 只统计不删除."""
    vectors = list_vectors(config, index, repo=repo)
    keys = [
        vector["key"]
        for vector in vectors
        if isinstance(vector.get("key"), str) and vector["key"]
    ]
    if dry_run:
        return len(keys)
    return delete_vectors(config, index, keys)
