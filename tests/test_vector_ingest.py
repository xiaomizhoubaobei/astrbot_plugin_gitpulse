"""Tests for the vector_ingest.py tool bundled with the vector-knowledge skill."""

import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPTS_DIR = (
    Path(__file__).resolve().parents[1]
    / ".claude"
    / "skills"
    / "vector-knowledge"
    / "scripts"
)
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from vector_knowledge import chunking  # noqa: E402  # isort: skip
from vector_knowledge import cli  # noqa: E402  # isort: skip
from vector_knowledge import embedding  # noqa: E402  # isort: skip
from vector_knowledge import errors  # noqa: E402  # isort: skip
from vector_knowledge import ingest  # noqa: E402  # isort: skip
from vector_knowledge import models  # noqa: E402  # isort: skip
from vector_knowledge import oss  # noqa: E402  # isort: skip
from vector_knowledge import vectors  # noqa: E402  # isort: skip
import vector_ingest  # noqa: E402  # isort: skip


def _options(**overrides):
    """构造切片函数需要的最小参数集."""
    values = {
        "chunk_size": 500,
        "chunk_overlap": 50,
        "key_prefix": "cnb",
        "kind": "knowledge",
        "tags": [],
        "repo": "XMZZUZHI/Astrbot/astrbot_plugin_github_webhook",
        "group": "Astrbot",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _oss_config(**overrides):
    """构造 OSS 向量连接配置."""
    values = {
        "bucket": "cnb-knowledge-base",
        "index": "cnbknowledge",
        "region": "cn-shanghai",
        "account_id": "123",
        "endpoint": "cn-shanghai.oss-vectors.aliyuncs.com",
        "access_key_id": "ak",
        "access_key_secret": "sk",
    }
    values.update(overrides)
    return models.OssConfig(**values)


def test_uri_encode_encodes_arn_but_keeps_slashes():
    """ARN 中的冒号必须编码，路径分隔符保留."""
    encoded = oss._uri_encode("acs:ossvector:cn-shanghai:123:demo", keep_slash=True)

    assert encoded == "acs%3Aossvector%3Acn-shanghai%3A123%3Ademo"


def test_build_canonical_request_matches_oss_v4_layout():
    """规范请求必须包含 ARN 路径、裸查询串与空的附加头行."""
    headers = {
        "content-md5": "abc==",  # DevSkim: ignore DS126858
        "content-type": "application/json",
        "x-oss-content-sha256": "UNSIGNED-PAYLOAD",
        "x-oss-date": "20260101T000000Z",
    }

    canonical = oss.build_canonical_request(
        "POST",
        "/acs%3Aossvector%3Acn-shanghai%3A123%3Ademo/",
        "putVectors",
        headers,
    )

    assert canonical == (
        "POST\n"
        "/acs%3Aossvector%3Acn-shanghai%3A123%3Ademo/\n"
        "putVectors\n"
        "content-md5:abc==\n"  # DevSkim: ignore DS126858
        "content-type:application/json\n"
        "x-oss-content-sha256:UNSIGNED-PAYLOAD\n"
        "x-oss-date:20260101T000000Z\n"
        "\n"
        "\n"
        "UNSIGNED-PAYLOAD"
    )


def test_sign_v4_returns_expected_authorization():
    """固定输入下的签名应保持稳定（防止重构破坏 V4 算法）."""
    headers = {
        "content-md5": "abc==",  # DevSkim: ignore DS126858
        "content-type": "application/json",
        "x-oss-content-sha256": "UNSIGNED-PAYLOAD",
        "x-oss-date": "20260101T000000Z",
    }

    authorization = oss.sign_v4(
        "POST",
        "/acs%3Aossvector%3Acn-shanghai%3A123%3Ademo/",
        "putVectors",
        headers,
        "AKID",
        "SECRET",
        "cn-shanghai",
        "20260101T000000Z",
    )

    assert authorization == (
        "OSS4-HMAC-SHA256 Credential=AKID/20260101/cn-shanghai/oss/"
        "aliyun_v4_request,Signature="
        "7fcd2c6bcabc00d6a1888f9b48920aff"  # DevSkim: ignore DS173237
        "76481a8b89f2701f6ffb8eba1bfa1ece"  # DevSkim: ignore DS173237
    )


def test_chunk_text_respects_size_limit():
    """每个切片都不得超过 chunk_size."""
    text = ("第一段内容。" * 40 + "\n\n") * 3

    chunks = chunking.chunk_text(text, chunk_size=100, overlap=20)

    assert len(chunks) > 1
    assert all(len(chunk) <= 100 for chunk in chunks)


def test_chunk_text_prefers_sentence_boundary():
    """窗口内存在句号时应在句号后断开."""
    text = "A" * 60 + "。" + "B" * 60

    chunks = chunking.chunk_text(text, chunk_size=70, overlap=10)

    assert chunks[0] == "A" * 60 + "。"
    assert chunks[0].endswith("。")


def test_chunk_text_short_input_is_single_chunk():
    """短文本不切片."""
    assert chunking.chunk_text("hello", 100, 10) == ["hello"]


def test_chunk_text_rejects_non_positive_size():
    """chunk_size 非正数属于配置错误."""
    with pytest.raises(errors.IngestError):
        chunking.chunk_text("hello", 0, 0)


def test_chunks_from_jsonl_supports_text_content_and_custom_key(tmp_path):
    """JSONL 同时支持 text/content 字段、自定义 key 与 metadata."""
    path = tmp_path / "notes.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps(
                    {"content": "内容一", "metadata": {"repo": "owner/repo"}},
                    ensure_ascii=False,
                ),
                json.dumps({"text": "内容二", "key": "custom-key"}, ensure_ascii=False),
            ]
        ),
        encoding="utf-8",
    )

    repo = "XMZZUZHI/Astrbot/astrbot_plugin_github_webhook"
    repo_prefix = chunking._repo_key_prefix("cnb", repo)
    chunks = chunking._chunks_from_jsonl(path, _options())

    assert [chunk.text for chunk in chunks] == ["内容一", "内容二"]
    assert chunks[0].metadata["repo"] == "owner/repo"
    assert chunks[0].metadata["group"] == "Astrbot"
    assert chunks[0].metadata["chunk"] == 0
    assert chunks[0].metadata["total"] == 2
    assert chunks[0].key.startswith(f"{repo_prefix}:")
    assert chunks[1].key == f"{repo_prefix}:custom-key"


def test_chunks_from_text_sets_title_and_tags(tmp_path):
    """Markdown 文件应提取标题并带上公共元数据."""
    path = tmp_path / "doc.md"
    path.write_text("# 标题\n\n正文内容。", encoding="utf-8")

    chunks = chunking._chunks_from_text(path, _options(tags=["cnb", "gpg"]))

    assert len(chunks) == 1
    assert chunks[0].metadata["title"] == "标题"
    assert chunks[0].metadata["tags"] == ["cnb", "gpg"]
    assert chunks[0].metadata["kind"] == "knowledge"
    assert chunks[0].metadata["repo"] == _options().repo
    assert chunks[0].metadata["group"] == "Astrbot"
    assert chunks[0].metadata["source"].endswith("doc.md")


def test_default_key_is_stable_and_scope_sensitive():
    """同一仓库/来源/序号稳定；不同序号或不同仓库不冲突."""
    repo = "XMZZUZHI/Astrbot/astrbot_plugin_github_webhook"
    first = chunking._default_key("cnb", repo, "docs/a.md", 0)
    second = chunking._default_key("cnb", repo, "docs/a.md", 0)
    other = chunking._default_key("cnb", repo, "docs/a.md", 1)
    other_repo = chunking._default_key("cnb", "XMZZUZHI/market", "docs/a.md", 0)

    assert first == second
    assert first != other
    assert first != other_repo


@pytest.mark.parametrize(
    ("remote", "expected"),
    [
        (
            "https://cnb.cool/XMZZUZHI/Astrbot/astrbot_plugin_github_webhook.git",
            "XMZZUZHI/Astrbot/astrbot_plugin_github_webhook",
        ),
        ("git@github.com:owner/repo.git", "owner/repo"),
        ("ssh://git@github.com/owner/repo.git", "owner/repo"),
        ("", None),
        ("https://github.com/owner", None),
    ],
)
def test_parse_repo_from_remote(remote, expected):
    """应从 https / ssh / scp 形式的 origin URL 解析仓库标识."""
    assert chunking.parse_repo_from_remote(remote) == expected


@pytest.mark.parametrize("repo", ["../evil", "owner", "owner/repo/../x", "a b/c"])
def test_normalize_repo_rejects_invalid(repo):
    """非法仓库标识必须被拒绝，避免进入 metadata/key."""
    assert chunking.normalize_repo(repo) is None


def test_repo_group_for_cnb_and_github_paths():
    """CNB 三级路径取第二段，GitHub 两级路径取 owner."""
    assert (
        chunking.repo_group("XMZZUZHI/Astrbot/astrbot_plugin_github_webhook")
        == "Astrbot"
    )
    assert chunking.repo_group("owner/repo") == "owner"


def test_dry_run_does_not_require_credentials(monkeypatch, tmp_path, capsys):
    """dry-run 只切片，不读取凭证、不发网络请求."""
    for name in (
        "ALIBABA_CLOUD_ACCESS_KEY_ID",
        "ALIBABA_CLOUD_ACCESS_KEY_SECRET",
        "OSS_ACCESS_KEY_ID",
        "OSS_ACCESS_KEY_SECRET",
        "DASHSCOPE_API_KEY",
        "OSS_VECTOR_ACCOUNT_ID",
        "ALIBABA_CLOUD_ACCOUNT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "note.md"
    path.write_text("# 标题\n\n正文内容。", encoding="utf-8")

    exit_code = cli.main(
        [
            "--dry-run",
            "--repo",
            "XMZZUZHI/Astrbot/astrbot_plugin_github_webhook",
            str(path),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "dry-run" in captured.out + captured.err


def test_real_run_reports_missing_credentials(monkeypatch, tmp_path, capsys):
    """非 dry-run 缺少凭证时应给出明确错误而不是抛出堆栈."""
    for name in (
        "ALIBABA_CLOUD_ACCESS_KEY_ID",
        "ALIBABA_CLOUD_ACCESS_KEY_SECRET",
        "OSS_ACCESS_KEY_ID",
        "OSS_ACCESS_KEY_SECRET",
        "DASHSCOPE_API_KEY",
        "OSS_VECTOR_ACCOUNT_ID",
        "ALIBABA_CLOUD_ACCOUNT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "note.md"
    path.write_text("正文内容。", encoding="utf-8")

    exit_code = cli.main([str(path)])

    assert exit_code == 2
    assert "缺少必要配置" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (["--embed-batch-size", "0"], "embed_batch_size"),
        (["--embed-batch-size", "11"], "embed_batch_size"),
        (["--vector-batch-size", "0"], "vector_batch_size"),
        (["--vector-batch-size", "501"], "vector_batch_size"),
        (["--dimension", "0"], "dimension"),
    ],
)
def test_invalid_batch_or_dimension_returns_clean_error(
    tmp_path, capsys, flags, message
):
    """批次/维度非法时应返回 IngestError 而不是 ValueError 或死循环."""
    path = tmp_path / "note.md"
    path.write_text("正文内容。", encoding="utf-8")

    exit_code = cli.main(
        [
            "--dry-run",
            "--repo",
            "XMZZUZHI/Astrbot/astrbot_plugin_github_webhook",
            *flags,
            str(path),
        ]
    )

    assert exit_code == 2
    assert message in capsys.readouterr().err


def test_http_request_rejects_non_https():
    """非 https URL 必须在发请求前被拒绝，避免 file:/自定义协议（Bandit B310）."""
    url = urllib.parse.urlunsplit(("http", "example.com", "/", "", ""))
    request = urllib.request.Request(url, data=b"{}", method="POST")

    with pytest.raises(errors.IngestError, match="仅允许 https"):
        oss._http_request(request, timeout=1, retries=0)


def test_query_vectors_builds_expected_payload(monkeypatch):
    """指定 repo 时检索请求必须带 metadata filter，实现仓库级隔离."""
    captured = {}

    def fake_request(config, operation, body):
        captured.update(operation=operation, body=body)
        return {"vectors": [{"key": "k1", "distance": 0.1, "metadata": {}}]}

    monkeypatch.setattr(oss, "_oss_vector_request", fake_request)

    result = vectors.query_vectors(
        _oss_config(),
        "idx",
        [0.1, 0.2],
        2,
        repo="XMZZUZHI/Astrbot/astrbot_plugin_github_webhook",
    )

    assert captured["operation"] == "queryVectors"
    assert captured["body"] == {
        "indexName": "idx",
        "queryVector": {"float32": [0.1, 0.2]},
        "topK": 2,
        "returnDistance": True,
        "returnMetadata": True,
        "filter": {"repo": {"$eq": "XMZZUZHI/Astrbot/astrbot_plugin_github_webhook"}},
    }
    assert result[0]["key"] == "k1"


def test_list_vectors_paginates_and_combines(monkeypatch):
    """ListVectors 应自动翻页并合并结果."""
    calls = []

    def fake_request(config, operation, body):
        calls.append((operation, body))
        if "nextToken" not in body:
            return {"vectors": [{"key": "a"}], "nextToken": "t1"}
        return {"vectors": [{"key": "b"}], "nextToken": ""}

    monkeypatch.setattr(oss, "_oss_vector_request", fake_request)

    result = vectors.list_vectors(_oss_config(), "idx")

    assert [vector["key"] for vector in result] == ["a", "b"]
    assert calls[0][0] == "listVectors"
    assert calls[0][1]["returnMetadata"] is True
    assert calls[1][1]["nextToken"] == "t1"


def test_list_vectors_applies_repo_filter(monkeypatch):
    """按仓库审计时应把 repo 作为 metadata filter 传给 ListVectors."""
    captured = {}

    def fake_request(config, operation, body):
        captured.update(body)
        return {"vectors": [], "nextToken": ""}

    monkeypatch.setattr(oss, "_oss_vector_request", fake_request)

    vectors.list_vectors(_oss_config(), "idx", repo="owner/repo")

    assert captured["filter"] == {"repo": {"$eq": "owner/repo"}}


def test_list_vectors_detects_repeated_token(monkeypatch):
    """服务端重复返回同一 nextToken 时必须中止，避免死循环."""

    def fake_request(config, operation, body):
        return {"vectors": [], "nextToken": "same"}

    monkeypatch.setattr(oss, "_oss_vector_request", fake_request)

    with pytest.raises(errors.IngestError, match="重复"):
        vectors.list_vectors(_oss_config(), "idx")


def test_list_repo_counts_groups_by_metadata(monkeypatch):
    """按 metadata.repo 统计数量，缺失的归入 (unassigned)."""
    monkeypatch.setattr(
        vectors,
        "list_vectors",
        lambda config, index: [
            {"key": "1", "metadata": {"repo": "a/b"}},
            {"key": "2", "metadata": {"repo": "a/b"}},
            {"key": "3", "metadata": {"repo": "c/d"}},
            {"key": "4", "metadata": {}},
        ],
    )

    counts = vectors.list_repo_counts(_oss_config(), "idx")

    assert counts == {"a/b": 2, "c/d": 1, "(unassigned)": 1}


def test_delete_vectors_batches_keys(monkeypatch):
    """DeleteVectors 单批超过上限时应拆分."""
    monkeypatch.setattr(vectors, "MAX_DELETE_BATCH", 2)
    calls = []

    def fake_request(config, operation, body):
        calls.append((operation, body))
        return {}

    monkeypatch.setattr(oss, "_oss_vector_request", fake_request)

    deleted = vectors.delete_vectors(_oss_config(), "idx", ["a", "b", "c"])

    assert deleted == 3
    assert len(calls) == 2
    assert calls[0][0] == "deleteVectors"
    assert calls[0][1]["keys"] == ["a", "b"]
    assert calls[1][1]["keys"] == ["c"]


def test_delete_repo_dry_run_does_not_delete(monkeypatch):
    """--dry-run 只统计数量，不调用删除接口."""
    monkeypatch.setattr(
        vectors,
        "list_vectors",
        lambda config, index, repo=None: [
            {"key": "a"},
            {"key": "b"},
        ],
    )
    monkeypatch.setattr(
        vectors,
        "delete_vectors",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("不应删除")),
    )

    assert vectors.delete_repo(_oss_config(), "idx", "owner/repo", dry_run=True) == 2


def test_delete_repo_deletes_all_keys(monkeypatch):
    """非 dry-run 时应删除该仓库的全部主键."""
    monkeypatch.setattr(
        vectors,
        "list_vectors",
        lambda config, index, repo=None: [{"key": "a"}, {"key": "b"}],
    )
    captured = {}
    monkeypatch.setattr(
        vectors,
        "delete_vectors",
        lambda config, index, keys: captured.update(keys=list(keys)) or len(keys),
    )

    deleted = vectors.delete_repo(_oss_config(), "idx", "owner/repo")

    assert deleted == 2
    assert captured["keys"] == ["a", "b"]


def test_query_vectors_without_repo_omits_filter(monkeypatch):
    """跨仓库检索时不带 repo filter."""
    captured = {}

    def fake_request(config, operation, body):
        captured["body"] = body
        return {"vectors": []}

    monkeypatch.setattr(oss, "_oss_vector_request", fake_request)

    vectors.query_vectors(_oss_config(), "idx", [0.1], 1)

    assert "filter" not in captured["body"]


@pytest.mark.parametrize("top_k", [0, -1, 501])
def test_query_vectors_rejects_invalid_top_k(top_k):
    """top_k 超出 1~500 时应给出清理后的错误."""
    with pytest.raises(errors.IngestError, match="top_k"):
        vectors.query_vectors(_oss_config(), "idx", [0.1], top_k)


def test_run_query_all_repos_passes_no_filter(monkeypatch):
    """--all-repos 模式下 run_query 不应传 repo filter."""
    captured = {}

    monkeypatch.setattr(embedding, "embed_texts", lambda options, texts: [[0.1]])

    def fake_query(config, index, vector, top_k, repo=None):
        captured["repo"] = repo
        return []

    monkeypatch.setattr(vectors, "query_vectors", fake_query)
    options = SimpleNamespace(oss=_oss_config(), repo="owner/repo")

    cli.run_query(options, "q", 3, all_repos=True)

    assert captured["repo"] is None


def test_main_query_mode_outputs_results(monkeypatch, capsys):
    """--query 模式应完成嵌入、检索并按可读格式输出."""
    for name, value in (
        ("ALIBABA_CLOUD_ACCESS_KEY_ID", "ak"),
        ("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "sk"),
        ("DASHSCOPE_API_KEY", "dk"),
        ("OSS_VECTOR_ACCOUNT_ID", "123"),
    ):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        embedding,
        "embed_texts",
        lambda options, texts: [[0.1, 0.2]],
    )
    monkeypatch.setattr(
        vectors,
        "query_vectors",
        lambda config, index, vector, top_k, repo=None: [
            {
                "key": "k1",
                "distance": 0.01,
                "metadata": {
                    "repo": "XMZZUZHI/Astrbot/astrbot_plugin_github_webhook",
                    "source": "docs/a.md",
                    "kind": "pitfall",
                },
            }
        ],
    )

    exit_code = cli.main(
        [
            "--query",
            "GPG unknown_key 怎么修",
            "--repo",
            "XMZZUZHI/Astrbot/astrbot_plugin_github_webhook",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "k1" in captured.out
    assert "docs/a.md" in captured.out


def test_query_repo_and_all_repos_conflict(monkeypatch, capsys):
    """--repo 与 --all-repos 不能同时使用."""
    for name, value in (
        ("ALIBABA_CLOUD_ACCESS_KEY_ID", "ak"),
        ("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "sk"),
        ("DASHSCOPE_API_KEY", "dk"),
        ("OSS_VECTOR_ACCOUNT_ID", "123"),
    ):
        monkeypatch.setenv(name, value)

    exit_code = cli.main(["--query", "x", "--repo", "owner/repo", "--all-repos"])

    assert exit_code == 2
    assert "不能同时使用" in capsys.readouterr().err


def test_main_all_repos_query_without_repo(monkeypatch, capsys):
    """--all-repos 检索不应因自动识别仓库而误报冲突."""
    for name, value in (
        ("ALIBABA_CLOUD_ACCESS_KEY_ID", "ak"),
        ("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "sk"),
        ("DASHSCOPE_API_KEY", "dk"),
        ("OSS_VECTOR_ACCOUNT_ID", "123"),
    ):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(embedding, "embed_texts", lambda options, texts: [[0.1]])
    monkeypatch.setattr(
        vectors,
        "query_vectors",
        lambda config, index, vector, top_k, repo=None: [
            {"key": "k1", "distance": 0.1, "metadata": {}}
        ],
    )

    exit_code = cli.main(["--query", "x", "--all-repos"])

    assert exit_code == 0
    assert "k1" in capsys.readouterr().out


def test_query_mode_rejects_inputs_and_dry_run(capsys):
    """--query 与输入文件/--dry-run 互斥，参数错误应返回 2."""
    assert cli.main(["--query", "x", "a.md"]) == 2
    assert "不能同时使用" in capsys.readouterr().err

    assert cli.main(["--query", "x", "--dry-run"]) == 2
    assert "不支持 --dry-run" in capsys.readouterr().err


def test_main_without_inputs_returns_error(capsys):
    """既没有输入文件也没有 --query 时应给出明确错误."""
    assert cli.main([]) == 2
    assert "请提供输入文件" in capsys.readouterr().err


def _set_oss_env(monkeypatch):
    """设置审计/清理所需的最小 OSS 凭证（不需要百炼 Key）."""
    for name, value in (
        ("ALIBABA_CLOUD_ACCESS_KEY_ID", "ak"),
        ("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "sk"),
        ("OSS_VECTOR_ACCOUNT_ID", "123"),
    ):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("ALIBABA_CLOUD_ACCOUNT_ID", raising=False)


def test_main_list_repos_does_not_require_dashscope(monkeypatch, capsys):
    """--list-repos 只读 OSS，不应强制要求 DASHSCOPE_API_KEY."""
    _set_oss_env(monkeypatch)
    monkeypatch.setattr(
        vectors,
        "list_repo_counts",
        lambda config, index: {"b/repo": 2, "a/repo": 1},
    )

    exit_code = cli.main(["--list-repos"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "b/repo" in captured.out
    assert "TOTAL" in captured.out


def test_main_list_repos_json(monkeypatch, capsys):
    """--list-repos --json 应输出机器可读映射."""
    _set_oss_env(monkeypatch)
    monkeypatch.setattr(
        vectors, "list_repo_counts", lambda config, index: {"a/repo": 3}
    )

    assert cli.main(["--list-repos", "--json"]) == 0

    assert json.loads(capsys.readouterr().out) == {"a/repo": 3}


def test_main_delete_requires_repo(capsys):
    """--delete 必须显式指定仓库，避免误删全库."""
    assert cli.main(["--delete"]) == 2
    assert "必须显式指定 --repo" in capsys.readouterr().err


def test_main_delete_dry_run(monkeypatch, capsys):
    """--delete --dry-run 只统计，不真正删除."""
    _set_oss_env(monkeypatch)
    monkeypatch.setattr(vectors, "delete_repo", lambda *args, **kwargs: 5)

    assert cli.main(["--delete", "--repo", "owner/repo", "--dry-run"]) == 0
    assert "将删除 5 条" in capsys.readouterr().err


def test_main_list_repos_rejects_inputs(capsys):
    """--list-repos 不应与输入文件混用."""
    assert cli.main(["--list-repos", "a.md"]) == 2
    assert "不能与其它操作或输入混用" in capsys.readouterr().err


def test_main_delete_rejects_all_repos(capsys):
    """--delete 不允许搭配 --all-repos."""
    assert cli.main(["--delete", "--repo", "owner/repo", "--all-repos"]) == 2
    assert "只能与 --repo" in capsys.readouterr().err


def _ingest_options(**overrides):
    """构造预检/写入所需的最小 IngestOptions."""
    values = {
        "oss": _oss_config(index="idx"),
        "dashscope_api_key": "dk",
        "repo": "owner/repo",
        "dimension": 1024,
        "quiet": True,
    }
    values.update(overrides)
    return models.IngestOptions(**values)


def test_get_vector_index_builds_expected_payload(monkeypatch):
    """GetVectorIndex 使用裸查询串与 indexName 请求体."""
    captured = {}

    def fake_request(config, operation, body):
        captured.update(operation=operation, body=body)
        return {"indexName": "idx", "dimension": 1024, "status": "enable"}

    monkeypatch.setattr(oss, "_oss_vector_request", fake_request)

    info = vectors.get_vector_index(_oss_config(), "idx")

    assert captured == {"operation": "getVectorIndex", "body": {"indexName": "idx"}}
    assert info["dimension"] == 1024


def test_precheck_index_accepts_matching_config(monkeypatch):
    """维度与状态都匹配时预检通过，并返回索引信息."""
    monkeypatch.setattr(
        vectors,
        "get_vector_index",
        lambda config, index: {"dimension": 1024, "status": "enable"},
    )

    info = ingest.precheck_index(_ingest_options())

    assert info == {"dimension": 1024, "status": "enable"}


def test_precheck_index_unwraps_index_container(monkeypatch):
    """兼容文档中的 index 容器结构."""
    monkeypatch.setattr(
        vectors,
        "get_vector_index",
        lambda config, index: {"index": {"dimension": "1024", "status": "enable"}},
    )

    info = ingest.precheck_index(_ingest_options())

    assert info == {"dimension": "1024", "status": "enable"}


def test_precheck_index_rejects_dimension_mismatch(monkeypatch):
    """索引维度与 --dimension 不一致时必须在嵌入前失败."""
    monkeypatch.setattr(
        vectors,
        "get_vector_index",
        lambda config, index: {"dimension": 1536, "status": "enable"},
    )

    with pytest.raises(errors.IngestError, match="维度"):
        ingest.precheck_index(_ingest_options())


def test_precheck_index_rejects_non_enable_status(monkeypatch):
    """索引仍在 creating/deleting 时不能写入."""
    monkeypatch.setattr(
        vectors,
        "get_vector_index",
        lambda config, index: {"dimension": 1024, "status": "creating"},
    )

    with pytest.raises(errors.IngestError, match="enable"):
        ingest.precheck_index(_ingest_options())


def test_precheck_index_missing_index_is_fatal(monkeypatch):
    """索引不存在（404）时必须给出创建索引的提示."""

    def fake_request(config, index):
        raise errors.OssHttpError(404, '{"Code":"NoSuchVectorIndex"}')

    monkeypatch.setattr(vectors, "get_vector_index", fake_request)

    with pytest.raises(errors.IngestError, match="不存在"):
        ingest.precheck_index(_ingest_options())


@pytest.mark.parametrize(
    "error",
    [
        errors.OssHttpError(403, '{"Code":"AccessDenied"}'),
        errors.IngestError("网络错误: timed out"),
    ],
)
def test_precheck_index_permission_or_network_only_warns(monkeypatch, capsys, error):
    """权限不足或网络异常只告警，不阻断只有数据面权限的凭证."""

    def fake_request(config, index):
        raise error

    monkeypatch.setattr(vectors, "get_vector_index", fake_request)

    assert ingest.precheck_index(_ingest_options()) is None
    assert "跳过预检" in capsys.readouterr().err


def test_run_ingest_prechecks_before_embedding(monkeypatch, tmp_path):
    """写入前先预检索引，再消耗嵌入额度."""
    path = tmp_path / "note.md"
    path.write_text("正文内容。", encoding="utf-8")
    order = []

    def fake_precheck(options):
        order.append("precheck")

    def fake_embed(options, texts):
        order.append("embed")
        return [[0.0] * options.dimension for _ in texts]

    def fake_put(config, index, vectors):
        order.append("put")

    monkeypatch.setattr(ingest, "precheck_index", fake_precheck)
    monkeypatch.setattr(embedding, "embed_texts", fake_embed)
    monkeypatch.setattr(vectors, "put_vectors", fake_put)

    chunk_count, written = ingest.run_ingest([str(path)], _ingest_options())

    assert order == ["precheck", "embed", "put"]
    assert (chunk_count, written) == (1, 1)


def test_run_ingest_dry_run_skips_precheck(monkeypatch, tmp_path, capsys):
    """dry-run 不调用任何 API，包括索引预检."""
    path = tmp_path / "note.md"
    path.write_text("正文内容。", encoding="utf-8")

    def fail(options):
        raise AssertionError("dry-run 不应触发预检")

    monkeypatch.setattr(ingest, "precheck_index", fail)

    assert ingest.run_ingest([str(path)], _ingest_options(dry_run=True)) == (
        1,
        0,
    )


def test_validate_chunks_rejects_oversized_key():
    """PutVectors 的 key 上限是 1024 字符."""
    chunk = models.Chunk(key="k" * 1025, text="正文", metadata={})

    with pytest.raises(errors.IngestError, match="主键长度"):
        ingest._validate_chunks([chunk])


def test_validate_chunks_rejects_duplicate_keys():
    """同一次导入内重复主键会导致整批写入失败."""
    chunks = [
        models.Chunk(key="dup", text="a", metadata={}),
        models.Chunk(key="dup", text="b", metadata={}),
    ]

    with pytest.raises(errors.IngestError, match="重复主键"):
        ingest._validate_chunks(chunks)


def test_validate_chunks_rejects_oversized_metadata():
    """可过滤 metadata 超过 2KB 时在嵌入前失败."""
    chunk = models.Chunk(key="big", text="正文", metadata={"text": "中" * 700})

    with pytest.raises(errors.IngestError, match="metadata"):
        ingest._validate_chunks([chunk])


def test_validate_chunks_accepts_boundary_metadata():
    """未超过 2KB 的 metadata 正常通过."""
    chunk = models.Chunk(key="ok", text="正文", metadata={"text": "中" * 600})

    ingest._validate_chunks([chunk])


def test_run_ingest_validates_before_precheck(monkeypatch, tmp_path):
    """本地校验失败时不触发预检与嵌入."""
    path = tmp_path / "duplicate.jsonl"
    path.write_text(
        '{"key": "dup", "text": "a"}\n{"key": "dup", "text": "b"}\n',
        encoding="utf-8",
    )

    def fail(*args, **kwargs):
        raise AssertionError("校验失败后不应调用任何 API")

    monkeypatch.setattr(ingest, "precheck_index", fail)
    monkeypatch.setattr(embedding, "embed_texts", fail)

    with pytest.raises(errors.IngestError, match="重复主键"):
        ingest.run_ingest([str(path)], _ingest_options())


def test_main_index_info_prints_human_readable(monkeypatch, capsys):
    """--index-info 输出关键索引字段，且不要求 DASHSCOPE_API_KEY."""
    _set_oss_env(monkeypatch)
    monkeypatch.setattr(
        vectors,
        "get_vector_index",
        lambda config, index: {
            "indexName": "cnbknowledge",
            "mode": "standard",
            "dataType": "float32",
            "dimension": 1024,
            "distanceMetric": "cosine",
            "status": "enable",
            "metadata": {"nonFilterableMetadataKeys": []},
        },
    )

    assert cli.main(["--index-info"]) == 0

    out = capsys.readouterr().out
    assert "indexName: cnbknowledge" in out
    assert "dimension: 1024" in out
    assert "status: enable" in out


def test_main_index_info_json(monkeypatch, capsys):
    """--index-info --json 输出机器可读配置."""
    _set_oss_env(monkeypatch)
    monkeypatch.setattr(
        vectors,
        "get_vector_index",
        lambda config, index: {
            "indexName": "cnbknowledge",
            "dimension": 1024,
            "status": "enable",
        },
    )

    assert cli.main(["--index-info", "--json"]) == 0

    assert json.loads(capsys.readouterr().out)["dimension"] == 1024


def test_main_index_info_rejects_mixed_modes(capsys):
    """--index-info 不能与输入文件或 --dry-run 混用."""
    assert cli.main(["--index-info", "a.md"]) == 2
    assert "不能与其它操作或输入混用" in capsys.readouterr().err

    assert cli.main(["--index-info", "--dry-run"]) == 2
    assert "不支持 --dry-run" in capsys.readouterr().err


def test_main_index_info_surfaces_api_error(monkeypatch, capsys):
    """--index-info 的 API 错误应走统一的 IngestError 出口."""
    _set_oss_env(monkeypatch)

    def fail(config, index):
        raise errors.OssHttpError(403, '{"Code":"AccessDenied"}')

    monkeypatch.setattr(vectors, "get_vector_index", fail)

    assert cli.main(["--index-info"]) == 2
    assert "HTTP 403" in capsys.readouterr().err


def test_account_id_falls_back_to_alibaba_cloud_env(monkeypatch):
    """OSS_VECTOR_ACCOUNT_ID 未设置时回落到 ALIBABA_CLOUD_ACCOUNT_ID."""
    _set_oss_env(monkeypatch)
    monkeypatch.delenv("OSS_VECTOR_ACCOUNT_ID", raising=False)
    monkeypatch.setenv("ALIBABA_CLOUD_ACCOUNT_ID", "456")

    args = cli.build_parser().parse_args(["--list-repos"])
    options = cli._build_options(args)

    assert options.oss.account_id == "456"


def test_account_id_prefers_oss_vector_env(monkeypatch):
    """两个账号 ID 环境变量同时存在时优先 OSS_VECTOR_ACCOUNT_ID."""
    _set_oss_env(monkeypatch)
    monkeypatch.setenv("ALIBABA_CLOUD_ACCOUNT_ID", "456")

    args = cli.build_parser().parse_args(["--list-repos"])
    options = cli._build_options(args)

    assert options.oss.account_id == "123"


def test_entry_script_delegates_to_cli_main():
    """入口脚本应直接暴露 cli.main，命令行用法保持不变."""
    assert vector_ingest.main is cli.main


def test_get_vectors_batches_and_sets_flags(monkeypatch):
    """每批最多 100 个 key，并透传 returnData/returnMetadata."""
    calls = []

    def fake_request(config, operation, body):
        calls.append(
            (
                operation,
                list(body["keys"]),
                body["returnData"],
                body["returnMetadata"],
            )
        )
        return {"vectors": [{"key": key} for key in body["keys"]]}

    monkeypatch.setattr(oss, "_oss_vector_request", fake_request)

    results = vectors.get_vectors(
        _oss_config(), "idx", [f"k{index}" for index in range(101)], return_data=True
    )

    assert len(results) == 101
    assert [len(call[1]) for call in calls] == [100, 1]
    assert all(call[0] == "getVectors" for call in calls)
    assert all(call[2] is True and call[3] is True for call in calls)


def test_get_vectors_deduplicates_keys(monkeypatch):
    """重复 key 只请求一次."""
    captured = {}

    def fake_request(config, operation, body):
        captured["keys"] = body["keys"]
        return {"vectors": []}

    monkeypatch.setattr(oss, "_oss_vector_request", fake_request)

    assert vectors.get_vectors(_oss_config(), "idx", ["k", "k", "j"]) == []
    assert captured["keys"] == ["k", "j"]


def test_get_vectors_rejects_empty_or_oversized_keys():
    """空 key 列表与超长 key 在发请求前报错."""
    with pytest.raises(errors.IngestError, match="至少需要"):
        vectors.get_vectors(_oss_config(), "idx", [])
    with pytest.raises(errors.IngestError, match="主键长度"):
        vectors.get_vectors(_oss_config(), "idx", ["k" * 1025])


def test_main_show_vectors_reports_missing_and_text(monkeypatch, capsys):
    """--show-vectors 输出元数据与缺失 key，且不要求百炼 Key."""
    _set_oss_env(monkeypatch)
    monkeypatch.setattr(
        vectors,
        "get_vectors",
        lambda *args, **kwargs: [
            {"key": "a", "metadata": {"title": "标题", "text": "原文"}}
        ],
    )

    assert cli.main(["--show-vectors", "a", "b"]) == 0

    out = capsys.readouterr().out
    assert "原文" in out
    assert "[missing] b" in out


def test_main_show_vectors_json(monkeypatch, capsys):
    """--show-vectors --json 输出 vectors 与 missing."""
    _set_oss_env(monkeypatch)
    monkeypatch.setattr(
        vectors,
        "get_vectors",
        lambda *args, **kwargs: [{"key": "a", "metadata": {"kind": "pitfall"}}],
    )

    assert cli.main(["--show-vectors", "a", "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["missing"] == []
    assert payload["vectors"][0]["key"] == "a"


def test_main_show_vectors_rejects_mixed_modes(monkeypatch, capsys):
    """--show-vectors 与其它模式互斥；--with-data 不能单独使用."""
    _set_oss_env(monkeypatch)

    assert cli.main(["--show-vectors", "a", "--query", "x"]) == 2
    assert "不能与其它操作" in capsys.readouterr().err

    assert cli.main(["--show-vectors", "a", "--repo", "owner/repo"]) == 2
    assert "不能与其它操作" in capsys.readouterr().err

    assert cli.main(["--with-data", "a.md"]) == 2
    assert "--with-data" in capsys.readouterr().err


def test_main_list_vectors_outputs_entries(monkeypatch, capsys):
    """--list-vectors 按仓库输出 key 与元数据，且不要求百炼 Key."""
    _set_oss_env(monkeypatch)
    monkeypatch.setattr(
        vectors,
        "list_vectors",
        lambda config, index, repo=None: [
            {
                "key": "k2",
                "metadata": {"source": "b.md", "title": "第二条", "chunk": 1},
            },
            {
                "key": "k1",
                "metadata": {"source": "a.md", "title": "第一条", "chunk": 0},
            },
        ],
    )

    assert cli.main(["--list-vectors", "--repo", "owner/repo"]) == 0

    out = capsys.readouterr().out
    assert "第一条" in out and "第二条" in out
    assert out.index("k1") < out.index("k2")


def test_main_list_vectors_with_text(monkeypatch, capsys):
    """--with-text 才输出 metadata.text."""
    _set_oss_env(monkeypatch)
    monkeypatch.setattr(
        vectors,
        "list_vectors",
        lambda config, index, repo=None: [
            {"key": "k", "metadata": {"title": "标题", "text": "原文"}}
        ],
    )

    assert cli.main(["--list-vectors", "--repo", "owner/repo"]) == 0
    assert "原文" not in capsys.readouterr().out

    assert cli.main(["--list-vectors", "--repo", "owner/repo", "--with-text"]) == 0
    assert "原文" in capsys.readouterr().out


def test_main_list_vectors_json(monkeypatch, capsys):
    """--list-vectors --json 输出原始向量列表."""
    _set_oss_env(monkeypatch)
    monkeypatch.setattr(
        vectors,
        "list_vectors",
        lambda config, index, repo=None: [{"key": "k", "metadata": {"title": "标题"}}],
    )

    assert cli.main(["--list-vectors", "--repo", "owner/repo", "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["key"] == "k"


def test_main_list_vectors_requires_repo(monkeypatch, capsys):
    """--list-vectors 必须显式指定 --repo."""
    _set_oss_env(monkeypatch)

    assert cli.main(["--list-vectors"]) == 2
    assert "必须显式指定 --repo" in capsys.readouterr().err


def test_main_list_vectors_rejects_mixed_modes(monkeypatch, capsys):
    """--list-vectors 与其它模式互斥；--with-text 不能单独使用."""
    _set_oss_env(monkeypatch)

    assert cli.main(["--list-vectors", "--repo", "owner/repo", "--query", "x"]) == 2
    assert "不能与其它操作" in capsys.readouterr().err

    assert cli.main(["--list-vectors", "--repo", "owner/repo", "a.md"]) == 2
    assert "不能与其它操作" in capsys.readouterr().err

    assert cli.main(["--with-text", "a.md"]) == 2
    assert "--with-text" in capsys.readouterr().err


def test_main_delete_keys_dry_run(monkeypatch, capsys):
    """--delete-keys --dry-run 只预览去重后的 key，不调用删除 API."""
    _set_oss_env(monkeypatch)

    def fail(*args, **kwargs):
        raise AssertionError("dry-run 不应调用删除接口")

    monkeypatch.setattr(vectors, "delete_vectors", fail)

    assert cli.main(["--delete-keys", "k1", "k1", "k2", "--dry-run"]) == 0

    captured = capsys.readouterr()
    assert captured.out.count("k1") == 1
    assert "k2" in captured.out
    assert "将删除 2 条" in captured.err


def test_main_delete_keys_calls_api(monkeypatch, capsys):
    """--delete-keys 去重后提交，并提示不可恢复."""
    _set_oss_env(monkeypatch)
    captured = {}

    def fake_delete(config, index, keys):
        captured["keys"] = list(keys)
        return len(set(keys))

    monkeypatch.setattr(vectors, "delete_vectors", fake_delete)

    assert cli.main(["--delete-keys", "k1", "k1", "k2"]) == 0

    assert captured["keys"] == ["k1", "k2"]
    assert "不可恢复" in capsys.readouterr().err


def test_main_delete_keys_requires_nonempty_key(monkeypatch, capsys):
    """全为空字符串时视为没有主键."""
    _set_oss_env(monkeypatch)

    assert cli.main(["--delete-keys", ""]) == 2
    assert "至少需要一个向量主键" in capsys.readouterr().err


def test_main_delete_keys_rejects_mixed_modes(monkeypatch, capsys):
    """--delete-keys 不能与其它操作、输入或 --repo 混用."""
    _set_oss_env(monkeypatch)

    assert cli.main(["--delete-keys", "k", "--repo", "owner/repo"]) == 2
    assert "不能与其它操作" in capsys.readouterr().err

    assert cli.main(["--delete-keys", "k", "--query", "x"]) == 2
    assert "不能与其它操作" in capsys.readouterr().err

    assert cli.main(["a.md", "--delete-keys", "k"]) == 2
    assert "不能与其它操作" in capsys.readouterr().err


def test_delete_vectors_rejects_oversized_key():
    """删除接口同样遵守 key 长度上限."""
    with pytest.raises(errors.IngestError, match="主键长度"):
        vectors.delete_vectors(_oss_config(), "idx", ["k" * 1025])
