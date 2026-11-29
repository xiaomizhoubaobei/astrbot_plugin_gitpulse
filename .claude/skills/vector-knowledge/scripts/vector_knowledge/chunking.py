"""知识文档切片、仓库标识解析与元数据构造."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import urllib.parse
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from .errors import IngestError
from .models import Chunk, IngestOptions

SUPPORTED_SUFFIXES = frozenset({".md", ".markdown", ".txt", ".jsonl"})
# 切片时优先在这些边界处断开，避免把句子/段落从中间截断。
_SENTENCE_BOUNDARIES = ("\n\n", "\n", "。", "！", "？", ". ", "! ", "? ")
# 仓库标识：至少两段（owner/repo 或 org/group/repo），只允许安全字符。
_REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+$")


def normalize_repo(repo: str) -> str | None:
    """校验并归一化仓库标识；非法时返回 None.

    支持 ``owner/repo`` 与 CNB 的 ``org/group/repo`` 形式，拒绝空段与
    ``.`` / ``..`` 路径段，避免污染签名与 metadata。
    """
    value = repo.strip().strip("/")
    if not _REPO_PATTERN.fullmatch(value):
        return None
    if any(segment in {".", ".."} for segment in value.split("/")):
        return None
    return value


def repo_group(repo: str) -> str:
    """从仓库标识推导分组：CNB 取第二段，GitHub 风格取 owner."""
    parts = repo.split("/")
    return parts[1] if len(parts) >= 3 else parts[0]


def repo_hash(repo: str) -> str:
    """返回仓库标识的稳定短哈希，用于主键命名空间隔离."""
    return hashlib.sha256(repo.lower().encode("utf-8")).hexdigest()[:16]


def parse_repo_from_remote(url: str) -> str | None:
    """从 git remote URL 解析仓库标识，支持 https / ssh / scp 形式."""
    value = url.strip()
    if not value:
        return None
    if "://" not in value and ":" in value:
        # scp 形式：git@host:owner/repo.git
        _, _, path = value.partition(":")
    else:
        path = urllib.parse.urlparse(value).path
    path = path.strip().strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return normalize_repo(path)


def detect_repo() -> str | None:
    """从当前仓库的 origin remote 自动识别仓库标识."""
    try:
        result = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return parse_repo_from_remote(result.stdout)


def chunk_text(text: str, chunk_size: int, overlap: int) -> list[str]:
    """按字符窗口切分文本，优先在段落/句子边界断开，并保留少量重叠."""
    normalized = re.sub(r"\r\n?", "\n", text).strip()
    if not normalized:
        return []
    if chunk_size <= 0:
        raise IngestError("chunk_size 必须大于 0")
    overlap = max(0, min(overlap, chunk_size // 2))

    if len(normalized) <= chunk_size:
        return [normalized]

    chunks: list[str] = []
    start = 0
    total = len(normalized)
    while start < total:
        end = min(start + chunk_size, total)
        if end < total:
            window = normalized[start:end]
            cut = max(window.rfind(boundary) for boundary in _SENTENCE_BOUNDARIES)
            # 边界过靠前时宁可按窗口硬切，避免产生过短的碎片。
            if cut >= chunk_size // 2:
                end = (
                    start
                    + cut
                    + len(
                        next(
                            boundary
                            for boundary in _SENTENCE_BOUNDARIES
                            if window[cut:].startswith(boundary)
                        )
                    )
                )
        chunk = normalized[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= total:
            break
        next_start = max(start + 1, end - overlap)
        newline = normalized.find("\n", next_start, end)
        if newline != -1:
            next_start = newline + 1
        start = next_start
    return chunks


def _iter_input_files(inputs: Sequence[str]) -> Iterator[Path]:
    """展开输入路径：目录递归收集受支持的文本文件，文件原样返回."""
    for raw in inputs:
        path = Path(raw)
        if path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_file() and child.suffix.lower() in SUPPORTED_SUFFIXES:
                    yield child
        elif path.is_file():
            if path.suffix.lower() not in SUPPORTED_SUFFIXES:
                raise IngestError(
                    f"不支持的文件类型: {path}（支持 "
                    f"{', '.join(sorted(SUPPORTED_SUFFIXES))}）"
                )
            yield path
        else:
            raise IngestError(f"输入路径不存在: {path}")


def _source_label(path: Path) -> str:
    """返回稳定的来源标识：优先使用相对当前目录的路径."""
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _repo_key_prefix(prefix: str, repo: str) -> str:
    """返回仓库级主键命名空间：不同仓库的同名文件不会互相覆盖."""
    digest = repo_hash(repo)
    return f"{prefix}:{digest}" if prefix else digest


def _default_key(prefix: str, repo: str, source: str, index: int) -> str:
    """生成稳定主键：同一仓库、同一来源的第 N 片始终覆盖同一向量."""
    source_digest = hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]
    return f"{_repo_key_prefix(prefix, repo)}:{source_digest}:{index:04d}"


def _base_metadata(options: IngestOptions, source: str) -> dict[str, Any]:
    """构造所有切片共享的元数据（含仓库与分组，用于检索隔离）."""
    metadata: dict[str, Any] = {"source": source, "kind": options.kind}
    if options.repo:
        metadata["repo"] = options.repo
    if options.group:
        metadata["group"] = options.group
    if options.tags:
        metadata["tags"] = list(options.tags)
    return metadata


def _chunks_from_text(path: Path, options: IngestOptions) -> list[Chunk]:
    """把纯文本/Markdown 文件切成带元数据的切片."""
    text = path.read_text(encoding="utf-8", errors="replace")
    source = _source_label(path)
    parts = chunk_text(text, options.chunk_size, options.chunk_overlap)
    title = next(
        (line[2:].strip() for line in text.splitlines() if line.startswith("# ")),
        "",
    )
    chunks: list[Chunk] = []
    for index, part in enumerate(parts):
        metadata = _base_metadata(options, source)
        metadata.update({"chunk": index, "total": len(parts)})
        if title:
            metadata["title"] = title
        chunks.append(
            Chunk(
                key=_default_key(options.key_prefix, options.repo, source, index),
                text=part,
                metadata=metadata,
            )
        )
    return chunks


def _chunks_from_jsonl(path: Path, options: IngestOptions) -> list[Chunk]:
    """把 JSONL 每行一条记录转换为切片；支持自定义 key/metadata."""
    source = _source_label(path)
    records: list[tuple[dict[str, Any], str]] = []
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line_number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as error:
                raise IngestError(
                    f"{path}:{line_number} JSON 解析失败: {error}"
                ) from error
            if not isinstance(record, dict):
                raise IngestError(f"{path}:{line_number} 记录必须是 JSON 对象")
            text = record.get("text") or record.get("content")
            if not isinstance(text, str) or not text.strip():
                continue
            records.append((record, text.strip()))

    chunks: list[Chunk] = []
    for index, (record, text) in enumerate(records):
        metadata = _base_metadata(options, source)
        extra = record.get("metadata")
        if isinstance(extra, dict):
            metadata.update(extra)
        metadata.update({"chunk": index, "total": len(records)})
        key = record.get("key")
        if not isinstance(key, str) or not key.strip():
            key = _default_key(options.key_prefix, options.repo, source, index)
        else:
            # 自定义 key 也强制落在仓库命名空间内，避免跨仓库覆盖。
            repo_prefix = _repo_key_prefix(options.key_prefix, options.repo)
            key = key.strip()
            if not key.startswith(f"{repo_prefix}:"):
                key = f"{repo_prefix}:{key}"
        chunks.append(Chunk(key=key, text=text, metadata=metadata))
    return chunks


def iter_chunks(inputs: Sequence[str], options: IngestOptions) -> Iterator[Chunk]:
    """遍历所有输入文件并产出切片."""
    for path in _iter_input_files(inputs):
        if path.suffix.lower() == ".jsonl":
            yield from _chunks_from_jsonl(path, options)
        else:
            yield from _chunks_from_text(path, options)
