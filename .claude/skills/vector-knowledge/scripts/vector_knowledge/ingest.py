"""写入编排：切片 → 嵌入 → PutVectors，以及写入前的索引预检."""

from __future__ import annotations

import sys
from collections.abc import Iterator, Sequence
from typing import Any

from . import embedding, vectors
from .chunking import iter_chunks
from .errors import IngestError, OssHttpError
from .models import Chunk, IngestOptions


def _vector_payload(chunk: Chunk, embedding_vector: Sequence[float]) -> dict[str, Any]:
    """把切片与向量组装为 PutVectors 的单条记录."""
    return {
        "key": chunk.key,
        "data": {"float32": list(embedding_vector)},
        "metadata": chunk.metadata,
    }


def _chunk_batches(chunks: Sequence[Chunk], size: int) -> Iterator[Sequence[Chunk]]:
    """按固定大小分批，控制单次嵌入请求的文本数量."""
    for start in range(0, len(chunks), size):
        yield chunks[start : start + size]


def _warn(message: str) -> None:
    """向 stderr 输出非阻断告警."""
    print(f"[warn] {message}", file=sys.stderr)


def precheck_index(options: IngestOptions) -> dict[str, Any] | None:
    """写入前校验索引存在、可用且维度与 ``--dimension`` 一致.

    预检在消耗百炼嵌入额度之前失败。``GetVectorIndex`` 需要额外的
    ``oss:GetVectorIndex`` 权限，因此 403 与网络异常只告警不阻断，
    避免只有数据面权限的凭证无法导入；索引不存在（404）、维度不匹配
    或状态不可写时直接抛出 ``IngestError``。
    """
    try:
        response = vectors.get_vector_index(options.oss, options.oss.index)
    except OssHttpError as error:
        if error.status == 404:
            raise IngestError(
                f"索引 {options.oss.index!r} 不存在，请先在 Bucket "
                f"{options.oss.bucket!r} 中创建索引（见 references/usage.md）"
            ) from error
        _warn(f"无法读取索引配置，跳过预检：{error}")
        return None
    except IngestError as error:
        _warn(f"无法读取索引配置，跳过预检：{error}")
        return None

    info = vectors.index_container(response)
    raw_dimension = info.get("dimension")
    if raw_dimension is not None:
        try:
            dimension = int(raw_dimension)
        except (TypeError, ValueError):
            dimension = None
        if dimension is not None and dimension != options.dimension:
            raise IngestError(
                f"索引维度 {dimension} 与 --dimension {options.dimension} 不一致"
            )
    status = info.get("status")
    if isinstance(status, str) and status and status != "enable":
        raise IngestError(
            f"索引 {options.oss.index!r} 状态为 {status!r}，需要 'enable' 才能写入"
        )
    return info


def run_ingest(inputs: Sequence[str], options: IngestOptions) -> tuple[int, int]:
    """执行切片、向量化与写入，返回（切片数, 写入向量数）."""
    chunks = list(iter_chunks(inputs, options))
    if not chunks:
        raise IngestError("没有找到可写入的文本内容")
    if options.dry_run:
        for chunk in chunks:
            print(
                f"[dry-run] {chunk.key}\t{len(chunk.text)} chars\t"
                f"{chunk.metadata.get('source', '')}"
            )
        return len(chunks), 0

    precheck_index(options)
    written = 0
    pending: list[dict[str, Any]] = []
    for batch in _chunk_batches(chunks, options.embed_batch_size):
        embeddings = embedding.embed_texts(options, [chunk.text for chunk in batch])
        pending.extend(
            _vector_payload(chunk, vector) for chunk, vector in zip(batch, embeddings)
        )
        while len(pending) >= options.vector_batch_size:
            vectors.put_vectors(
                options.oss, options.oss.index, pending[: options.vector_batch_size]
            )
            written += options.vector_batch_size
            pending = pending[options.vector_batch_size :]
            if not options.quiet:
                print(f"[write] 已写入 {written}/{len(chunks)}", file=sys.stderr)

    if pending:
        vectors.put_vectors(options.oss, options.oss.index, pending)
        written += len(pending)
        if not options.quiet:
            print(f"[write] 已写入 {written}/{len(chunks)}", file=sys.stderr)
    return len(chunks), written
