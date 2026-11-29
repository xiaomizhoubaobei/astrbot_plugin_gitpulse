"""命令行参数解析、模式校验与执行编排."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

from . import chunking, embedding, ingest, vectors
from .errors import IngestError
from .models import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_DIMENSION,
    DEFAULT_EMBED_BATCH_SIZE,
    DEFAULT_MODEL,
    DEFAULT_VECTOR_BATCH_SIZE,
    IngestOptions,
    OssConfig,
)


def _env(*names: str) -> str:
    """返回第一个非空环境变量的值."""
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _build_options(args: argparse.Namespace) -> IngestOptions:
    """把命令行参数转换为导入配置，并做基础校验."""
    access_key_id = _env("ALIBABA_CLOUD_ACCESS_KEY_ID", "OSS_ACCESS_KEY_ID")
    access_key_secret = _env("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "OSS_ACCESS_KEY_SECRET")
    endpoint = args.endpoint or (
        f"{args.region}-internal.oss-vectors.aliyuncs.com"
        if args.internal
        else f"{args.region}.oss-vectors.aliyuncs.com"
    )

    list_mode = bool(getattr(args, "list_repos", False))
    list_vectors_mode = bool(getattr(args, "list_vectors", False))
    delete_mode = bool(getattr(args, "delete", False))
    delete_keys_mode = bool(getattr(args, "delete_keys", None))
    index_info_mode = bool(getattr(args, "index_info", False))
    show_mode = bool(getattr(args, "show_vectors", None))
    if args.with_data and not show_mode:
        raise IngestError("--with-data 只能与 --show-vectors 搭配使用")
    if args.with_text and not list_vectors_mode:
        raise IngestError("--with-text 只能与 --list-vectors 搭配使用")
    if delete_keys_mode and (
        list_mode
        or list_vectors_mode
        or delete_mode
        or index_info_mode
        or show_mode
        or args.query
        or args.repo
        or args.all_repos
        or args.inputs
    ):
        raise IngestError("--delete-keys 不能与其它操作、输入或 --repo 混用")
    if list_vectors_mode and (
        list_mode
        or delete_mode
        or index_info_mode
        or show_mode
        or args.query
        or args.all_repos
        or args.inputs
        or args.dry_run
    ):
        raise IngestError("--list-vectors 不能与其它操作、输入或 --dry-run 混用")
    if list_vectors_mode and not args.repo:
        raise IngestError("--list-vectors 必须显式指定 --repo")
    if show_mode and (
        list_mode
        or list_vectors_mode
        or delete_mode
        or index_info_mode
        or args.query
        or args.repo
        or args.all_repos
        or args.inputs
        or args.dry_run
    ):
        raise IngestError(
            "--show-vectors 不能与其它操作、输入、--repo 或 --dry-run 混用"
        )
    if list_mode and (
        delete_mode or args.query or args.repo or args.all_repos or args.inputs
    ):
        raise IngestError("--list-repos 不能与其它操作或输入混用")
    if delete_mode and (list_mode or args.query or args.all_repos or args.inputs):
        raise IngestError("--delete 只能与 --repo 搭配使用")
    if delete_mode and not args.repo:
        raise IngestError("--delete 必须显式指定 --repo，避免误删")
    if index_info_mode and (
        list_mode
        or delete_mode
        or args.query
        or args.all_repos
        or args.repo
        or args.inputs
    ):
        raise IngestError("--index-info 不能与其它操作或输入混用")
    if index_info_mode and args.dry_run:
        raise IngestError("--index-info 不支持 --dry-run")

    needs_oss = (
        list_mode
        or list_vectors_mode
        or delete_mode
        or delete_keys_mode
        or index_info_mode
        or show_mode
        or not args.dry_run
    )
    needs_dashscope = (
        not (
            list_mode
            or list_vectors_mode
            or delete_mode
            or delete_keys_mode
            or index_info_mode
            or show_mode
        )
        and not args.dry_run
    )
    if needs_oss:
        missing = [
            name
            for name, value in (
                ("ALIBABA_CLOUD_ACCESS_KEY_ID", access_key_id),
                ("ALIBABA_CLOUD_ACCESS_KEY_SECRET", access_key_secret),
            )
            if not value
        ]
        if needs_dashscope and not _env("DASHSCOPE_API_KEY"):
            missing.append("DASHSCOPE_API_KEY")
        if not args.account_id:
            missing.append(
                "--account-id / OSS_VECTOR_ACCOUNT_ID / ALIBABA_CLOUD_ACCOUNT_ID"
            )
        if missing:
            raise IngestError("缺少必要配置: " + ", ".join(missing))

    if not 0 < args.embed_batch_size <= embedding.MAX_EMBED_BATCH_SIZE:
        raise IngestError(
            f"embed_batch_size 必须在 1~{embedding.MAX_EMBED_BATCH_SIZE} 之间"
        )
    if not 0 < args.vector_batch_size <= vectors.MAX_VECTOR_BATCH_SIZE:
        raise IngestError(
            f"vector_batch_size 必须在 1~{vectors.MAX_VECTOR_BATCH_SIZE} 之间"
        )
    if args.chunk_size <= 0:
        raise IngestError("chunk_size 必须大于 0")
    if args.chunk_overlap < 0 or args.chunk_overlap >= args.chunk_size:
        raise IngestError("chunk_overlap 必须满足 0 <= overlap < chunk_size")
    if args.dimension <= 0:
        raise IngestError("dimension 必须大于 0")
    if args.timeout <= 0:
        raise IngestError("timeout 必须大于 0")
    if args.retries < 0:
        raise IngestError("retries 不能为负数")

    repo: str | None
    if list_mode or index_info_mode or show_mode or delete_keys_mode:
        repo = ""
    elif delete_mode or list_vectors_mode:
        repo = chunking.normalize_repo(args.repo)
        if not repo:
            raise IngestError(f"--repo 非法: {args.repo!r}")
    elif args.all_repos:
        if args.repo:
            raise IngestError("--all-repos 与 --repo 不能同时使用")
        if not args.query:
            raise IngestError("--all-repos 仅用于检索，写入必须指定仓库")
        repo = None
    elif args.repo:
        repo = chunking.normalize_repo(args.repo)
        if not repo:
            raise IngestError(f"--repo 非法: {args.repo!r}")
    else:
        repo = chunking.detect_repo()
        if not repo:
            raise IngestError(
                "无法确定仓库，请使用 --repo 指定（检索时可改用 --all-repos）"
            )

    group = chunking.repo_group(repo) if repo else ""
    oss = OssConfig(
        bucket=args.bucket,
        index=args.index,
        region=args.region,
        account_id=args.account_id,
        endpoint=endpoint,
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
        timeout=args.timeout,
        retries=args.retries,
    )
    return IngestOptions(
        oss=oss,
        dashscope_api_key=_env("DASHSCOPE_API_KEY"),
        repo=repo or "",
        group=group,
        model=args.model,
        dimension=args.dimension,
        chunk_size=args.chunk_size,
        chunk_overlap=args.chunk_overlap,
        embed_batch_size=args.embed_batch_size,
        vector_batch_size=args.vector_batch_size,
        key_prefix=args.key_prefix,
        kind=args.kind,
        tags=args.tag,
        dry_run=args.dry_run,
        quiet=args.quiet,
    )


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器."""
    parser = argparse.ArgumentParser(
        description=(
            "将知识文档切片、调用百炼 text-embedding-v4 生成向量，"
            "并通过 OSS V4 签名 API 按仓库隔离地写入/检索/审计/清理向量 Bucket"
            "（无需 SDK/ossutil）。"
        )
    )
    parser.add_argument(
        "inputs", nargs="*", help="Markdown/TXT 文件、JSONL 或目录（写入模式）"
    )
    parser.add_argument("--query", default="", help="检索文本；提供后进入只读检索模式")
    parser.add_argument("--top-k", type=int, default=5, help="检索返回条数（上限 500）")
    parser.add_argument(
        "--json", action="store_true", help="检索/审计/索引结果以 JSON 输出"
    )
    parser.add_argument(
        "--list-repos",
        action="store_true",
        help="列出各仓库的向量数量（仓库级审计）",
    )
    parser.add_argument(
        "--list-vectors",
        action="store_true",
        help="按 --repo 列出该仓库的全部向量主键与元数据（只读）",
    )
    parser.add_argument(
        "--with-text",
        action="store_true",
        help="与 --list-vectors 搭配，输出 metadata.text",
    )
    parser.add_argument(
        "--index-info",
        action="store_true",
        help="读取并打印向量索引配置与状态（只读，需要 oss:GetVectorIndex）",
    )
    parser.add_argument(
        "--show-vectors",
        nargs="+",
        metavar="KEY",
        help="按主键读取向量与元数据（只读，单批最多 100 个 key）",
    )
    parser.add_argument(
        "--with-data",
        action="store_true",
        help="与 --show-vectors 搭配，额外返回向量数据",
    )
    parser.add_argument(
        "--delete",
        action="store_true",
        help="删除 --repo 指定仓库的全部向量；建议先加 --dry-run 预览",
    )
    parser.add_argument(
        "--delete-keys",
        nargs="+",
        metavar="KEY",
        help="按主键删除指定向量（不可恢复，建议先加 --dry-run 预览）",
    )
    parser.add_argument(
        "--repo",
        default="",
        help="仓库标识（owner/repo 或 org/group/repo），默认从 origin 自动识别",
    )
    parser.add_argument(
        "--all-repos",
        action="store_true",
        help="跨仓库检索；写入模式必须指定具体仓库",
    )
    parser.add_argument(
        "--bucket",
        default=_env("OSS_VECTOR_BUCKET") or "cnb-knowledge-base",
        help="向量 Bucket 名称",
    )
    parser.add_argument(
        "--index",
        default=_env("OSS_VECTOR_INDEX") or "cnbknowledge",
        help="向量索引名称",
    )
    parser.add_argument(
        "--region",
        default=_env("OSS_VECTOR_REGION") or "cn-shanghai",
        help="OSS 地域 ID",
    )
    parser.add_argument(
        "--account-id",
        default=_env("OSS_VECTOR_ACCOUNT_ID", "ALIBABA_CLOUD_ACCOUNT_ID"),
        help=(
            "阿里云账号 ID（可通过 OSS_VECTOR_ACCOUNT_ID 或 "
            "ALIBABA_CLOUD_ACCOUNT_ID 设置）"
        ),
    )
    parser.add_argument(
        "--endpoint",
        default=_env("OSS_VECTOR_ENDPOINT"),
        help="向量 API 域名后缀，默认 <region>.oss-vectors.aliyuncs.com",
    )
    parser.add_argument(
        "--internal",
        action="store_true",
        help="使用内网 Endpoint（<region>-internal.oss-vectors.aliyuncs.com）",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help="嵌入模型名称")
    parser.add_argument(
        "--dimension", type=int, default=DEFAULT_DIMENSION, help="向量维度"
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=DEFAULT_CHUNK_SIZE,
        help="单切片最大字符数",
    )
    parser.add_argument(
        "--chunk-overlap",
        type=int,
        default=DEFAULT_CHUNK_OVERLAP,
        help="相邻切片重叠字符数",
    )
    parser.add_argument(
        "--embed-batch-size",
        type=int,
        default=DEFAULT_EMBED_BATCH_SIZE,
        help="单次嵌入请求的文本数（上限 10）",
    )
    parser.add_argument(
        "--vector-batch-size",
        type=int,
        default=DEFAULT_VECTOR_BATCH_SIZE,
        help="单次 PutVectors 的向量数（上限 500）",
    )
    parser.add_argument(
        "--key-prefix", default="cnb", help="向量主键前缀，留空表示不加前缀"
    )
    parser.add_argument(
        "--kind", default="knowledge", help="元数据 kind 字段（如 knowledge/pitfall）"
    )
    parser.add_argument(
        "--tag", action="append", default=[], help="元数据标签，可重复传入"
    )
    parser.add_argument("--timeout", type=float, default=60.0, help="HTTP 超时秒数")
    parser.add_argument("--retries", type=int, default=3, help="失败重试次数")
    parser.add_argument(
        "--dry-run", action="store_true", help="只展示切片计划，不调用任何 API"
    )
    parser.add_argument("--quiet", action="store_true", help="减少进度输出")
    return parser


def run_query(
    options: IngestOptions,
    query: str,
    top_k: int,
    as_json: bool = False,
    all_repos: bool = False,
) -> int:
    """检索知识库并输出结果，返回命中条数.

    默认只检索当前仓库；``all_repos=True`` 时跨仓库检索。
    """
    vector = embedding.embed_texts(options, [query])[0]
    repo = None if all_repos else (options.repo or None)
    results = vectors.query_vectors(options.oss, options.oss.index, vector, top_k, repo)

    if as_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return len(results)

    if not results:
        print("未找到匹配结果", file=sys.stderr)
        return 0

    scope = "all repos" if all_repos else (options.repo or "unknown")
    print(f"scope: {scope}", file=sys.stderr)
    for index, item in enumerate(results, start=1):
        distance = item.get("distance")
        print(f"{index}. {item.get('key', '')}  distance={distance}")
        metadata = item.get("metadata")
        if isinstance(metadata, dict):
            for field_name in ("repo", "source", "title", "kind", "chunk", "tags"):
                if field_name in metadata:
                    print(f"   {field_name}: {metadata[field_name]}")
    return len(results)


def run_delete_keys(
    options: IngestOptions, keys: Sequence[str], dry_run: bool = False
) -> int:
    """按主键删除向量，返回提交删除的 key 数量."""
    unique_keys = list(dict.fromkeys(key for key in keys if key))
    if not unique_keys:
        raise IngestError("至少需要一个向量主键")
    for key in unique_keys:
        if not 1 <= len(key) <= vectors.MAX_VECTOR_KEY_LENGTH:
            raise IngestError(
                f"主键长度 {len(key)} 超出 1~{vectors.MAX_VECTOR_KEY_LENGTH} 字符: "
                f"{key[:80]}"
            )

    if dry_run:
        for key in unique_keys:
            print(f"[dry-run] {key}")
        print(
            f"[dry-run] 将删除 {len(unique_keys)} 条向量（不可恢复）",
            file=sys.stderr,
        )
        return 0

    count = vectors.delete_vectors(options.oss, options.oss.index, unique_keys)
    print(f"已删除 {count} 条向量（不可恢复）", file=sys.stderr)
    return 0


def _vector_sort_key(item: dict[str, Any]) -> tuple[str, int, str]:
    """按 source / chunk / key 排序，便于人工比对."""
    metadata = item.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    chunk = metadata.get("chunk")
    return (
        str(metadata.get("source", "")),
        chunk if isinstance(chunk, int) else 0,
        str(item.get("key", "")),
    )


def run_list_vectors(
    options: IngestOptions,
    repo: str,
    with_text: bool = False,
    as_json: bool = False,
) -> int:
    """列出指定仓库的全部向量，返回条目数."""
    results = vectors.list_vectors(options.oss, options.oss.index, repo=repo)
    results.sort(key=_vector_sort_key)

    if as_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return len(results)

    for index, item in enumerate(results, start=1):
        print(f"{index}. {item.get('key', '')}")
        metadata = item.get("metadata")
        if not isinstance(metadata, dict):
            continue
        for field_name in ("title", "source", "kind", "chunk"):
            if field_name in metadata:
                print(f"   {field_name}: {metadata[field_name]}")
        if with_text and "text" in metadata:
            print(f"   text: {metadata['text']}")
    return len(results)


def run_show_vectors(
    options: IngestOptions,
    keys: Sequence[str],
    with_data: bool = False,
    as_json: bool = False,
) -> int:
    """按主键读取向量并输出，返回缺失的 key 数量."""
    results = vectors.get_vectors(
        options.oss,
        options.oss.index,
        keys,
        return_data=with_data,
        return_metadata=True,
    )
    returned = {item.get("key") for item in results if isinstance(item.get("key"), str)}
    requested = list(dict.fromkeys(keys))
    missing = [key for key in requested if key not in returned]

    if as_json:
        payload = {"vectors": results, "missing": missing}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return len(missing)

    for item in results:
        print(item.get("key", ""))
        metadata = item.get("metadata")
        if isinstance(metadata, dict):
            for field_name in (
                "repo",
                "source",
                "title",
                "kind",
                "chunk",
                "tags",
                "text",
            ):
                if field_name in metadata:
                    print(f"   {field_name}: {metadata[field_name]}")
        data = item.get("data")
        if with_data and isinstance(data, dict):
            float32 = data.get("float32")
            if isinstance(float32, list):
                print(f"   data: {len(float32)} floats")
    for key in missing:
        print(f"[missing] {key}")
    return len(missing)


def print_index_info(response: dict[str, Any], as_json: bool = False) -> None:
    """输出 ``GetVectorIndex`` 返回的索引配置."""
    info = vectors.index_container(response)
    if as_json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return
    for key in (
        "indexName",
        "mode",
        "dataType",
        "dimension",
        "distanceMetric",
        "status",
    ):
        if key in info:
            print(f"{key}: {info[key]}")
    if "metadata" in info:
        print(f"metadata: {json.dumps(info['metadata'], ensure_ascii=False)}")


def main(argv: Sequence[str] | None = None) -> int:
    """脚本入口：解析参数并执行导入、检索、审计或清理."""
    args = build_parser().parse_args(argv)
    try:
        if args.query and args.inputs:
            raise IngestError("--query 与输入文件不能同时使用")
        if args.query and args.dry_run:
            raise IngestError("--query 不支持 --dry-run")
        if (
            not (
                args.query
                or args.list_repos
                or args.list_vectors
                or args.delete
                or args.delete_keys is not None
                or args.index_info
                or args.show_vectors is not None
            )
            and not args.inputs
        ):
            raise IngestError(
                "请提供输入文件，或使用 --query / --list-repos / "
                "--list-vectors / --index-info / --show-vectors / "
                "--delete / --delete-keys"
            )

        options = _build_options(args)
        if args.index_info:
            print_index_info(
                vectors.get_vector_index(options.oss, options.oss.index), args.json
            )
            return 0

        if args.show_vectors is not None:
            run_show_vectors(options, args.show_vectors, args.with_data, args.json)
            return 0

        if args.list_vectors:
            run_list_vectors(options, options.repo, args.with_text, args.json)
            return 0

        if args.list_repos:
            counts = vectors.list_repo_counts(options.oss, options.oss.index)
            if args.json:
                print(json.dumps(counts, ensure_ascii=False, indent=2, sort_keys=True))
            else:
                total = 0
                for repo, count in sorted(
                    counts.items(), key=lambda item: (-item[1], item[0])
                ):
                    print(f"{count:>6}  {repo}")
                    total += count
                print(f"{total:>6}  TOTAL")
            return 0

        if args.delete_keys is not None:
            run_delete_keys(options, args.delete_keys, args.dry_run)
            return 0

        if args.delete:
            count = vectors.delete_repo(
                options.oss, options.oss.index, options.repo, args.dry_run
            )
            if args.dry_run:
                print(
                    f"[dry-run] 将删除 {count} 条向量（repo={options.repo}）",
                    file=sys.stderr,
                )
            else:
                print(
                    f"已删除 {count} 条向量（repo={options.repo}）",
                    file=sys.stderr,
                )
            return 0

        if args.query:
            count = run_query(
                options, args.query, args.top_k, args.json, args.all_repos
            )
            if not args.quiet and not args.json:
                print(f"查询完成：返回 {count} 条结果", file=sys.stderr)
            return 0

        chunk_count, written = ingest.run_ingest(args.inputs, options)
    except IngestError as error:
        print(f"错误: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130

    if options.dry_run:
        print(f"dry-run 完成：{chunk_count} 个切片（未写入）", file=sys.stderr)
    else:
        print(
            f"完成：{chunk_count} 个切片，写入 {written} 条向量到 "
            f"{options.oss.bucket}/{options.oss.index}",
            file=sys.stderr,
        )
    return 0
